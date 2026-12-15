"""P1-API-05: /predict concurrency limit, bounded queue, overload 503, and liveness/readiness that never wait for the
threadpool. Real uvicorn server in a thread (see live_server.py) with a fake ensemble that blocks until released."""

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx2
import pytest
from prometheus_client.parser import text_string_to_metric_families

from milk10k_serving import api
from milk10k_serving.api import CLIENT_CLOSED_REQUEST, RETRY_AFTER_BUSY, create_app
from milk10k_serving.settings import Settings

from .fakes import VALID_FORM, FakeEnsemble, image_bytes, make_predictor
from .live_server import live_server

pytestmark = pytest.mark.api
TIMEOUT = 10.0


class BlockingEnsemble(FakeEnsemble):
    """Each call blocks until `release` is set; tracks how many calls run at once."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self._lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def predict(self, feeds, stage=None):
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            assert self.release.wait(TIMEOUT), "test never released the ensemble"
            return super().predict(feeds, stage)
        finally:
            with self._lock:
                self.active -= 1


def _wait_until(condition, what: str) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.01)


def _post(base: str) -> httpx2.Response:
    files = {"derm_image": ("derm.jpg", image_bytes(), "image/jpeg")}
    return httpx2.post(base + "/predict", data=VALID_FORM, files=files, timeout=TIMEOUT * 2)


def _timed_get(url: str) -> tuple[httpx2.Response, float]:
    t0 = time.perf_counter()
    response = httpx2.get(url, timeout=TIMEOUT)
    return response, (time.perf_counter() - t0) * 1000


def _app(ensemble, running: int, queued: int):
    settings = Settings(max_concurrent_predictions=running, max_queued_predictions=queued)
    return create_app(settings, loader=lambda: make_predictor(ensemble))


def test_at_most_n_run_at_once_and_five_parallel_requests_all_succeed():
    ensemble = BlockingEnsemble()
    app = _app(ensemble, running=2, queued=3)
    limiter = app.state.limiter
    with live_server(app) as base, ThreadPoolExecutor(5) as pool:
        futures = [pool.submit(_post, base) for _ in range(5)]
        _wait_until(lambda: ensemble.active == 2 and limiter.waiting == 3, "2 running and 3 queued")
        health, health_ms = _timed_get(base + "/health")
        ready, _ = _timed_get(base + "/ready")
        assert health.status_code == 200 and health_ms < 100
        assert ready.status_code == 200
        ensemble.release.set()
        statuses = [f.result().status_code for f in futures]
    assert statuses == [200] * 5
    assert ensemble.peak == 2


def test_health_and_ready_answer_fast_while_the_threadpool_is_saturated():
    # 40 = anyio's default threadpool size: every worker thread is busy with a blocked prediction
    ensemble = BlockingEnsemble()
    app = _app(ensemble, running=40, queued=0)
    with live_server(app) as base, ThreadPoolExecutor(40) as pool:
        futures = [pool.submit(_post, base) for _ in range(40)]
        _wait_until(lambda: ensemble.active == 40, "40 blocked predictions")
        health, health_ms = _timed_get(base + "/health")
        ready, ready_ms = _timed_get(base + "/ready")
        ensemble.release.set()
        statuses = [f.result().status_code for f in futures]
    assert health.status_code == 200 and health_ms < 100, f"/health took {health_ms:.0f} ms"
    assert ready.status_code == 200 and ready_ms < 100, f"/ready took {ready_ms:.0f} ms"
    assert statuses == [200] * 40


def test_queue_overflow_is_503_with_retry_after_and_ready_stays_200():
    ensemble = BlockingEnsemble()
    app = _app(ensemble, running=1, queued=1)
    limiter = app.state.limiter
    with live_server(app) as base, ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(_post, base) for _ in range(2)]
        _wait_until(lambda: ensemble.active == 1 and limiter.waiting == 1, "1 running and 1 queued")
        rejected = _post(base)
        ready, _ = _timed_get(base + "/ready")
        ensemble.release.set()
        statuses = [f.result().status_code for f in futures]
    assert rejected.status_code == 503
    assert rejected.headers["retry-after"] == RETRY_AFTER_BUSY
    assert "busy" in rejected.json()["detail"]
    assert ready.status_code == 200 and ready.json()["status"] == "ready"
    assert statuses == [200, 200]
    assert ensemble.peak == 1


def test_a_rejected_or_failed_request_frees_its_slot():
    ensemble = FakeEnsemble()
    app = _app(ensemble, running=1, queued=0)
    with live_server(app) as base:
        bad = httpx2.post(
            base + "/predict",
            data={**VALID_FORM, "sex": "unknown"},
            files={"derm_image": ("d.jpg", image_bytes(), "image/jpeg")},
        )
        assert bad.status_code == 422
        assert [_post(base).status_code for _ in range(3)] == [200, 200, 200]
    assert (app.state.limiter.running, app.state.limiter.waiting) == (0, 0)


def _raw_post(base: str) -> socket.socket:
    """Send a complete /predict request on a raw socket and return the socket (the caller closes it = disconnects)."""
    request = httpx2.Request(
        "POST", base + "/predict", data=VALID_FORM, files={"derm_image": ("d.jpg", image_bytes(), "image/jpeg")}
    )
    body = request.read()
    head = (
        f"POST /predict HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: {request.headers['content-type']}\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    )
    sock = socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])))
    sock.sendall(head.encode() + body)
    return sock


def test_capacity_is_fully_back_after_queued_clients_disconnect():
    """Queued clients that disconnect do not leak slots. They stay queued until a slot frees; their predictions are
    then skipped (P1-API-12, asserted in the test below; before that fix they still ran, see qa.md M13)."""
    ensemble = BlockingEnsemble()
    app = _app(ensemble, running=1, queued=2)
    limiter = app.state.limiter
    with live_server(app) as base, ThreadPoolExecutor(3) as pool:
        first = pool.submit(_post, base)
        _wait_until(lambda: ensemble.active == 1, "1 running")
        gone = [_raw_post(base) for _ in range(2)]
        _wait_until(lambda: limiter.waiting == 2, "2 queued")
        for sock in gone:
            sock.close()
        ensemble.release.set()
        assert first.result().status_code == 200
        _wait_until(lambda: limiter.running == 0 and limiter.waiting == 0, "all slots free")
        ensemble.release.clear()
        again = [pool.submit(_post, base) for _ in range(3)]
        _wait_until(lambda: ensemble.active == 1 and limiter.waiting == 2, "1 running and 2 queued again")
        overflow = _post(base)
        ensemble.release.set()
        statuses = [f.result().status_code for f in again]
    assert overflow.status_code == 503 and statuses == [200, 200, 200]
    assert (limiter.running, limiter.waiting) == (0, 0)


def test_a_client_that_disconnected_while_queued_is_not_predicted(monkeypatch, caplog):
    """P1-API-12: a queued request whose client is gone gets its slot, skips the prediction (logged and counted as
    499) and frees the slot at once; a queued request whose client is still connected is predicted as before."""
    seen = []  # one entry per finished disconnect listener: True = the client disconnected
    listen = api._client_disconnected

    async def spy(request):
        gone = await listen(request)
        seen.append(gone)
        return gone

    monkeypatch.setattr(api, "_client_disconnected", spy)
    caplog.set_level("INFO", logger="milk10k_serving")
    ensemble = BlockingEnsemble()
    app = _app(ensemble, running=1, queued=2)
    limiter = app.state.limiter
    with live_server(app) as base, ThreadPoolExecutor(4) as pool:
        first = pool.submit(_post, base)
        _wait_until(lambda: ensemble.active == 1, "1 running")
        gone = _raw_post(base)
        _wait_until(lambda: limiter.waiting == 1, "the disconnecting client queued")
        stays = pool.submit(_post, base)
        _wait_until(lambda: limiter.waiting == 2, "2 queued")
        gone.close()
        _wait_until(lambda: seen == [True], "the server to see the disconnect")
        ensemble.release.set()
        assert first.result().status_code == 200
        kept = stays.result()
        _wait_until(lambda: limiter.running == 0 and limiter.waiting == 0, "all slots free")
        metrics = httpx2.get(base + "/metrics", timeout=TIMEOUT).text
        # capacity is fully back: 1 running and 2 queued again, the next request is rejected
        ensemble.release.clear()
        again = [pool.submit(_post, base) for _ in range(3)]
        _wait_until(lambda: ensemble.active == 1 and limiter.waiting == 2, "1 running and 2 queued again")
        overflow = _post(base)
        ensemble.release.set()
        statuses = [f.result().status_code for f in again]
    assert kept.status_code == 200 and "p_malignant" in kept.json()  # the connected queued client was predicted
    assert len(ensemble.calls) == 2 + 3  # first + the connected one, then the 3 again: never the gone client
    skip_message = "client disconnected while queued: prediction skipped"
    skipped_lines = [r for r in caplog.records if r.getMessage() == skip_message]
    assert len(skipped_lines) == 1 and skipped_lines[0].levelname == "INFO"  # once per skipped request
    assert f"path=/predict status={CLIENT_CLOSED_REQUEST}" in caplog.text  # the access line
    predict_counts = {
        sample.labels["status"]: sample.value
        for family in text_string_to_metric_families(metrics)
        for sample in family.samples
        if sample.name == "milk10k_http_requests_total" and sample.labels["route"] == "/predict"
    }
    # before the overflow request: 2 predicted, 1 skipped, and no 5xx series (the 5xx alert never sees a skip)
    assert predict_counts == {"200": 2.0, str(CLIENT_CLOSED_REQUEST): 1.0}
    assert overflow.status_code == 503 and statuses == [200, 200, 200]
    assert (limiter.running, limiter.waiting) == (0, 0)


def test_a_failed_disconnect_listener_lets_the_prediction_run(monkeypatch, caplog):
    """P1-API-12: if the listener's receive() raises while the request is queued, the client counts as connected:
    the request is predicted as before (200) and the failure is logged once at DEBUG."""
    failures = []
    listen = api._client_disconnected

    async def failing_receive():
        failures.append(1)
        raise OSError("receive failed")

    async def spy(request):
        request._receive = failing_receive  # the listener's receive() raises
        return await listen(request)

    monkeypatch.setattr(api, "_client_disconnected", spy)
    caplog.set_level("DEBUG", logger="milk10k_serving")
    ensemble = BlockingEnsemble()
    settings = Settings(max_concurrent_predictions=1, max_queued_predictions=1, log_level="DEBUG")
    app = create_app(settings, loader=lambda: make_predictor(ensemble))  # the app sets its own log level
    limiter = app.state.limiter
    with live_server(app) as base, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_post, base)
        _wait_until(lambda: ensemble.active == 1, "1 running")
        queued = pool.submit(_post, base)
        _wait_until(lambda: limiter.waiting == 1 and failures == [1], "the queued request's listener to fail")
        ensemble.release.set()
        statuses = [first.result().status_code, queued.result().status_code]
        body = queued.result().json()
    assert statuses == [200, 200] and "p_malignant" in body
    assert len(ensemble.calls) == 2  # the queued request was predicted
    failed = [r for r in caplog.records if r.getMessage().startswith("disconnect listener failed")]
    assert len(failed) == 1 and failed[0].levelname == "DEBUG"
    assert "prediction skipped" not in caplog.text
    assert (limiter.running, limiter.waiting) == (0, 0)
