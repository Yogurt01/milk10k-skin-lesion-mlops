"""The lake-size step (deploy/scripts/lake_size.py) with a fake gcloud: what is counted, units, exit codes."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("lake_size", ROOT / "deploy" / "scripts" / "lake_size.py")
lake_size = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lake_size)


def fake(sizes: dict[str, int], failing: tuple[str, ...] = (), empty: tuple[str, ...] = ()):
    def du(url: str) -> subprocess.CompletedProcess:
        prefix = url.split("/", 3)[3]
        if prefix in empty:
            return subprocess.CompletedProcess([], 1, "", "ERROR: One or more URLs matched no objects.")
        if prefix in failing:
            return subprocess.CompletedProcess([], 1, "", "ERROR: (gcloud.storage.du) HTTPError 403")
        return subprocess.CompletedProcess([], 0, f"{sizes.get(prefix, 0)}  {url}\n", "")

    return du


def test_only_raw_and_warehouse_count(capsys):
    du = fake({"raw/": 113_999_999_515, "warehouse/": 120_000_000, "backups/": 31_230, "unpack-state/": 99_000_000})
    assert lake_size.main(du, bucket="example-dp-lake") == 0
    out = capsys.readouterr().out
    assert "114.12 GB" in out and "106.28 GiB" in out
    assert "example" not in out  # the bucket name (it contains the project id) is never printed


def test_below_the_threshold_exits_1(capsys):
    assert lake_size.main(fake({"raw/": 99 * 10**9}), bucket="b") == 1
    assert "BELOW 100 GB" in capsys.readouterr().out


def test_an_empty_listed_prefix_is_zero_but_a_failing_counted_one_is_an_error(capsys):
    assert lake_size.main(fake({"raw/": 101 * 10**9}, failing=("reports/",)), bucket="b") == 0
    assert lake_size.main(fake({"raw/": 101 * 10**9}, failing=("warehouse/",)), bucket="b") == 2


def test_parse_du_sums_the_summary_lines():
    assert lake_size.parse_du("10  gs://b/raw/\n\n5  gs://b/raw/x\n") == 15


def test_an_empty_counted_prefix_is_zero(capsys):
    """Session 3: warehouse/ was empty before the full-set bronze ran."""
    assert lake_size.main(fake({"raw/": 113_999_998_423}, empty=("warehouse/", "reports/")), bucket="b") == 0
    assert "114.00 GB" in capsys.readouterr().out
