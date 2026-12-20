"""Read-only report of the current Iceberg snapshot of every silver and gold table (idempotency evidence).

Prints one line per table (namespace.table, current snapshot id, its commit time, row count) and one JSON line with a
digest over all "table=snapshot" pairs, so two runs can be compared by one value: on unchanged input a second batch
run creates no snapshot, and the digest stays the same. Writes nothing. The throw-away namespace lake.gx_faults of the
GX demo is not part of the report.

Usage (job image): spark-submit snapshot_report.py [--namespaces silver gold]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys


def digest(snapshots: dict[str, int | None]) -> str:
    """sha256 over the sorted "table=snapshot" pairs (a table without a snapshot counts as "none")."""
    text = "\n".join(f"{table}={'none' if sid is None else sid}" for table, sid in sorted(snapshots.items()))
    return hashlib.sha256(text.encode()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--namespaces", nargs="+", default=["silver", "gold"])
    args = parser.parse_args()
    from lake_session import lake_session  # here, so digest() is importable without Spark (host tests)

    spark = lake_session("snapshot-report")
    try:
        snapshots: dict[str, int | None] = {}
        print(f"{'table':<36} {'snapshot_id':>20}  {'committed_at (UTC)':<24} {'rows':>8}")
        for namespace in args.namespaces:
            tables = sorted(r.tableName for r in spark.sql(f"SHOW TABLES IN lake.{namespace}").collect())
            for table in tables:
                name = f"{namespace}.{table}"
                ref = spark.sql(
                    f"SELECT r.snapshot_id, s.committed_at FROM lake.{name}.refs r "
                    f"JOIN lake.{name}.snapshots s ON r.snapshot_id = s.snapshot_id WHERE r.name = 'main'"
                ).collect()
                sid, committed = (ref[0].snapshot_id, ref[0].committed_at) if ref else (None, None)
                rows = spark.table(f"lake.{name}").count()
                snapshots[name] = sid
                print(f"{name:<36} {str(sid):>20}  {str(committed):<24} {rows:>8}")
        print(json.dumps({"snapshot_report": len(snapshots), "digest": digest(snapshots), "snapshots": snapshots}))
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
