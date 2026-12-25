# The main project's API image plus the Kafka client for prediction events (docs/extensions-design.md §2.7).
# BASE is the main project's image built from serving/ at the same commit (make api-events-image); only
# confluent-kafka is added, from hashed requirements. The flag stays off unless PREDICTION_EVENTS=true is set.
ARG BASE
FROM ${BASE}
USER root
COPY api-requirements.txt /tmp/api-requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/api-requirements.txt \
    && pip check \
    && rm /tmp/api-requirements.txt
USER app:app
