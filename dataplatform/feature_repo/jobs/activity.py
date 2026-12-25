"""Records of stream.lesion-activity -> the push DataFrame of the stream feature view (no Kafka, no Feast here).

Kafka values use the Confluent wire format (magic byte 0, 4-byte schema id, Avro body). The writer schema is fetched
once per id from the registry's Confluent-compatible API (Apicurio, docs/stream-design.md §6) and decoded with
fastavro. Shared by the freshen consumer, the latency check and verify.py; tested on the host with fixture bytes.
"""

from __future__ import annotations

import io
import json
import os
import struct
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

import fastavro
import pandas as pd

REGISTRY_URL = os.environ.get("REGISTRY_URL", "http://schema-registry:8080/apis/ccompat/v7")
TOPIC = "stream.lesion-activity"
# Columns of lake.stream.lesion_activity (jobs/push_table.py), in table order.
COLUMNS = [
    "lesion_id", "window_start", "window_end", "n_examinations", "n_first_examinations", "n_reexaminations",
    "max_diameter_mm", "any_bleeding", "event_timestamp", "ingested_at", "ingest_run_id", "record_hash",
]  # fmt: skip
TIMESTAMPS = ["window_start", "window_end", "event_timestamp", "ingested_at"]
COUNTS = ["n_examinations", "n_first_examinations", "n_reexaminations"]


def fetch_schema(registry_url: str, schema_id: int) -> dict:
    with urllib.request.urlopen(f"{registry_url.rstrip('/')}/schemas/ids/{schema_id}", timeout=10) as response:
        return json.loads(json.load(response)["schema"])


class Decoder:
    def __init__(self, fetch: Callable[[int], dict] | None = None):
        self.fetch = fetch or (lambda schema_id: fetch_schema(REGISTRY_URL, schema_id))
        self.schemas: dict[int, object] = {}

    def decode(self, raw: bytes) -> dict:
        if raw is None or len(raw) < 5 or raw[0] != 0:
            raise ValueError("not a Confluent wire-format Avro value")
        schema_id = struct.unpack(">I", raw[1:5])[0]
        if schema_id not in self.schemas:
            self.schemas[schema_id] = fastavro.parse_schema(self.fetch(schema_id))
        return fastavro.schemaless_reader(io.BytesIO(raw[5:]), self.schemas[schema_id])


def utc(value) -> pd.Timestamp:
    """Flink's TIMESTAMP(3) is UTC (session time zone); fastavro gives aware or naive datetimes by logical type."""
    ts = pd.Timestamp(value)
    return ts.tz_localize(UTC) if ts.tzinfo is None else ts.tz_convert(UTC)


def push_frame(records: Iterable[dict], ingested_at: datetime) -> pd.DataFrame:
    """One row per window, the table's columns and types; ingested_at = the consumer's write time (UTC)."""
    rows = []
    for record in records:
        row = {name: record.get(name) for name in COLUMNS}
        row["ingested_at"] = ingested_at
        rows.append(row)
    frame = pd.DataFrame(rows, columns=COLUMNS)
    for name in TIMESTAMPS:
        frame[name] = pd.to_datetime([utc(v) for v in frame[name]], utc=True)
    for name in COUNTS:
        frame[name] = frame[name].astype("int64")
    frame["max_diameter_mm"] = frame["max_diameter_mm"].astype("float64")
    frame["any_bleeding"] = frame["any_bleeding"].astype("bool")
    return frame


def latest_per_lesion(frame: pd.DataFrame) -> pd.DataFrame:
    """The window with the latest event_timestamp per lesion (what the online store keeps)."""
    return frame.sort_values(["lesion_id", "event_timestamp"]).groupby("lesion_id", as_index=False).tail(1)


def now_utc() -> datetime:
    return datetime.now(UTC)


def online_scope(latest: pd.DataFrame, since: datetime) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split latest-per-lesion windows into (comparable, skipped) for the online check.

    The online store (Valkey, no persistence) only holds windows pushed since it started; a materialise restores the
    gold views, not lesion_activity. A window appended to the topic at or after `since` (the store's start) was pushed
    after it, so the online value must equal it; a lesion whose latest window is older may legitimately be missing
    online. `latest` needs the column `appended_at` (the Kafka message time, UTC).
    """
    inside = latest["appended_at"] >= pd.Timestamp(since)
    return latest[inside], latest[~inside]
