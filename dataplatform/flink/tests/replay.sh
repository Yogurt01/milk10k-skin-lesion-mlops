#!/usr/bin/env bash
# Out-of-order replay test (`make -C dataplatform stream-replay-test`; docs/stream-design.md, section 8). Needs the
# stream profile up. Steps: recreate the 1-partition test topics; write replay_events.json in arrival order (Avro,
# registry); run both jobs bounded on the session cluster (per-record watermarks, parallelism 1); compare their
# outputs with the reference model. Exit 0 only when everything matches. Run from dataplatform/.
set -euo pipefail

ENV_FILE=$([[ -f .env ]] && echo "--env-file .env" || true)
# shellcheck disable=SC2086
compose() { docker compose -p "${DP_PROJECT:-milk10k-data}" -f compose/compose.yaml $ENV_FILE "$@"; }
topics() { compose exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:19092 "$@"; }
tools() { compose --profile stream-jobs run --rm --no-deps stream-tools "$@" 2>&1 | grep -vE 'WARN|SLF4J|Container'; }
flink() { compose exec -T flink-jobmanager /opt/flink/bin/flink "$@" 2>&1 | grep -E 'replay|submitted|bounded|Job has|finished|rror' || true; }

WINDOW=$(python3 -c 'import json; print(json.load(open("flink/tests/replay_events.json"))["window"])')
WATERMARK=$(python3 -c 'import json; print(json.load(open("flink/tests/replay_events.json"))["watermark"])')
TEST_TOPICS="test.cdc.clinic.lesion_observations test.cdc.clinic.visits test.stream.lesion-activity test.stream.patient-visits test.stream.late-events"
JOBS=/opt/dataplatform/flink/jobs
TESTS=/opt/dataplatform/flink/tests

echo "== 1/4 recreate test topics (1 partition each)"
for topic in $TEST_TOPICS; do topics --delete --if-exists --topic "$topic"; done
for topic in $TEST_TOPICS; do
    for _ in $(seq 1 20); do
        topics --create --if-not-exists --topic "$topic" --partitions 1 --replication-factor 1 >/dev/null 2>&1 && break
        sleep 1
    done
done
topics --list | grep -c '^test\.' | xargs -I{} echo "{} test topics"

echo "== 2/4 write the replay events (window $WINDOW, watermark $WATERMARK)"
tools $TESTS/replay_produce.py

echo "== 3/4 run both jobs bounded on the session cluster"
common_args=(--bounded --window "$WINDOW" --watermark "$WATERMARK" --run-id replay-test)
flink run -pyfs $JOBS -py $JOBS/lesion_activity.py "${common_args[@]}" --group-id test-lesion-activity \
    --source-topic test.cdc.clinic.lesion_observations --output-topic test.stream.lesion-activity
flink run -pyfs $JOBS -py $JOBS/patient_visits.py "${common_args[@]}" --group-id test-patient-visits \
    --source-topic test.cdc.clinic.visits --output-topic test.stream.patient-visits --late-topic test.stream.late-events

echo "== 4/4 compare with the reference model"
compose --profile stream-jobs run --rm --no-deps stream-tools $TESTS/replay_check.py 2>&1 | grep -vE 'WARN|SLF4J|Container'
exit "${PIPESTATUS[0]}"
