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


def test_gate_exit_code_is_zero_only_when_every_table_passes():
    import run_checkpoint as gate

    passed = {f"silver_{t}": [{"success": True}, {"success": True}] for t in gate.TABLES}
    assert gate.exit_code(passed) == 0
    for table in gate.TABLES:  # one failed expectation in any table, first or last, fails the gate
        one_failed = {**passed, f"silver_{table}": [{"success": True}, {"success": False}]}
        assert gate.exit_code(one_failed) == 1
    assert gate.exit_code({k: v for k, v in passed.items() if k != "silver_image_stats"}) == 2  # a table missing
    assert gate.exit_code({**passed, "silver_image_stats": []}) == 2  # a checkpoint without results
