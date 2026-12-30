#!/usr/bin/env python3
"""Download the ISIC 2018 Task 3 training package and build a manifest of its images.

Resumable and idempotent. Everything is written under DP_DATA_DIR (outside the repository):

    <DP_DATA_DIR>/isic2018_task3_train/ISIC2018_Task3_Training_Input.zip    the package (resumed with HTTP Range)
    <DP_DATA_DIR>/isic2018_task3_train/images/ISIC_<n>.jpg                   extracted images
    <DP_DATA_DIR>/isic2018_task3_train/manifest.csv                          one row per image
    <DP_DATA_DIR>/isic2018_task3_train/manifest.meta.json                    package URL, sha256, metadata source
    <DP_DATA_DIR>/isic2018_task3_train/isic_metadata_collection66.csv        per-image licence and attribution

A re-run skips the download when the zip already has the right size and sha256, skips every image whose sha256
already matches the zip member, and rewrites the manifest (same input, same output).

DP_DATA_DIR comes from the environment, or from dataplatform/.env (read from the folder above this script).
Per-image licence, attribution and lesion id come from the ISIC Archive API through isic-cli (an isolated tool, see
dataplatform/README.md). Where the archive returns no licence for an image, the dataset-level licence of the
challenge page is used and licence_level is "dataset".

Usage: python3 dataplatform/ingest/fetch_isic_sample.py [--skip-download]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

PACKAGE_URL = "https://isic-archive.s3.amazonaws.com/challenges/2018/ISIC2018_Task3_Training_Input.zip"
PACKAGE_PAGE = "https://challenge.isic-archive.com/data/"
SOURCE_DATASET = "ISIC 2018 Task 3 Training"
ISIC_COLLECTION_ID = 66  # "Challenge 2018: Task 3: Training" in the ISIC Archive
DATASET_LICENCE = "CC-BY-NC"  # the challenge page, section 2018 (dataset level)
DATASET_ATTRIBUTION = "see dataplatform/docs/isic2018-citation.md"
SUBDIR = "isic2018_task3_train"
KEY_PREFIX = "isic2018/task3/train"
IMAGE_NAME = re.compile(r"^ISIC_\d{7}\.jpg$")
CHUNK = 1024 * 1024
MANIFEST_COLUMNS = [
    "object_key",
    "bytes",
    "sha256",
    "source_dataset",
    "source_package_url",
    "licence",
    "licence_level",
    "attribution",
    "isic_id",
    "patient_id",
    "lesion_id",
]


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines (comments and blank lines ignored, optional quotes stripped)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def data_dir(env_file: Path) -> Path:
    value = os.environ.get("DP_DATA_DIR") or read_env_file(env_file).get("DP_DATA_DIR", "")
    if not value:
        sys.exit("DP_DATA_DIR is not set: put it in dataplatform/.env (see .env.example) or the environment")
    path = Path(value).expanduser().resolve()
    repo_root = Path(__file__).resolve().parents[2]
    if path == repo_root or repo_root in path.parents:
        sys.exit("DP_DATA_DIR must be outside the repository: data are never committed")
    return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def remote_size(url: str) -> int:
    request = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(request, timeout=60) as response:
        return int(response.headers["Content-Length"])


def download(url: str, target: Path, expected_size: int) -> None:
    """Fetch url into target, resuming a partial file (target + .part) with an HTTP Range request."""
    part = target.with_name(target.name + ".part")
    while True:
        have = part.stat().st_size if part.exists() else 0
        if have == expected_size:
            break
        if have > expected_size:
            part.unlink()
            have = 0
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        with urllib.request.urlopen(request, timeout=60) as response:
            if have and response.status != 206:
                part.unlink()  # the server ignored Range: start again
                continue
            with part.open("ab") as out:
                while chunk := response.read(CHUNK):
                    out.write(chunk)
                    print(f"\r  {part.stat().st_size / 1e9:6.2f} / {expected_size / 1e9:.2f} GB", end="", flush=True)
    print()
    part.replace(target)


def ensure_package(zip_path: Path, meta_path: Path, skip_download: bool) -> str:
    """Make sure the zip is complete and return its sha256 (recomputed only when needed)."""
    meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
    if skip_download:
        if not zip_path.is_file():
            sys.exit(f"--skip-download given but {zip_path.name} is missing")
        size = zip_path.stat().st_size
    else:
        size = remote_size(PACKAGE_URL)
    if zip_path.is_file() and zip_path.stat().st_size == size and meta.get("package_sha256"):
        print(f"package present ({size} bytes), sha256 recorded: skipped")
        return meta["package_sha256"]
    if not (zip_path.is_file() and zip_path.stat().st_size == size):
        print(f"downloading {PACKAGE_URL}")
        download(PACKAGE_URL, zip_path, size)
    print("computing the package sha256")
    return sha256_file(zip_path)


ISIC_CLI_SOURCE = f"isic-cli metadata download --collections {ISIC_COLLECTION_ID}"
API_SOURCE = f"ISIC API images/search, collection {ISIC_COLLECTION_ID} (isic_api.py; isic-cli could not run)"


def api_marker(metadata_csv: Path) -> Path:
    return metadata_csv.with_name(metadata_csv.name + ".source")


def metadata_source(metadata_csv: Path) -> str:
    """How the metadata CSV on disk was made: isic-cli (the pin), or the public API when isic-cli could not run."""
    return API_SOURCE if api_marker(metadata_csv).is_file() else ISIC_CLI_SOURCE


def load_licence_metadata(metadata_csv: Path) -> dict[str, dict[str, str]]:
    """Per-image rows of isic-cli's metadata CSV, keyed by isic_id. When the file is missing, isic-cli downloads it;
    if isic-cli is not installed or refuses to run (12.8.0 now asks for an upgrade, and 13.0.0 cannot be installed
    from PyPI), the same rows come from the public API in the same layout (isic_api.py), and a marker file records
    that for manifest.meta.json."""
    if not metadata_csv.is_file():
        isic = shutil.which("isic")
        done = False
        if isic:
            done = subprocess.run(
                [isic, "metadata", "download", "--collections", str(ISIC_COLLECTION_ID), "--outfile",
                 str(metadata_csv)],
                check=False,
            ).returncode == 0 and metadata_csv.is_file()  # fmt: skip
        if not done:
            print("isic-cli could not download the metadata: reading the same list from the ISIC API")
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import isic_api

            isic_api.fetch_collections([ISIC_COLLECTION_ID], {ISIC_COLLECTION_ID: metadata_csv}, workers=1)
            api_marker(metadata_csv).write_text(API_SOURCE + "\n")
    with metadata_csv.open(newline="", encoding="utf-8") as handle:
        return {row["isic_id"]: row for row in csv.DictReader(handle)}


def extract_images(zip_path: Path, images_dir: Path) -> dict[str, tuple[int, str]]:
    """Extract the JPEG members and return {file name: (bytes, sha256)}; files that already match are kept."""
    images_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, tuple[int, str]] = {}
    written = skipped = 0
    with zipfile.ZipFile(zip_path) as archive:
        for info in sorted(archive.infolist(), key=lambda i: i.filename):
            name = Path(info.filename).name  # basename only: a member can never leave images_dir
            if info.is_dir() or not IMAGE_NAME.match(name):
                continue
            target = images_dir / name
            digest = hashlib.sha256()
            with archive.open(info) as member:
                while chunk := member.read(CHUNK):
                    digest.update(chunk)
            sha = digest.hexdigest()
            if target.is_file() and target.stat().st_size == info.file_size and sha256_file(target) == sha:
                skipped += 1
            else:
                tmp = target.with_name(target.name + ".tmp")
                with archive.open(info) as member, tmp.open("wb") as out:
                    shutil.copyfileobj(member, out, CHUNK)
                tmp.replace(target)
                written += 1
            result[name] = (info.file_size, sha)
    print(f"images: {written} written, {skipped} already matching")
    return result


def build_rows(images: dict[str, tuple[int, str]], metadata: dict[str, dict[str, str]]) -> list[dict[str, str | int]]:
    rows: list[dict[str, str | int]] = []
    for name in sorted(images):
        size, sha = images[name]
        isic_id = name.removesuffix(".jpg")
        meta = metadata.get(isic_id, {})
        per_image = bool(meta.get("copyright_license"))
        rows.append(
            {
                "object_key": f"{KEY_PREFIX}/{name}",
                "bytes": size,
                "sha256": sha,
                "source_dataset": SOURCE_DATASET,
                "source_package_url": PACKAGE_URL,
                "licence": meta["copyright_license"] if per_image else DATASET_LICENCE,
                "licence_level": "image" if per_image else "dataset",
                "attribution": meta.get("attribution") or DATASET_ATTRIBUTION,
                "isic_id": isic_id,
                "patient_id": meta.get("patient_id", ""),
                "lesion_id": meta.get("lesion_id", ""),
            }
        )
    return rows


def write_manifest(path: Path, rows: list[dict[str, str | int]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--skip-download", action="store_true", help="use the zip already on disk, no network for it")
    args = parser.parse_args()

    env_file = Path(__file__).resolve().parents[1] / ".env"
    base = data_dir(env_file) / SUBDIR
    base.mkdir(parents=True, exist_ok=True)
    zip_path = base / PACKAGE_URL.rsplit("/", 1)[1]
    meta_path = base / "manifest.meta.json"
    metadata_csv = base / f"isic_metadata_collection{ISIC_COLLECTION_ID}.csv"

    package_sha = ensure_package(zip_path, meta_path, args.skip_download)
    metadata = load_licence_metadata(metadata_csv)
    images = extract_images(zip_path, base / "images")
    rows = build_rows(images, metadata)
    write_manifest(base / "manifest.csv", rows)

    files_on_disk = sum(1 for p in (base / "images").iterdir() if IMAGE_NAME.match(p.name))
    meta_path.write_text(
        json.dumps(
            {
                "source_dataset": SOURCE_DATASET,
                "package_url": PACKAGE_URL,
                "package_page": PACKAGE_PAGE,
                "package_bytes": zip_path.stat().st_size,
                "package_sha256": package_sha,
                "metadata_source": metadata_source(metadata_csv),
                "metadata_sha256": sha256_file(metadata_csv),
                "dataset_licence": DATASET_LICENCE,
                "images": len(rows),
                "retrieved": datetime.now(UTC).strftime("%Y-%m-%d"),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    total = sum(int(r["bytes"]) for r in rows)
    print(f"manifest rows {len(rows)}, image files on disk {files_on_disk}, image bytes {total}")
    if len(rows) != files_on_disk:
        sys.exit("manifest rows and image files differ")


if __name__ == "__main__":
    main()
