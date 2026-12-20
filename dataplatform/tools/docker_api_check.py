"""Check the Docker API proxy from inside the scheduler (make docker-api-check; stdin of `python -`).

Allowed: the calls DockerOperator makes. Refused (HTTP 403 from the proxy): exec, image pull, a container listing,
and a container whose bind mount is outside DP_DATA_DIR / DP_REPORTS_DIR. Prints one line per check; exit 1 if any
check has an unexpected result. No container is started.
"""

import os
import sys

import docker
from docker.errors import APIError

client = docker.APIClient(base_url="tcp://docker-api-proxy:2375", version="auto", timeout=30)
image = os.environ["DP_JOB_IMAGE"]
failures = 0


def check(name, call, expect_allowed):
    global failures
    try:
        call()
        allowed, detail = True, "ok"
    except APIError as error:
        allowed = error.response is None or error.response.status_code != 403
        detail = f"HTTP {getattr(error.response, 'status_code', '?')}"
    ok = allowed == expect_allowed
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:<55} {'allowed' if allowed else 'refused'} ({detail})")


created = []


def create(mount_source):
    host_config = client.create_host_config(binds={mount_source: {"bind": "/x", "mode": "ro"}})
    created.append(client.create_container(image=image, command=["true"], host_config=host_config)["Id"])


check("ping and version", lambda: (client.ping(), client.version()), True)
check(f"list images named {image}", lambda: client.images(name=image), True)
check("create a job container with the data folder mounted", lambda: create(os.environ["DP_DATA_DIR"]), True)
for cid in created:
    check("inspect that container", lambda cid=cid: client.inspect_container(cid), True)
    check("remove that container", lambda cid=cid: client.remove_container(cid, force=True), True)
created.clear()
check("create a container mounting /etc (outside the data folders)", lambda: create("/etc"), False)
check("list all containers", lambda: client.containers(all=True), False)
check("pull an image", lambda: client.pull("busybox", tag="latest"), False)
check("exec in a container", lambda: client.exec_create("airflow-scheduler", ["id"]), False)
for cid in created:  # only if a refused create was allowed after all
    client.remove_container(cid, force=True)
print("docker-api-check: " + ("all checks as expected" if not failures else f"{failures} unexpected result(s)"))
sys.exit(1 if failures else 0)
