"""The shared diagnosis taxonomy (reference/taxonomy_map.csv): checks of the table and the lookup rules.

Pure Python, shared by silver_sources.py, the GX gate and the host tests. Classes are the 11 MILK10k classes (the
main project's model). `label_level` is 3 when a class is known, 1 when only diagnosis_1 (benign, malignant or
indeterminate) is known, 0 without a diagnosis. A row's `scope` is `*` or a dataset name; a dataset row overrides
the `*` row of the same path for the images of that dataset.
"""

from __future__ import annotations

import csv
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[3] / "reference" / "taxonomy_map.csv"
IMAGE_REFERENCE = Path("/opt/dataplatform/reference/taxonomy_map.csv")
CLASSES = ("AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC")
MALIGNANT = frozenset({"BCC", "MAL_OTH", "MEL", "SCCKA"})  # MILK10k target_binary = 1
MAP_VERSION = "2"
KEY = ("scope", "diagnosis_1", "diagnosis_2", "diagnosis_3")


def map_path() -> Path:
    return IMAGE_REFERENCE if IMAGE_REFERENCE.is_file() else DEFAULT


def load(path: Path | None = None, version: str = MAP_VERSION) -> list[dict[str, str]]:
    with (path or map_path()).open(newline="", encoding="utf-8") as handle:
        return [row for row in csv.DictReader(handle) if row["map_version"] == version]


def problems(rows: list[dict[str, str]]) -> list[str]:
    """Every rule the map must follow; an empty list means the map is valid."""
    found = []
    keys = [tuple(row[k] for k in KEY) for row in rows]
    if len(set(keys)) != len(keys):
        found.append("a (scope, diagnosis_1, diagnosis_2, diagnosis_3) key repeats")
    generic = {key[1:] for key in keys if key[0] == "*"}
    for row, key in zip(rows, keys, strict=True):
        name = "|".join(key)
        cls, level, mal = row["shared_class"], row["label_level"], row["malignant"]
        if cls and cls not in CLASSES:
            found.append(f"{name}: class {cls!r} is not one of the 11")
        if level not in ("0", "1", "3"):
            found.append(f"{name}: label_level {level!r}")
        if (level == "3") != bool(cls):
            found.append(f"{name}: label_level 3 exactly when a class is set")
        if cls and mal != ("true" if cls in MALIGNANT else "false"):
            found.append(f"{name}: malignant must follow the class")
        if not cls and mal != {"Malignant": "true", "Benign": "false"}.get(row["diagnosis_1"], ""):
            found.append(f"{name}: without a class, malignant follows diagnosis_1")
        if row["diagnosis_1"] == "Benign" and cls in MALIGNANT:
            found.append(f"{name}: a benign diagnosis_1 with a malignant class")
        if row["diagnosis_1"] == "Malignant" and cls and cls not in MALIGNANT and cls != "AKIEC":
            found.append(f"{name}: a malignant diagnosis_1 with a benign class other than AKIEC (in situ)")
        if key[0] != "*" and key[1:] not in generic:
            found.append(f"{name}: a dataset row needs a * row of the same path")
        if not row["rationale"].strip():
            found.append(f"{name}: no rationale")
    return found


def lookup(rows: list[dict[str, str]], dataset: str, d1: str, d2: str, d3: str) -> dict[str, str] | None:
    """The row for one image: the dataset row if there is one, else the * row; None if the path is unmapped."""
    by_key = {tuple(row[k] for k in KEY): row for row in rows}
    return by_key.get((dataset, d1, d2, d3)) or by_key.get(("*", d1, d2, d3))
