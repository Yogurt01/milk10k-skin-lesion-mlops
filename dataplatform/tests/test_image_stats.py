"""Unit tests of the image statistics (pure numpy/Pillow functions; no Spark, no MinIO)."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spark" / "jobs"))

import image_stats  # noqa: E402


def encode(array: np.ndarray, quality: int = 95) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(array.astype(np.uint8)).save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def test_flat_grey_image():
    stats = image_stats.compute_stats(encode(np.full((450, 600, 3), 128)))
    assert (stats["width"], stats["height"], stats["aspect_ratio"]) == (600, 450, pytest.approx(4 / 3))
    assert stats["luminance_mean"] == pytest.approx(128, abs=1)
    assert stats["luminance_std"] < 1 and stats["sharpness"] < 1
    assert stats["saturation_mean"] < 2 and stats["dark_border_ratio"] == 0


def test_dark_frame_and_sharp_texture_are_measured():
    frame = np.full((450, 600, 3), 200)
    frame[:20], frame[-20:], frame[:, :20], frame[:, -20:] = 0, 0, 0, 0
    assert image_stats.compute_stats(encode(frame))["dark_border_ratio"] > 0.9
    checker = (np.indices((450, 600)).sum(axis=0) % 2 * 255)[..., None].repeat(3, axis=2)
    assert image_stats.compute_stats(encode(checker))["sharpness"] > 1000


def test_large_images_are_decoded_smaller_but_keep_their_size():
    stats = image_stats.compute_stats(encode(np.random.default_rng(0).integers(0, 255, (3000, 4000, 3))))
    assert (stats["width"], stats["height"]) == (4000, 3000)
    assert max(stats["decoded_width"], stats["decoded_height"]) <= image_stats.MAX_SIDE


def test_dhash_is_stable_under_recompression_and_differs_between_images():
    rng = np.random.default_rng(1)
    base = np.kron(rng.integers(0, 255, (9, 12, 3)), np.ones((50, 50, 1)))
    other = np.kron(rng.integers(0, 255, (9, 12, 3)), np.ones((50, 50, 1)))
    h1 = image_stats.compute_stats(encode(base, 95))["dhash"]
    h2 = image_stats.compute_stats(encode(base, 70))["dhash"]
    h3 = image_stats.compute_stats(encode(other, 95))["dhash"]
    assert len(h1) == 16
    assert bin(int(h1, 16) ^ int(h2, 16)).count("1") <= 4
    assert bin(int(h1, 16) ^ int(h3, 16)).count("1") > 10


def test_columns_match_the_declared_schema():
    stats = image_stats.compute_stats(encode(np.full((50, 60, 3), 90)))
    assert list(stats) == [name for name, _ in image_stats.STATS_COLUMNS]


def test_a_scan_above_the_default_pillow_limit_is_read_and_greyscale_keeps_its_values():
    from PIL import Image

    assert Image.MAX_IMAGE_PIXELS == image_stats.MAX_PIXELS > 301_989_888
    grey = np.random.default_rng(1).integers(0, 255, (1500, 2000)).astype(np.uint8)
    out = io.BytesIO()
    Image.fromarray(grey, "L").save(out, "PNG")
    as_grey = image_stats.compute_stats(out.getvalue())
    out = io.BytesIO()
    Image.fromarray(np.stack([grey] * 3, axis=-1), "RGB").save(out, "PNG")
    as_rgb = image_stats.compute_stats(out.getvalue())
    assert as_grey == as_rgb


def test_reduced_dhash_decodes_a_jpeg_at_an_eighth_and_keeps_other_formats_on_the_stats_path():
    rng = np.random.default_rng(2)
    smooth = np.clip(np.cumsum(rng.integers(-3, 4, (900, 1200, 3)), axis=1) + 128, 0, 255)
    jpeg = encode(smooth, 95)
    fast = image_stats.reduced_dhash(jpeg)
    assert (fast["width"], fast["height"]) == (1200, 900)
    assert (fast["decoded_width"], fast["decoded_height"]) == (150, 113)  # DCT scale 1/8, rounded up
    old = image_stats.compute_stats(jpeg)["dhash"]
    assert bin(int(fast["dhash"], 16) ^ int(old, 16)).count("1") <= 8
    out = io.BytesIO()
    Image.fromarray(smooth.astype(np.uint8), "RGB").save(out, "PNG")
    assert image_stats.reduced_dhash(out.getvalue())["dhash"] == image_stats.compute_stats(out.getvalue())["dhash"]


@pytest.mark.parametrize(("size", "decoded"), [((131, 131), (66, 66)), ((200, 150), (100, 75)), ((100, 90), (100, 90))])
def test_reduced_dhash_keeps_the_minimum_side_on_small_jpegs(size, decoded):
    """Small tiles (isic2024 is about 130 px) are not reduced below MIN_DECODE_SIDE on their shorter side."""
    rng = np.random.default_rng(3)
    jpeg = encode(rng.integers(0, 256, (size[1], size[0], 3)), 90)
    fast = image_stats.reduced_dhash(jpeg)
    assert (fast["decoded_width"], fast["decoded_height"]) == decoded
    assert min(decoded) >= min(image_stats.MIN_DECODE_SIDE, *size)
