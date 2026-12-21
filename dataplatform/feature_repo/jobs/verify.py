"""Compare the topic with both stores (make freshen-verify; the restart check ends with it).

1. The consumer group feast-freshen has committed up to the end of every partition (lag 0); otherwise wait.
2. Online: for every lesion in the topic, the online lesion_activity features equal its latest window in the topic.
3. Offline: every distinct window of the topic (lesion_id, window_end, record_hash) is in lake.stream.lesion_activity;
   rows - distinct windows = the duplicates from replays (Flink's at-least-once sink and the consumer's).
4. Retrieval unchanged by duplicates: get_historical_features over 200 windows (at window_end; the duplicated ones
   first) from the table as it is equals the as-of answer computed from the de-duplicated topic.
"""

from __future__ import annotations

import os
import sys
import time
import uuid

import _repo  # noqa: F401
import lake_env
import pandas as pd
from activity import TOPIC, Decoder, latest_per_lesion, now_utc, push_frame
from confluent_kafka import Consumer, TopicPartition

GROUP = "feast-freshen"
FEATURES = ["n_examinations", "n_first_examinations", "n_reexaminations", "max_diameter_mm", "any_bleeding"]
KEY = ["lesion_id", "window_end", "record_hash"]


def kafka_consumer(group: str) -> Consumer:
    return Consumer({
        "bootstrap.servers": os.environ.get("KAFKA_BOOTSTRAP", "kafka:19092"),
        "group.id": group, "enable.auto.commit": False, "auto.offset.reset": "earliest",
    })  # fmt: skip


def read_topic() -> tuple[pd.DataFrame, dict[int, int]]:
    consumer = kafka_consumer(f"verify-{uuid.uuid4().hex[:8]}")
    partitions = consumer.list_topics(TOPIC, timeout=10).topics[TOPIC].partitions
    ends = {p: consumer.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=10)[1] for p in partitions}
    consumer.assign([TopicPartition(TOPIC, p, 0) for p in partitions])
    decoder, records, seen = Decoder(), [], {p: 0 for p in partitions}
    while any(seen[p] < ends[p] for p in partitions):
        for message in consumer.consume(num_messages=1000, timeout=2.0):
            if message.error():
                continue
            seen[message.partition()] = message.offset() + 1
            if message.value() is not None:
                records.append(decoder.decode(message.value()))
    consumer.close()
    return push_frame(records, ingested_at=now_utc()), ends


def committed(ends: dict[int, int]) -> dict[int, int]:
    consumer = kafka_consumer(GROUP)
    offsets = consumer.committed([TopicPartition(TOPIC, p) for p in ends], timeout=10)
    consumer.close()
    return {tp.partition: tp.offset for tp in offsets}


def main() -> int:
    topic, ends = read_topic()
    for _ in range(60):
        done = committed(ends)
        lag = sum(ends[p] - max(done.get(p, 0), 0) for p in ends)
        if lag == 0:
            break
        time.sleep(2)
    print(f"topic {TOPIC}: {len(topic)} records, {topic[KEY].drop_duplicates().shape[0]} distinct windows,"
          f" {topic['lesion_id'].nunique()} lesions; consumer lag {lag}")  # fmt: skip
    store = lake_env.store()
    latest = latest_per_lesion(topic.drop_duplicates(KEY)).reset_index(drop=True)
    online = store.get_online_features(
        features=[f"lesion_activity:{name}" for name in FEATURES],
        entity_rows=[{"lesion_id": k} for k in latest["lesion_id"]],
    ).to_df()
    merged = latest.merge(online, on="lesion_id", suffixes=("_topic", "_online"))
    mismatched = merged[
        ~pd.concat([(merged[f"{n}_topic"] == merged[f"{n}_online"]) for n in FEATURES], axis=1).all(axis=1)
    ]
    print(f"online: {len(merged)} lesions compared with their latest topic window, {len(mismatched)} mismatches")
    if len(mismatched):
        print(mismatched.head(5).to_string())

    table = lake_env.catalog().load_table("stream.lesion_activity").scan().to_pandas()
    table["window_end"] = pd.to_datetime(table["window_end"], utc=True)
    offline_keys = set(map(tuple, table[KEY].drop_duplicates().itertuples(index=False)))
    topic_keys = set(map(tuple, topic[KEY].drop_duplicates().itertuples(index=False)))
    missing = topic_keys - offline_keys
    distinct = len(offline_keys)
    print(f"offline: {len(table)} rows, {distinct} distinct windows, {len(table) - distinct} duplicate rows;"
          f" topic windows missing from the table: {len(missing)}")  # fmt: skip

    dedup = topic.drop_duplicates(KEY)
    duplicated = table[table.duplicated(KEY, keep=False)][KEY].drop_duplicates()
    is_duplicated = pd.MultiIndex.from_frame(dedup[KEY]).isin(pd.MultiIndex.from_frame(duplicated))
    first = dedup[is_duplicated].head(100)
    others = dedup[~dedup.index.isin(first.index)]
    sample = pd.concat([first, others.sample(n=min(200 - len(first), len(others)), random_state=7)])
    entity_df = sample[["lesion_id", "window_end"]].rename(columns={"window_end": "event_timestamp"})
    entity_df = entity_df.reset_index(drop=True)
    hist = store.get_historical_features(
        entity_df=entity_df, features=[f"lesion_activity:{name}" for name in FEATURES]
    ).to_df()
    hist["event_timestamp"] = pd.to_datetime(hist["event_timestamp"], utc=True)
    expected = []
    for row in entity_df.itertuples(index=False):
        rows = dedup[(dedup["lesion_id"] == row.lesion_id) & (dedup["event_timestamp"] <= row.event_timestamp)]
        rows = rows[rows["event_timestamp"] > row.event_timestamp - pd.Timedelta(days=1)]  # TTL 1 day
        expected.append(rows.sort_values("event_timestamp").iloc[-1][FEATURES].to_dict())
    expected = pd.concat([entity_df, pd.DataFrame(expected)], axis=1)
    check = hist.merge(expected, on=["lesion_id", "event_timestamp"], suffixes=("_feast", "_expected"))
    wrong = check[~pd.concat([(check[f"{n}_feast"] == check[f"{n}_expected"]) for n in FEATURES], axis=1).all(axis=1)]
    print(f"retrieval: {len(check)} windows ({len(first)} of them duplicated in the table) vs the de-duplicated"
          f" topic: {len(wrong)} mismatches")  # fmt: skip
    ok = lag == 0 and not len(mismatched) and not missing and not len(wrong) and len(check) == len(entity_df)
    print("verify: " + ("ok" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
