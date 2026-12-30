"""multi_source parses, runs its jobs in order with the lake_batch runner settings, gates twice, and mounts the
MILK10k folder read-only only where a job reads it."""

from __future__ import annotations

import pytest
from airflow.dag_processing.dagbag import DagBag
from conftest import DAGS
from dp_common import runner
from dp_common.runner import LakeJobOperator

SUBMIT = "/opt/spark/bin/spark-submit"
ORDER = ["bronze_sources", "silver_sources", "gx_sources", "source_image_stats", "source_image_hashes", "source_dedup",
         "gold_sources", "feast_materialize_sources"]  # fmt: skip


@pytest.fixture(scope="module")
def dag():
    dagbag = DagBag(dag_folder=str(DAGS))
    assert dagbag.import_errors == {}
    return dagbag.dags["multi_source"]


def test_manual_trigger_one_run_paused(dag):
    assert dag.schedule is None and dag.catchup is False
    assert dag.max_active_runs == 1 and dag.is_paused_upon_creation is True


def test_tasks_run_in_one_chain(dag):
    assert [t.task_id for t in sorted(dag.tasks, key=lambda t: ORDER.index(t.task_id))] == ORDER
    for first, second in zip(ORDER, ORDER[1:], strict=False):
        assert dag.get_task(first).downstream_task_ids == {second}


def test_both_gates_fail_without_retry_on_data_and_jobs_share_the_spark_pool(dag):
    jobs = [t for t in dag.tasks if isinstance(t, LakeJobOperator)]
    assert len(jobs) == 8
    assert sorted(t.task_id for t in jobs if t.gate) == ["gx_sources", "silver_sources"]
    for task in jobs:
        assert task.pool == "spark" and task.retries == 2 and task.execution_timeout is not None
        assert task.mounts == [] and "AWS_SECRET_ACCESS_KEY" not in task.environment


def test_only_silver_statistics_and_hashes_mount_the_milk10k_folder_read_only(dag):
    for task in dag.tasks:
        if task.task_id in ("silver_sources", "source_image_stats", "source_image_hashes"):
            assert task.bind_mounts["MILK10K_DATA_DIR"] == ("/milk10k", True)
        elif task.task_id == "feast_materialize_sources":
            assert task.bind_mounts == {} and task.secret_env == runner.FEAST_SECRET_ENV
        else:
            assert task.bind_mounts == runner.MOUNTS


def test_commands_are_the_make_targets_argv(dag):
    def argv(task_id):
        task = dag.get_task(task_id)
        return task.render_template(task.command, {"params": {}})

    assert argv("bronze_sources") == [SUBMIT, "/opt/dataplatform/jobs/bronze_sources.py", "--metadata",
                                      "/source/isic_archive_snapshot/ISIC_metadata.parquet", "--lists",
                                      "/source/isic_collections"]  # fmt: skip
    assert argv("silver_sources")[-2:] == ["--milk10k-labels", "/milk10k/train_metadata.csv"]
    assert argv("source_image_stats")[:3] == [SUBMIT, "--master", "local[4]"]
    assert argv("source_image_hashes")[-2:] == ["--milk10k-root", "/milk10k"]
    assert argv("gx_sources") == [SUBMIT, "/opt/dataplatform/quality/run_source_checks.py"]
    assert argv("feast_materialize_sources")[-2:] == ["--views", "sources"]


def test_missing_milk10k_setting_is_named(monkeypatch):
    monkeypatch.delenv("MILK10K_DATA_DIR", raising=False)
    names = runner.missing_settings({"DP_DATA_DIR": "x", "DP_REPORTS_DIR": "y"}, {}, {**runner.MOUNTS,
                                    "MILK10K_DATA_DIR": ("/milk10k", True)})  # fmt: skip
    assert names == ["MILK10K_DATA_DIR"]
