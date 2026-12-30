"""Small pure rules shared by the multi-source jobs and tested on the host."""

from __future__ import annotations

MODALITIES = ("dermoscopic", "clinical", "tbp_tile", "rcm", "unknown")


def modality(image_type: str | None) -> str:
    """ISIC image_type -> shared modality (docs/multi-source-design.md, section 1)."""
    value = (image_type or "").strip()
    if value == "dermoscopic":
        return "dermoscopic"
    if value.startswith("clinical"):
        return "clinical"
    if value.startswith("TBP tile"):
        return "tbp_tile"
    if value.startswith("RCM"):
        return "rcm"
    return "unknown"


def image_key(dataset: str, source_id: str) -> str:
    return f"{dataset}:{source_id}"


def hamming(a: str, b: str) -> int:
    """Bits that differ between two 64-bit hashes written as 16 hex digits."""
    return (int(a, 16) ^ int(b, 16)).bit_count()


def bands(dhash: str, count: int = 4) -> list[str]:
    """Split a 16-hex-digit hash into `count` bands. Two hashes within count - 1 bits of each other share at least
    one band (pigeonhole), so comparing only images that share a band finds every pair below that distance."""
    width = len(dhash) // count
    return [f"{i}:{dhash[i * width : (i + 1) * width]}" for i in range(count)]
