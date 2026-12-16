"""Unit tests of the sample download script's pure parts (no network, no real data)."""

import importlib.util
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ingest" / "fetch_isic_sample.py"
spec = importlib.util.spec_from_file_location("fetch_isic_sample", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def make_zip(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Pkg/ISIC_0000001.jpg", b"aaa")
        z.writestr("Pkg/ISIC_0000002.jpg", b"bbbb")
        z.writestr("Pkg/ATTRIBUTION.txt", b"text")
        z.writestr("../../escape/ISIC_0000003.jpg", b"c")  # path traversal: only the basename is used


def test_read_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\n\nDP_DATA_DIR='/some/dir'\nOTHER=1\n")
    assert mod.read_env_file(env) == {"DP_DATA_DIR": "/some/dir", "OTHER": "1"}
    assert mod.read_env_file(tmp_path / "missing") == {}


def test_data_dir_must_be_outside_repo(monkeypatch):
    monkeypatch.setenv("DP_DATA_DIR", str(SCRIPT.parent))
    with pytest.raises(SystemExit):
        mod.data_dir(Path("unused"))
    monkeypatch.delenv("DP_DATA_DIR")
    with pytest.raises(SystemExit):
        mod.data_dir(Path("does-not-exist"))


def test_extract_is_idempotent_and_ignores_non_images(tmp_path):
    zip_path = tmp_path / "p.zip"
    make_zip(zip_path)
    images = tmp_path / "images"
    first = mod.extract_images(zip_path, images)
    assert sorted(first) == ["ISIC_0000001.jpg", "ISIC_0000002.jpg", "ISIC_0000003.jpg"]
    assert sorted(p.name for p in images.iterdir()) == sorted(first)
    assert not (tmp_path.parent / "escape").exists()
    before = {p.name: p.stat().st_mtime_ns for p in images.iterdir()}
    second = mod.extract_images(zip_path, images)
    assert second == first
    assert {p.name: p.stat().st_mtime_ns for p in images.iterdir()} == before  # nothing rewritten


def test_extract_repairs_a_corrupted_file(tmp_path):
    zip_path = tmp_path / "p.zip"
    make_zip(zip_path)
    images = tmp_path / "images"
    mod.extract_images(zip_path, images)
    (images / "ISIC_0000001.jpg").write_bytes(b"zzz")
    mod.extract_images(zip_path, images)
    assert (images / "ISIC_0000001.jpg").read_bytes() == b"aaa"


def test_manifest_columns_and_licence_level(tmp_path):
    images = {"ISIC_0000001.jpg": (3, "a" * 64), "ISIC_0000002.jpg": (4, "b" * 64)}
    metadata = {
        "ISIC_0000001.jpg".removesuffix(".jpg"): {
            "copyright_license": "CC-BY-NC",
            "attribution": "X",
            "lesion_id": "L1",
        }
    }
    rows = mod.build_rows(images, metadata)
    assert list(rows[0]) == mod.MANIFEST_COLUMNS
    assert (rows[0]["licence"], rows[0]["licence_level"], rows[0]["attribution"], rows[0]["lesion_id"]) == (
        "CC-BY-NC",
        "image",
        "X",
        "L1",
    )
    assert (rows[1]["licence"], rows[1]["licence_level"], rows[1]["lesion_id"], rows[1]["patient_id"]) == (
        mod.DATASET_LICENCE,
        "dataset",
        "",
        "",
    )
    out = tmp_path / "manifest.csv"
    mod.write_manifest(out, rows)
    assert out.read_text().splitlines()[0] == ",".join(mod.MANIFEST_COLUMNS)
