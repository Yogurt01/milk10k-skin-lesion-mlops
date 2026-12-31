"""A random sample of near-duplicate candidates (dHash level of <namespace>.source_duplicates) as side-by-side
thumbnails, for a person to label same / different; the precision of the level is the share labelled same.

Writes to --out (a folder, or gs://bucket/prefix on GKE, uploaded with the pod's Workload Identity token):
    pair-NN.jpg   both images, each fitted into a --side square, pair number and distance above them
    pairs.csv     pair, isic ids, sources, modality, distance and an empty `label` column (same / different)
    key.csv       pair and whether both images carry the same lesion id: kept apart, so the labels are blind

Only images with an object in the lake are drawn (on GKE every image; locally the sample). The sample is fixed by
--seed (a hash of the pair and the seed). Nothing is written to the lake tables.

Usage (job image): spark-submit source_dup_sample.py --namespace lakegcs.silver --out gs://<bucket>/<prefix>
    [--count 30 --seed 30 --max-distance 3 --side 256 --cross-source]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

PAIR_COLUMNS = ["pair", "isic_id_a", "isic_id_b", "dataset_a", "dataset_b", "modality", "distance", "label"]
KEY_COLUMNS = ["pair", "lesion_id_a", "lesion_id_b", "same_lesion"]
HEADER = 28
GAP = 8


def side_by_side(a: bytes, b: bytes, caption: str, side: int = 256) -> bytes:
    """Two encoded images fitted into side x side squares next to each other, with a caption above (JPEG bytes)."""
    from PIL import Image, ImageDraw

    canvas = Image.new("RGB", (2 * side + 3 * GAP, side + HEADER + GAP), "white")
    for i, data in enumerate((a, b)):
        image = Image.open(io.BytesIO(data))
        image.draft("RGB", (side, side))
        image = image.convert("RGB")
        image.thumbnail((side, side))
        x = GAP + i * (side + GAP) + (side - image.width) // 2
        y = HEADER + (side - image.height) // 2
        canvas.paste(image, (x, y))
    ImageDraw.Draw(canvas).text((GAP, 8), caption, fill="black")
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=88)
    return out.getvalue()


def csv_text(columns: list[str], rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def put(out: str, name: str, data: bytes, content_type: str, token=None) -> str:
    """Write one file into a folder or a gs:// prefix; returns its location."""
    if not out.startswith("gs://"):
        path = Path(out) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)
    bucket, _, prefix = out[len("gs://") :].partition("/")
    key = f"{prefix.rstrip('/')}/{name}" if prefix else name
    url = (
        f"https://storage.googleapis.com/upload/storage/v1/b/{urllib.parse.quote(bucket)}/o"
        f"?uploadType=media&name={urllib.parse.quote(key, safe='')}"
    )
    request = urllib.request.Request(
        url, data=data, method="POST", headers={"Authorization": f"Bearer {token()}", "Content-Type": content_type}
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        response.read()
    return f"gs://{bucket}/{key}"


def sample(duplicates, images, count: int, seed: int, max_distance: int, cross_source: bool = False):
    """count random dHash pairs within max_distance whose two images both have a lake object (a list of Rows);
    with cross_source, only pairs whose images come from two different sources."""
    from pyspark.sql import functions as F

    if cross_source:
        duplicates = duplicates.filter(F.col("dataset_a") != F.col("dataset_b"))
    cols = ("isic_id", "object_uri", "lesion_id", "modality")
    ia = images.select(*[F.col(c).alias(c + "_a") for c in cols])
    ib = images.select(*[F.col(c).alias(c + "_b") for c in cols])
    return (
        duplicates.filter((F.col("level") == "dhash") & (F.col("distance") <= max_distance))
        .join(ia, "isic_id_a")
        .join(ib, "isic_id_b")
        .filter(F.col("object_uri_a").isNotNull() & F.col("object_uri_b").isNotNull())
        .select(
            "isic_id_a",
            "isic_id_b",
            "dataset_a",
            "dataset_b",
            F.col("modality_a").alias("modality"),
            "distance",
            "object_uri_a",
            "object_uri_b",
            "lesion_id_a",
            "lesion_id_b",
        )
        # a hash of the pair and the seed, not rand(): the same sample whatever the partitioning
        .withColumn("r", F.xxhash64("isic_id_a", "isic_id_b", F.lit(seed)))
        .orderBy("r", "isic_id_a", "isic_id_b")
        .limit(count)
        .drop("r")
        .collect()
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--namespace", default="lake.silver")
    parser.add_argument("--out", required=True, help="a folder, or gs://bucket/prefix")
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--seed", type=int, default=30)
    parser.add_argument("--max-distance", type=int, default=3)
    parser.add_argument("--side", type=int, default=256)
    parser.add_argument("--cross-source", action="store_true", help="only pairs from two different sources")
    args = parser.parse_args()

    from catalog_session import catalog_session
    from source_image_stats import Reader, gcs_token

    ns = args.namespace
    spark = catalog_session("source-dup-sample", [ns])
    try:
        duplicates = spark.table(f"{ns}.source_duplicates")
        images = spark.table(f"{ns}.source_images").select("isic_id", "object_uri", "lesion_id", "modality")
        within = f"level = 'dhash' AND distance <= {int(args.max_distance)}"
        if args.cross_source:
            within += " AND dataset_a != dataset_b"
        total = duplicates.filter(within).count()
        rows = sample(duplicates, images, args.count, args.seed, args.max_distance, args.cross_source)
    finally:
        spark.stop()

    reader = Reader()
    tokens = {}

    def token():
        if "t" not in tokens:
            tokens["t"] = gcs_token()
        return tokens["t"]

    pairs, keys = [], []
    for n, row in enumerate(rows, start=1):
        caption = f"pair {n:02d}   distance {row.distance}   {row.dataset_a} / {row.dataset_b}"
        image = side_by_side(reader.read(row.object_uri_a), reader.read(row.object_uri_b), caption, args.side)
        put(args.out, f"pair-{n:02d}.jpg", image, "image/jpeg", token)
        pairs.append(
            {
                "pair": n,
                "isic_id_a": row.isic_id_a,
                "isic_id_b": row.isic_id_b,
                "dataset_a": row.dataset_a,
                "dataset_b": row.dataset_b,
                "modality": row.modality,
                "distance": row.distance,
                "label": "",
            }
        )
        same = row.lesion_id_a is not None and row.lesion_id_a == row.lesion_id_b
        keys.append({"pair": n, "lesion_id_a": row.lesion_id_a, "lesion_id_b": row.lesion_id_b, "same_lesion": same})
    put(args.out, "pairs.csv", csv_text(PAIR_COLUMNS, pairs).encode(), "text/csv", token)
    put(args.out, "key.csv", csv_text(KEY_COLUMNS, keys).encode(), "text/csv", token)
    report = {
        "job": "source-dup-sample",
        "candidates_within_distance": total,
        "drawn": len(rows),
        "seed": args.seed,
        "max_distance": args.max_distance,
        "cross_source": args.cross_source,
        "by_sources": {},
        "files": len(rows) + 2,
    }
    for p in pairs:
        name = f"{p['dataset_a']}/{p['dataset_b']}"
        report["by_sources"][name] = report["by_sources"].get(name, 0) + 1
    print(json.dumps(report, indent=2))
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
