#!/usr/bin/env bash
# Topics written by the Flink jobs (docs/stream-design.md, section 5); idempotent. The CDC topics are created by
# Kafka Connect from the connector's topic.creation.default.* settings, the registry journal by the registry.
# One broker, so replication factor 1. Retention: 7 days and at most 512 MB per partition.
set -euo pipefail
BOOTSTRAP=kafka:19092
TOPICS=/opt/kafka/bin/kafka-topics.sh
RETENTION="--config retention.ms=604800000 --config retention.bytes=536870912 --config cleanup.policy=delete"

create() {  # name partitions
    "$TOPICS" --bootstrap-server "$BOOTSTRAP" --create --if-not-exists --topic "$1" --partitions "$2" \
        --replication-factor 1 $RETENTION >/dev/null
    echo "topic $1 ($2 partitions)"
}

create stream.lesion-activity 3
create stream.patient-visits 3
create stream.late-events 1
# Prediction events of the API and the drift windows of the Flink job (docs/extensions-design.md §2.3, §2.4): one
# partition each, so the event-time watermark is never held back by an idle partition.
create serving.prediction-events 1
create serving.prediction-drift 1
