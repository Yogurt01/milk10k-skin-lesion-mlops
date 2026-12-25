"""Prediction events for the data platform's drift view (`PREDICTION_EVENTS`, off by default).

With the flag on, `create_app` builds one `EventPublisher`; `/predict` calls `publish()` after the response is built.
The Kafka client (`confluent-kafka`, the optional extra `events`) is imported in the constructor only, so with the
flag off nothing here runs and nothing new is imported.

A request never waits for Kafka and never fails because of it: `produce()` only appends to librdkafka's local queue
(bounded: 10,000 events), a daemon thread runs the delivery callbacks, and any error is counted in
`milk10k_prediction_events_dropped_total{reason}` and logged at most once a minute. Shutdown flushes for at most 2 s.

An event holds the prediction only: no image bytes or hashes, no metadata values (only the names of the fields that
were missing), no client address, headers, request or trace ids. Schema: dataplatform/docs/extensions-design.md §2.3.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from prometheus_client import CollectorRegistry, Counter

SCHEMA_VERSION = 1
DROP_REASONS = ("queue_full", "error", "delivery")
PRODUCER_CONFIG = {
    "queue.buffering.max.messages": 10000,
    "linger.ms": 200,
    "message.timeout.ms": 30000,
    "acks": 1,
    "enable.idempotence": False,
}
FLUSH_SECONDS = 2.0
LOG_EVERY_SECONDS = 60.0

logger = logging.getLogger(__name__)


def event_body(response: Any, now: datetime | None = None) -> dict:
    """The event for one prediction response (`PredictionResponse` or anything with its fields)."""
    when = (now or datetime.now(UTC)).astimezone(UTC)
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": str(uuid.uuid4()),
        "event_time": when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "model": response.model,
        "model_version": response.model_version,
        "diagnosis": response.diagnosis,
        "p_malignant": float(response.p_malignant),
        "probabilities": {k: float(v) for k, v in response.probabilities.items()},
        "clinical_image_used": bool(response.clinical_image_used),
        "metadata_missing": list(response.metadata_missing),
    }


class EventPublisher:
    """Kafka producer for prediction events; `producer_factory` lets tests pass a fake producer."""

    def __init__(
        self,
        bootstrap: str,
        topic: str,
        registry: CollectorRegistry,
        producer_factory: Callable[[dict], Any] | None = None,
    ):
        if producer_factory is None:
            from confluent_kafka import Producer  # the optional extra `events`; only imported with the flag on

            producer_factory = Producer
        self.topic = topic
        self.sent = Counter("milk10k_prediction_events_sent_total", "Prediction events delivered to Kafka.",
                            registry=registry)  # fmt: skip
        self.dropped = Counter(
            "milk10k_prediction_events_dropped_total",
            "Prediction events not delivered (queue_full, error, delivery).",
            ["reason"],
            registry=registry,
        )
        for reason in DROP_REASONS:
            self.dropped.labels(reason)
        self._last_log = 0.0
        self._log_lock = threading.Lock()
        self._producer = producer_factory({"bootstrap.servers": bootstrap, **PRODUCER_CONFIG})
        self._stop = threading.Event()
        self._poller = threading.Thread(target=self._poll, name="prediction-events", daemon=True)
        self._poller.start()

    def _warn(self, message: str) -> None:
        with self._log_lock:
            now = time.monotonic()
            if now - self._last_log < LOG_EVERY_SECONDS:
                return
            self._last_log = now
        logger.warning("prediction events: %s", message)

    def _delivered(self, err, _msg) -> None:
        if err is None:
            self.sent.inc()
        else:
            self.dropped.labels("delivery").inc()
            self._warn(f"delivery failed: {err}")

    def _poll(self) -> None:
        while not self._stop.is_set():
            try:
                self._producer.poll(0.5)
            except Exception as exc:  # keep polling; a broken poll must not end the thread
                self._warn(f"poll failed: {type(exc).__name__}")
                time.sleep(0.5)

    def publish(self, response: Any) -> None:
        """Queue one event; never raises."""
        try:
            body = event_body(response)
            self._producer.produce(
                self.topic,
                key=body["model_version"].encode(),
                value=json.dumps(body, separators=(",", ":")).encode(),
                on_delivery=self._delivered,
            )
        except BufferError:
            self.dropped.labels("queue_full").inc()
            self._warn("local queue full: event dropped")
        except Exception as exc:
            self.dropped.labels("error").inc()
            self._warn(f"event dropped: {type(exc).__name__}")

    def close(self) -> None:
        self._stop.set()
        try:
            self._producer.flush(FLUSH_SECONDS)
        except Exception as exc:
            self._warn(f"flush failed: {type(exc).__name__}")
        self._poller.join(timeout=1.0)
