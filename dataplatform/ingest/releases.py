"""Dataset release instants: the event_timestamp convention of the lake (docs/lake-design.md, section 5).

Archive images have no acquisition time, so every row of a dataset gets the publication instant of that dataset
as its event_timestamp. The instants live in dataset_releases.csv next to this file, one row per dataset, with the
source of the date; no date is written in code. Standard library only: imported by the Spark job (Python 3.10)
and by the tests.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

RELEASES_FILE = Path(__file__).with_name("dataset_releases.csv")
COLUMNS = ["dataset_id", "source_dataset", "release_timestamp", "source"]


@dataclass(frozen=True)
class Release:
    dataset_id: str
    source_dataset: str
    release_timestamp: datetime  # timezone-aware, UTC
    source: str


def parse_utc(value: str) -> datetime:
    """Parse an ISO 8601 instant that must end in Z (UTC); naive or other offsets are rejected."""
    if not value.endswith("Z"):
        raise ValueError(f"release_timestamp must be UTC and end with Z: {value!r}")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError(f"release_timestamp is not UTC: {value!r}")
    return parsed


def load_releases(path: Path = RELEASES_FILE) -> dict[str, Release]:
    """Read the reference file; every column is required and dataset_id is unique."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != COLUMNS:
            raise ValueError(f"{path.name}: columns must be {COLUMNS}, got {reader.fieldnames}")
        releases: dict[str, Release] = {}
        for line, row in enumerate(reader, start=2):
            if any(not (row[c] or "").strip() for c in COLUMNS):
                raise ValueError(f"{path.name} line {line}: every column is required")
            if row["dataset_id"] in releases:
                raise ValueError(f"{path.name} line {line}: duplicate dataset_id {row['dataset_id']!r}")
            releases[row["dataset_id"]] = Release(
                dataset_id=row["dataset_id"],
                source_dataset=row["source_dataset"],
                release_timestamp=parse_utc(row["release_timestamp"]),
                source=row["source"],
            )
    return releases


def release_for(dataset_id: str, path: Path = RELEASES_FILE) -> Release:
    releases = load_releases(path)
    if dataset_id not in releases:
        raise KeyError(f"no release row for dataset {dataset_id!r} in {path.name}: add one before ingesting")
    return releases[dataset_id]
