"""The statistics job's timing measurement: per-task timings from the read loop and one summary per chunk."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pandas as pd
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spark" / "jobs"))

import source_image_stats  # noqa: E402


class Collect:
    def __init__(self):
        self.value = []

    def add(self, items):
        self.value.extend(items)


def test_the_read_loop_reports_one_timing_per_task_and_the_summary_splits_read_and_compute(tmp_path, monkeypatch):
    paths = []
    for i, colour in enumerate(["red", "navy", "olive"]):
        path = tmp_path / f"ISIC_000000{i}.jpg"
        out = io.BytesIO()
        Image.new("RGB", (320, 240), colour).save(out, "JPEG")
        path.write_bytes(out.getvalue())
        paths.append(path)
    batch = pd.DataFrame({"isic_id": [p.stem for p in paths], "image_origin": "lake_object",
                          "uri": [f"file://{p}" for p in paths], "expected_sha256": None})  # fmt: skip
    timings = Collect()
    rows = list(source_image_stats.stats_partition(iter([batch]), timings=timings))
    assert len(rows[0]) == 3 and len(timings.value) == 1
    task = timings.value[0]
    assert task["images"] == 3 and task["bytes"] == sum(p.stat().st_size for p in paths)
    assert task["wall_s"] >= task["compute_s"] > 0 and task["read_s"] > 0 and task["cpu_s"] > 0
    summary = source_image_stats.timing_summary(timings.value * 2)
    assert summary["tasks"] == 2 and summary["images"] == 6
    assert summary["compute_ms_per_image"] == round(1000 * task["compute_s"] / 3, 1)
    assert source_image_stats.timing_summary([]) == {"tasks": 0}
    # without an accumulator the loop measures nothing (the hashes job)
    assert len(list(source_image_stats.stats_partition(iter([batch])))[0]) == 3


def test_cgroup_counters_are_read_from_v2_or_v1_and_summarised(tmp_path, monkeypatch):
    v2 = tmp_path / "v2.stat"
    v2.write_text("usage_usec 2500000\nnr_periods 100\nnr_throttled 40\nthrottled_usec 800000\n")
    monkeypatch.setattr(source_image_stats, "CPU_STAT", (v2, tmp_path / "none"))
    assert source_image_stats.cgroup_cpu() == {"usage_s": 2.5, "periods": 100, "throttled_periods": 40,
                                               "throttled_s": 0.8}  # fmt: skip
    v1 = tmp_path / "v1.stat"
    v1.write_text("nr_periods 10\nnr_throttled 1\nthrottled_time 2000000000\n")
    monkeypatch.setattr(source_image_stats, "CPU_STAT", (tmp_path / "none", v1))
    assert source_image_stats.cgroup_cpu() == {"periods": 10, "throttled_periods": 1, "throttled_s": 2.0}
    monkeypatch.setattr(source_image_stats, "CPU_STAT", (tmp_path / "none",))
    assert source_image_stats.cgroup_cpu() == {}
    task = {"images": 10, "bytes": 10, "wall_s": 4.0, "cpu_s": 2.0, "read_s": 8.0, "compute_s": 1.0,
            "cgroup": {"usage_s": 3.0, "periods": 40, "throttled_periods": 10, "throttled_s": 0.5}}  # fmt: skip
    s = source_image_stats.timing_summary([task])
    assert s["worker_cpu_per_wall"] == 0.5 and s["container_cpu_per_wall"] == 0.75
    assert s["throttled_share"] == 0.25 and s["read_ms_per_image"] == 800.0 and s["wall_ms_per_image"] == 400.0
