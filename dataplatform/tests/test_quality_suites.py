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


def test_observed_at_rule_holds_for_live_rows_and_takes_its_upper_bound_at_run_time():
    from datetime import UTC, datetime, timedelta

    import run_checkpoint as gate

    rule = next(
        e for e in suites.build_suite("clinic_observations").expectations if getattr(e, "column", None) == "observed_at"
    )
    assert rule.min_value == suites.CLINIC_HISTORY_START == datetime(2015, 1, 1, tzinfo=UTC)
    assert rule.max_value == {"$PARAMETER": "observed_at_max"}
    start = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    params = gate.suite_parameters(10013, start, suites.CLOCK_SKEW_MINUTES)
    assert params == {"expected_images": 10013, "observed_at_max": start + timedelta(minutes=5)}
    assert set(params) == set(suites.PARAMETERS)
    assert gate.printable(params)["observed_at_max"] == "2026-12-20T10:05:00+00:00"
    with pytest.raises(ValueError):
        gate.suite_parameters(1, datetime(2026, 12, 20), 5)  # a naive time would compare wrongly


def test_observed_at_rule_on_data_passes_seed_and_live_rows_and_fails_the_rest():
    """Runs the real expectation with GX on a small pandas frame (the gate runs it on Spark in the job image)."""
    from datetime import UTC, datetime

    import pandas as pd
    import run_checkpoint as gate

    start = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    rows = [
        datetime(2015, 1, 1, 8, 27, tzinfo=UTC),  # earliest seeded observation
        datetime(2018, 6, 30, 8, 49, tzinfo=UTC),  # latest seeded observation
        datetime(2026, 12, 20, 10, 3, tzinfo=UTC),  # live row inside the clock-skew margin
        datetime(2014, 12, 31, 23, 59, tzinfo=UTC),  # before the clinic history: fails
        datetime(2026, 12, 20, 10, 6, tzinfo=UTC),  # in the future: fails
    ]
    context = gx.get_context(mode="ephemeral")
    batch = (
        context.data_sources.add_pandas("p")
        .add_dataframe_asset("obs")
        .add_batch_definition_whole_dataframe("whole")
        .get_batch(batch_parameters={"dataframe": pd.DataFrame({"observed_at": rows})})
    )
    rule = next(
        e for e in suites.build_suite("clinic_observations").expectations if getattr(e, "column", None) == "observed_at"
    )
    result = batch.validate(rule, expectation_parameters=gate.suite_parameters(1, start, suites.CLOCK_SKEW_MINUTES))
    assert not result.success
    assert result.result["unexpected_count"] == 2
