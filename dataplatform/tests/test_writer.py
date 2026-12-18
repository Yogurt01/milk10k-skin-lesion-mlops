"""Unit tests of the clinic writer's planner (pure: no database). Design: docs/stream-design.md, section 3."""

import copy
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clinic"))
import writer  # noqa: E402

ANCHOR = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)


def small_state() -> writer.State:
    return writer.State(
        patients=["PT_000001", "PT_000002", "PT_000003"],
        lesions_of={
            "PT_000001": ["IL_0000001", "IL_0000002"],
            "PT_000002": ["IL_0000003"],
            "PT_000003": ["IL_0000004"],
        },
        observations_of={"IL_0000001": [1, 2], "IL_0000002": [3], "IL_0000003": [4], "IL_0000004": [5]},
        diameter={1: 5.0, 2: 5.2, 3: 8.0, 4: 3.1, 5: 12.0},
        unobserved={"IL_0000003": ["ISIC_0000100", "ISIC_0000101"]},
    )


def run(state, steps=300, seed=2026, **overrides):
    cfg = dict(writer.DEFAULTS, **overrides)
    rng = random.Random(seed)
    return [writer.plan_step(state, rng, n, writer.clock(ANCHOR, n, cfg["rate"]), cfg) for n in range(steps)]


def test_same_seed_and_state_give_the_same_plan():
    assert run(small_state()) == run(small_state())
    assert run(small_state(), seed=1) != run(small_state(), seed=2)


def test_first_examinations_use_only_images_without_observation_each_once():
    state = small_state()
    steps = run(state)
    inserted = [e.isic_id for s in steps for e in s.exams if e.kind == "insert"]
    assert sorted(inserted) == ["ISIC_0000100", "ISIC_0000101"]  # the pool, each image once, then exhausted
    assert state.unobserved["IL_0000003"] == []


def test_reexaminations_update_existing_observations_of_the_patients_lesions():
    state = small_state()
    for step in run(state):
        for exam in step.exams:
            assert exam.lesion_id in state.lesions_of[step.patient_id]
            if exam.kind == "update":
                assert exam.observation_id in state.observations_of[exam.lesion_id]
                assert 2.0 <= exam.diameter_mm <= 40.0


def test_cancelled_visits_have_no_examinations():
    steps = run(small_state(), cancel_fraction=0.5)
    cancelled = [s for s in steps if s.cancelled]
    assert 100 < len(cancelled) < 200
    assert all(not s.exams for s in cancelled)


def test_event_times_stay_inside_the_disorder_bound_except_late_visits():
    cfg = dict(writer.DEFAULTS, late_fraction=0.1)
    steps = run(small_state(), late_fraction=0.1)
    for step in steps:
        behind = writer.clock(ANCHOR, step.number, cfg["rate"]) - step.visit_at
        if step.late:
            assert timedelta(minutes=cfg["late_by"]) <= behind <= timedelta(minutes=cfg["late_by"], seconds=21)
        else:
            assert timedelta(0) <= behind <= timedelta(seconds=cfg["disorder"])
        assert step.visit_at.microsecond % 1000 == 0  # millisecond event times
    assert 10 < sum(s.late for s in steps) < 60


def test_the_planner_changes_only_the_state_it_returns():
    state = small_state()
    before = copy.deepcopy(state)
    run(state, steps=0)
    assert state == before


@pytest.mark.parametrize("rate", [0.5, 2.0])
def test_clock_follows_the_rate(rate):
    assert writer.clock(ANCHOR, 10, rate) == ANCHOR + timedelta(seconds=10 / rate)
