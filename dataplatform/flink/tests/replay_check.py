"""Replay test, step 3: compare both jobs' outputs with the reference model (window_model), field by field.

Reads the test output topics with the raw Kafka connector and decodes them with fastavro + the registry
(avro_wire: independent of Flink's Avro format). ingested_at and ingest_run_id are excluded (they change per run).
Exit 0 when the lesion windows, the patient windows and the late visits all match.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "jobs"))
sys.path.insert(0, str(HERE.parent / "tools"))
from avro_wire import Decoder  # noqa: E402
from tail import read_raw  # noqa: E402
from window_model import assign, duration_ms, lesion_features, patient_features, record_hash  # noqa: E402

OUTPUTS = {
    "lesion": "test.stream.lesion-activity",
    "patient": "test.stream.patient-visits",
    "late": "test.stream.late-events",
}


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def to_ms(value) -> int:
    return int(value.timestamp() * 1000)


def decoded(topic: str, decoder: Decoder) -> list[dict]:
    return [decoder.decode(value)[1] for _, value, *_ in read_raw(topic, "kafka:19092")]


def expected(events: dict) -> tuple[dict, dict, set]:
    size, delay = duration_ms(events["window"]), duration_ms(events["watermark"])
    windows, _ = assign(events["observations"], lambda e: e["lesion_id"], lambda e: ms(e["observed_at"]), size, delay)
    lesions = {}
    for (lesion, start), group in windows.items():
        f = lesion_features(group)
        if f["n_examinations"]:
            f["record_hash"] = record_hash(*f.values())
            lesions[(lesion, start)] = dict(f, window_end=start + size)
    visits = [dict(e, event_ms=ms(e["visit_at"])) for e in events["visits"]]
    windows, late = assign(visits, lambda e: e["patient_id"], lambda e: e["event_ms"], size, delay)
    patients = {}
    for (patient, start), group in windows.items():
        f = patient_features(group)
        f["record_hash"] = record_hash(*f.values())
        patients[(patient, start)] = dict(f, window_end=start + size)
    return lesions, patients, {str(e["visit_id"]) for e in late}


def compare(name: str, want: dict, got: dict) -> bool:
    ok = want == got
    print(f"{name}: expected {len(want)} windows, got {len(got)} -> {'MATCH' if ok else 'MISMATCH'}")
    for key in sorted(set(want) | set(got)):
        mark = "  " if want.get(key) == got.get(key) else "!!"
        window = datetime.fromtimestamp(key[1] / 1000).strftime("%H:%M") if isinstance(key[1], int) else key[1]
        print(f" {mark} {key[0]} [{window}] expected {json.dumps(want.get(key))}")
        if mark == "!!":
            print(f"    got      {json.dumps(got.get(key))}")
    return ok


def main() -> int:
    events = json.loads((HERE / "replay_events.json").read_text())
    want_lesions, want_patients, want_late = expected(events)
    decoder = Decoder()
    got_lesions = {}
    for r in decoded(OUTPUTS["lesion"], decoder):
        key = (r["lesion_id"], to_ms(r["window_start"]))
        got_lesions[key] = {
            k: r[k]
            for k in (
                "n_examinations",
                "n_first_examinations",
                "n_reexaminations",
                "max_diameter_mm",
                "any_bleeding",
                "record_hash",
            )
        }
        got_lesions[key]["window_end"] = to_ms(r["window_end"])
        assert r["event_timestamp"] == r["window_end"], "event_timestamp must equal window_end"
    got_patients = {}
    for r in decoded(OUTPUTS["patient"], decoder):
        key = (r["patient_id"], to_ms(r["window_start"]))
        got_patients[key] = {k: r[k] for k in ("n_visits", "n_cancelled", "minutes_first_to_last", "record_hash")}
        got_patients[key]["window_end"] = to_ms(r["window_end"])
        assert r["event_timestamp"] == r["window_end"], "event_timestamp must equal window_end"
    got_late = {r["record_key"] for r in decoded(OUTPUTS["late"], decoder)}

    results = [
        compare("Table API job (lesion windows; late events dropped)", want_lesions, got_lesions),
        compare("DataStream API job (patient windows)", want_patients, got_patients),
    ]
    late_ok = want_late == got_late
    print(
        f"late visits in the side output: expected {sorted(want_late)}, got {sorted(got_late)} ->"
        f" {'MATCH' if late_ok else 'MISMATCH'}"
    )
    results.append(late_ok)
    print("REPLAY TEST PASSED" if all(results) else "REPLAY TEST FAILED")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
