"""lake_batch with DP_RUNNER=kubernetes: every job task is a KubernetesPodOperator with the task's Secret and the FUSE
volumes that replace the host folders (docs/gke-design.md 4.5). Runs in the kubernetes image target plus pytest
(make test-dags-kubernetes); skipped where the cncf-kubernetes provider is missing."""

from __future__ import annotations

import pytest

pytest.importorskip("airflow.providers.cncf.kubernetes")

from airflow.dag_processing.dagbag import DagBag  # noqa: E402
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator  # noqa: E402
from conftest import DAGS  # noqa: E402
from dp_common import runner  # noqa: E402

LANDING, LAKE = "example-dp-landing", "example-dp-lake"


@pytest.fixture
def dag(monkeypatch):
    monkeypatch.setenv("DP_RUNNER", "kubernetes")
    monkeypatch.setenv("DP_LANDING_BUCKET", LANDING)
    monkeypatch.setenv("DP_LAKE_BUCKET", LAKE)
    dagbag = DagBag(dag_folder=str(DAGS))
    assert dagbag.import_errors == {}
    return dagbag.dags["lake_batch"]


def _volumes(task) -> dict:
    return {
        v.name: (v.csi.volume_attributes["bucketName"], v.csi.volume_attributes["mountOptions"], v.csi.read_only)
        for v in task.volumes
    }


def test_every_job_task_is_a_pod_in_batch_on_core_without_a_token(dag):
    jobs = [t for t in dag.tasks if t.task_id != "choose_gate_input"]
    assert len(jobs) == 10
    for task in jobs:
        assert isinstance(task, KubernetesPodOperator), task.task_id
        assert task.namespace == "batch"
        assert task.service_account_name == "lake-jobs"
        assert task.automount_service_account_token is False
        assert task.node_selector == {"pool": "core"}
        assert task.pool == "spark"


def test_spark_tasks_get_the_lake_secret_and_both_fuse_mounts(dag):
    bronze = dag.get_task("bronze")
    assert [e.secret_ref.name for e in bronze.env_from] == ["lake-job-credentials"]
    assert bronze.annotations == {"gke-gcsfuse/volumes": "true"}
    volumes = _volumes(bronze)
    assert volumes["source"][0] == LANDING and "only-dir=sample" in volumes["source"][1] and volumes["source"][2]
    assert volumes["reports"][0] == LAKE and "only-dir=reports" in volumes["reports"][1] and not volumes["reports"][2]
    mounts = {m.mount_path: m.read_only for m in bronze.volume_mounts}
    assert mounts == {"/source": True, "/reports": False}
    assert bronze.arguments[0].endswith("bronze_isic.py")


def test_feast_task_gets_its_own_secret_and_no_folder(dag):
    feast = dag.get_task("feast_materialize")
    assert [e.secret_ref.name for e in feast.env_from] == ["feast-job-credentials"]
    assert feast.volumes == [] and feast.volume_mounts == []
    assert not feast.annotations
    assert feast.image.endswith("-test") and "feast" in feast.image


def test_unset_bucket_names_are_visible_not_silent():
    volumes = runner.k8s_volumes(runner.MOUNTS, {})
    assert {v[1] for v in volumes} == {"dp-landing-bucket-not-set", "dp-lake-bucket-not-set"}


def test_gate_is_not_retried_on_gke_but_the_other_jobs_are(dag):
    assert dag.get_task("gx_gate").retries == 0
    for task_id in ("upload_images", "bronze", "silver", "gold", "feast_materialize", "snapshot_report"):
        assert dag.get_task(task_id).retries == 2, task_id
