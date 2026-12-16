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
CHANGED = "ISIC_0024310"
FILES = (bronze_isic.MANIFEST_FILE, bronze_isic.META_JSON, bronze_isic.METADATA_FILE)


def write_package(source: Path, target: Path, *, without: str | None, age_delta: int) -> None:
    """Copy the package files, leaving out one isic_id and shifting the age of CHANGED by age_delta."""
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / bronze_isic.META_JSON, target / bronze_isic.META_JSON)
    for name in (bronze_isic.MANIFEST_FILE, bronze_isic.METADATA_FILE):
        with (source / name).open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields, rows = reader.fieldnames, [r for r in reader if r["isic_id"] != without]
        if name == bronze_isic.METADATA_FILE and age_delta:
            for row in rows:
                if row["isic_id"] == CHANGED:
                    row["age_approx"] = str(int(row["age_approx"] or 50) + age_delta)
        with (target / name).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def run_bronze(dataset: str, root: Path) -> tuple[int, dict]:
    argv = ["bronze_isic.py", "--dataset", dataset, "--source-root", str(root), "--namespace", NAMESPACE]
    out = io.StringIO()
    saved = sys.argv
    sys.argv = argv
    try:
        with contextlib.redirect_stdout(out):
            code = bronze_isic.main()
    finally:
        sys.argv = saved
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
