"""Content hash of a training set (docs/extensions-design.md §3.3): sha256 over a canonical serialisation.

Header: the format version, then `name:type` of every column in output order. Rows sorted by (isic_id,
event_timestamp). Values by declared type: doubles as float.hex() (exact), integers in decimal, booleans 0/1,
strings as UTF-8, timestamps as microseconds since the epoch in UTC, null as \\N. Fields are separated by \\x1f, rows
by \\x1e; ties in the sort keys are ordered by the encoded row. Same rows and columns give the same hash on any
machine and in any partitioning; any changed value, row, column, column order or type changes it. No Spark here.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

import pandas as pd

VERSION = "ts-hash-v1"
SORT_KEYS = ("isic_id", "event_timestamp")
FIELD, ROW, NULL = b"\x1f", b"\x1e", b"\\N"
TYPES = ("string", "int", "double", "bool", "timestamp")


def is_null(value) -> bool:
    if value is None or value is pd.NaT:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):  # arrays and the like are not nulls
        return False


def encode(value, kind: str) -> bytes:
    if is_null(value):
        return NULL
    if kind == "double":
        number = float(value)
        if math.isnan(number):
            return NULL
        return number.hex().encode()
    if kind == "int":
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"not an integer: {value!r}")
        return str(int(value)).encode()
    if kind == "bool":
        return b"1" if bool(value) else b"0"
    if kind == "timestamp":
        ts = pd.Timestamp(value)
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
        return str(ts.value // 1000).encode()  # ns -> µs
    if kind == "string":
        return str(value).encode("utf-8")
    raise ValueError(f"unknown column type {kind!r}")


def header(columns: Sequence[tuple[str, str]]) -> bytes:
    for name, kind in columns:
        if kind not in TYPES:
            raise ValueError(f"column {name}: unknown type {kind!r}")
    return FIELD.join([VERSION.encode(), *(f"{name}:{kind}".encode() for name, kind in columns)]) + ROW


def rows(frame: pd.DataFrame, columns: Sequence[tuple[str, str]]) -> list[bytes]:
    """Encoded rows in canonical order: (isic_id, event_timestamp), ties broken by the encoded row itself."""
    names = [name for name, _ in columns]
    missing = [n for n in [*names, *SORT_KEYS] if n not in frame.columns]
    if missing:
        raise ValueError(f"columns not in the frame: {missing}")
    kinds = [kind for _, kind in columns]
    keyed = []
    for key, ts, values in zip(
        frame["isic_id"], frame["event_timestamp"], frame[names].itertuples(index=False, name=None), strict=True
    ):
        line = FIELD.join(encode(v, k) for v, k in zip(values, kinds, strict=True)) + ROW
        keyed.append((encode(key, "string"), int(encode(ts, "timestamp")), line))
    keyed.sort()
    return [line for _, _, line in keyed]


def content_hash(frame: pd.DataFrame, columns: Sequence[tuple[str, str]]) -> str:
    digest = hashlib.sha256(header(columns))
    for line in rows(frame, columns):
        digest.update(line)
    return digest.hexdigest()
