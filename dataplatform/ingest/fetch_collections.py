#!/usr/bin/env python3
"""Download the image lists (metadata only) of the ISIC collections that the multi-source adapters read.

Resumable and idempotent. For every collection in reference/sources.csv this writes, under DP_DATA_DIR (outside the
repository):

    <DP_DATA_DIR>/isic_collections/collection_<id>.csv    isic-cli's metadata CSV of the collection (no images)
    <DP_DATA_DIR>/isic_collections/collections.meta.json   per file: collection id, rows, bytes, sha256, retrieved at

A file that is already there is kept (its sha256 is recorded again); delete it to fetch the list again. The rows come
from the public ISIC Archive API in isic-cli's CSV layout (ingest/isic_api.py says why isic-cli itself is not used).
The terms of the ISIC Archive are in docs/sources.md. Paths are never printed.

Usage: python3 dataplatform/ingest/fetch_collections.py [--only 212,425]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_isic_sample import data_dir, sha256_file  # noqa: E402
from isic_api import fetch_collections  # noqa: E402

HERE = Path(__file__).resolve().parent
REGISTRY = HERE.parent / "reference" / "sources.csv"
SUBDIR = "isic_collections"
SOURCE = "https://api.isic-archive.com/api/v2/images/search/ (isic-cli CSV layout)"


def collection_ids(registry: Path) -> list[int]:
    """Every collection id of the registry's ISIC rows with status use, in registry order, without repeats."""
    ids: list[int] = []
    with registry.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["kind"] != "isic_collection" or row["status"] != "use":
                continue
            for part in filter(None, row["collection_ids"].split(";")):
                if int(part) not in ids:
                    ids.append(int(part))
    return ids


def count_rows(path: Path) -> int:
    with path.open(newline="", encoding="utf-8") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", default="", help="comma-separated collection ids (default: every registry id)")
    parser.add_argument("--check", action="store_true", help="only check that the snapshot metadata and lists exist")
    parser.add_argument(
        "--subdir",
        default=SUBDIR,
        help=f"folder under DP_DATA_DIR (default {SUBDIR}; another one keeps lists the adapters do not read apart)",
    )
    args = parser.parse_args(argv)
    ids = [int(x) for x in args.only.split(",") if x] or collection_ids(REGISTRY)
    if "/" in args.subdir or args.subdir.startswith("."):
        sys.exit("--subdir must be one folder name under DP_DATA_DIR")
    root = data_dir(HERE.parent / ".env")
    base = root / args.subdir
    if args.check:
        missing = [
            f"collection list {c} (make fetch-collections)" for c in ids if not (base / f"collection_{c}.csv").is_file()
        ]
        if not (root / "isic_archive_snapshot" / "ISIC_metadata.parquet").is_file():
            missing.insert(0, "isic_archive_snapshot/ISIC_metadata.parquet (docs/data-plan.md)")
        for item in missing:
            print(f"missing in DP_DATA_DIR: {item}", file=sys.stderr)
        if not missing:
            print("snapshot metadata and collection lists found")
        return 2 if missing else 0
    base.mkdir(parents=True, exist_ok=True)
    meta_path = base / "collections.meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {"source": SOURCE, "files": {}}
    targets = {c: base / f"collection_{c}.csv" for c in ids}
    missing = [c for c in ids if not targets[c].is_file()]
    if missing:
        started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            fetch_collections(missing, targets)
        except (OSError, RuntimeError) as error:
            sys.exit(f"collection lists: {type(error).__name__}: {str(error).split('/')[0]}")
        for c in missing:
            meta["files"][targets[c].name] = {"retrieved_at": started}
    for collection in ids:
        target = targets[collection]
        entry = meta["files"].setdefault(target.name, {"retrieved_at": None})
        entry.update(
            collection_id=collection, rows=count_rows(target), bytes=target.stat().st_size, sha256=sha256_file(target)
        )
        print(f"collection {collection}: {entry['rows']} rows, sha256 {entry['sha256'][:12]}")
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
