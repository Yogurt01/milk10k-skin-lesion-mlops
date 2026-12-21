"""lake_batch: ingest (upload + bronze) -> silver -> image statistics -> GX gate -> gold -> Feast materialise ->
snapshot report.

Every job runs in the Spark job image with the same command as its make target (dp_common/runner.py). Design and
decisions: dataplatform/docs/orchestration-design.md.

- Idempotent: on unchanged input no job writes a snapshot, so the snapshot report (last task) prints the same ids and
  digest as the run before.
- GX gate (quality/run_checkpoint.py, run directly): exit 0 -> gold runs; exit 1 (an expectation failed) -> the gate
  fails without retry, gold is upstream_failed and the run fails; any other exit -> retried (infrastructure).
- gx_demo_faults=true: the gate checks a throw-away copy of silver with known faults (lake.gx_faults, made by
  inject_faults.py create) instead of silver, so the run is stopped by the gate while real silver stays untouched;
  drop_faults removes the copy afterwards, whatever the gate did.
- feast_materialize runs in the Feast image (FROM the job image) and writes the three gold feature views to the online
  store (Valkey); it covers the whole time range each run, and the online store skips rows that are not newer, so a
  re-run changes nothing (docs/feature-store-design.md, section 4).
- Live clinic data: silver reads clinic-db as it is now (the stream stage's writer adds rows); `make clinic-reseed`
  (by hand, owner account, never from Airflow) restores the seeded state for reproducible numbers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from airflow.providers.standard.operators.python import BranchPythonOperator
from airflow.sdk import DAG, Param, TriggerRule
from dp_common.params import DATASET_PATTERN, DEFAULT_DATASET
from dp_common.runner import (
    FEAST_SECRET_ENV,
    FEATURE_JOBS,
    INGEST,
    JOBS,
    QUALITY,
    feast_image,
    lake_job,
    spark_submit,
)

DATASET = "{{ params.dataset_id }}"
GATE_NAMESPACE = "{{ 'gx_faults' if params.gx_demo_faults else 'silver' }}"


def choose_gate_input(params: dict, **_) -> list[str]:
    """Demo runs follow both branches (prepare_faults, then the gate); normal runs skip prepare_faults."""
    return ["prepare_faults", "gx_gate"] if params["gx_demo_faults"] else ["gx_gate"]


with DAG(
    dag_id="lake_batch",
    description="Ingest -> silver -> GX gate -> gold on the ISIC sample and the SYNTHETIC clinic database",
    schedule="@daily",
    start_date=datetime(2026, 12, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=1),
        "pool": "spark",  # one slot: never two Spark jobs (up to 3 GB each) at once
    },
    params={
        "dataset_id": Param(
            DEFAULT_DATASET,
            type="string",
            pattern=DATASET_PATTERN,
            description="Package folder under DP_DATA_DIR (its dataset_id in ingest/dataset_releases.csv)",
        ),
        "gx_demo_faults": Param(
            False,
            type="boolean",
            description="Gate a copy of silver with known faults: the run is stopped by GX, real silver is untouched",
        ),
    },
    tags=["lake", "batch", "gx"],
    doc_md=__doc__,
) as dag:
    upload_images = lake_job(
        "upload_images",
        ["python3", f"{INGEST}/upload_images.py", "--package-dir", f"/source/{DATASET}"],
        execution_timeout=timedelta(minutes=20),
    )
    bronze = lake_job(
        "bronze", spark_submit(f"{JOBS}/bronze_isic.py", "--dataset", DATASET), execution_timeout=timedelta(minutes=15)
    )
    silver = lake_job("silver", spark_submit(f"{JOBS}/silver.py"), execution_timeout=timedelta(minutes=20))
    image_stats = lake_job(
        "image_stats",
        spark_submit(f"{JOBS}/image_stats.py", master="local[4]"),
        execution_timeout=timedelta(minutes=30),
    )
    choose = BranchPythonOperator(task_id="choose_gate_input", python_callable=choose_gate_input, pool="default_pool")
    prepare_faults = lake_job(
        "prepare_faults",
        spark_submit(f"{QUALITY}/inject_faults.py", "create"),
        execution_timeout=timedelta(minutes=15),
    )
    gx_gate = lake_job(
        "gx_gate",
        spark_submit(f"{QUALITY}/run_checkpoint.py", "--namespace", GATE_NAMESPACE),
        gate=True,
        trigger_rule=TriggerRule.NONE_FAILED_MIN_ONE_SUCCESS,  # after the branch skipped prepare_faults
        execution_timeout=timedelta(minutes=15),
    )
    gold = lake_job("gold", spark_submit(f"{JOBS}/gold.py"), execution_timeout=timedelta(minutes=15))
    feast_materialize = lake_job(
        "feast_materialize",
        ["python", f"{FEATURE_JOBS}/materialize.py"],
        image=feast_image(),
        secret_env=FEAST_SECRET_ENV,
        bind_mounts={},
        execution_timeout=timedelta(minutes=15),
    )
    snapshot_report = lake_job(
        "snapshot_report", spark_submit(f"{JOBS}/snapshot_report.py"), execution_timeout=timedelta(minutes=10)
    )
    drop_faults = lake_job(
        "drop_faults",
        spark_submit(f"{QUALITY}/inject_faults.py", "drop"),
        trigger_rule=TriggerRule.NONE_SKIPPED,  # demo runs only (skipped with prepare_faults), even after a failed gate
        execution_timeout=timedelta(minutes=10),
    )

    upload_images >> bronze >> silver >> image_stats >> choose >> [prepare_faults, gx_gate]
    prepare_faults >> gx_gate >> gold >> feast_materialize >> snapshot_report
    [prepare_faults, gx_gate] >> drop_faults
