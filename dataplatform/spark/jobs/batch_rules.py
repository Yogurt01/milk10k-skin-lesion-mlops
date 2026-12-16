"""Pure rules of the silver and gold jobs (standard library only, unit-tested on the host).

- the versioned diagnosis map (dataplatform/reference/diagnosis_map.csv): loading and validation;
- cleaning of sex and body site;
- dedup choice for images with the same content;
- `event_timestamp` of combined rows (the newest component);
- the reconciliation of the silver join.
Design: docs/batch-design.md, sections 3 and 4.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

HAM7 = ("akiec", "bcc", "bkl", "df", "mel", "nv", "vasc")
MILK11 = ("AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC")
DIAGNOSIS_1 = ("Benign", "Malignant", "Indeterminate")
SEXES = ("female", "male")
MAP_COLUMNS = (
    "map_version",
    "diagnosis_1",
    "diagnosis_2",
    "diagnosis_3",
    "diagnosis_ham7",
    "diagnosis_milk11",
    "rationale",
)


@dataclass(frozen=True)
class MapRow:
    map_version: int
    diagnosis_1: str
    diagnosis_2: str | None
    diagnosis_3: str | None
    diagnosis_ham7: str
    diagnosis_milk11: str
    rationale: str

    @property
    def key(self) -> tuple[str, str | None, str | None]:
        return (self.diagnosis_1, self.diagnosis_2, self.diagnosis_3)


def load_diagnosis_map(path: Path) -> list[MapRow]:
    """Read and validate the map: one version, known codes, a rationale per row, unique keys."""
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != MAP_COLUMNS:
            raise ValueError(f"{path.name}: header must be {','.join(MAP_COLUMNS)}")
        rows = []
        for number, raw in enumerate(reader, start=2):
            row = MapRow(
                map_version=int(raw["map_version"]),
                diagnosis_1=raw["diagnosis_1"],
                diagnosis_2=raw["diagnosis_2"] or None,
                diagnosis_3=raw["diagnosis_3"] or None,
                diagnosis_ham7=raw["diagnosis_ham7"],
                diagnosis_milk11=raw["diagnosis_milk11"],
                rationale=raw["rationale"].strip(),
            )
            if row.diagnosis_1 not in DIAGNOSIS_1:
                raise ValueError(f"{path.name} line {number}: unknown diagnosis_1 {row.diagnosis_1!r}")
            if row.diagnosis_ham7 not in HAM7 or row.diagnosis_milk11 not in MILK11:
                raise ValueError(f"{path.name} line {number}: unknown class code")
            if not row.rationale:
                raise ValueError(f"{path.name} line {number}: rationale is empty")
            rows.append(row)
    if len({r.map_version for r in rows}) != 1:
        raise ValueError(f"{path.name}: rows must share one map_version")
    keys = [r.key for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{path.name}: duplicate (diagnosis_1, diagnosis_2, diagnosis_3) keys")
    return rows


def clean_sex(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    cleaned = value.strip().lower()
    if cleaned not in SEXES:
        raise ValueError(f"unknown sex value {value!r}")
    return cleaned


def site_general(value: str | None) -> str | None:
    """`Head and neck` -> `head_neck`, `Lower extremity` -> `lower_extremity` (lower snake case, no 'and')."""
    if value is None or not value.strip():
        return None
    words = [w for w in re.split(r"[^a-z0-9]+", value.lower()) if w and w != "and"]
    return "_".join(words)


def keep_and_drop(isic_ids: list[str]) -> tuple[str, list[str]]:
    """Images with the same sha256: the lowest isic_id is kept, the others are dropped as duplicates."""
    ordered = sorted(isic_ids)
    return ordered[0], ordered[1:]


def combined_event_timestamp(*parts: datetime | None) -> datetime:
    """event_timestamp of a row built from several sources: the newest part (no value newer than the row)."""
    present = [p for p in parts if p is not None]
    if not present:
        raise ValueError("at least one component timestamp is required")
    return max(present)


def reconcile(counts: dict[str, int]) -> list[str]:
    """Problems of the silver join (empty list = reconciled). Keys as printed by the silver job."""
    c = counts
    rules = [
        ("bronze metadata rows = bronze image rows", c["bronze_metadata_rows"] == c["bronze_image_rows"]),
        (
            "silver images = bronze rows - dropped duplicates",
            c["silver_images"] == c["bronze_image_rows"] - c["dup_sha256_rows_dropped"],
        ),
        ("image_clinical rows = silver images (left join)", c["image_clinical_rows"] == c["silver_images"]),
        (
            "silver images = matched + without observation",
            c["silver_images"] == c["matched"] + c["images_without_observation"],
        ),
        (
            "clinic observations = matched + on dropped duplicates + orphans",
            c["clinic_observations"]
            == c["matched"] + c["observations_on_dropped_duplicates"] + c["orphan_observations"],
        ),
        ("orphan observations = 0", c["orphan_observations"] == 0),
        ("lesion id mismatches = 0", c["lesion_id_mismatches"] == 0),
    ]
    return [name for name, ok in rules if not ok]
