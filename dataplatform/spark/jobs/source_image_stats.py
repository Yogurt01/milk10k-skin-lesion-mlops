"""Image statistics (STATS_VERSION of image_stats.py, with its 64-bit dHash) of the multi-source images that can be
read, into <namespace>.source_image_stats.

Where an image comes from (`image_origin`):
    lake_object     its object in the lake: s3:// (MinIO, the local sample) or gs:// (the full set on GKE, read
                    with the pod's Workload Identity token); checked against the bronze sha256 before decoding
    milk10k_folder  the main project's prepared MILK10k folder, mounted read-only at --milk10k-root (local only;
                    never copied anywhere: only the statistics and the sha256 are written)

Written per chunk, as the hashes (source_image_hashes.py): every image has a fixed chunk (a hash of its isic_id
modulo --chunks), each chunk is merged and committed on its own, so a stopped run keeps its finished chunks and a
rerun computes only the images without a row of the current STATS_VERSION. The plan is recomputed from the tables'
pinned snapshots, with no checkpoint. Reads hold at most DP_READ_BYTES of image bytes per worker. Rows of images that
left silver.source_images are deleted once no chunk is left. A rerun on unchanged input reads no image and writes
nothing.

Usage (job image): spark-submit --master 'local[4]' source_image_stats.py [--milk10k-root /milk10k]
    [--images lake.silver.source_images] [--namespace lake.silver] [--chunks 64] [--max-chunks N]
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

from image_stats import STATS_COLUMNS, STATS_VERSION, compute_stats

KEYS = ["isic_id", "image_origin"]
FOLDERS = ("train/derm", "train/clinical", "test/derm", "test/clinical")
ISIC_FILE = re.compile(r"^(ISIC_[0-9]{7})\.(jpg|jpeg|png)$", re.IGNORECASE)
METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"


def milk10k_index(root: Path) -> dict[str, str]:
    """isic_id -> path of each image in the MILK10k folder (train and test, dermoscopic and clinical)."""
    if not root.is_dir():
        raise SystemExit("MILK10K_DATA_DIR is not mounted: set it in dataplatform/.env (make check-milk10k)")
    index = {}
    for folder in FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for name in os.listdir(base):
            match = ISIC_FILE.match(name)
            if match:
                index[match.group(1)] = str(base / name)
    return index


def gcs_token() -> str:
    request = urllib.request.Request(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["access_token"]


READ_BYTES = 1536 * 1024 * 1024  # default cap on image bytes held at once per Python worker (DP_READ_BYTES)


def read_bytes_cap() -> int:
    """Image bytes a Python worker may hold at once (DP_READ_BYTES, default 1.5 GiB): read but not yet hashed. With
    one core per executor a worker runs one task at a time, so this is the cap per executor."""
    return max(1, int(os.environ.get("DP_READ_BYTES", str(READ_BYTES))))


class ByteBudget:
    """A counting budget of bytes shared by the read threads of one worker. A read takes its object's size before it
    reads the body and the consumer gives it back once the bytes are dropped. An object larger than the whole cap is
    let through alone, when nothing else is held."""

    def __init__(self, cap: int) -> None:
        import threading

        self.cap, self.held, self.peak = cap, 0, 0
        self._cond = threading.Condition()

    def acquire(self, n: int) -> None:
        with self._cond:
            while self.held > 0 and self.held + n > self.cap:
                self._cond.wait()
            self.held += n
            self.peak = max(self.peak, self.held)

    def release(self, n: int) -> None:
        with self._cond:
            self.held -= n
            self._cond.notify_all()


class Reader:
    """Reads one image's bytes by URI; one S3 client and one GCS token per Python worker, shared by its threads
    (boto3 clients are thread-safe; the lock only guards their lazy creation and the token refresh)."""

    def __init__(self) -> None:
        import threading

        self._s3 = None
        self._token, self._token_at = None, 0.0
        self._lock = threading.Lock()

    def read(self, uri: str, budget: ByteBudget | None = None) -> bytes:
        """The object's bytes. With a budget, its size is taken from the budget before the body is read (the caller
        gives back len(data) when it drops them); the size comes from the object store's length or the file's."""
        scheme, _, rest = uri.partition("://")
        bucket, _, key = rest.partition("/")
        if scheme == "s3":
            with self._lock:
                if self._s3 is None:
                    import boto3
                    from botocore.config import Config

                    self._s3 = boto3.client(
                        "s3",
                        endpoint_url=os.environ["S3_ENDPOINT"],
                        region_name=os.environ.get("AWS_REGION", "us-east-1"),
                        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5, "mode": "standard"}),
                    )
            obj = self._s3.get_object(Bucket=bucket, Key=key)
            return _held_read(obj["Body"].read, obj.get("ContentLength"), budget)
        if scheme == "gs":
            with self._lock:
                if self._token is None or time.time() - self._token_at > 1800:
                    self._token, self._token_at = gcs_token(), time.time()
            url = (
                f"https://storage.googleapis.com/storage/v1/b/{urllib.parse.quote(bucket)}/o/"
                f"{urllib.parse.quote(key, safe='')}?alt=media"
            )
            request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}"})
            for attempt in range(5):
                try:
                    with urllib.request.urlopen(request, timeout=120) as response:
                        length = response.headers.get("Content-Length")
                        return _held_read(response.read, int(length) if length else None, budget)
                except OSError:
                    if attempt == 4:
                        raise
                    time.sleep(2**attempt)
        if scheme == "file":
            path = Path("/" + rest.lstrip("/"))
            return _held_read(path.read_bytes, path.stat().st_size, budget)
        raise ValueError(f"unsupported image URI scheme {scheme!r}")


def read_threads() -> int:
    """Reads in flight per Python worker (DP_READ_THREADS, default 8): an object read waits on the network, so a few
    threads keep one core busy decoding; on the local folder and MinIO the reads are fast and the pool costs little."""
    return max(1, int(os.environ.get("DP_READ_THREADS", "8")))


def _held_read(read, length: int | None, budget: ByteBudget | None) -> bytes:
    """read() under the budget: take `length` first (after the read when the store gave none), give it back if the
    read fails, and correct it to the real size."""
    if budget is None:
        return read()
    taken = length or 0
    if taken:
        budget.acquire(taken)
    try:
        data = read()
    except BaseException:
        if taken:
            budget.release(taken)
        raise
    if len(data) != taken:
        if taken:
            budget.release(taken)
        budget.acquire(len(data))
    return data


CPU_STAT = (Path("/sys/fs/cgroup/cpu.stat"), Path("/sys/fs/cgroup/cpu/cpu.stat"))  # cgroup v2, then v1


def cgroup_cpu() -> dict[str, float]:
    """The container's CPU counters in seconds: usage, CFS periods, throttled periods and time (cgroup v2 or v1);
    empty where the file does not exist (the laptop outside a container)."""
    for path in CPU_STAT:
        try:
            raw = dict(line.split() for line in path.read_text().splitlines() if line.strip())
        except OSError:
            continue
        if "usage_usec" in raw:  # v2, microseconds
            return {"usage_s": int(raw["usage_usec"]) / 1e6, "periods": int(raw.get("nr_periods", 0)),
                    "throttled_periods": int(raw.get("nr_throttled", 0)),
                    "throttled_s": int(raw.get("throttled_usec", 0)) / 1e6}  # fmt: skip
        return {"periods": int(raw.get("nr_periods", 0)), "throttled_periods": int(raw.get("nr_throttled", 0)),
                "throttled_s": int(raw.get("throttled_time", 0)) / 1e9}  # fmt: skip
    return {}


class TaskTimes:
    """AccumulatorParam (duck-typed, so this module imports without pyspark): a list of one dict per task."""

    def zero(self, value):
        return []

    def addInPlace(self, a, b):
        a.extend(b)
        return a


def timing_summary(tasks: list[dict]) -> dict:
    """One line per chunk from its tasks' timings: where the time of a task went (measurement only)."""
    if not tasks:
        return {"tasks": 0}
    total = {k: sum(t.get(k, 0) for t in tasks) for k in ("images", "bytes", "wall_s", "cpu_s", "read_s", "compute_s")}
    images = max(total["images"], 1)
    out = {
        "tasks": len(tasks),
        "images": total["images"],
        "mb": round(total["bytes"] / 1e6, 1),
        "task_wall_s": round(total["wall_s"], 1),
        "task_wall_max_s": round(max(t["wall_s"] for t in tasks), 1),
        "worker_cpu_s": round(total["cpu_s"], 1),
        "worker_cpu_per_wall": round(total["cpu_s"] / max(total["wall_s"], 1e-9), 3),
        "wall_ms_per_image": round(1000 * total["wall_s"] / images, 1),
        "compute_ms_per_image": round(1000 * total["compute_s"] / images, 1),
        "read_ms_per_image": round(1000 * total["read_s"] / images, 1),
    }
    cg = [t["cgroup"] for t in tasks if t.get("cgroup")]
    if cg:
        periods = sum(c.get("periods", 0) for c in cg)
        out["container_cpu_per_wall"] = round(
            sum(c.get("usage_s", 0) for c in cg) / max(sum(t["wall_s"] for t in tasks if t.get("cgroup")), 1e-9), 3
        )
        out["throttled_share"] = round(sum(c.get("throttled_periods", 0) for c in cg) / max(periods, 1), 3)
        out["throttled_s"] = round(sum(c.get("throttled_s", 0) for c in cg), 1)
    return out


def budgeted_partition(batches, names: list[str], compute, timings=None):
    """The read loop of the image jobs' mapInPandas bodies: read in a thread pool (read_threads()) under a byte budget
    (read_bytes_cap()), then compute(record, data, digest) -> row dict for each image, one batch -> one DataFrame.

    At most read_bytes_cap() image bytes are held at once, whatever the thread count: a read takes its object's size
    from the budget before it reads the body, and the bytes are given back once the row is computed. Results are
    taken in the order they finish, so a read waiting for budget never blocks the work that frees it. The sha256 is
    checked against bronze when bronze has one."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    import pandas as pd

    reader, budget = Reader(), ByteBudget(read_bytes_cap())
    times = {"images": 0, "bytes": 0, "read_s": 0.0, "compute_s": 0.0}
    wall0, cpu0, cg0 = time.perf_counter(), time.process_time(), cgroup_cpu() if timings is not None else {}

    def fetch(record):
        t = time.perf_counter()
        data = reader.read(record.uri, budget)
        return record, data, time.perf_counter() - t

    def row(record, data):
        t = time.perf_counter()
        try:
            digest = hashlib.sha256(data).hexdigest()
            if record.expected_sha256 and digest != record.expected_sha256:
                raise ValueError(f"{record.isic_id}: sha256 differs from bronze")
            return compute(record, data, digest)
        finally:
            budget.release(len(data))
            times["images"] += 1
            times["bytes"] += len(data)
            times["compute_s"] += time.perf_counter() - t

    threads = read_threads()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for batch in batches:
            records = list(batch.itertuples(index=False))
            pending, rows, nxt = set(), [], 0
            while nxt < len(records) or pending:
                while nxt < len(records) and len(pending) < 4 * threads:  # a bounded queue of reads
                    pending.add(pool.submit(fetch, records[nxt]))
                    nxt += 1
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    record, data, read_s = future.result()
                    times["read_s"] += read_s
                    rows.append(row(record, data))
            yield pd.DataFrame(rows, columns=names)
    if timings is not None:  # measurement only: where a task's time went (read, compute, CPU, CFS throttling)
        cg1 = cgroup_cpu()
        delta = {k: round(cg1[k] - cg0.get(k, 0), 3) for k in cg1} if cg0 else {}
        times |= {"wall_s": time.perf_counter() - wall0, "cpu_s": time.process_time() - cpu0, "cgroup": delta}
        timings.add([times])


STATS_NAMES = ["isic_id", "image_origin", "sha256", "file_bytes", *[name for name, _ in STATS_COLUMNS]]


def stats_partition(batches, timings=None):
    """mapInPandas body: the statistics of each image, read under the byte budget (budgeted_partition); with an
    accumulator, each task adds its timings to it."""

    def compute(record, data, digest):
        return {
            "isic_id": record.isic_id,
            "image_origin": record.image_origin,
            "sha256": digest,
            "file_bytes": len(data),
            **compute_stats(data),
        }

    yield from budgeted_partition(batches, STATS_NAMES, compute, timings)


def ddl(table: str) -> str:
    stats = ",\n    ".join(f"{name} {kind.upper()}" for name, kind in STATS_COLUMNS)
    return f"""CREATE TABLE IF NOT EXISTS {table} (
    isic_id STRING NOT NULL, image_origin STRING NOT NULL COMMENT 'lake_object or milk10k_folder',
    sha256 STRING NOT NULL, file_bytes BIGINT NOT NULL,
    {stats},
    stats_version INT NOT NULL,
    event_timestamp TIMESTAMP NOT NULL, ingested_at TIMESTAMP NOT NULL, ingest_run_id STRING NOT NULL,
    record_hash STRING NOT NULL
) USING iceberg COMMENT 'Silver: image statistics and dHash of the multi-source images that can be read'
TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"""


def plan(spark, images_table: str, table: str, milk10k_root: Path | None, chunks: int):
    """(wanted, todo, folder images, snapshots): every image that can be read, and those without a row of the current
    STATS_VERSION in `table`. As in source_image_hashes.plan: no checkpoint, both recomputed from pinned snapshots."""
    from pyspark.sql import functions as F
    from source_image_hashes import pinned, wanted_images

    wanted, folder_images = wanted_images(spark, images_table, milk10k_root, chunks)
    stats, stats_sid = pinned(spark, table)
    current = stats.filter(F.col("stats_version") == STATS_VERSION).select(*KEYS)
    todo = wanted.join(current, KEYS, "left_anti")
    return wanted, todo, folder_images, {"images": pinned(spark, images_table)[1], "stats": stats_sid}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--images", default="lake.silver.source_images")
    parser.add_argument("--namespace", default="lake.silver")
    parser.add_argument("--milk10k-root", type=Path, default=None)
    parser.add_argument("--chunks", type=int, default=64, help="fixed chunks of the image set (default 64)")
    parser.add_argument("--max-chunks", type=int, default=0, help="stop after N chunks (a timing run); 0: all")
    parser.add_argument("--partitions", type=int, default=0, help="read tasks per chunk (default: 4 per core)")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    args = parser.parse_args()

    from catalog_session import catalog_session
    from lake_merge import conform, lineage, record_hash, upsert
    from pyspark.sql import functions as F

    table = f"{args.namespace}.source_image_stats"
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("source-image-stats", [args.namespace, args.images])
    try:
        here = Path(__file__).resolve()
        for module in ("image_stats.py", "source_image_stats.py"):  # imported by the Python workers
            spark.sparkContext.addPyFile(str(here.with_name(module)))
        spark.sql(ddl(table))
        event = spark.table(args.images).select(F.max("event_timestamp")).first()[0]
        wanted, todo, folder_images, snapshots = plan(spark, args.images, table, args.milk10k_root, args.chunks)
        per_chunk = {r.chunk: r["count"] for r in todo.groupBy("chunk").count().collect()}
        order = sorted(per_chunk)
        if args.max_chunks:
            order = order[: args.max_chunks]
        schema = "isic_id string, image_origin string, sha256 string, file_bytes long, " + ", ".join(
            f"{name} {kind}" for name, kind in STATS_COLUMNS
        )
        parts = args.partitions or max(1, spark.sparkContext.defaultParallelism * 4)
        props = {"job": "source-image-stats", "ingest-run-id": run_id, "source-tables": lineage(spark, [args.images])}
        done, images_done, started = [], 0, time.monotonic()
        timings = spark.sparkContext.accumulator([], TaskTimes())
        for chunk in order:  # each chunk merged and committed on its own: a stopped run keeps its finished chunks
            t0, seen = time.monotonic(), len(timings.value)
            computed = (
                todo.filter(F.col("chunk") == chunk)
                .repartition(parts)
                .mapInPandas(functools.partial(stats_partition, timings=timings), schema)
                .withColumns({"stats_version": F.lit(STATS_VERSION), "event_timestamp": F.lit(event)})
            )
            content = list(computed.columns)
            frame = computed.withColumns({"ingested_at": F.lit(run_at), "ingest_run_id": F.lit(run_id)}).withColumn(
                "record_hash", record_hash(content)
            )
            result = upsert(
                spark,
                table,
                conform(spark, frame, table),
                KEYS,
                f"{run_id}-{chunk}",
                properties=props,
                source_once=True,
            )
            images_done += per_chunk[chunk]
            done.append(chunk)
            line = {"chunk": chunk, "images": per_chunk[chunk], "seconds": round(time.monotonic() - t0, 1)}
            print("STATS_CHUNK " + json.dumps(line | {"inserted": result["inserted"]}), flush=True)
            print("STATS_TIMING " + json.dumps({"chunk": chunk} | timing_summary(timings.value[seen:])), flush=True)
        seconds = time.monotonic() - started
        remaining = sum(per_chunk.values()) - images_done
        pruned = 0
        if remaining == 0:  # rows of images that left silver, once every chunk is done (a few at most)
            gone = spark.table(table).join(wanted.select(*KEYS), KEYS, "left_anti").select(*KEYS).collect()
            pruned = len(gone)
            if pruned:
                spark.createDataFrame(gone, "isic_id string, image_origin string").createOrReplaceTempView("stats_gone")
                spark.sql(
                    f"DELETE FROM {table} t WHERE EXISTS (SELECT 1 FROM stats_gone g "
                    "WHERE g.isic_id = t.isic_id AND g.image_origin = t.image_origin)"
                )
        written = spark.table(table)
        report = {
            "job": "source-image-stats",
            "run_id": run_id,
            "stats_version": STATS_VERSION,
            "snapshots": snapshots,
            "chunks": args.chunks,
            "chunks_written": len(done),
            "chunks_left": len(per_chunk) - len(done),
            "computed": images_done,
            "remaining": remaining,
            "seconds": round(seconds, 1),
            "ms_per_image": round(1000 * seconds / images_done, 1) if images_done else None,
            "milk10k_folder_images": folder_images,
            "pruned": pruned,
            "rows_by_origin": {r.image_origin: r["count"] for r in written.groupBy("image_origin").count().collect()},
            "table_rows": written.count(),
        }
        text = json.dumps(report, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            (args.reports / "runs").mkdir(exist_ok=True)
            (args.reports / "runs" / f"source-image-stats-{run_at:%Y%m%dT%H%M%SZ}.json").write_text(text + "\n")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
