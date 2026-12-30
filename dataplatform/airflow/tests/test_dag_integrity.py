"""lake_batch parses without import errors and has the shape, settings and commands the design note describes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from airflow.dag_processing.dagbag import DagBag
from airflow.exceptions import ParamValidationError
from airflow.sdk.exceptions import AirflowException, AirflowFailException
from conftest import DAGS
from dp_common import runner
from dp_common.runner import LakeJobOperator

JOB_IMAGE = "milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12-test"
FEAST_IMAGE = "milk10k-data/feast:0.69.0-py3.12-test"


@pytest.fixture(scope="module")
def dagbag():
    return DagBag(dag_folder=str(DAGS))


@pytest.fixture(scope="module")
def dag(dagbag):
    return dagbag.dags["lake_batch"]


def test_no_import_errors_and_only_the_two_dags(dagbag):
    assert dagbag.import_errors == {}
    assert sorted(dagbag.dag_ids) == ["lake_batch", "multi_source"]


def test_schedule_and_run_settings(dag):
    assert dag.schedule == "@daily"  # CronTriggerTimetable "0 0 * * *" in Airflow 3
    assert type(dag.timetable).__name__ == "CronTriggerTimetable"
    assert dag.catchup is False
    assert dag.max_active_runs == 1
    assert dag.is_paused_upon_creation is True
    assert dag.params["gx_demo_faults"] is False
    assert dag.params["dataset_id"] == "isic2018_task3_train"


def test_task_order(dag):
    def down(task_id):
        return sorted(dag.get_task(task_id).downstream_task_ids)

    assert down("upload_images") == ["bronze"]
    assert down("bronze") == ["silver"]
    assert down("silver") == ["image_stats"]
    assert down("image_stats") == ["choose_gate_input"]
    assert down("choose_gate_input") == ["gx_gate", "prepare_faults"]
    assert down("prepare_faults") == ["drop_faults", "gx_gate"]
    assert down("gx_gate") == ["drop_faults", "gold"]
    assert down("gold") == ["feast_materialize"]
    assert down("feast_materialize") == ["snapshot_report"]
    assert down("snapshot_report") == []
    assert down("drop_faults") == []


def test_trigger_rules(dag):
    assert dag.get_task("gx_gate").trigger_rule == "none_failed_min_one_success"
    assert dag.get_task("drop_faults").trigger_rule == "none_skipped"
    assert dag.get_task("gold").trigger_rule == "all_success"


def test_job_tasks_share_image_pool_retries_and_proxy(dag):
    jobs = [task for task in dag.tasks if isinstance(task, LakeJobOperator)]
    assert len(jobs) == 10
    for task in jobs:
        assert task.image == (FEAST_IMAGE if task.task_id == "feast_materialize" else JOB_IMAGE)
        assert task.pool == "spark"
        assert task.retries == 2
        assert task.docker_url == "tcp://docker-api-proxy:2375"
        assert task.network_mode == "milk10k-data_default"
        assert task.mem_limit == "3g"
        assert task.auto_remove == "never"
        assert task.execution_timeout is not None
        assert task.mounts == []  # built when the task runs, never part of the parsed DAG
        assert "AWS_SECRET_ACCESS_KEY" not in task.environment
    assert [task.task_id for task in jobs if task.gate] == ["gx_gate"]


def test_feast_materialize_gets_only_the_feature_store_accounts(dag):
    task = dag.get_task("feast_materialize")
    assert task.secret_env == runner.FEAST_SECRET_ENV
    assert set(task.secret_env) == {
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "CATALOG_DB_USER", "CATALOG_DB_PASSWORD",
        "FEAST_REGISTRY_DB_USER", "FEAST_REGISTRY_DB_PASSWORD", "VALKEY_PASSWORD",
    }  # fmt: skip
    assert task.bind_mounts == {}  # no host folder
    assert dag.get_task("gold").secret_env == runner.SECRET_ENV


def test_commands_are_the_make_targets_argv(dag):
    def render(task_id, **params):
        task = dag.get_task(task_id)
        context = {"params": {"dataset_id": "isic2018_task3_train", "gx_demo_faults": False, **params}}
        return task.render_template(task.command, context)

    submit = "/opt/spark/bin/spark-submit"
    assert render("upload_images") == [
        "python3",
        "/opt/dataplatform/ingest/upload_images.py",
        "--package-dir",
        "/source/isic2018_task3_train",
    ]
    assert render("bronze") == [submit, "/opt/dataplatform/jobs/bronze_isic.py", "--dataset", "isic2018_task3_train"]
    assert render("silver") == [submit, "/opt/dataplatform/jobs/silver.py"]
    assert render("image_stats") == [submit, "--master", "local[4]", "/opt/dataplatform/jobs/image_stats.py"]
    assert render("gx_gate")[-2:] == ["--namespace", "silver"]
    assert render("gx_gate", gx_demo_faults=True)[-2:] == ["--namespace", "gx_faults"]
    assert render("prepare_faults")[-1] == "create"
    assert render("drop_faults")[-1] == "drop"
    assert render("gold") == [submit, "/opt/dataplatform/jobs/gold.py"]
    assert render("feast_materialize") == ["python", "/opt/dataplatform/feature_repo/jobs/materialize.py"]
    assert render("snapshot_report") == [submit, "/opt/dataplatform/jobs/snapshot_report.py"]


def test_branch_follows_the_demo_flag(dag):
    choose = dag.get_task("choose_gate_input").python_callable
    assert choose(params={"gx_demo_faults": False}) == ["gx_gate"]
    assert choose(params={"gx_demo_faults": True}) == ["prepare_faults", "gx_gate"]


def test_dataset_param_refuses_paths(dag):
    param = dag.params.get_param("dataset_id")
    param.resolve("isic2018_task3_train")
    for bad in ["../etc", "a/b", "ISIC", "x y"]:
        with pytest.raises(ParamValidationError):
            param.resolve(bad)


class FakeClient:
    """The Docker API calls DockerOperator makes, with a chosen exit code."""

    def __init__(self, exit_code):
        self.exit_code, self.removed, self.created, self.calls = exit_code, [], None, []

    def images(self, name):
        return [{"Id": "sha256:x"}]

    def create_host_config(self, **kwargs):
        return kwargs

    def create_container(self, **kwargs):
        self.created = kwargs
        return {"Id": "c1"}

    def attach(self, **kwargs):
        return iter([b"job output\n"])

    def start(self, container_id):
        pass

    def wait(self, container_id):
        return {"StatusCode": self.exit_code}

    def inspect_container(self, container_id):
        self.calls.append("inspect")
        return {"State": {"ExitCode": self.exit_code}}

    def remove_container(self, container_id, force=False):
        self.calls.append("remove")
        self.removed.append(container_id)


SETTINGS = {
    "DP_DATA_DIR": "/data/source",
    "DP_REPORTS_DIR": "/data/reports",
    "LAKE_S3_ACCESS_KEY": "k",
    "LAKE_S3_SECRET_KEY": "s",
    "CATALOG_DB_USER": "u",
    "CATALOG_DB_PASSWORD": "p",
    "CLINIC_READER_USER": "r",
    "CLINIC_READER_PASSWORD": "q",
}


def run_task(monkeypatch, exit_code, gate, settings=SETTINGS):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    client = FakeClient(exit_code)
    task = LakeJobOperator(task_id="t", command=["true"], gate=gate)
    monkeypatch.setattr(LakeJobOperator, "cli", property(lambda self: client))
    monkeypatch.setattr(LakeJobOperator, "hook", property(lambda self: SimpleNamespace(get_conn=lambda: client)))
    task.execute({})
    return task, client


def test_successful_job_gets_mounts_and_credentials_at_run_time(monkeypatch):
    task, client = run_task(monkeypatch, 0, gate=False)
    env = client.created["environment"]
    assert env["AWS_SECRET_ACCESS_KEY"] == "s" and env["CLINIC_READER_USER"] == "r" and env["AWS_REGION"]
    mounts = {m["Target"]: (m["Source"], m["ReadOnly"]) for m in client.created["host_config"]["mounts"]}
    assert mounts == {"/source": ("/data/source", True), "/reports": ("/data/reports", False)}
    assert client.removed == ["c1"]


@pytest.mark.parametrize(
    ("exit_code", "gate", "error"),
    [
        (1, True, AirflowFailException),
        (2, True, AirflowException),
        (137, True, AirflowException),
        (1, False, AirflowException),
    ],
)
def test_exit_codes_map_to_fail_or_retry(monkeypatch, exit_code, gate, error):
    with pytest.raises(error) as raised:
        run_task(monkeypatch, exit_code, gate)
    # Only the gate's exit 1 stops retries; everything else is retried.
    assert isinstance(raised.value, AirflowFailException) == (gate and exit_code == 1)


def test_failed_container_is_removed_after_its_exit_code_is_read(monkeypatch):
    clients = []
    original = FakeClient.__init__

    def init(self, exit_code):
        original(self, exit_code)
        clients.append(self)

    monkeypatch.setattr(FakeClient, "__init__", init)
    with pytest.raises(AirflowFailException):
        run_task(monkeypatch, 1, gate=True)
    assert clients[0].calls == ["inspect", "remove"]


def test_missing_settings_are_named_and_no_container_starts(monkeypatch):
    with pytest.raises(AirflowException, match="CLINIC_READER_PASSWORD"):
        run_task(
            monkeypatch, 0, gate=False, settings={k: v for k, v in SETTINGS.items() if k != "CLINIC_READER_PASSWORD"}
        )
    assert runner.missing_settings({}) == list(runner.SECRET_ENV.values()) + list(runner.MOUNTS)


def test_feast_task_gets_its_accounts_and_no_mounts_at_run_time(monkeypatch):
    feast = {"FEAST_REGISTRY_DB_USER": "f", "FEAST_REGISTRY_DB_PASSWORD": "g", "VALKEY_PASSWORD": "v"}
    for name, value in {**SETTINGS, **feast}.items():
        monkeypatch.setenv(name, value)
    client = FakeClient(0)
    task = LakeJobOperator(task_id="f", command=["true"], secret_env=runner.FEAST_SECRET_ENV, bind_mounts={})
    monkeypatch.setattr(LakeJobOperator, "cli", property(lambda self: client))
    monkeypatch.setattr(LakeJobOperator, "hook", property(lambda self: SimpleNamespace(get_conn=lambda: client)))
    task.execute({})
    env = client.created["environment"]
    assert env["VALKEY_PASSWORD"] == "v" and env["FEAST_REGISTRY_DB_USER"] == "f" and env["CATALOG_DB_USER"] == "u"
    assert "CLINIC_READER_USER" not in env and "CLINIC_READER_PASSWORD" not in env
    assert client.created["host_config"]["mounts"] == []
