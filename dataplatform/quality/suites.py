"""GX expectation suites on the silver tables, as reviewed code (docs/batch-design.md, section 6).

One suite per table. Row counts are suite parameters ({"$PARAMETER": name}), computed by the checkpoint runner
from the lake at run time, so a suite never hard-codes the size of one package.
"""

from __future__ import annotations

from datetime import UTC, datetime

import great_expectations as gx
from great_expectations import expectations as gxe

HAM7 = ["akiec", "bcc", "bkl", "df", "mel", "nv", "vasc"]
MILK11 = ["AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC"]
LICENCES = ["CC-0", "CC-BY", "CC-BY-NC"]
# Release instant of the ISIC 2018 Task 3 sample (bronze event_timestamp): no clinic visit can be later.
SAMPLE_RELEASE = datetime(2018, 8, 14, tzinfo=UTC)
PARAMETERS = ("expected_images",)


def parameter(name: str) -> dict:
    assert name in PARAMETERS, name
    return {"$PARAMETER": name}


def isic_images() -> list:
    return [
        gxe.ExpectTableRowCountToEqual(value=parameter("expected_images")),
        gxe.ExpectColumnValuesToNotBeNull(column="isic_id"),
        gxe.ExpectColumnValuesToBeUnique(column="isic_id"),
        gxe.ExpectColumnValuesToMatchRegex(column="isic_id", regex=r"^ISIC_\d{7}$"),
        gxe.ExpectColumnValuesToMatchRegex(column="lesion_id", regex=r"^IL_\d{7}$"),
        gxe.ExpectCompoundColumnsToBeUnique(column_list=["dataset_id", "isic_id"]),
        gxe.ExpectColumnValuesToBeUnique(column="sha256"),
        gxe.ExpectColumnValuesToMatchRegex(column="sha256", regex=r"^[0-9a-f]{64}$"),
        gxe.ExpectColumnValuesToBeInSet(column="diagnosis_1", value_set=["Benign", "Malignant", "Indeterminate"]),
        gxe.ExpectColumnValuesToNotBeNull(column="diagnosis_ham7"),
        gxe.ExpectColumnValuesToBeInSet(column="diagnosis_ham7", value_set=HAM7),
        gxe.ExpectColumnValuesToNotBeNull(column="diagnosis_milk11"),
        gxe.ExpectColumnValuesToBeInSet(column="diagnosis_milk11", value_set=MILK11),
        gxe.ExpectColumnValuesToBeBetween(column="age_approx", min_value=0, max_value=100),
        gxe.ExpectColumnValuesToBeInSet(column="sex", value_set=["female", "male"]),
        gxe.ExpectColumnValuesToNotBeNull(column="sex", mostly=0.99),
        gxe.ExpectColumnValuesToBeBetween(column="bytes", min_value=1),
        gxe.ExpectColumnValuesToBeBetween(column="pixels_x", min_value=100, max_value=10_000),
        gxe.ExpectColumnValuesToBeBetween(column="pixels_y", min_value=100, max_value=10_000),
        gxe.ExpectColumnValuesToBeInSet(column="licence", value_set=LICENCES),
        gxe.ExpectColumnValuesToNotBeNull(column="event_timestamp"),
    ]


def clinic_observations() -> list:
    return [
        gxe.ExpectColumnValuesToBeUnique(column="observation_id"),
        gxe.ExpectColumnValuesToNotBeNull(column="isic_id"),
        gxe.ExpectColumnValuesToBeUnique(column="isic_id"),
        gxe.ExpectColumnValuesToBeBetween(column="diameter_mm", min_value=1, max_value=100),
        gxe.ExpectColumnValuesToBeBetween(column="observed_at", max_value=SAMPLE_RELEASE),
        gxe.ExpectColumnValuesToBeInSet(column="clinic_data_origin", value_set=["synthetic"]),
    ]


def image_clinical() -> list:
    """Validated on image_clinical plus the clinic lesion_id (clinic_lesion_id), joined by the runner."""
    return [
        gxe.ExpectTableRowCountToEqual(value=parameter("expected_images")),
        gxe.ExpectColumnValuesToNotBeNull(column="patient_id", mostly=0.95),
        gxe.ExpectColumnPairValuesToBeEqual(
            column_A="lesion_id", column_B="clinic_lesion_id", ignore_row_if="either_value_is_missing"
        ),
        gxe.ExpectColumnPairValuesAToBeGreaterThanB(
            column_A="event_timestamp", column_B="isic_event_timestamp", or_equal=True
        ),
    ]


def image_stats() -> list:
    channels = ["mean_r", "mean_g", "mean_b", "std_r", "std_g", "std_b"]
    return [
        gxe.ExpectTableRowCountToEqual(value=parameter("expected_images")),
        gxe.ExpectColumnValuesToBeUnique(column="isic_id"),
        *[gxe.ExpectColumnValuesToBeBetween(column=c, min_value=0, max_value=255) for c in channels],
        gxe.ExpectColumnValuesToBeBetween(column="width", min_value=1),
        gxe.ExpectColumnValuesToBeBetween(column="height", min_value=1),
        gxe.ExpectColumnValuesToNotBeNull(column="dhash"),
        gxe.ExpectColumnValuesToMatchRegex(column="dhash", regex=r"^[0-9a-f]{16}$"),
    ]


SUITES = {
    "isic_images": isic_images,
    "clinic_observations": clinic_observations,
    "image_clinical": image_clinical,
    "image_stats": image_stats,
}


def build_suite(table: str) -> gx.ExpectationSuite:
    suite = gx.ExpectationSuite(name=f"silver_{table}")
    for expectation in SUITES[table]():
        suite.add_expectation(expectation)
    return suite
