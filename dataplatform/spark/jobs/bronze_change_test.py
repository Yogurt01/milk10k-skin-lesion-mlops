"""Test the bronze ingest's changed-row path on the real stack, in the throw-away namespace lake.bronze_test.

The three package files (not the images) are copied to a temp folder; the real sample and lake.bronze are never
touched. Bronze keeps what it received: a row that leaves the source is not deleted (removals are handled in
silver), and the job then exits 1 because its rows no longer match the manifest.

    run 1  one image (REMOVED) left out of manifest and metadata   inserted 10,014 in each table
    run 2  REMOVED restored; one metadata value of CHANGED edited   images inserted 1; metadata inserted 1, updated 1;
                                                                    one new snapshot each; CHANGED keeps ingested_at
                                                                    and gets the new ingest_run_id
    run 3  same input                                               nothing written, no new snapshot
    run 4  REMOVED left out again                                   nothing written, row kept, exit 1 (row count)
    run 5  a second dataset (SECOND, 3 images, release row in a     exit 0 although the first dataset still misses a
           temp copy of the release file)                           source row: the row-count check is per dataset_id;
                                                                    the first dataset's rows are untouched
Then the namespace is dropped (PURGE). Exit 0 when every expectation holds, 1 otherwise.

Usage (job image): spark-submit bronze_change_test.py [--dataset isic2018_task3_train]
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

import bronze_isic
from lake_session import lake_session

NAMESPACE = "lake.bronze_test"
REMOVED = "ISIC_0024306"
SECOND = "bronze_test_second"
SECOND_IMAGES = {"ISIC_0024307", "ISIC_0024308", "ISIC_0024309"}
CHANGED = "ISIC_0024310"
FILES = (bronze_isic.MANIFEST_FILE, bronze_isic.META_JSON, bronze_isic.METADATA_FILE)


def write_package(
    source: Path, target: Path, *, without: str | None, age_delta: int, only: set[str] | None = None
) -> None:
    """Copy the package files, leaving out one isic_id (or keeping `only` these) and shifting the age of CHANGED."""
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / bronze_isic.META_JSON, target / bronze_isic.META_JSON)
    for name in (bronze_isic.MANIFEST_FILE, bronze_isic.METADATA_FILE):
        with (source / name).open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields, rows = (
                reader.fieldnames,
                [r for r in reader if r["isic_id"] != without and (not only or r["isic_id"] in only)],
            )
        if name == bronze_isic.METADATA_FILE and age_delta:
            for row in rows:
                if row["isic_id"] == CHANGED:
                    row["age_approx"] = str(int(row["age_approx"] or 50) + age_delta)
        with (target / name).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def run_bronze(dataset: str, root: Path, ingest_dir: Path | None = None) -> tuple[int, dict]:
    argv = ["bronze_isic.py", "--dataset", dataset, "--source-root", str(root), "--namespace", NAMESPACE]
    if ingest_dir:
        argv += ["--ingest-dir", str(ingest_dir)]
    out = io.StringIO()
    saved = sys.argv
    sys.argv = argv
    sys.modules.pop("releases", None)  # bronze imports the release loader from --ingest-dir: load it afresh
    try:
        with contextlib.redirect_stdout(out):
            code = bronze_isic.main()
    finally:
        sys.argv = saved
        sys.modules.pop("releases", None)
    text = out.getvalue()
    summary = json.loads(text[text.index("{") : text.rindex("}") + 1])
    return code, {r["table"].rsplit(".", 1)[1]: r for r in summary["tables"]} | {"run_id": summary["run_id"]}


def brief(result: dict) -> dict:
    keep = ("inserted", "updated", "unchanged", "merge", "snapshots_before", "snapshots_after")
    return {t: {k: r[k] for k in keep} for t, r in result.items() if t != "run_id"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dataset", default="isic2018_task3_train")
    parser.add_argument("--source-root", type=Path, default=Path("/source"))
    parser.add_argument("--ingest-dir", type=Path, default=Path("/opt/dataplatform/ingest"))
    args = parser.parse_args()
    source = args.source_root / args.dataset
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))
        print(f"{'PASS' if ok else 'FAIL'}  {name}", flush=True)

    with tempfile.TemporaryDirectory(prefix="bronze-change-") as tmp:
        root = Path(tmp)
        package = root / args.dataset
        try:
            write_package(source, package, without=REMOVED, age_delta=0)
            code1, r1 = run_bronze(args.dataset, root)
            print("run 1", json.dumps(brief(r1)))
            check("run 1 exit 0", code1 == 0)
            for t in ("isic_image_objects", "isic_metadata"):
                check(f"run 1 {t}: inserted 10014", r1[t]["inserted"] == 10014)

            spark = lake_session("bronze-change-probe")
            before = spark.table(f"{NAMESPACE}.isic_metadata").filter(f"isic_id = '{CHANGED}'").first()
            spark.stop()

            write_package(source, package, without=None, age_delta=5)
            code2, r2 = run_bronze(args.dataset, root)
            print("run 2", json.dumps(brief(r2)))
            check("run 2 exit 0", code2 == 0)
            images, meta = r2["isic_image_objects"], r2["isic_metadata"]
            check("run 2 images: inserted 1, updated 0", (images["inserted"], images["updated"]) == (1, 0))
            check("run 2 metadata: inserted 1, updated 1", (meta["inserted"], meta["updated"]) == (1, 1))
            check(
                "run 2: one new snapshot per table",
                all(r["snapshots_after"] == r["snapshots_before"] + 1 for r in (images, meta)),
            )

            spark = lake_session("bronze-change-probe")
            table = spark.table(f"{NAMESPACE}.isic_metadata")
            after = table.filter(f"isic_id = '{CHANGED}'").first()
            check(f"{CHANGED}: age_approx +5", after.age_approx == before.age_approx + 5)
            check(f"{CHANGED}: ingested_at kept", after.ingested_at == before.ingested_at)
            check(f"{CHANGED}: ingest_run_id = run 2", after.ingest_run_id == r2["run_id"])
            check(
                "metadata: other 10013 rows still from run 1",
                table.filter(f"ingest_run_id = '{r1['run_id']}'").count() == 10013,
            )
            spark.stop()

            code3, r3 = run_bronze(args.dataset, root)
            print("run 3", json.dumps(brief(r3)))
            check("run 3 exit 0", code3 == 0)
            check(
                "run 3: nothing written, no new snapshot",
                all(
                    r["merge"].startswith("skipped") and r["snapshots_after"] == r["snapshots_before"]
                    for t, r in r3.items()
                    if t != "run_id"
                ),
            )

            write_package(source, package, without=REMOVED, age_delta=5)
            code4, r4 = run_bronze(args.dataset, root)
            print("run 4", json.dumps(brief(r4)))
            check("run 4 exit 1 (bronze rows differ from the manifest)", code4 == 1)
            check(
                "run 4: nothing written, no new snapshot",
                all(r["snapshots_after"] == r["snapshots_before"] for t, r in r4.items() if t != "run_id"),
            )
            spark = lake_session("bronze-change-probe")
            kept = spark.table(f"{NAMESPACE}.isic_image_objects").filter(f"isic_id = '{REMOVED}'").count()
            check(f"run 4: {REMOVED} kept in bronze", kept == 1)
            first_rows = {
                t: set(
                    spark.table(f"{NAMESPACE}.{t}")
                    .filter(f"dataset_id = '{args.dataset}'")
                    .select("isic_id", "record_hash", "ingest_run_id", "ingested_at")
                    .collect()
                )
                for t in ("isic_image_objects", "isic_metadata")
            }
            spark.stop()

            # a second dataset: its release row lives in a temp copy of the release file, never in the repo
            ingest = root / "ingest"
            ingest.mkdir()
            shutil.copy2(args.ingest_dir / "releases.py", ingest / "releases.py")
            with (args.ingest_dir / "dataset_releases.csv").open(newline="", encoding="utf-8") as handle:
                releases = list(csv.DictReader(handle))
            first = next(r for r in releases if r["dataset_id"] == args.dataset)
            with (ingest / "dataset_releases.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(first))
                writer.writeheader()
                writer.writerows([*releases, {**first, "dataset_id": SECOND, "source": "test only"}])
            write_package(source, root / SECOND, without=None, age_delta=0, only=SECOND_IMAGES)
            code5, r5 = run_bronze(SECOND, root, ingest_dir=ingest)
            print("run 5", json.dumps(brief(r5)))
            check("run 5 exit 0 (the first dataset's missing source row does not count)", code5 == 0)
            for t in ("isic_image_objects", "isic_metadata"):
                check(f"run 5 {t}: inserted 3", (r5[t]["inserted"], r5[t]["updated"]) == (3, 0))
            spark = lake_session("bronze-change-probe")
            for t, before_rows in first_rows.items():
                after_rows = set(
                    spark.table(f"{NAMESPACE}.{t}")
                    .filter(f"dataset_id = '{args.dataset}'")
                    .select("isic_id", "record_hash", "ingest_run_id", "ingested_at")
                    .collect()
                )
                check(f"run 5 {t}: the first dataset's {len(before_rows)} rows untouched", after_rows == before_rows)
        finally:
            spark = lake_session("bronze-change-cleanup")
            for t in ("isic_image_objects", "isic_metadata"):
                spark.sql(f"DROP TABLE IF EXISTS {NAMESPACE}.{t} PURGE")
            spark.sql(f"DROP NAMESPACE IF EXISTS {NAMESPACE}")
            print(f"{NAMESPACE} dropped")
            spark.stop()

    failed = [name for name, ok in checks if not ok]
    print(
        json.dumps(
            {"bronze_change_test": "passed" if not failed else "failed", "checks": len(checks), "failed": failed}
        )
    )
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
