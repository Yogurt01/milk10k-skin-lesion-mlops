#!/usr/bin/env python3
"""Upload the sample images and the package's sidecar files to the raw bucket, skipping what is already there.

Idempotent: for every file it reads the object's size and its sha256 user metadata (HEAD). The upload is skipped
when both match the manifest; otherwise the file is uploaded with that metadata and an S3 SHA-256 checksum, so
MinIO rejects a file whose bytes do not match the manifest. A second run uploads 0 objects.

    raw/<object_key>                                   one object per manifest row (the image)
    raw/_manifests/<key prefix>/<sidecar file>         manifest.csv, manifest.meta.json, the ISIC metadata CSV

Runs in the Spark job image (Python 3.10 + boto3), started by `make -C dataplatform ingest`. The package folder
is mounted read-only; S3 credentials are those of the MinIO user "lake" (AWS_ACCESS_KEY_ID /
AWS_SECRET_ACCESS_KEY), the endpoint comes from S3_ENDPOINT.

Usage: upload_images.py --package-dir /source/isic2018_task3_train [--workers 16]
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

BUCKET = "raw"
SIDECAR_PREFIX = "_manifests"
SIDECAR_FILES = ("manifest.csv", "manifest.meta.json", "isic_metadata_collection66.csv")
CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Item:
    path: Path
    key: str
    size: int
    sha256: str
    content_type: str


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def checksum_b64(sha256_hex: str) -> str:
    """The S3 ChecksumSHA256 header value: base64 of the raw digest."""
    return base64.b64encode(bytes.fromhex(sha256_hex)).decode("ascii")


def image_items(package_dir: Path) -> list[Item]:
    """One item per manifest row; the local file is images/<file name of object_key>."""
    with (package_dir / "manifest.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    return [
        Item(
            path=package_dir / "images" / row["object_key"].rsplit("/", 1)[-1],
            key=row["object_key"],
            size=int(row["bytes"]),
            sha256=row["sha256"],
            content_type="image/jpeg",
        )
        for row in rows
    ]


def sidecar_items(package_dir: Path, key_prefix: str) -> list[Item]:
    items = []
    for name in SIDECAR_FILES:
        path = package_dir / name
        content_type = "application/json" if name.endswith(".json") else "text/csv"
        items.append(
            Item(path, f"{SIDECAR_PREFIX}/{key_prefix}/{name}", path.stat().st_size, sha256_file(path), content_type)
        )
    return items


def key_prefix_of(items: list[Item]) -> str:
    """The common folder of the image keys, e.g. isic2018/task3/train."""
    prefixes = {item.key.rsplit("/", 1)[0] for item in items}
    if len(prefixes) != 1:
        raise ValueError(f"manifest keys do not share one prefix: {sorted(prefixes)[:3]}")
    return prefixes.pop()


def is_current(head: dict | None, item: Item) -> bool:
    """True when the stored object has the manifest's size and sha256 (the upload can be skipped)."""
    if head is None:
        return False
    stored_sha = (head.get("Metadata") or {}).get("sha256", "")
    return head.get("ContentLength") == item.size and stored_sha == item.sha256


def make_client():
    import boto3  # imported here so the pure functions above need only the standard library
    from botocore.config import Config

    endpoint = os.environ.get("S3_ENDPOINT", "http://minio:9000")
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        if not os.environ.get(name):
            sys.exit(f"{name} is not set (LAKE_S3_* in dataplatform/.env)")
    config = Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5, "mode": "standard"})
    return boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1", config=config)


def sync_item(client, item: Item) -> str:
    from botocore.exceptions import ClientError

    try:
        head = client.head_object(Bucket=BUCKET, Key=item.key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
            raise
        head = None
    if is_current(head, item):
        return "skipped"
    if item.path.stat().st_size != item.size:
        raise ValueError(f"{item.path.name}: size on disk differs from the manifest")
    with item.path.open("rb") as body:
        client.put_object(
            Bucket=BUCKET,
            Key=item.key,
            Body=body,
            ContentType=item.content_type,
            Metadata={"sha256": item.sha256},
            ChecksumSHA256=checksum_b64(item.sha256),
        )
    return "uploaded"


def count_objects(client, prefix: str) -> int:
    paginator = client.get_paginator("list_objects_v2")
    return sum(page.get("KeyCount", 0) for page in paginator.paginate(Bucket=BUCKET, Prefix=prefix + "/"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()

    images = image_items(args.package_dir)
    prefix = key_prefix_of(images)
    items = images + sidecar_items(args.package_dir, prefix)
    client = make_client()

    results: Counter[str] = Counter()
    failures: list[str] = []
    lock = threading.Lock()

    def run(item: Item) -> None:
        try:
            outcome = sync_item(client, item)
            with lock:
                results[outcome] += 1
                if outcome == "uploaded":
                    results["uploaded_bytes"] += item.size
        except Exception as error:  # report every failure, then exit non-zero
            with lock:
                results["failed"] += 1
                failures.append(f"{item.key}: {error}")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(run, items))

    in_bucket = count_objects(client, prefix)
    summary = {
        "manifest_rows": len(images),
        "sidecar_files": len(items) - len(images),
        "uploaded": results["uploaded"],
        "skipped": results["skipped"],
        "failed": results["failed"],
        "image_objects_in_bucket": in_bucket,
        "uploaded_bytes": results["uploaded_bytes"],
    }
    print(json.dumps(summary))
    for line in failures[:20]:
        print("failed:", line, file=sys.stderr)
    if failures or in_bucket != len(images):
        print("upload incomplete: failures, or bucket count differs from the manifest", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
