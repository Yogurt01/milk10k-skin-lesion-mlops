"""Unit tests of the stream jobs' reference model (pure Python). Design: docs/stream-design.md, section 8."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flink" / "jobs"))
import window_model as wm  # noqa: E402

MIN = 60_000


def ev(key: str, minute: float, op: str = "c") -> dict:
    return {"k": key, "t": int(minute * MIN), "__op": op}


def run(events, size=10 * MIN, delay=5 * MIN):
    return wm.assign(events, lambda e: e["k"], lambda e: e["t"], size, delay)


@pytest.mark.parametrize("text,ms", [("300ms", 300), ("15s", 15_000), ("5m", 300_000), ("1h", 3_600_000)])
def test_duration(text, ms):
    assert wm.duration_ms(text) == ms


@pytest.mark.parametrize("text", ["5", "5 min", "-1m", "1d"])
def test_duration_rejects(text):
    with pytest.raises(ValueError):
        wm.duration_ms(text)


def test_in_order_events_share_windows():
    windows, late = run([ev("a", 1), ev("a", 3), ev("a", 12)])
    assert late == []
    assert {k: len(v) for k, v in windows.items()} == {("a", 0): 2, ("a", 10 * MIN): 1}


def test_out_of_order_within_delay_is_on_time():
    # watermark after 10:12 is 10:07; the 10:00 window's last ms (10:09:59.999) is not reached yet
    windows, late = run([ev("a", 12), ev("a", 7)])
    assert late == [] and len(windows[("a", 0)]) == 1


def test_event_after_its_window_fired_is_late():
    windows, late = run([ev("a", 16), ev("b", 2)])  # watermark 10:11 > 10:09:59.999
    assert [e["k"] for e in late] == ["b"] and ("b", 0) not in windows


def test_watermark_on_last_millisecond_fires_window():
    windows, late = run([{"k": "a", "t": 15 * MIN - 1, "__op": "c"}, ev("b", 9)])  # watermark 10:09:59.999
    assert [e["k"] for e in late] == ["b"]


def test_watermark_never_goes_back():
    _, late = run([ev("a", 30), ev("a", 1), ev("a", 2)])  # 10:01 lowers no watermark: 10:02 is late too
    assert len(late) == 2


def test_window_bound_belongs_to_next_window():
    windows, _ = run([ev("a", 10)])
    assert list(windows) == [("a", 10 * MIN)]


def test_lesion_features_skip_deletes():
    events = [
        {"__op": "c", "diameter_mm": 4.0, "bleeding": False},
        {"__op": "u", "diameter_mm": 4.5, "bleeding": True},
        {"__op": "d", "diameter_mm": 9.0, "bleeding": True},
    ]
    assert wm.lesion_features(events) == {
        "n_examinations": 2,
        "n_first_examinations": 1,
        "n_reexaminations": 1,
        "max_diameter_mm": 4.5,
        "any_bleeding": True,
    }


def test_patient_features_count_cancellations():
    events = [{"__op": "c", "event_ms": 0}, {"__op": "c", "event_ms": 6 * MIN}, {"__op": "d", "event_ms": 3 * MIN}]
    assert wm.patient_features(events) == {"n_visits": 2, "n_cancelled": 1, "minutes_first_to_last": 6.0}
    assert wm.patient_features([{"__op": "d", "event_ms": 0}])["minutes_first_to_last"] == 0.0


def test_record_hash_text_matches_sql():
    # the SQL job hashes CONCAT_WS('|', counts, CAST(max AS STRING), 'true'/'false')
    import hashlib

    assert wm.record_hash(2, 1, 1, 4.5, True) == hashlib.sha256(b"2|1|1|4.5|true").hexdigest()
    assert wm.record_hash(None, False) == hashlib.sha256(b"|false").hexdigest()


def test_replay_fixture_exercises_every_case():
    data = json.loads((ROOT / "flink" / "tests" / "replay_events.json").read_text())
    size, delay = wm.duration_ms(data["window"]), wm.duration_ms(data["watermark"])
    from datetime import datetime

    def ms(s):
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)

    _, late_obs = wm.assign(data["observations"], lambda e: e["lesion_id"], lambda e: ms(e["observed_at"]), size, delay)
    _, late_visits = wm.assign(data["visits"], lambda e: e["patient_id"], lambda e: ms(e["visit_at"]), size, delay)
    assert [e["note"].startswith("LATE") for e in data["observations"]].count(True) == len(late_obs) == 2
    assert [e["visit_id"] for e in late_visits] == [7]
    assert {e["__op"] for e in data["observations"]} == {"c", "u", "d"}
    assert {e["__op"] for e in data["visits"]} == {"c", "d"}
