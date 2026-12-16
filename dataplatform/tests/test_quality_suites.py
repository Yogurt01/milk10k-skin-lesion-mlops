"""The GX suites build, reference only known parameters, and cover the columns the design lists."""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("GX_ANALYTICS_ENABLED", "False")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "quality"))

import great_expectations as gx  # noqa: E402
import pytest  # noqa: E402
import suites  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def ephemeral_context():
    """Suites need an active context; an in-memory one writes nothing."""
    return gx.get_context(mode="ephemeral")


def test_every_suite_builds_with_the_expected_size():
    sizes = {table: len(suites.build_suite(table).expectations) for table in suites.SUITES}
    assert sizes == {"isic_images": 21, "clinic_observations": 6, "image_clinical": 4, "image_stats": 12}


def test_row_counts_are_parameters_not_constants():
    for table in suites.SUITES:
        for expectation in suites.build_suite(table).expectations:
            if expectation.expectation_type == "expect_table_row_count_to_equal":
                assert expectation.value == {"$PARAMETER": "expected_images"}


def test_the_injected_faults_are_each_covered_by_an_expectation():
    covered = {(e.expectation_type, getattr(e, "column", None)) for e in suites.build_suite("isic_images").expectations}
    for fault in [
        ("expect_column_values_to_be_unique", "isic_id"),
        ("expect_column_values_to_not_be_null", "diagnosis_ham7"),
        ("expect_column_values_to_be_between", "age_approx"),
        ("expect_column_values_to_match_regex", "sha256"),
        ("expect_column_values_to_be_in_set", "licence"),
    ]:
        assert fault in covered


def test_label_sets_match_the_diagnosis_map_codes():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spark" / "jobs"))
    import batch_rules

    assert set(suites.HAM7) == set(batch_rules.HAM7)
    assert set(suites.MILK11) == set(batch_rules.MILK11)
