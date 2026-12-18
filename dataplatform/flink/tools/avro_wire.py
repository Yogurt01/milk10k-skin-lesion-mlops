"""Confluent wire format (magic byte 0, 4-byte schema id, Avro body) decoded with fastavro and the registry.

Used by the tools and the replay test to read topics independently of Flink's Avro format: the writer schema is
fetched from the registry's Confluent-compatible API by the id in each record (docs/stream-design.md, section 6).
"""

from __future__ import annotations

import io
import json
import os
import struct
import urllib.request

import fastavro

REGISTRY_URL = os.environ.get("REGISTRY_URL", "http://schema-registry:8080/apis/ccompat/v7")


class Decoder:
    def __init__(self, registry_url: str = REGISTRY_URL):
        self.registry_url = registry_url.rstrip("/")
        self.schemas: dict[int, object] = {}

    def schema(self, schema_id: int):
        if schema_id not in self.schemas:
            with urllib.request.urlopen(f"{self.registry_url}/schemas/ids/{schema_id}", timeout=10) as response:
                body = json.load(response)
            self.schemas[schema_id] = fastavro.parse_schema(json.loads(body["schema"]))
        return self.schemas[schema_id]

    def decode(self, raw: bytes | None) -> tuple[int | None, object]:
        """(schema id, record); (None, None) for a tombstone; (None, text) for a non-Avro payload."""
        if raw is None:
            return None, None
        if len(raw) < 5 or raw[0] != 0:
            return None, raw.decode("utf-8", "replace")
        schema_id = struct.unpack(">I", raw[1:5])[0]
        return schema_id, fastavro.schemaless_reader(io.BytesIO(raw[5:]), self.schema(schema_id))
