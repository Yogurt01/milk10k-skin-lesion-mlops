"""Unit tests of the lake ingest's pure parts: the release reference file and the upload decisions.

No network, no MinIO, no Spark: boto3 is imported only inside the functions that talk to S3.
"""

import base64
import hashlib
import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

INGEST = Path(__file__).resolve().parents[1] / "ingest"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, INGEST / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


releases = load("releases")
upload = load("upload_images")


# ---------------------------------------------------------------- dataset_releases.csv


def test_committed_release_file_has_the_sample_row():
    release = releases.release_for("isic2018_task3_train")
    assert release.source_dataset == "ISIC 2018 Task 3 Training"
    assert release.release_timestamp == datetime(2018, 8, 14, tzinfo=UTC)
    assert "10.1038/sdata.2018.161" in release.source


def write_releases(path: Path, rows: list[str]) -> Path:
    path.write_text("dataset_id,source_dataset,release_timestamp,source\n" + "".join(r + "\n" for r in rows))
    return path


def test_unknown_dataset_is_refused(tmp_path):
    path = write_releases(tmp_path / "r.csv", ["a,A,2020-01-01T00:00:00Z,somewhere"])
    with pytest.raises(KeyError, match="no release row"):
        releases.release_for("b", path)


@pytest.mark.parametrize("value", ["2020-01-01T00:00:00", "2020-01-01T00:00:00+02:00", "2020-01-01"])
def test_release_timestamp_must_be_utc_with_z(tmp_path, value):
    path = write_releases(tmp_path / "r.csv", [f"a,A,{value},somewhere"])
    with pytest.raises(ValueError, match="UTC"):
        releases.load_releases(path)


def test_duplicate_and_empty_rows_are_refused(tmp_path):
    dup = write_releases(tmp_path / "d.csv", ["a,A,2020-01-01T00:00:00Z,x", "a,A,2021-01-01T00:00:00Z,y"])
    with pytest.raises(ValueError, match="duplicate"):
        releases.load_releases(dup)
    empty = write_releases(tmp_path / "e.csv", ["a,A,2020-01-01T00:00:00Z,"])
    with pytest.raises(ValueError, match="required"):
        releases.load_releases(empty)


def test_wrong_header_is_refused(tmp_path):
    path = tmp_path / "h.csv"
    path.write_text("dataset_id,release_timestamp\na,2020-01-01T00:00:00Z\n")
    with pytest.raises(ValueError, match="columns"):
        releases.load_releases(path)


# ---------------------------------------------------------------- upload decisions


def make_package(tmp_path: Path) -> Path:
    images = tmp_path / "images"
    images.mkdir()
    rows = []
    for n, body in ((1, b"aaa"), (2, b"bbbb")):
        name = f"ISIC_000000{n}.jpg"
        (images / name).write_bytes(body)
        rows.append(f"pkg/task/train/{name},{len(body)},{hashlib.sha256(body).hexdigest()}")
    (tmp_path / "manifest.csv").write_text("object_key,bytes,sha256\n" + "\n".join(rows) + "\n")
    (tmp_path / "manifest.meta.json").write_text("{}\n")
    (tmp_path / "isic_metadata_collection66.csv").write_text("isic_id\n")
    return tmp_path


def test_image_items_follow_the_manifest(tmp_path):
    items = upload.image_items(make_package(tmp_path))
    assert [i.key for i in items] == ["pkg/task/train/ISIC_0000001.jpg", "pkg/task/train/ISIC_0000002.jpg"]
    assert items[1].path == tmp_path / "images" / "ISIC_0000002.jpg"
    assert items[1].size == 4
    assert upload.key_prefix_of(items) == "pkg/task/train"


def test_sidecar_keys_sit_under_manifests(tmp_path):
    package = make_package(tmp_path)
    items = upload.sidecar_items(package, "pkg/task/train")
    assert [i.key for i in items] == [
        "_manifests/pkg/task/train/manifest.csv",
        "_manifests/pkg/task/train/manifest.meta.json",
        "_manifests/pkg/task/train/isic_metadata_collection66.csv",
    ]
    assert items[0].sha256 == hashlib.sha256((package / "manifest.csv").read_bytes()).hexdigest()


def test_mixed_key_prefixes_are_refused(tmp_path):
    item = upload.Item(tmp_path, "a/x.jpg", 1, "0" * 64, "image/jpeg")
    other = upload.Item(tmp_path, "b/y.jpg", 1, "0" * 64, "image/jpeg")
    with pytest.raises(ValueError, match="prefix"):
        upload.key_prefix_of([item, other])


def test_is_current_needs_same_size_and_sha256(tmp_path):
    item = upload.Item(tmp_path / "f", "k", 3, "ab" * 32, "image/jpeg")
    assert upload.is_current({"ContentLength": 3, "Metadata": {"sha256": "ab" * 32}}, item)
    assert not upload.is_current(None, item)  # missing object
    assert not upload.is_current({"ContentLength": 4, "Metadata": {"sha256": "ab" * 32}}, item)
    assert not upload.is_current({"ContentLength": 3, "Metadata": {"sha256": "cd" * 32}}, item)
    assert not upload.is_current({"ContentLength": 3}, item)  # uploaded without the metadata


def test_checksum_header_is_base64_of_the_raw_digest():
    digest = hashlib.sha256(b"abc").digest()
    assert upload.checksum_b64(digest.hex()) == base64.b64encode(digest).decode()
