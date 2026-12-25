"""Host tests of the prediction drift view: the reference file against the OOF files, the exporter's gauges, the
load generator's requests, and the derived API image's hashed requirement (extensions design §2)."""

from __future__ import annotations

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


reference_tool = load("prediction_reference", ROOT / "tools" / "prediction_reference.py")
loadgen = load("loadgen", ROOT / "events" / "loadgen.py")
REFERENCE = ROOT / "reference" / "prediction_reference.csv"


def test_reference_file_matches_the_oof_files_and_their_sha256():
    if not (reference_tool.ROOT / reference_tool.SOURCES[0]).is_file():
        pytest.skip("training/results/oof not in this checkout")
    assert REFERENCE.read_text() == reference_tool.render()
    shares = reference_tool.read_reference(REFERENCE)
    assert set(shares) == set(reference_tool.CLASSES) and sum(shares.values()) == pytest.approx(1.0, abs=1e-5)
    assert sum(loadgen.read_reference(REFERENCE).values()) == 5240


def test_exporter_shows_only_a_later_window_and_no_psi_sample_when_it_is_null():
    prometheus_client = pytest.importorskip("prometheus_client")
    exporter = load("exporter", ROOT / "events" / "exporter.py")
    registry = prometheus_client.CollectorRegistry()
    gauges = exporter.DriftGauges(registry, reference_tool.read_reference(REFERENCE))

    def row(end: str, events: int, psi):
        shares = {f"share_{c}": 0.0 for c in exporter.CLASSES} | {"share_NV": 0.75, "share_BCC": 0.25}
        return {"window_end": end, "events": events, "mean_p_malignant": 0.2, "psi": psi, **shares}

    def value(name, labels=None):
        return registry.get_sample_value(name, labels or {})

    # before the first window: no window sample at all (a plain Gauge would export 0)
    for name in ("prediction_window_psi", "prediction_window_events", "prediction_window_mean_p_malignant",
                 "prediction_window_end_timestamp_seconds"):  # fmt: skip
        assert value(name) is None, name
    assert value("prediction_reference_share", {"class": "BCC"}) == pytest.approx(0.492176)
    assert gauges.update(row("2026-12-25T10:05:00", 300, 0.42))
    assert value("prediction_window_psi") == 0.42 and value("prediction_window_events") == 300
    assert value("prediction_window_share", {"class": "NV"}) == 0.75
    assert value("prediction_reference_share", {"class": "BCC"}) == pytest.approx(0.492176)
    assert value("prediction_window_end_timestamp_seconds") == 1798193100.0  # 2026-12-25T10:05:00Z
    assert not gauges.update(row("2026-12-25T10:04:00", 10, 0.01))  # older: ignored
    assert value("prediction_window_psi") == 0.42
    assert gauges.update(row("2026-12-25T10:06:00.000", 50, None))  # under 100 events: psi is NULL
    assert value("prediction_window_psi") is None and value("prediction_window_events") == 50
    exposition = prometheus_client.generate_latest(registry).decode()
    assert "\nprediction_window_psi " not in exposition and "NaN" not in exposition
    assert value("prediction_windows_consumed_total") == 3


def test_loadgen_requests_real_milk10k_metadata_and_the_placeholder_only_for_ham10000(tmp_path):
    milk = tmp_path / "milk"
    (milk / "test" / "derm").mkdir(parents=True)
    (milk / "test" / "derm" / "a.jpg").write_bytes(b"x")
    with open(milk / "test_metadata.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["isic_id", "derm_image_path", "clinical_image_path", "age_approx", "sex",
                    "anatomical_site_general", "fitzpatrick_type"])  # fmt: skip
        w.writerow(["ISIC_1", "test/derm/a.jpg", "test/clinical/missing.jpg", "70.0", "male", "head/neck", "4"])
    ((form, files),) = loadgen.milk10k_requests(milk)
    assert form == {
        "age_approx": "70.0",
        "sex": "male",
        "anatomical_site_general": "head/neck",
        "fitzpatrick_type": "4",
    }
    assert list(files) == ["derm_image"]  # a clinical image that is not on disk is left out

    ham = tmp_path / "ham"
    ham.mkdir()
    with open(ham / "isic_metadata_collection66.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["isic_id", "age_approx", "sex", "anatom_site_1", "diagnosis_1"])
        w.writerows([["ISIC_2", "45", "female", "Trunk", "Benign"], ["ISIC_3", "", "male", "", "Malignant"],
                     ["ISIC_4", "50", "", "", "Benign"]])  # fmt: skip
    requests = loadgen.ham10000_requests(ham)
    assert [f for f, _ in requests] == [{"sex": "female", "fitzpatrick_type": "3", "age_approx": "45"},
                                        {"sex": "male", "fitzpatrick_type": "3"}]  # fmt: skip
    assert all("anatomical_site_general" not in f for f, _ in requests)  # site sent as missing
    assert loadgen.shuffled(list(range(50))) == loadgen.shuffled(list(range(50)))  # fixed order, seed 7


def test_loadgen_psi_matches_the_flink_job_measure():
    flink_job = load("prediction_drift", ROOT / "flink" / "jobs" / "prediction_drift.py")
    ref = loadgen.read_reference(REFERENCE)
    window = {"NV": 200, "BKL": 60, "MEL": 40}
    full = dict.fromkeys(loadgen.CLASSES, 0) | window
    assert loadgen.psi(window, ref) == pytest.approx(flink_job.psi(full, ref), rel=1e-12)
    assert flink_job.read_reference(REFERENCE) == ref


def test_api_events_requirement_has_the_lock_hashes():
    def block(path: Path) -> list[str]:
        lines = path.read_text().splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("confluent-kafka=="))
        out = [lines[start]]
        for line in lines[start + 1 :]:
            if not line.startswith("    --hash="):
                break
            out.append(line)
        return out

    ours, lock = block(ROOT / "events" / "api-requirements.txt"), block(ROOT / "feast" / "requirements.txt")
    assert ours == lock and ours[0].startswith("confluent-kafka==2.16.2") and len(ours) > 1
