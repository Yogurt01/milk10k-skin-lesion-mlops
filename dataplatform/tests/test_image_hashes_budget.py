"""The hashes worker holds at most DP_READ_BYTES of image bytes at once, whatever the thread count (fake objects)."""

from __future__ import annotations

import io
import random
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spark" / "jobs"))

import source_image_hashes  # noqa: E402
import source_image_stats  # noqa: E402

MIB = 1024 * 1024


def small_jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (640, 480), "teal").save(out, "JPEG")
    return out.getvalue()


class FakeStore:
    """Objects of given sizes (a small JPEG padded with zeros), read with a random delay; records what it saw."""

    def __init__(self, sizes: dict[str, int]) -> None:
        self.sizes, self.jpeg, self.budgets = sizes, small_jpeg(), []
        self.alone, self._lock = [], threading.Lock()

    def reader(self):
        store = self

        class Reader:
            def read(self, uri, budget=None):
                with store._lock:
                    if budget not in store.budgets:
                        store.budgets.append(budget)
                size = store.sizes[uri]
                if size > budget.cap:  # an object above the cap must be the only one held

                    def read_alone():
                        store.alone.append(budget.held == size)
                        return store.jpeg + bytes(size - len(store.jpeg))

                    return source_image_stats._held_read(read_alone, size, budget)
                time.sleep(random.uniform(0, 0.01))
                return source_image_stats._held_read(lambda: store.jpeg + bytes(size - len(store.jpeg)), size, budget)

        return Reader


def run(monkeypatch, sizes, threads, cap):
    store = FakeStore(sizes)
    monkeypatch.setattr(source_image_stats, "Reader", store.reader())
    monkeypatch.setenv("DP_READ_THREADS", str(threads))
    monkeypatch.setenv("DP_READ_BYTES", str(cap))
    batch = pd.DataFrame(
        {"isic_id": list(sizes), "image_origin": "lake_object", "uri": list(sizes), "expected_sha256": None, "chunk": 0}
    )
    (out,) = list(source_image_hashes.hash_partition(iter([batch])))
    (budget,) = store.budgets
    return out, budget, store


@pytest.mark.parametrize("threads", [4, 32])
def test_the_worker_never_holds_more_than_the_cap(monkeypatch, threads):
    random.seed(threads)
    sizes = {f"ISIC_{i:07d}": 20 * MIB for i in range(24)}
    out, budget, _ = run(monkeypatch, sizes, threads, cap=64 * MIB)
    assert sorted(out["isic_id"]) == sorted(sizes) and set(out["file_bytes"]) == {20 * MIB}
    assert 40 * MIB <= budget.peak <= 64 * MIB  # several reads in flight, never more than the cap
    assert budget.held == 0


def test_without_a_real_cap_the_same_reads_hold_more(monkeypatch):
    random.seed(1)
    sizes = {f"ISIC_{i:07d}": 20 * MIB for i in range(24)}
    _, budget, _ = run(monkeypatch, sizes, threads=32, cap=10**12)
    assert budget.peak > 64 * MIB  # the test above would see it


def test_an_object_above_the_cap_is_read_alone(monkeypatch):
    sizes = {f"ISIC_{i:07d}": 20 * MIB for i in range(8)} | {"ISIC_0999999": 100 * MIB}
    out, budget, store = run(monkeypatch, sizes, threads=32, cap=64 * MIB)
    assert len(out) == 9 and store.alone == [True]
    assert budget.peak == 100 * MIB and budget.held == 0


def test_a_failed_read_gives_its_bytes_back():
    budget = source_image_stats.ByteBudget(10 * MIB)

    def broken():
        raise OSError("connection reset")

    with pytest.raises(OSError):
        source_image_stats._held_read(broken, 5 * MIB, budget)
    assert budget.held == 0
    data = source_image_stats._held_read(lambda: bytes(3 * MIB), None, budget)  # no length from the store
    assert budget.held == len(data) == 3 * MIB
