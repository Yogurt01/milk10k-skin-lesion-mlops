"""Drift exporter: the latest window of serving.prediction-drift as Prometheus gauges on :9464 (design §2.5).

Consumer group drift-exporter; at start it reads from the latest offset (--from-earliest for the replay variant),
then every new window. Only a window that ends later than the one shown replaces it, so a replayed or duplicated
row never moves the view back. Nothing about the window is exported before the first one arrives, and a NULL psi
(fewer than 100 events) exports no psi sample at all, so Prometheus marks the series stale and the dashboard shows
a gap (a plain Gauge would export 0 from the start). Runs in the Feast image, which has both packages
(prometheus-client, confluent-kafka).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from prometheus_client import CollectorRegistry, Counter, Gauge, start_http_server
from prometheus_client.core import GaugeMetricFamily

CLASSES = ("AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC")


class LatestWindow:
    """Collector for the unlabelled values of the window shown: no sample before the first window, none for a
    NULL psi."""

    METRICS = (
        ("prediction_window_events", "Predictions in the latest window.", "events"),
        ("prediction_window_psi", "PSI of the latest window against the reference (no sample below 100 events).",
         "psi"),
        ("prediction_window_mean_p_malignant", "Mean P(malignant) in the latest window.", "mean_p_malignant"),
        ("prediction_window_end_timestamp_seconds", "End of the latest window (Unix time).", "window_end"),
    )  # fmt: skip

    def __init__(self) -> None:
        self.values: dict[str, float] = {}

    def collect(self):
        for name, help_text, key in self.METRICS:
            if key in self.values:
                family = GaugeMetricFamily(name, help_text)
                family.add_metric([], self.values[key])
                yield family

    def describe(self):
        return []  # values are unknown until a window arrives; avoids a collect() at registration


class DriftGauges:
    def __init__(self, registry: CollectorRegistry, reference: dict[str, float]):
        self.share = Gauge("prediction_window_share", "Share of each predicted class in the latest window.", ["class"],
                           registry=registry)  # fmt: skip
        ref = Gauge("prediction_reference_share", "Reference share of each class (out-of-fold predictions).",
                    ["class"], registry=registry)  # fmt: skip
        for name, value in reference.items():
            ref.labels(name).set(value)
        self.latest = LatestWindow()
        registry.register(self.latest)
        self.windows = Counter("prediction_windows_consumed_total", "Window rows read from the topic.",
                               registry=registry)  # fmt: skip
        self.shown_end: float | None = None

    def update(self, row: dict) -> bool:
        """Show `row` if it ends later than the window shown; True when it was shown."""
        self.windows.inc()
        end = window_end_seconds(row["window_end"])
        if self.shown_end is not None and end <= self.shown_end:
            return False
        self.shown_end = end
        values = {"window_end": end, "events": float(row["events"]), "mean_p_malignant": float(row["mean_p_malignant"])}
        if row.get("psi") is not None:
            values["psi"] = float(row["psi"])
        self.latest.values = values
        for name in CLASSES:
            self.share.labels(name).set(row[f"share_{name}"])
        return True


def window_end_seconds(text: str) -> float:
    """Flink's ISO-8601 TIMESTAMP(3) text ('2026-12-25T10:05:00' or with .SSS), UTC -> Unix seconds."""
    return datetime.fromisoformat(text.replace("Z", "")).replace(tzinfo=UTC).timestamp()


def read_reference(path: Path) -> dict[str, float]:
    lines = [line for line in path.read_text().splitlines() if not line.startswith("#")]
    return {row["class"]: float(row["share"]) for row in csv.DictReader(lines)}


def main(argv: list[str] | None = None) -> int:
    from confluent_kafka import Consumer

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bootstrap", default=os.environ.get("KAFKA_BOOTSTRAP", "kafka:19092"))
    parser.add_argument("--topic", default="serving.prediction-drift")
    parser.add_argument("--port", type=int, default=9464)
    parser.add_argument("--reference", type=Path, default=Path("/opt/dataplatform/reference/prediction_reference.csv"))
    parser.add_argument("--from-earliest", action="store_true")
    args = parser.parse_args(argv)
    registry = CollectorRegistry()
    gauges = DriftGauges(registry, read_reference(args.reference))
    start_http_server(args.port, registry=registry)
    consumer = Consumer({
        "bootstrap.servers": args.bootstrap, "group.id": "drift-exporter", "enable.auto.commit": True,
        "auto.offset.reset": "earliest" if args.from_earliest else "latest",
    })  # fmt: skip
    consumer.subscribe([args.topic])
    print(f"drift exporter on :{args.port}, {args.topic} ({'earliest' if args.from_earliest else 'latest'})",
          flush=True)  # fmt: skip
    try:
        while True:
            message = consumer.poll(1.0)
            if message is None or message.error() or message.value() is None:
                continue
            row = json.loads(message.value())
            if gauges.update(row):
                print(f"window end {row['window_end']}: {row['events']} events, psi {row.get('psi')}", flush=True)
    finally:
        consumer.close()


if __name__ == "__main__":
    sys.exit(main())
