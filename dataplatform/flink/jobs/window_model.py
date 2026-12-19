"""Reference model of the jobs' event-time windows (pure Python, no Flink; docs/stream-design.md, section 8).

Same rules as the jobs: a watermark after every event (`scan.watermark.emit.strategy = on-event`) equal to the
largest event time seen minus the delay; tumbling windows [start, start + size) aligned to the epoch; an event is
late when its window has already fired, i.e. when window_end - 1 <= the watermark before the event (Flink fires a
window when the watermark reaches its last millisecond). The replay test compares the jobs' output with this model.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Callable, Iterable

_UNITS = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000}


def duration_ms(text: str) -> int:
    """'5m' -> 300000; units ms, s, m, h."""
    match = re.fullmatch(r"(\d+)(ms|s|m|h)", text.strip())
    if not match:
        raise ValueError(f"duration must look like 300ms, 15s, 5m or 1h: {text!r}")
    return int(match.group(1)) * _UNITS[match.group(2)]


def assign(
    events: Iterable[dict], key: Callable[[dict], str], time_ms: Callable[[dict], int], size_ms: int, delay_ms: int
) -> tuple[dict[tuple[str, int], list[dict]], list[dict]]:
    """Events in arrival order -> ({(key, window_start): [events]}, [late events])."""
    windows: dict[tuple[str, int], list[dict]] = defaultdict(list)
    late: list[dict] = []
    watermark = None
    for event in events:
        ts = time_ms(event)
        start = ts - ts % size_ms
        if watermark is not None and start + size_ms - 1 <= watermark:
            late.append(event)
        else:
            windows[(key(event), start)].append(event)
        candidate = ts - delay_ms
        watermark = candidate if watermark is None else max(watermark, candidate)
    return dict(windows), late


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


def record_hash(*features) -> str:
    """sha256 of the feature values, '|'-joined (lake convention: the hash of the features, not of the key or window;
    booleans as true/false, numbers as Python/Java print them: the SQL job builds the same text with CONCAT_WS)."""
    return hashlib.sha256("|".join(_text(v) for v in features).encode()).hexdigest()


def lesion_features(events: list[dict]) -> dict:
    """Table API job (lesion_activity): examinations of one lesion in one window; deletes are not examinations."""
    exams = [e for e in events if e["__op"] in ("c", "u", "r")]
    return {
        "n_examinations": len(exams),
        "n_first_examinations": sum(e["__op"] == "c" for e in exams),
        "n_reexaminations": sum(e["__op"] == "u" for e in exams),
        "max_diameter_mm": max((e["diameter_mm"] for e in exams), default=None),
        "any_bleeding": any(e["bleeding"] for e in exams),
    }


def patient_features(events: list[dict]) -> dict:
    """DataStream job (patient_visits): visits of one patient in one window; a delete is a cancelled visit.

    `events` need `__op` and `event_ms`; the gap is between the first and the last kept visit (0 for one visit).
    """
    kept = sorted(e["event_ms"] for e in events if e["__op"] in ("c", "r"))
    return {
        "n_visits": len(kept),
        "n_cancelled": sum(e["__op"] == "d" for e in events),
        "minutes_first_to_last": round((kept[-1] - kept[0]) / 60_000, 3) if kept else 0.0,
    }
