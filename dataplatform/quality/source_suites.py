"""GX expectation suites of the multi-source tables and the taxonomy map (docs/multi-source-design.md, section 10).

The map suite checks reference/taxonomy_map.csv itself; the silver suites check that every image has a mapped label
(label_level not NULL), that the class is one of the 11, that a benign diagnosis_1 never carries a malignant class
and a malignant one never a benign class other than AKIEC (in situ), and that the image count equals the snapshot's.
"""

from __future__ import annotations

import sys
from pathlib import Path

import great_expectations as gx
from great_expectations import expectations as gxe

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spark" / "jobs"))
sys.path.insert(0, "/opt/dataplatform/jobs")
from sources.common import MODALITIES  # noqa: E402
from sources.taxonomy import CLASSES, MALIGNANT  # noqa: E402

LICENCES = ["CC-0", "CC-BY", "CC-BY-NC"]
PARAMETERS = ("expected_images", "datasets")


def parameter(name: str) -> dict:
    assert name in PARAMETERS, name
    return {"$PARAMETER": name}


def allowed_class_pairs() -> list[tuple[str, str]]:
    benign = [c for c in CLASSES if c not in MALIGNANT]
    return (
        [("Benign", c) for c in benign]
        + [("Malignant", c) for c in [*MALIGNANT, "AKIEC"]]
        + [("Indeterminate", c) for c in CLASSES]
    )


def taxonomy_map() -> list:
    return [
        gxe.ExpectCompoundColumnsToBeUnique(column_list=["map_version", "scope", "diagnosis_1", "diagnosis_2",
                                                         "diagnosis_3"]),
        gxe.ExpectColumnValuesToBeInSet(column="shared_class", value_set=list(CLASSES)),
        gxe.ExpectColumnValuesToBeInSet(column="label_level", value_set=["0", "1", "3"]),
        gxe.ExpectColumnValuesToBeInSet(column="malignant", value_set=["true", "false"]),
        gxe.ExpectColumnValuesToNotBeNull(column="rationale"),
        gxe.ExpectColumnPairValuesToBeInSet(column_A="diagnosis_1", column_B="shared_class",
                                            value_pairs_set=allowed_class_pairs(),
                                            ignore_row_if="either_value_is_missing"),
    ]  # fmt: skip


def source_images() -> list:
    return [
        gxe.ExpectTableRowCountToEqual(value=parameter("expected_images")),
        gxe.ExpectColumnValuesToBeUnique(column="isic_id"),
        gxe.ExpectColumnValuesToBeUnique(column="image_key"),
        gxe.ExpectColumnValuesToMatchRegex(column="isic_id", regex=r"^ISIC_\d{7}$"),
        gxe.ExpectColumnValuesToNotBeNull(column="label_level"),
        gxe.ExpectColumnValuesToBeInSet(column="label_level", value_set=[0, 1, 3]),
        gxe.ExpectColumnValuesToBeInSet(column="shared_class", value_set=list(CLASSES)),
        gxe.ExpectColumnPairValuesToBeInSet(column_A="diagnosis_1", column_B="shared_class",
                                            value_pairs_set=allowed_class_pairs(),
                                            ignore_row_if="either_value_is_missing"),
        gxe.ExpectColumnValuesToBeInSet(column="modality", value_set=list(MODALITIES)),
        gxe.ExpectColumnValuesToBeInSet(column="primary_dataset", value_set=parameter("datasets")),
        gxe.ExpectColumnValuesToBeInSet(column="licence", value_set=LICENCES),
        gxe.ExpectColumnValuesToNotBeNull(column="map_version"),
        gxe.ExpectColumnValuesToNotBeNull(column="event_timestamp"),
    ]  # fmt: skip


def lesion_image_pairs() -> list:
    return [
        gxe.ExpectColumnValuesToBeUnique(column="clinical_image_key"),
        gxe.ExpectColumnValuesToNotBeNull(column="dermoscopic_image_key"),
        gxe.ExpectColumnValuesToBeInSet(column="pair_rule", value_set=["one_each", "nearest_day"]),
    ]


def source_lesion_overlap() -> list:
    return [
        gxe.ExpectColumnValuesToBeUnique(column="lesion_id"),
        gxe.ExpectColumnValuesToBeBetween(column="images", min_value=2),
    ]


SUITES = {
    "taxonomy_map": taxonomy_map,
    "source_images": source_images,
    "lesion_image_pairs": lesion_image_pairs,
    "source_lesion_overlap": source_lesion_overlap,
}


def build_suite(table: str) -> gx.ExpectationSuite:
    suite = gx.ExpectationSuite(name=f"sources_{table}")
    for expectation in SUITES[table]():
        suite.add_expectation(expectation)
    return suite
