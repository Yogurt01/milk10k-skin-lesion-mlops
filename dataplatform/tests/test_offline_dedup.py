"""The offline near-duplicate search is exact: it equals a brute-force search, drops no bucket and counts once."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import offline_dedup  # noqa: E402


def brute(hashes, groups, max_distance):
    found = set()
    for i in range(len(hashes)):
        for j in range(i + 1, len(hashes)):
            if groups[i] == groups[j]:
                d = int(np.bitwise_count(hashes[i] ^ hashes[j]))
                if d <= max_distance:
                    found.add((i, j, d))
    return found


def sample_hashes(n=700, seed=1):
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 2**63, size=n, dtype=np.uint64) * np.uint64(2) + rng.integers(0, 2, size=n, dtype=np.uint64)
    base[:300] &= np.uint64(0x0000FFFFFFFFFFFF)  # a large bucket: 300 hashes share their first band (0000)
    base[:60] &= np.uint64(0x00000000000000FF)  # and many of them sit within a few bits of each other
    for k in range(300, 400):  # near copies at 0-3 bits, some across groups
        flips = rng.choice(64, size=rng.integers(0, 4), replace=False)
        base[k] = base[k - 100] ^ np.uint64(sum(1 << int(f) for f in flips))
    groups = rng.integers(0, 2, size=n)
    return base, groups


@pytest.mark.parametrize("max_distance", [0, 1, 3])
def test_close_pairs_equal_a_brute_force_search(max_distance):
    hashes, groups = sample_hashes()
    i, j, d = offline_dedup.close_pairs(hashes, groups, max_distance, block=64)
    got = [(min(a, b), max(a, b), int(c)) for a, b, c in zip(i, j, d, strict=True)]
    assert len(got) == len(set(got))  # each pair once, even when it shares several bands
    assert set(got) == brute(hashes, groups, max_distance)
    assert len(got) >= {0: 10, 1: 30, 3: 100}[max_distance]  # the planted big bucket is searched, not skipped


def test_the_search_refuses_settings_that_could_miss_pairs():
    with pytest.raises(ValueError):
        offline_dedup.close_pairs(np.zeros(3, np.uint64), np.zeros(3, int), max_distance=4, bands=4)


def test_counts_put_cross_source_first_and_isic2024_apart():
    frame = pd.DataFrame(
        {
            "isic_id": ["a", "b", "c", "d", "e"],
            "primary_dataset": ["milk10k", "ham10000", "ham10000", "isic2024", "isic_other"],
            "modality": ["dermoscopic"] * 5,
            "lesion_id": ["L1", "L1", None, "L2", "L2"],
        }
    )
    i, j, d = np.array([0, 1, 3]), np.array([1, 2, 4]), np.array([0, 1, 3], np.int8)
    pairs = offline_dedup.pair_frame(frame, i, j, d)
    assert list(pairs.dataset_a) == ["ham10000", "ham10000", "isic2024"]  # sorted by name within a pair
    c = offline_dedup.counts(pairs, 3)
    assert list(c) == ["cross_source", "within_source", "with_isic2024"]
    assert c["cross_source"]["ham10000/milk10k"]["d<=0"] == {"pairs": 1, "same_lesion": 1}
    assert c["within_source"]["ham10000/ham10000"]["d<=1"] == {"pairs": 1, "same_lesion": 0}
    assert c["with_isic2024"]["isic2024/isic_other"]["d<=1"]["pairs"] == 0
    assert c["with_isic2024"]["isic2024/isic_other"]["d<=3"] == {"pairs": 1, "same_lesion": 1}
    drawn, pool = offline_dedup.draw(pairs, 5, 30, 1)
    assert pool == 1 and list(drawn.isic_id_b) == ["a"]  # cross-source only, within the distance
    table = offline_dedup.per_source(pairs, 3)
    assert table["milk10k"]["ham10000"] == table["ham10000"]["milk10k"] == {"d<=0": 1, "d<=1": 1, "d<=3": 1}


def test_cards_get_the_offline_counts_marked_as_offline(tmp_path):
    import json

    card = {
        "dataset": "ham10000", "catalog": "lake", "terms": "docs/sources.md#isic-archive", "published": {"images": 1},
        "bronze": {}, "listed_images": 2, "primary_images": 2, "lesions": 1, "patients": 0, "licence": {},
        "modality": {}, "label_level": {}, "shared_class": {}, "fitzpatrick_skin_type": {}, "missing": {},
        "also_listed_by": {}, "duplicates": {}, "shared_lesions": {}, "pairs": {}, "images_with_statistics": 0,
        "map_version": 2,
    }  # fmt: skip
    (tmp_path / "ham10000.json").write_text(json.dumps(card))
    (tmp_path / "isic2024.json").write_text(json.dumps(card | {"dataset": "isic2024"}))
    table = {"ham10000": {"milk10k": {"d<=0": 9, "d<=1": 47, "d<=3": 605}}}
    assert offline_dedup.add_to_cards(tmp_path, table, 3) == ["ham10000.json", "isic2024.json"]
    text = (tmp_path / "ham10000.md").read_text()
    assert "computed offline from the hashes table" in text and "| milk10k | 9 | 47 | 605 |" in text
    assert "No pair within the distance." in (tmp_path / "isic2024.md").read_text()
    assert json.loads((tmp_path / "ham10000.json").read_text())["offline_dedup"]["max_distance"] == 3
