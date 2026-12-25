"""Prediction events (`PREDICTION_EVENTS`): off by default and then invisible; on, a request never waits for Kafka
and never fails because of it. A fake `confluent_kafka` module stands in for the client (not installed here)."""

import json
import sys
import time
import types

import pytest
from fastapi.testclient import TestClient

from milk10k_serving.api import create_app
from milk10k_serving.settings import Settings, load_settings

from .fakes import VALID_FORM, image_bytes, make_predictor

pytestmark = pytest.mark.api
EVENT_FIELDS = {"schema_version", "event_id", "event_time", "model", "model_version", "diagnosis", "p_malignant",
                "probabilities", "clinical_image_used", "metadata_missing"}  # fmt: skip


class FakeProducer:
    """Records produce() calls; `fail` makes produce() raise; deliveries run on poll()."""

    instances: list["FakeProducer"] = []

    def __init__(self, config: dict):
        self.config, self.messages, self.pending, self.fail, self.flushed = config, [], [], None, []
        FakeProducer.instances.append(self)

    def produce(self, topic, key=None, value=None, on_delivery=None):
        if self.fail is not None:
            raise self.fail
        self.messages.append((topic, key, value))
        self.pending.append(on_delivery)

    def poll(self, timeout):
        while self.pending:
            self.pending.pop(0)(None, None)
        time.sleep(min(timeout, 0.01))
        return 0

    def flush(self, timeout):
        self.flushed.append(timeout)
        return 0


@pytest.fixture
def fake_kafka(monkeypatch):
    FakeProducer.instances = []
    monkeypatch.setitem(sys.modules, "confluent_kafka", types.SimpleNamespace(Producer=FakeProducer))
    return FakeProducer


def on_settings(**extra) -> Settings:
    return Settings(prediction_events=True, prediction_events_bootstrap="kafka:9092", **extra)


def ready_client(app) -> TestClient:
    client = TestClient(app)
    client.__enter__()
    assert app.state.model.wait(5)
    return client


def post(client: TestClient, form: dict | None = None):
    files = {"derm_image": ("d.jpg", image_bytes(), "image/jpeg")}
    return client.post("/predict", data=form or VALID_FORM, files=files)


def series(client: TestClient) -> set[str]:
    return {line.split("{")[0].split(" ")[0] for line in client.get("/metrics").text.splitlines() if line[:1] != "#"}


def test_flag_off_creates_no_publisher_imports_nothing_and_adds_no_series():
    before = set(sys.modules)
    app = create_app(Settings(), loader=make_predictor)
    assert app.state.events is None
    assert not {m for m in set(sys.modules) - before if "events" in m or "confluent" in m}
    client = ready_client(app)
    try:
        assert post(client).status_code == 200
        assert not {s for s in series(client) if "prediction_events" in s}
    finally:
        client.__exit__(None, None, None)


def test_flag_on_returns_the_same_response_and_publishes_one_event(fake_kafka):
    off = ready_client(create_app(Settings(), loader=make_predictor))
    on_app = create_app(on_settings(), loader=make_predictor)
    on = ready_client(on_app)
    try:
        form = {**VALID_FORM, "age_approx": ""}  # one missing field, listed by name only
        r_off, r_on = post(off, form), post(on, form)
        assert r_on.status_code == r_off.status_code == 200
        assert r_on.json() == r_off.json()
        varying = {"date", "x-request-id"}
        assert sorted(set(r_on.headers) - varying) == sorted(set(r_off.headers) - varying)
        producer = fake_kafka.instances[0]
        assert producer.config["bootstrap.servers"] == "kafka:9092" and producer.config["acks"] == 1
        ((topic, key, value),) = producer.messages
        event = json.loads(value)
        assert topic == "serving.prediction-events" and key == b"0.0-test"
        assert set(event) == EVENT_FIELDS
        assert event["metadata_missing"] == ["age_approx"] and event["diagnosis"] == r_on.json()["diagnosis"]
        assert event["probabilities"] == r_on.json()["probabilities"] and event["event_time"].endswith("Z")
        assert not {"male", "head/neck", "sex", "fitzpatrick_type"} & set(value.decode().replace('"', " ").split())
        deadline = time.monotonic() + 5
        while "milk10k_prediction_events_sent_total 1.0" not in on.get("/metrics").text:
            assert time.monotonic() < deadline, "delivery not counted"
            time.sleep(0.05)
    finally:
        off.__exit__(None, None, None)
        on.__exit__(None, None, None)
    assert producer.flushed == [2.0]  # the lifespan flushes on shutdown


@pytest.mark.parametrize(("error", "reason"), [(BufferError("queue full"), "queue_full"), (RuntimeError("x"), "error")])
def test_a_failing_produce_still_gives_200_and_counts_a_drop(fake_kafka, error, reason):
    app = create_app(on_settings(), loader=make_predictor)
    client = ready_client(app)
    try:
        fake_kafka.instances[0].fail = error
        assert post(client).status_code == 200
        assert post(client).status_code == 200
        text = client.get("/metrics").text
        assert f'milk10k_prediction_events_dropped_total{{reason="{reason}"}} 2.0' in text
    finally:
        client.__exit__(None, None, None)


def test_a_failed_delivery_counts_as_dropped(fake_kafka):
    app = create_app(on_settings(), loader=make_predictor)
    publisher = app.state.events
    publisher._delivered("broker down", None)
    publisher._delivered(None, None)
    assert publisher.dropped.labels("delivery")._value.get() == 1 and publisher.sent._value.get() == 1
    publisher.close()


def test_an_unreachable_bootstrap_does_not_delay_startup_or_requests():
    pytest.importorskip("confluent_kafka")  # the optional extra `events`; not installed in the main environment
    t0 = time.perf_counter()
    app = create_app(Settings(prediction_events=True, prediction_events_bootstrap="127.0.0.1:1"), loader=make_predictor)
    client = ready_client(app)
    try:
        assert time.perf_counter() - t0 < 5
        t1 = time.perf_counter()
        assert post(client).status_code == 200
        assert time.perf_counter() - t1 < 5
    finally:
        client.__exit__(None, None, None)


def test_settings_parse_the_three_variables_and_reject_an_empty_bootstrap():
    s = load_settings({"PREDICTION_EVENTS": "true", "PREDICTION_EVENTS_BOOTSTRAP": "kafka:9092",
                       "PREDICTION_EVENTS_TOPIC": "t"})  # fmt: skip
    assert (s.prediction_events, s.prediction_events_bootstrap, s.prediction_events_topic) == (True, "kafka:9092", "t")
    assert load_settings({}).prediction_events is False
    assert load_settings({}).prediction_events_topic == "serving.prediction-events"
    with pytest.raises(ValueError, match="PREDICTION_EVENTS_BOOTSTRAP"):
        load_settings({"PREDICTION_EVENTS": "true"})
    with pytest.raises(ValueError, match="PREDICTION_EVENTS"):
        load_settings({"PREDICTION_EVENTS": "sometimes"})
