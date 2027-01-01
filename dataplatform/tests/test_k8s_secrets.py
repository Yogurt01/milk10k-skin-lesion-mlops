"""deploy/scripts/k8s_secrets.py builds the session's Secrets from .env without printing a value; k8s_render.py fills in
the project id only into a pipe; the manifests under deploy/k8s parse, pin their images and follow the pod rules."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
K8S = ROOT / "deploy" / "k8s"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "deploy" / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


k8s_secrets = _load("k8s_secrets")
k8s_render = _load("k8s_render")
from dp_common import runner  # noqa: E402  (k8s_secrets put airflow/dags on sys.path)

FAKE = {name: f"value-of-{name.lower()}" for m in k8s_secrets.SECRETS.values() for name in m.values()}
FAKE.update({name: f"value-of-{name.lower()}" for name in k8s_secrets.BUILT_FROM})
FAKE["AIRFLOW_DB_PASSWORD"] = "p@ss/word:%"  # characters a URL must escape
FAKE["GKE_PROJECT"] = "example-project"


def _items():
    return {(i["metadata"]["namespace"], i["metadata"]["name"]): i for i in k8s_secrets.manifests(FAKE)}


def _decode(item, key):
    return base64.b64decode(item["data"][key]).decode()


def test_job_secrets_are_the_runner_account_sets():
    items = _items()
    assert sorted(items[("batch", "lake-job-credentials")]["data"]) == sorted(runner.SECRET_ENV)
    assert sorted(items[("batch", "feast-job-credentials")]["data"]) == sorted(runner.FEAST_SECRET_ENV)
    lake = items[("batch", "lake-job-credentials")]
    assert _decode(lake, "AWS_ACCESS_KEY_ID") == FAKE["LAKE_S3_ACCESS_KEY"]
    assert "CLINIC_DB_PASSWORD" not in lake["data"]  # the clinic owner only reaches the seed job
    assert "CLINIC_READER_USER" not in items[("batch", "feast-job-credentials")]["data"]


def test_built_secrets_escape_the_connection_and_hold_the_password_file():
    items = _items()
    connection = _decode(items[("airflow", "airflow-metadata")], "connection")
    assert connection.endswith("@airflow-db.airflow.svc.cluster.local:5432/airflow")
    assert "p%40ss%2Fword%3A%25" in connection
    passwords = json.loads(_decode(items[("airflow", "airflow-admin")], "passwords.json"))
    assert passwords == {"admin": FAKE["AIRFLOW_ADMIN_PASSWORD"]}


def test_configmaps_hold_the_repository_files_and_the_scheduler_settings():
    items = _items()
    assert set(items[("lake", "minio-init")]["data"]) == {"init.sh", "lake-policy.json"}
    assert "02-feast-registry.sh" in items[("lake", "catalog-db-initdb")]["data"]
    assert set(items[("stream", "clinic-db-initdb")]["data"]) == {"01-schema.sql", "02-reader-role.sh", "03-cdc.sh"}
    assert set(items[("batch", "clinic-seed")]["data"]) == {"seed.py"}
    env = items[("airflow", "airflow-dp-env")]["data"]
    assert env["DP_LANDING_BUCKET"] == "example-project-dp-landing"
    assert env["DP_JOB_IMAGE"].startswith("us-central1-docker.pkg.dev/example-project/milk10k-data/spark:")
    assert set(env) == {"DP_JOB_IMAGE", "DP_FEAST_IMAGE", "DP_LANDING_BUCKET", "DP_LAKE_BUCKET"}
    assert {name for name, _prefix in runner.K8S_BUCKETS.values()} <= set(env)


def test_missing_variables_are_named_and_nothing_is_applied(monkeypatch, capsys):
    monkeypatch.setattr(k8s_secrets, "read_env", lambda path=None: {**FAKE, "AIRFLOW_JWT_SECRET": ""})
    monkeypatch.setattr(k8s_secrets.subprocess, "run", lambda *a, **k: pytest.fail("kubectl must not run"))
    assert k8s_secrets.main([]) == 1
    err = capsys.readouterr().err
    assert "AIRFLOW_JWT_SECRET" in err and "value-of" not in err


def test_names_mode_lists_keys_without_values(monkeypatch, capsys):
    monkeypatch.setattr(k8s_secrets, "read_env", lambda path=None: FAKE)
    monkeypatch.setattr(k8s_secrets.subprocess, "run", lambda *a, **k: pytest.fail("kubectl must not run"))
    assert k8s_secrets.main(["--names"]) == 0
    out = capsys.readouterr().out
    assert "batch/Secret/lake-job-credentials: AWS_ACCESS_KEY_ID" in out
    assert "value-of" not in out and "p@ss" not in out and "example-project" not in out


def test_apply_sends_values_on_stdin_and_prints_names_only(monkeypatch, capsys):
    seen = {}

    class Done:
        returncode, stdout = 0, "secret/minio-root created\n"

    def fake_run(argv, **kwargs):
        seen["argv"], seen["input"] = argv, kwargs["input"]
        return Done()

    monkeypatch.setattr(k8s_secrets, "read_env", lambda path=None: FAKE)
    monkeypatch.setattr(k8s_secrets.subprocess, "run", fake_run)
    assert k8s_secrets.main([]) == 0
    assert seen["argv"] == ["kubectl", "apply", "-f", "-"] and json.loads(seen["input"])["kind"] == "List"
    assert "value-of" not in capsys.readouterr().out and not any("value-of" in a for a in seen["argv"])


def test_render_fills_in_the_project_only_into_a_pipe(monkeypatch, capsys, tmp_path):
    manifest = tmp_path / "x.yaml"
    manifest.write_text("bucketName: GKE_PROJECT-dp-lake\n")
    monkeypatch.setattr(k8s_render, "project_id", lambda: "example-project")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert k8s_render.main([str(manifest)]) == 2
    assert "example-project" not in capsys.readouterr().out
    assert k8s_render.main(["--placeholder", str(manifest)]) == 0
    assert capsys.readouterr().out == "bucketName: GKE_PROJECT-dp-lake\n"
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert k8s_render.main([str(manifest)]) == 0
    assert capsys.readouterr().out == "bucketName: example-project-dp-lake\n"


MANIFESTS = sorted(p for p in K8S.rglob("*.yaml") if p.name != "kustomization.yaml")
SPOT_TOLERATION = {"key": "batch", "operator": "Equal", "value": "spot", "effect": "NoSchedule"}
REGISTRY = "us-central1-docker.pkg.dev/GKE_PROJECT/milk10k-data/"


def _pod_templates(doc):
    if doc["kind"] in ("Job", "StatefulSet", "Deployment"):
        template = doc["spec"]["template"]
        yield template.get("metadata", {}).get("annotations", {}), template["spec"]


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda p: p.name)
def test_manifests_pin_images_and_follow_the_pod_rules(path):
    tags = set(k8s_secrets.IMAGES.values()) | {k8s_secrets.FLINK_IMAGE}
    if path.name.startswith("sources-"):
        tags = {k8s_secrets.GOLD_IMAGE if path.name.startswith("sources-gold") else k8s_secrets.SOURCES_IMAGE}
    for doc in yaml.safe_load_all(path.read_text()):
        assert doc and doc.get("kind") and doc.get("metadata", {}).get("name")
        images = []
        if doc["kind"] == "SparkApplication":
            images.append(doc["spec"]["image"])
            assert doc["spec"]["driver"]["nodeSelector"] == {"pool": "core"}
            if path.name not in SPREAD:  # Spot only; the spread ones are checked against the core budget below
                assert doc["spec"]["executor"]["nodeSelector"] == {"pool": "batch"}
        if doc["kind"] == "FlinkDeployment":  # JobManager and TaskManager pods: the operator makes them, on core
            images.append(doc["spec"]["image"])
            assert doc["spec"]["podTemplate"]["spec"]["nodeSelector"] == {"pool": "core"}
            assert doc["spec"]["serviceAccount"] == "flink"
        for pod_annotations, pod in _pod_templates(doc):
            if pod.get("nodeSelector") == {"pool": "batch"}:  # Spot: tolerate the taint, survive a preemption
                assert SPOT_TOLERATION in pod.get("tolerations", []), path.name
                rules = doc["spec"].get("podFailurePolicy", {}).get("rules", [])
                assert {"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]} in rules, path.name
            else:
                assert pod.get("nodeSelector") == {"pool": "core"}, path.name
            assert pod.get("automountServiceAccountToken") is False, path.name
            if pod_annotations.get("gke-gcsfuse/volumes") == "true":
                assert pod["serviceAccountName"] == "lake-jobs"
            images += [c["image"] for c in pod["containers"]]
        for image in images:
            assert "@sha256:" in image or (image.startswith(REGISTRY) and image[len(REGISTRY) :] in tags), image


def test_every_manifest_is_in_a_kustomization_or_applied_on_its_own():
    listed = set()
    for kustomization in K8S.rglob("kustomization.yaml"):
        listed |= {kustomization.parent / r for r in yaml.safe_load(kustomization.read_text())["resources"]}
    assert all(path.exists() for path in listed)
    on_its_own = {p for p in MANIFESTS if p not in listed}
    assert all(p.parent.name in ("batch", "lake", "stream") or p.name == "namespaces.yaml" for p in on_its_own)


def _spark_defaults() -> dict[str, str]:
    conf = {}
    for line in (ROOT / "spark" / "conf" / "spark-defaults.conf").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, value = line.split(None, 1)
            conf[key] = value.strip()
    return {k: v for k, v in conf.items() if k not in ("spark.master", "spark.driver.memory")}


SPARK_APPS = sorted(  # the SparkApplications of our jobs (spark-version-check runs Spark's own example)
    p for p in (K8S / "batch").glob("*.yaml") if "mainApplicationFile: local:///opt/dataplatform/jobs/" in p.read_text()
)


@pytest.mark.parametrize("path", SPARK_APPS, ids=lambda p: p.name)
def test_cluster_mode_spark_apps_repeat_the_image_spark_defaults(path):
    """The driver of a SparkApplication does not read the image's spark-defaults.conf (cluster mode). The sample
    apps repeat it; the full-set apps use catalog lakegcs instead: the same JDBC catalog, the warehouse on GCS."""
    conf = {k: str(v) for k, v in yaml.safe_load(path.read_text())["spec"]["sparkConf"].items()}
    lake = _spark_defaults()
    if lake["spark.sql.defaultCatalog"] == conf["spark.sql.defaultCatalog"]:
        assert conf == lake
        return
    expected = {k: v for k, v in lake.items() if not k.startswith("spark.sql.catalog.lake")}
    expected["spark.sql.defaultCatalog"] = "lakegcs"
    for key in ("", ".type", ".uri", ".jdbc.schema-version"):
        expected[f"spark.sql.catalog.lakegcs{key}"] = lake[f"spark.sql.catalog.lake{key}"]
    expected["spark.sql.catalog.lakegcs.warehouse"] = "gs://GKE_PROJECT-dp-lake/warehouse"
    expected["spark.sql.catalog.lakegcs.io-impl"] = "org.apache.iceberg.gcp.gcs.GCSFileIO"
    assert {k: v for k, v in conf.items() if not k.startswith(("spark.hadoop.fs.", "spark.sql.shuffle"))} == expected
    assert conf["spark.hadoop.fs.gs.auth.type"] == "APPLICATION_DEFAULT"
    spec = yaml.safe_load(path.read_text())["spec"]
    assert spec["driver"]["serviceAccount"] == spec["executor"]["serviceAccount"] == "lake-jobs"


def _gib(value: str) -> float:
    return float(value[:-1]) / (1024 if value.endswith("m") else 1)


def test_full_set_executors_fit_one_spot_node():
    """node_plan full: one e2-standard-4 Spot node, about 3.92 vCPU and 13 GiB allocatable."""
    for name in ("full-bronze.yaml", "full-silver.yaml", *(p.name for p in (K8S / "batch").glob("sources-*.yaml"))):
        executor = yaml.safe_load((K8S / "batch" / name).read_text())["spec"]["executor"]
        on_spot = min(executor["instances"], SPOT_EXECUTORS) if name in SPREAD else executor["instances"]
        assert on_spot * executor["cores"] <= 3
        assert on_spot * (_gib(executor["memory"]) + _gib(executor["memoryOverhead"])) <= 12


# Executors that may also run on `core` (node_plan full: 2 x e2-standard-4, about 3.92 vCPU and 13 GiB allocatable
# each). Spread evenly over the two pools (topology spread on the node label `pool`, max skew 1, min 2 domains),
# so at most SPOT_EXECUTORS land on core, and only 1 while the Spot node is missing. What core keeps for its own
# services at the peak of a batch session with Airflow (vCPU, GiB): requests where the manifests set them, budgets
# where the charts set none, and a margin left free.
SPREAD = {"sources-image-hashes.yaml", "sources-image-stats.yaml"}  # one at a time, each inside the core budget
SPOT_EXECUTORS = 3
CORE_ALLOCATABLE = (2 * 3.92, 2 * 13.0)
CORE_KEPT = {
    "GKE system pods on two nodes (budget; read at pre-flight)": (0.8, 1.5),
    "spark-operator controller and webhook (budget; the chart sets no requests)": (0.2, 0.5),
    "Airflow scheduler, api-server, dag-processor, triggerer (budget; locally 842 MiB in all)": (1.0, 2.0),
    "one small Job at a time (catalog-dump, fuse-check: requests)": (0.1, 0.25),
    "margin left free for the services above": (1.0, 4.0),
}
CORE_SERVICES = ["lake/minio.yaml", "lake/catalog-db.yaml", "lake/valkey.yaml", "airflow/airflow-db.yaml"]


def _requests(path: Path) -> tuple[float, float]:
    cpu = mem = 0.0
    for doc in yaml.safe_load_all(path.read_text()):
        if doc and doc["kind"] in ("Deployment", "StatefulSet"):
            for c in doc["spec"]["template"]["spec"]["containers"]:
                r = c["resources"]["requests"]
                cpu += float(r["cpu"][:-1]) / 1000 if r["cpu"].endswith("m") else float(r["cpu"])
                mem += float(r["memory"][:-2]) / (1024 if r["memory"].endswith("Mi") else 1)
    return cpu, mem


@pytest.mark.parametrize("name", sorted(SPREAD))
def test_spread_executors_have_fixed_limits_and_leave_core_its_budget(name):
    spec = yaml.safe_load((K8S / "batch" / name).read_text())["spec"]
    executor, driver = spec["executor"], spec["driver"]
    assert "nodeSelector" not in executor
    terms = executor["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
    assert terms == [{"matchExpressions": [{"key": "pool", "operator": "In", "values": ["core", "batch"]}]}]
    assert SPOT_TOLERATION in executor["tolerations"]
    # Spark loads the template's container list (a NullPointerException without it) and uses its first entry
    assert executor["template"]["spec"]["containers"] == [{"name": "spark-kubernetes-executor"}]
    (spread,) = executor["template"]["spec"]["topologySpreadConstraints"]
    assert spread["topologyKey"] == "pool" and spread["maxSkew"] == 1 and spread["minDomains"] == 2
    assert spread["whenUnsatisfiable"] == "DoNotSchedule"
    assert spread["labelSelector"]["matchLabels"] == {
        "spark-role": "executor",
        "sparkoperator.k8s.io/app-name": name[:-5],
    }
    # the image bytes a worker may hold (DP_READ_BYTES) fit in the executor's overhead, where the Python worker lives
    env = {e["name"]: e["value"] for e in executor["env"]}
    assert int(env["DP_READ_BYTES"]) <= _gib(executor["memoryOverhead"]) * 1024**3
    # limits equal requests: an executor never takes more CPU or memory than it reserved on core
    assert executor["coreRequest"] == executor["coreLimit"] == str(executor["cores"])
    assert executor["instances"] <= 2 * SPOT_EXECUTORS
    # max skew 1 over two pools: the Spot node takes at most half (rounded down) and at most SPOT_EXECUTORS
    on_core = executor["instances"] - min(executor["instances"] // 2, SPOT_EXECUTORS)
    assert on_core <= SPOT_EXECUTORS
    per = (executor["cores"], _gib(executor["memory"]) + _gib(executor["memoryOverhead"]))
    driver_mem = _gib(driver["memory"]) + max(0.375, 0.1 * _gib(driver["memory"]))  # Spark's default overhead
    kept = [sum(v[i] for v in CORE_KEPT.values()) + sum(_requests(K8S / f)[i] for f in CORE_SERVICES) for i in (0, 1)]
    used = (kept[0] + driver["cores"] + on_core * per[0], kept[1] + driver_mem + on_core * per[1])
    assert used[0] <= CORE_ALLOCATABLE[0] and used[1] <= CORE_ALLOCATABLE[1], used


def test_airflow_passwords_file_is_on_a_writable_volume():
    """The simple auth manager opens its passwords file in append mode; a Secret mount is always read-only."""
    values = yaml.safe_load((ROOT / "deploy" / "helm" / "airflow-values.yaml").read_text())
    path = values["config"]["core"]["simple_auth_manager_passwords_file"]
    api = values["apiServer"]
    volumes = {v["name"]: v for v in api["extraVolumes"]}
    mount = next(m for m in api["extraVolumeMounts"] if path.startswith(m["mountPath"] + "/"))
    assert "emptyDir" in volumes[mount["name"]] and not mount.get("readOnly")
    init = {c["name"]: c for c in api["extraInitContainers"]}["copy-admin-password"]
    sources = {m["name"] for m in init["volumeMounts"]}
    assert mount["name"] in sources
    assert any(volumes[name].get("secret", {}).get("secretName") == "airflow-admin" for name in sources)


def test_dedup_has_at_least_the_memory_of_the_passing_local_run():
    """The full-scale local dedup passed in one JVM with a 4 GiB heap and 3 task slots (docs/gke-runbook.md, Plan
    for session 8): the driver and the executor each get at least that heap, and the executor keeps the 3 slots."""
    spec = yaml.safe_load((K8S / "batch" / "sources-dedup.yaml").read_text())["spec"]
    driver, executor = spec["driver"], spec["executor"]
    assert _gib(driver["memory"]) >= 4 and _gib(executor["memory"]) >= 4
    assert executor["instances"] * executor["cores"] == 3
    assert _gib(executor["memory"]) + _gib(executor["memoryOverhead"]) <= 12
