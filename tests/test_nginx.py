"""nginx in front of the API (P1-NGX-01..04, Compose profiles `proxy` and `lb`): checks of nginx/nginx.conf and its
Compose services that need no running stack (the stack checks are in the checklist evidence)."""

import re

import pytest

from milk10k_serving.api import MB
from milk10k_serving.settings import Settings

from .conftest import ROOT

pytestmark = pytest.mark.unit
CONF = (ROOT / "nginx/nginx.conf").read_text(encoding="utf-8")
COMPOSE = (ROOT / "compose.yaml").read_text(encoding="utf-8")


def _location(path: str) -> str:
    match = re.search(r"^        location = " + re.escape(path) + r" \{\n(.*?)^        \}", CONF, re.M | re.S)
    assert match, f"no location = {path}"
    return match.group(1)


def _service(name: str) -> str:
    match = re.search(r"^  " + re.escape(name) + r":.*?\n(.*?)(?=^  [a-z0-9-]+:|\Z)", COMPOSE, re.M | re.S)
    assert match, f"no service {name}"
    return match.group(1)


def test_nginx_body_limit_equals_the_api_limit():
    """nginx must never reject a body the API accepts: same limit, and nginx's `m` is MiB like the API's MB."""
    mib = int(re.search(r"^\s*client_max_body_size (\d+)m;", CONF, re.M).group(1))
    assert mib * 1024 * 1024 == 2 * Settings().max_upload_mb * MB + MB


def test_nginx_errors_are_json_like_the_api():
    """nginx's own 413, 429, 500 (e.g. upload temp space full), 502 and 504 answer {"detail": ...} like the API."""
    for status in (413, 429, 500, 502, 504):
        assert re.search(rf"^\s*error_page {status} @{status};$", CONF, re.M), status
        page = re.search(rf"^\s*location @{status} \{{(.*)\}}$", CONF, re.M).group(1)
        assert "default_type application/json;" in page
        assert re.search(rf"return {status} '\{{\"detail\":\"[^']+\"\}}';", page)
    assert "Retry-After" in re.search(r"^\s*location @429 \{(.*)\}$", CONF, re.M).group(1)


def test_only_openapi_is_cached_and_metrics_is_not_proxied():
    assert "proxy_cache openapi;" in _location("/openapi.json")
    assert "proxy_cache_valid 200 1m;" in _location("/openapi.json")  # short: an entry stored during a load
    assert "proxy_cache" not in _location("/predict")  # never cached (POST, medical images)
    assert len(re.findall(r"^\s*proxy_cache ", CONF, re.M)) == 1
    metrics = _location("/metrics")
    assert "return 404" in metrics and "proxy_pass" not in metrics


def test_nginx_and_api_2_are_profile_only_local_and_pinned():
    nginx, api_2 = _service("nginx"), _service("api-2")
    assert "profiles: [proxy, lb]" in nginx and "profiles: [lb]" in api_2  # the default stack is unchanged
    assert re.search(r"image: nginx:[0-9.]+-alpine-slim@sha256:[0-9a-f]{64}\n", nginx)
    assert '- "127.0.0.1:${NGINX_PORT:-8080}:8080"' in nginx
    assert "ports: []" in api_2  # api keeps the only published API port
