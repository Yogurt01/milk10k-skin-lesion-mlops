"""Freshen consumer: stream.lesion-activity -> Feast push to the online and the offline store.

Design: docs/feature-store-design.md, section 5.

- Consumer group feast-freshen, auto commit off, earliest offset on the first start. Each poll takes up to 500
  records or 1 s; the batch becomes one DataFrame and one push (PushMode.ONLINE_AND_OFFLINE): Valkey keys of the
  stream view, and one Iceberg append to lake.stream.lesion_activity (PyIceberg, no JVM). Then the offsets are
  committed (synchronous). A crash between push and commit replays the batch: at-least-once.
- Replays are harmless online (Feast's redis store skips a row that is not newer than the stored one) and append
  identical rows offline (same lesion_id, window_end and record_hash), which do not change retrieval results.
- SIGTERM (docker stop): the current batch is pushed and committed, then the consumer leaves the group.
- Per batch it logs the records, lesions, push time, and the largest push_done - window_end (the stream part of the
  latency without the window wait).
"""

from __future__ import annotations

import os
import signal
import sys
import time

import _repo  # noqa: F401
import lake_env
from activity import TOPIC, Decoder, now_utc, push_frame
from confluent_kafka import Consumer, KafkaError
from feast.data_source import PushMode
from stream_views import PUSH_SOURCE

GROUP = "feast-freshen"
BATCH, POLL_SECONDS = 500, 1.0
stopping = False


def stop(*_):
    global stopping
    stopping = True


def log(message: str) -> None:
    print(f"{now_utc().isoformat(timespec='milliseconds')} {message}", flush=True)


def main() -> int:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    store = lake_env.store()
    decoder = Decoder()
    consumer = Consumer({
        "bootstrap.servers": os.environ.get("KAFKA_BOOTSTRAP", "kafka:19092"),
        "group.id": GROUP,
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        "client.id": "feast-freshen",
    })  # fmt: skip
    consumer.subscribe([TOPIC])
    log(f"consumer {GROUP} subscribed to {TOPIC}; pushing to {PUSH_SOURCE} (online and offline)")
    total = 0
    try:
        while not stopping:
            messages = consumer.consume(num_messages=BATCH, timeout=POLL_SECONDS)
            records = []
            for message in messages:
                if message.error():
                    if message.error().code() != KafkaError._PARTITION_EOF:
                        log(f"kafka error: {message.error()}")
                    continue
                if message.value() is not None:
                    records.append(decoder.decode(message.value()))
            if not records:
                continue
            frame = push_frame(records, ingested_at=now_utc())
            started = time.time()
            store.push(PUSH_SOURCE, frame, to=PushMode.ONLINE_AND_OFFLINE)
            done = now_utc()
            consumer.commit(asynchronous=False)
            total += len(frame)
            lag = (done - frame["window_end"].min()).total_seconds()
            log(
                f"pushed {len(frame)} windows ({frame['lesion_id'].nunique()} lesions)"
                f" in {time.time() - started:.2f} s; committed; max push_done - window_end {lag:.1f} s; total {total}"
            )
    finally:
        consumer.close()
        log(f"consumer closed after {total} windows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
