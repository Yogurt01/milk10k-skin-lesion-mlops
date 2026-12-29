"""The stream on GKE (deploy/k8s/stream, runbook step 15) matches the code it runs: service names and ports are the
jobs' and the connector's defaults, the FlinkDeployments run job files that exist with the image's Flink version and
plugin, every mounted ConfigMap and referenced Secret is made by k8s_secrets.py, and the catalog reset touches only
the sample lake."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
K8S = ROOT / "deploy" / "k8s"
sys.path.insert(0, str(ROOT / "flink" / "jobs"))
sys.path.insert(0, str(ROOT / "deploy" / "scripts"))
import common  # noqa: E402
import k8s_secrets  # noqa: E402


def docs(*names: str) -> list[dict]:
    out = []
    for name in names:
        out += [d for d in yaml.safe_load_all((K8S / name).read_text()) if d]
    return out


STREAM = docs(*(f"stream/{p.name}" for p in sorted((K8S / "stream").glob("*.yaml")) if p.name != "kustomization.yaml"))
BATCH = docs(
    "batch/services.yaml", "batch/clinic-writer.yaml", "batch/feast-freshen.yaml", "batch/lake-catalog-reset.yaml"
)


def service_ports(namespace_docs) -> dict[str, set[int]]:
    return {d["metadata"]["name"]: {p["port"] for p in d["spec"].get("ports", [])} for d in namespace_docs
            if d["kind"] == "Service"}  # fmt: skip


def test_services_answer_on_the_jobs_and_connectors_default_addresses():
    services = service_ports(STREAM)
    host, port = common.BOOTSTRAP.split(":")
    assert int(port) in services[host]
    registry = re.match(r"http://([^:/]+):(\d+)/", common.REGISTRY)
    assert int(registry.group(2)) in services[registry.group(1)]
    connector = json.loads((ROOT / "connect" / "clinic-cdc.json").read_text())
    assert int(connector["database.port"]) in services[connector["database.hostname"]]
    for key in ("key.converter.apicurio.registry.url", "value.converter.apicurio.registry.url"):
        url = re.match(r"http://([^:/]+):(\d+)/", connector[key])
        assert int(url.group(2)) in services[url.group(1)]
    assert "BOOTSTRAP=kafka:19092" in (ROOT / "kafka" / "init.sh").read_text()


def test_the_broker_advertises_a_name_every_namespace_resolves():
    kafka = next(d for d in STREAM if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "kafka")
    env = {e["name"]: e.get("value") for e in kafka["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["KAFKA_ADVERTISED_LISTENERS"] == "INTERNAL://kafka.stream.svc.cluster.local:19092"
    assert env["KAFKA_LOG_DIRS"].startswith("/var/lib/kafka/data/")  # not the volume root (lost+found)
    external = {d["metadata"]["name"]: d["spec"]["externalName"] for d in BATCH if d["kind"] == "Service"}
    assert external["kafka"] == "kafka.stream.svc.cluster.local"
    assert external["schema-registry"] == "schema-registry.stream.svc.cluster.local"


def test_stream_pods_get_no_service_link_variables():
    """The Kafka and Connect images read KAFKA_* and CONNECT_* variables as settings; Kubernetes would set
    CONNECT_PORT and friends in every pod of the namespace."""
    for d in STREAM:
        if d["kind"] in ("Deployment", "StatefulSet", "Job") and d["metadata"]["name"] != "clinic-db":
            assert d["spec"]["template"]["spec"]["enableServiceLinks"] is False, d["metadata"]["name"]
        if d["kind"] == "FlinkDeployment":
            assert d["spec"]["podTemplate"]["spec"]["enableServiceLinks"] is False


def test_flink_deployments_run_existing_jobs_with_the_images_flink_and_plugin():
    dockerfile = (ROOT / "flink" / "Dockerfile").read_text()
    flink = re.search(r"flink-python-(\d+)\.(\d+)\.(\d+)\.jar", dockerfile)
    apps = [d for d in STREAM if d["kind"] == "FlinkDeployment"]
    assert {d["metadata"]["name"] for d in apps} == {"flink-lesion-activity", "flink-patient-visits"}
    for app in apps:
        spec = app["spec"]
        assert spec["flinkVersion"] == f"v{flink.group(1)}_{flink.group(2)}"
        assert spec["image"].endswith("/" + k8s_secrets.FLINK_IMAGE)
        assert spec["job"]["jarURI"] == f"local:///opt/flink/opt/{flink.group(0)}"
        args = spec["job"]["args"]
        script = Path(args[args.index("-py") + 1])
        assert (
            script.parent == Path("/opt/dataplatform/flink/jobs") and (ROOT / "flink" / "jobs" / script.name).is_file()
        )
        env = {e["name"]: e for e in spec["podTemplate"]["spec"]["containers"][0]["env"]}
        plugin = env["ENABLE_BUILT_IN_PLUGINS"]["value"]
        assert f"! -name '{plugin}'" in dockerfile  # the image keeps that jar under opt/
        name = app["metadata"]["name"].removeprefix("flink-")
        conf = spec["flinkConfiguration"]
        assert conf["execution.checkpointing.dir"] == f"s3://lakehouse/flink/{name}/checkpoints"
        assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "flink-s3"


def _volumes_and_secrets(all_docs):
    for d in all_docs:
        if d["kind"] in ("Deployment", "StatefulSet", "Job"):
            pod, namespace = d["spec"]["template"]["spec"], d["metadata"]["namespace"]
            for volume in pod.get("volumes", []):
                if "configMap" in volume:
                    yield namespace, "ConfigMap", volume["configMap"]["name"]
            for container in pod["containers"]:
                for source in container.get("envFrom", []):
                    yield namespace, "Secret", source["secretRef"]["name"]
                for env in container.get("env", []):
                    ref = env.get("valueFrom", {}).get("secretKeyRef")
                    if ref:
                        yield namespace, "Secret", ref["name"]
        if d["kind"] == "FlinkDeployment":
            for env in d["spec"]["podTemplate"]["spec"]["containers"][0]["env"]:
                if "valueFrom" in env:
                    yield d["metadata"]["namespace"], "Secret", env["valueFrom"]["secretKeyRef"]["name"]


def test_every_configmap_and_secret_the_stream_uses_is_made_by_k8s_secrets():
    made = {(ns, "Secret", name) for ns, name in k8s_secrets.SECRETS} | {
        (ns, "ConfigMap", name) for ns, name in k8s_secrets.CONFIGMAPS
    }
    used = set(_volumes_and_secrets(STREAM + BATCH))
    assert used and used <= made, used - made


def test_the_catalog_reset_deletes_only_the_sample_lake():
    sql = (K8S / "batch" / "checks" / "lake_catalog_reset.sql").read_text()
    deletes = [line for line in sql.splitlines() if line.startswith("DELETE")]
    assert len(deletes) == 2 and all("WHERE catalog_name = 'lake'" in line for line in deletes)
    assert "lakegcs" not in " ".join(deletes) and "BEGIN;" in sql and "COMMIT;" in sql


def images_of(node) -> list[str]:
    """Every `image:` value in a manifest, in pod specs, init containers and podTemplates alike."""
    if isinstance(node, dict):
        found = [node["image"]] if isinstance(node.get("image"), str) else []
        return found + [i for v in node.values() for i in images_of(v)]
    if isinstance(node, list):
        return [i for v in node for i in images_of(v)]
    return []


def test_third_party_images_on_gke_are_the_ones_compose_runs():
    """A third-party image (pinned by digest, not built here) is the same reference on GKE as in Compose, so a re-pin
    (a registry that drops a digest, as quay.io did for Debezium) changes both or the test fails."""
    compose = yaml.safe_load((ROOT / "compose" / "compose.yaml").read_text())
    pinned = {s["image"] for s in compose["services"].values() if "@sha256:" in s.get("image", "")}
    on_gke = {}
    for path in sorted(K8S.rglob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text()):
            for image in images_of(doc or {}):
                if "GKE_PROJECT" not in image:  # images built here come from the project's registry
                    on_gke.setdefault(image, path.relative_to(K8S).as_posix())
    assert on_gke, "no third-party image found in deploy/k8s"
    for image, where in on_gke.items():
        assert "@sha256:" in image, f"{where}: {image} is not pinned by digest"
        assert image in pinned, f"{where}: {image} is not the reference compose/compose.yaml uses"
    debezium = {i for i in on_gke if i.startswith("quay.io/debezium/connect:")}
    assert len(debezium) == 1 and re.search(r":\d+\.\d+\.\d+\.Final@sha256:[0-9a-f]{64}$", debezium.pop())
