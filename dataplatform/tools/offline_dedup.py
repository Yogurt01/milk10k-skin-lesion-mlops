"""Near-duplicate candidates over the full set, computed offline from an export of the lake's hashes table.

Reads the Parquet data files of silver.source_image_hashes and silver.source_images (copied out of the lake
bucket), finds every pair of images of one modality whose 64-bit dHash differ by at most --max-distance bits, and
writes counts per source pair and distance, and the pairs, to --out. Nothing is written to the lake.

The search is exact and drops nothing: the hash is cut into --bands bands of 16 bits, a pair within
max_distance < bands bits shares at least one band (pigeonhole), and every bucket is compared in full, however large.
A pair is kept at the first band it shares, so it is counted once.

Optionally draws the blind near-duplicate sample from the cross-source pairs (`--sample-out`, `--key-out`): the
pair list and an empty label column in one folder, the lesion key in another. The images are read from a folder
that holds the drawn objects (`--images`), so only those are downloaded.

Usage:
    python3 -I tools/offline_dedup.py --export <folder> --out <folder> [--max-distance 3] [--cards <folder>]
    python3 -I tools/offline_dedup.py --export <folder> --out <folder> --draw 30 --sample-distance 1
    python3 -I tools/offline_dedup.py --export <folder> --out <folder> --draw 30 --sample-distance 1 \\
        --images <folder> --sample-out <folder> --key-out <folder>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "spark" / "jobs"))

BITS = 64
SEPARATE = "isic2024"  # reported on its own: its tiles collide far more than the other sources
NOTE = "computed offline from the hashes table"


def close_pairs(hashes: np.ndarray, groups: np.ndarray, max_distance: int = 3, bands: int = 4, block: int = 4096):
    """(i, j, distance) with i < j for every pair in one group (modality) whose hashes differ by at most
    max_distance bits. hashes: uint64; groups: int. Exact: no bucket is skipped, each pair is returned once."""
    if max_distance >= bands or BITS % bands:
        raise ValueError("max_distance must be below bands, and bands must divide 64")
    width = BITS // bands
    mask = np.uint64((1 << width) - 1)
    shifts = [np.uint64(BITS - width * (b + 1)) for b in range(bands)]
    out_i, out_j, out_d = [], [], []
    for b, shift in enumerate(shifts):
        value = (hashes >> shift) & mask
        order = np.lexsort((value, groups))
        key_g, key_v = groups[order], value[order]
        edge = np.flatnonzero((np.diff(key_g) != 0) | (np.diff(key_v) != 0)) + 1
        starts = np.concatenate(([0], edge))
        ends = np.concatenate((edge, [len(order)]))
        for s, e in zip(starts[ends - starts > 1], ends[ends - starts > 1], strict=True):
            members = np.sort(order[s:e])
            h = hashes[members]
            for r0 in range(0, len(members) - 1, block):
                rows = np.arange(r0, min(r0 + block, len(members) - 1))
                # every pair (row, col) with col > row inside this bucket
                for row in rows:
                    x = h[row] ^ h[row + 1 :]
                    d = np.bitwise_count(x)
                    keep = d <= max_distance
                    if b:  # counted at the first band the pair shares
                        for earlier in shifts[:b]:
                            keep &= ((x >> earlier) & mask) != 0
                    if keep.any():
                        cols = np.flatnonzero(keep) + row + 1
                        out_i.append(np.full(len(cols), members[row]))
                        out_j.append(members[cols])
                        out_d.append(d[keep].astype(np.int8))
    if not out_i:
        return np.zeros(0, int), np.zeros(0, int), np.zeros(0, np.int8)
    return np.concatenate(out_i), np.concatenate(out_j), np.concatenate(out_d)


def load_export(folder: Path):
    """The hashes joined to the images (pandas), from the Parquet data files of the two tables."""
    import pandas as pd
    import pyarrow.parquet as pq

    def table(name: str, columns: list[str]):
        files = sorted((folder / name / "data").rglob("*.parquet"))
        if not files:
            raise SystemExit(f"no data files for {name}")
        return pd.concat([pq.ParquetFile(f).read(columns=columns).to_pandas() for f in files], ignore_index=True)

    hashes = table("source_image_hashes", ["isic_id", "dhash", "hash_version", "file_bytes"])
    images = table("source_images", ["isic_id", "primary_dataset", "modality", "lesion_id", "object_uri"])
    for name, frame in (("source_image_hashes", hashes), ("source_images", images)):
        if frame.isic_id.duplicated().any():  # an old data file left by a rewrite would show here
            raise SystemExit(f"{name}: an isic_id appears twice; export only the current snapshot's files")
    merged = images.merge(hashes, on="isic_id", how="left", validate="one_to_one")
    return merged.sort_values("isic_id", ignore_index=True)


def pair_frame(frame, i, j, d):
    """The pairs with their sources (a before b by name), modality and whether the lesion ids match."""
    import pandas as pd

    ds = frame.primary_dataset.to_numpy()
    swap = ds[i] > ds[j]
    a, b = np.where(swap, j, i), np.where(swap, i, j)
    lesion = frame.lesion_id.to_numpy()
    same = pd.notna(lesion[a]) & (lesion[a] == lesion[b])
    return pd.DataFrame(
        {
            "isic_id_a": frame.isic_id.to_numpy()[a],
            "isic_id_b": frame.isic_id.to_numpy()[b],
            "dataset_a": ds[a],
            "dataset_b": ds[b],
            "modality": frame.modality.to_numpy()[a],
            "distance": d,
            "same_lesion": same.astype(bool),
        }
    )


def counts(pairs, max_distance: int) -> dict:
    """Pairs per source pair at distance 0, <= 1 and <= max_distance, with the same-lesion split; in three groups:
    cross-source pairs without isic2024, pairs within one source without it, and every pair that has an isic2024
    image."""
    limits = sorted({0, 1, max_distance})
    has_sep = (pairs.dataset_a == SEPARATE) | (pairs.dataset_b == SEPARATE)
    cross = pairs.dataset_a != pairs.dataset_b
    groups = {
        "cross_source": pairs[cross & ~has_sep],
        "within_source": pairs[~cross & ~has_sep],
        f"with_{SEPARATE}": pairs[has_sep],
    }
    out = {}
    for name, part in groups.items():
        rows = {}
        for (a, b), g in part.groupby(["dataset_a", "dataset_b"], sort=True):
            rows[f"{a}/{b}"] = {
                f"d<={k}": {
                    "pairs": int((g.distance <= k).sum()),
                    "same_lesion": int(g.same_lesion[g.distance <= k].sum()),
                }
                for k in limits
            }
        out[name] = rows
    return out


def per_source(pairs, max_distance: int) -> dict:
    """dataset -> {other dataset: {d<=k: pairs}} for the data cards (a pair within one source counts once)."""
    limits = sorted({0, 1, max_distance})
    out: dict[str, dict] = {}
    for (a, b), g in pairs.groupby(["dataset_a", "dataset_b"], sort=True):
        entry = {f"d<={k}": int((g.distance <= k).sum()) for k in limits}
        out.setdefault(a, {})[b] = entry
        if a != b:
            out.setdefault(b, {})[a] = entry
    return out


def draw(pairs, count: int, seed: int, max_distance: int):
    """count cross-source pairs within max_distance in a fixed random order (a hash of the pair and the seed)."""
    pool = pairs[(pairs.dataset_a != pairs.dataset_b) & (pairs.distance <= max_distance)].copy()
    pool["r"] = [
        hashlib.sha256(f"{a}|{b}|{seed}".encode()).hexdigest()
        for a, b in zip(pool.isic_id_a, pool.isic_id_b, strict=True)
    ]
    return pool.sort_values(["r", "isic_id_a", "isic_id_b"]).head(count).drop(columns="r").reset_index(drop=True), len(
        pool
    )


def write_sample(drawn, frame, images: Path, sample_out: Path, key_out: Path, side: int = 256) -> int:
    """Side-by-side thumbnails and pairs.csv in sample_out, key.csv (lesion ids) in key_out; returns files written."""
    from source_dup_sample import KEY_COLUMNS, PAIR_COLUMNS, csv_text, side_by_side

    lesion = dict(zip(frame.isic_id, frame.lesion_id, strict=True))
    sample_out.mkdir(parents=True, exist_ok=True)
    key_out.mkdir(parents=True, exist_ok=True)
    pairs, keys = [], []
    for n, row in enumerate(drawn.itertuples(index=False), start=1):
        caption = f"pair {n:02d}   distance {row.distance}   {row.dataset_a} / {row.dataset_b}"
        a, b = ((images / f"{i}.jpg").read_bytes() for i in (row.isic_id_a, row.isic_id_b))
        (sample_out / f"pair-{n:02d}.jpg").write_bytes(side_by_side(a, b, caption, side))
        pairs.append(
            {
                "pair": n,
                "isic_id_a": row.isic_id_a,
                "isic_id_b": row.isic_id_b,
                "dataset_a": row.dataset_a,
                "dataset_b": row.dataset_b,
                "modality": row.modality,
                "distance": int(row.distance),
                "label": "",
            }
        )
        la, lb = lesion[row.isic_id_a], lesion[row.isic_id_b]
        la, lb = (None if v != v else v for v in (la, lb))  # NaN -> None
        keys.append({"pair": n, "lesion_id_a": la, "lesion_id_b": lb, "same_lesion": la is not None and la == lb})
    (sample_out / "pairs.csv").write_text(csv_text(PAIR_COLUMNS, pairs))
    (key_out / "key.csv").write_text(csv_text(KEY_COLUMNS, keys))
    return len(pairs) + 2


def add_to_cards(cards: Path, table: dict, max_distance: int) -> list[str]:
    """Adds the per-source counts to each card JSON in `cards` (key `offline_dedup`) and writes its Markdown."""
    from source_cards import markdown

    written = []
    for path in sorted(cards.glob("*.json")):
        card = json.loads(path.read_text())
        card["offline_dedup"] = {
            "note": NOTE,
            "max_distance": max_distance,
            "by_source": table.get(card["dataset"], {}),
        }
        path.write_text(json.dumps(card, indent=2, default=str) + "\n")
        path.with_suffix(".md").write_text(markdown(card))
        written.append(path.name)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-distance", type=int, default=3)
    parser.add_argument("--bands", type=int, default=4)
    parser.add_argument("--cards", type=Path)
    parser.add_argument("--draw", type=int, default=0, help="draw this many cross-source pairs for the sample")
    parser.add_argument("--sample-distance", type=int, default=1)
    parser.add_argument("--seed", type=int, default=30)
    parser.add_argument("--images", type=Path, help="folder with <isic_id>.jpg of the drawn pairs")
    parser.add_argument("--sample-out", type=Path)
    parser.add_argument("--key-out", type=Path)
    args = parser.parse_args()

    import time

    t0 = time.monotonic()
    frame = load_export(args.export)
    missing = int(frame.dhash.isna().sum())
    if missing:
        raise SystemExit(f"{missing} images have no hash")
    hashes = np.array([int(h, 16) for h in frame.dhash], dtype=np.uint64)
    groups = frame.modality.fillna("").astype("category").cat.codes.to_numpy().astype(np.int64)
    i, j, d = close_pairs(hashes, groups, args.max_distance, args.bands)
    pairs = pair_frame(frame, i, j, d)
    args.out.mkdir(parents=True, exist_ok=True)
    pairs.to_parquet(args.out / "near-duplicate-pairs.parquet", index=False)
    report = {
        "job": "offline-dedup",
        "note": NOTE,
        "images": len(frame),
        "hash_versions": {str(k): int(v) for k, v in frame.hash_version.value_counts().items()},
        "bands": args.bands,
        "max_distance": args.max_distance,
        "skipped_buckets": 0,
        "pairs": len(pairs),
        "pairs_by_distance": {str(k): int(v) for k, v in pairs.distance.value_counts().sort_index().items()},
        "counts": counts(pairs, args.max_distance),
        "seconds": round(time.monotonic() - t0, 1),
    }
    if args.draw:
        drawn, pool = draw(pairs, args.draw, args.seed, args.sample_distance)
        uris = frame.set_index("isic_id").object_uri
        ids = sorted(set(drawn.isic_id_a) | set(drawn.isic_id_b))
        (args.out / "sample-objects.txt").write_text("".join(f"{uris[k]}\n" for k in ids))
        sizes = frame.set_index("isic_id").file_bytes
        report["sample"] = {
            "candidates": pool,
            "drawn": len(drawn),
            "seed": args.seed,
            "max_distance": args.sample_distance,
            "images": len(ids),
            "image_bytes": int(sizes[ids].sum()),
            "by_sources": {
                f"{a}/{b}": int(n) for (a, b), n in drawn.groupby(["dataset_a", "dataset_b"]).size().items()
            },
            "by_distance": {str(k): int(n) for k, n in drawn.distance.value_counts().sort_index().items()},
        }
        if args.images and args.sample_out and args.key_out:
            report["sample"]["files"] = write_sample(drawn, frame, args.images, args.sample_out, args.key_out)
    if args.cards:
        report["cards"] = add_to_cards(args.cards, per_source(pairs, args.max_distance), args.max_distance)
    (args.out / "offline-dedup-report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "counts"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
