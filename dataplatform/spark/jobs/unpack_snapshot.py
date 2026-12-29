"""Unpack a zip (the ISIC archive snapshot) into the lake: restartable, every member checked against its CRC-32.

Reads the zip's central directory, splits the members, in file order, into batches of --batch-size, and for each
batch reads every member by byte range (stored or deflated), checks its size and CRC-32 against the central
directory, computes its sha256 and writes it as <out>/images/<name> (JPEG, TIFF, PNG) or <out>/files/<name> (the
other members: metadata CSV, licence texts). When every member of a batch is good, the batch's member list is
written to <state>/members/batch-NNNNN.jsonl. That file is the progress marker and the input of the full-set
bronze job (one line per member: key, bytes, crc32, sha256, content type).

Restart: a batch with a marker is skipped. In an unfinished batch, a member whose output already has the right size
is read back and checked instead of written again; anything else is written again. A member that fails its check
is not kept (its partial output is removed) and is listed in <state>/failed/batch-NNNNN.jsonl; its batch gets no
marker, so the next run tries the batch again. SIGTERM (a Spot node going away) stops the run after the members in
flight; nothing of the unfinished batch is marked.

At the end, or with --check alone, the check compares the markers with the central directory (member count, bytes)
and counts the objects under <out>/images/; it writes <state>/summary.json.

Exit codes: 0 every member written and checked; 1 a member failed or the check does not match; 2 usage or input
error; 3 stopped by SIGTERM before the end (run it again); 4 stopped by the watchdog (--stall-seconds) after no
progress (run it again).

Locally: python3 unpack_snapshot.py --zip <package>.zip --out <dir>/raw --state <dir>/state.
On GKE (deploy/k8s/batch/full-unpack.yaml) the same code reads the zip through a read-only Cloud Storage FUSE mount
of the landing bucket and writes through a FUSE mount of the lake bucket. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

CHUNK = 8 * 1024 * 1024
HEADER_SLACK = 1024  # room for the local header's name and extra field in the first read of a member
LOCAL_HEADER = struct.Struct("<4sHHHHHIIIHH")
LOCAL_SIGNATURE = b"PK\x03\x04"
IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".png": "image/png",
}
OTHER_TYPES = {".csv": "text/csv", ".txt": "text/plain"}
STOP = threading.Event()
PROGRESS = [time.monotonic()]  # the last time a member, a listed name or a size was done (watchdog)
STALLED = 4  # exit code of the watchdog


def progress() -> None:
    PROGRESS[0] = time.monotonic()


def start_watchdog(seconds: float) -> None:
    """Exit with code 4 when nothing has progressed for `seconds` (runbook step 14: a FUSE request that never
    returns). os._exit ends every thread; the Job then starts a new pod, which resumes from the markers."""

    def watch() -> None:
        while True:
            time.sleep(min(15.0, seconds / 4))
            idle = time.monotonic() - PROGRESS[0]
            if idle > seconds:
                print(json.dumps({"watchdog": "no progress", "idle_seconds": round(idle), "exit": STALLED}), flush=True)
                os._exit(STALLED)

    threading.Thread(target=watch, name="watchdog", daemon=True).start()


@dataclass(frozen=True)
class Member:
    name: str
    key: str
    kind: str
    content_type: str
    header_offset: int
    compress_type: int
    compress_size: int
    file_size: int
    crc32: int


def members_of(zip_path: Path) -> tuple[list[Member], int]:
    """Members in file order (directories left out), with their output keys; refuses names that collide."""
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
    members, keys, directories = [], set(), 0
    for info in sorted(infos, key=lambda i: i.header_offset):
        if info.is_dir():
            directories += 1
            continue
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise SystemExit(f"{info.filename}: compression method {info.compress_type} is not supported")
        name = PurePosixPath(info.filename).name
        suffix = PurePosixPath(name).suffix.lower()
        kind = "image" if suffix in IMAGE_TYPES else "file"
        key = f"{'images' if kind == 'image' else 'files'}/{name}"
        if key in keys:
            raise SystemExit(f"two members map to {key}: the layout needs the member's folder")
        keys.add(key)
        content_type = IMAGE_TYPES.get(suffix) or OTHER_TYPES.get(suffix, "application/octet-stream")
        members.append(
            Member(
                info.filename,
                key,
                kind,
                content_type,
                info.header_offset,
                info.compress_type,
                info.compress_size,
                info.file_size,
                info.CRC,
            )
        )
    return members, directories


def member_chunks(fd: int, member: Member):
    """The member's uncompressed bytes, chunk by chunk, read by range.

    The first read takes the local header (its name and extra lengths may differ from the index) together with the
    start of the data, so a member under one chunk costs one ranged read: through Cloud Storage FUSE every read of
    the zip is a request to the bucket, and the snapshot's 581,007 members average about 196 KB."""
    first = os.pread(fd, min(CHUNK, LOCAL_HEADER.size + HEADER_SLACK + member.compress_size), member.header_offset)
    if len(first) < LOCAL_HEADER.size:
        raise ValueError("the zip ends inside a local file header")
    fields = LOCAL_HEADER.unpack(first[: LOCAL_HEADER.size])
    if fields[0] != LOCAL_SIGNATURE:
        raise ValueError("no local file header at the offset of the central directory")
    start = LOCAL_HEADER.size + fields[9] + fields[10]
    position, left = member.header_offset + start, member.compress_size
    inflater = zlib.decompressobj(-15) if member.compress_type == zipfile.ZIP_DEFLATED else None
    head = first[start : start + left]
    if head:
        position, left = position + len(head), left - len(head)
        yield inflater.decompress(head) if inflater else head
    while left:
        raw = os.pread(fd, min(CHUNK, left), position)
        if not raw:
            raise ValueError("the zip ends inside the member")
        position, left = position + len(raw), left - len(raw)
        yield inflater.decompress(raw) if inflater else raw
    if inflater:
        yield inflater.flush()


def file_chunks(path: Path):
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            yield chunk


def record(member: Member, sha256: str) -> dict:
    return {
        "member": member.name,
        "key": member.key,
        "kind": member.kind,
        "bytes": member.file_size,
        "crc32": f"{member.crc32:08x}",
        "sha256": sha256,
        "content_type": member.content_type,
    }


def check_chunks(chunks, member: Member, sink=None) -> tuple[str | None, str]:
    """Run the chunks through CRC-32, sha256 and the sink; (failure reason or None, sha256)."""
    crc, digest, size = 0, hashlib.sha256(), 0
    for chunk in chunks:
        crc = zlib.crc32(chunk, crc)
        digest.update(chunk)
        size += len(chunk)
        if sink:
            sink.write(chunk)
    if size != member.file_size:
        return f"size {size} != {member.file_size} in the central directory", digest.hexdigest()
    if crc != member.crc32:
        return f"CRC-32 {crc:08x} != {member.crc32:08x} in the central directory", digest.hexdigest()
    return None, digest.hexdigest()


def unpack_member(fd: int, member: Member, out: Path) -> tuple[dict | None, dict | None, bool]:
    """(record if good, failure if not, True if an existing output was checked instead of written)."""
    if STOP.is_set():  # SIGTERM: the members not started yet are left for the next run
        return None, None, False
    dest = out / member.key
    if dest.is_file() and dest.stat().st_size == member.file_size:
        reason, sha256 = check_chunks(file_chunks(dest), member)
        if reason is None:
            progress()
            return record(member, sha256), None, True
    try:
        with dest.open("wb") as sink:
            reason, sha256 = check_chunks(member_chunks(fd, member), member, sink)
    except (OSError, ValueError, zlib.error) as error:
        reason, sha256 = f"{type(error).__name__}: {error}", ""
    progress()
    if reason is None:
        return record(member, sha256), None, False
    dest.unlink(missing_ok=True)
    return None, {"member": member.name, "key": member.key, "reason": reason}, False


def write_jsonl(path: Path, rows: list[dict]) -> None:
    """Written whole under a temporary name, then renamed: a marker is never half written."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    os.replace(temporary, path)


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def batch_name(number: int) -> str:
    return f"batch-{number:05d}.jsonl"


def load_plan(state: Path, zip_path: Path, members: list[Member], batch_size: int) -> dict:
    """The batch split is fixed on the first run; a later run with another zip or batch size is refused."""
    plan = {
        "zip_bytes": zip_path.stat().st_size,
        "members": len(members),
        "member_bytes": sum(m.file_size for m in members),
        "batch_size": batch_size,
        "batches": (len(members) + batch_size - 1) // batch_size,
    }
    path = state / "plan.json"
    if path.is_file():
        stored = json.loads(path.read_text())
        if stored != plan:
            raise SystemExit(f"{path} was made for another zip or batch size: {stored} vs {plan}")
    else:
        temporary = path.with_name("plan.json.tmp")
        temporary.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, path)
    return plan


def unpack(zip_path: Path, out: Path, state: Path, members: list[Member], plan: dict, workers: int) -> int:
    for folder in (out / "images", out / "files", state / "members", state / "failed"):
        folder.mkdir(parents=True, exist_ok=True)
    size = plan["batch_size"]
    batches = [members[i : i + size] for i in range(0, len(members), size)]
    done = {number for number in range(len(batches)) if (state / "members" / batch_name(number)).is_file()}
    print(json.dumps({"batches": len(batches), "already_done": len(done), "workers": workers}), flush=True)
    failed_batches = 0
    # One handle on the zip per worker thread: Cloud Storage FUSE serves the reads of one handle one at a time
    # (measured in the pod: 3.6 reads/s from 16 threads on one handle, 73 reads/s with a handle per thread).
    handles, local, lock = [], threading.local(), threading.Lock()

    def thread_fd() -> int:
        if not hasattr(local, "fd"):
            local.fd = os.open(zip_path, os.O_RDONLY)
            with lock:
                handles.append(local.fd)
        return local.fd

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for number, batch in enumerate(batches):
                if number in done:
                    continue
                if STOP.is_set():
                    print(json.dumps({"stopped_before_batch": number}), flush=True)
                    return 3
                started = time.monotonic()
                results = list(pool.map(lambda m: unpack_member(thread_fd(), m, out), batch))
                if STOP.is_set():
                    print(json.dumps({"stopped_in_batch": number, "marker": "not written"}), flush=True)
                    return 3
                good = [r for r, _, _ in results if r]
                failures = [f for _, f, _ in results if f]
                checked_existing = sum(1 for _, _, existing in results if existing)
                failed_path = state / "failed" / batch_name(number)
                if failures:
                    write_jsonl(failed_path, failures)
                    failed_batches += 1
                else:
                    failed_path.unlink(missing_ok=True)
                    write_jsonl(state / "members" / batch_name(number), good)
                seconds = time.monotonic() - started
                written = sum(r["bytes"] for r in good)
                print(
                    json.dumps(
                        {
                            "batch": number,
                            "members": len(batch),
                            "good": len(good),
                            "failed": len(failures),
                            "checked_existing": checked_existing,
                            "bytes": written,
                            "seconds": round(seconds, 2),
                            "mb_per_s": round(written / 1e6 / seconds, 1) if seconds else None,
                        }
                    ),
                    flush=True,
                )
                for failure in failures:
                    print(json.dumps({"failed_member": failure}), flush=True)
    finally:
        for handle in handles:
            os.close(handle)
    return 1 if failed_batches else 0


METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"


def metadata_token() -> str:
    """Access token of the pod's Google service account (Workload Identity); no key file."""
    request = urllib.request.Request(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["access_token"]


def gcs_sizes(url: str, token: Callable[[], str] = metadata_token, opener=urllib.request.urlopen) -> dict[str, int]:
    """name -> size of every object under gs://bucket/prefix/images/, from the JSON API listing: one request per
    1,000 objects. Through FUSE each size is one request of its own (session 3b: about 100 a second)."""
    bucket, _, prefix = url.removeprefix("gs://").partition("/")
    prefix = prefix.rstrip("/") + "/images/"
    sizes, page = {}, None
    while True:
        query = {"prefix": prefix, "maxResults": "1000", "fields": "nextPageToken,items(name,size)"}
        if page:
            query["pageToken"] = page
        request = urllib.request.Request(
            f"https://storage.googleapis.com/storage/v1/b/{urllib.parse.quote(bucket)}/o?"
            + urllib.parse.urlencode(query),
            headers={"Authorization": f"Bearer {token()}"},
        )
        with opener(request, timeout=60) as response:
            body = json.load(response)
        for item in body.get("items", []):
            name = item["name"][len(prefix) :]
            if name and "/" not in name:  # the folder's own placeholder object has an empty name
                sizes[name] = int(item["size"])
        progress()
        page = body.get("nextPageToken")
        if not page:
            return sizes


def check(
    out: Path,
    state: Path,
    members: list[Member],
    plan: dict,
    directories: int,
    workers: int = 16,
    gcs_out: str | None = None,
) -> int:
    """Markers against the central directory, and the image objects on disk (or in the bucket, through FUSE).

    The listing gives the names; the sizes need one stat per object, which through FUSE is one request each, so
    they are read by a pool of threads (session 3: one thread took over 25 min for the 581,002 objects)."""
    rows, missing = [], []
    for number in range(plan["batches"]):
        path = state / "members" / batch_name(number)
        if path.is_file():
            rows.extend(read_jsonl(path))
            progress()
        else:
            missing.append(number)
    failed = sorted(p.name for p in (state / "failed").glob("batch-*.jsonl"))
    by_key = {m.key: m for m in members}
    mismatched = [
        r["key"]
        for r in rows
        if r["key"] not in by_key
        or r["bytes"] != by_key[r["key"]].file_size
        or r["crc32"] != f"{by_key[r['key']].crc32:08x}"
    ]
    images = [m for m in members if m.kind == "image"]
    expected = {PurePosixPath(m.key).name for m in images}
    if gcs_out:  # the bucket's own listing gives names and sizes together
        listed = gcs_sizes(gcs_out)
        names, sizes = list(listed), list(listed.values())
    else:
        names = []
        with os.scandir(out / "images") as entries:
            for entry in entries:
                if entry.is_file():
                    names.append(entry.name)
                    progress()
        with ThreadPoolExecutor(max_workers=workers) as pool:

            def size_of(name: str) -> int:
                size = os.stat(out / "images" / name).st_size
                progress()
                return size

            sizes = list(pool.map(size_of, names, chunksize=256))
    image_objects, image_object_bytes = len(names), sum(sizes)
    unexpected = sorted(set(names) - expected)
    absent = sorted(expected - set(names))
    by_type: dict[str, list[int]] = {}
    for m in members:
        counts = by_type.setdefault(m.content_type, [0, 0])
        counts[0] += 1
        counts[1] += m.file_size
    summary = {
        "zip_bytes": plan["zip_bytes"],
        "central_directory": {
            "members": len(members),
            "directories_left_out": directories,
            "member_bytes": plan["member_bytes"],
            "images": len(images),
            "image_bytes": sum(m.file_size for m in images),
            "by_content_type": {k: {"members": v[0], "bytes": v[1]} for k, v in sorted(by_type.items())},
        },
        "markers": {
            "batches_marked": plan["batches"] - len(missing),
            "batches_missing": missing[:20],
            "batches_failed": failed[:20],
            "members_checked": len(rows),
            "bytes_checked": sum(r["bytes"] for r in rows),
            "mismatched_with_index": mismatched[:20],
        },
        "image_objects": {
            "count": image_objects,
            "bytes": image_object_bytes,
            "not_in_the_index": unexpected[:20],
            "missing": absent[:20],
        },
    }
    passed = (
        not missing
        and not failed
        and not mismatched
        and len(rows) == len(members)
        and summary["markers"]["bytes_checked"] == plan["member_bytes"]
        and image_objects == len(images)
        and not unexpected
        and not absent
        and image_object_bytes == summary["central_directory"]["image_bytes"]
    )
    summary["check"] = "passed" if passed else "FAILED"
    write_jsonl(state / "summary.json", [summary])
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--zip", type=Path, required=True, dest="zip_path")
    parser.add_argument("--out", type=Path, required=True, help="images/ and files/ go here")
    parser.add_argument("--state", type=Path, required=True, help="plan, markers, failures, summary")
    parser.add_argument("--batch-size", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--check", action="store_true", help="only the check, no writes")
    parser.add_argument("--gcs-out", help="gs:// URL of --out: the check lists sizes with the JSON API, not FUSE")
    parser.add_argument(
        "--stall-seconds", type=float, default=0, help="watchdog: exit 4 after this long with no progress; 0 is off"
    )
    args = parser.parse_args(argv)
    if args.batch_size < 1 or args.workers < 1:
        parser.error("--batch-size and --workers must be at least 1")
    if not args.zip_path.is_file():
        print(f"no zip at {args.zip_path}", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    if args.stall_seconds > 0:
        progress()
        start_watchdog(args.stall_seconds)
    try:
        members, directories = members_of(args.zip_path)
        args.state.mkdir(parents=True, exist_ok=True)
        plan = load_plan(args.state, args.zip_path, members, args.batch_size)
    except (SystemExit, zipfile.BadZipFile, OSError) as error:
        print(f"input error: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"members": len(members), "directories": directories, **plan}), flush=True)
    if not args.check:
        code = unpack(args.zip_path, args.out, args.state, members, plan, args.workers)
        if code:
            return code
    return check(args.out, args.state, members, plan, directories, args.workers, args.gcs_out)


if __name__ == "__main__":
    sys.exit(main())
