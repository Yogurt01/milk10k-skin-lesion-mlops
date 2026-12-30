"""multi_source: adapters (bronze) -> silver with the taxonomy gate -> GX gate -> image statistics -> dedup -> gold
and data cards -> Feast materialise of the two multi-source views.

Same runner, image and pool as lake_batch, which this DAG does not change (dataplatform/docs/multi-source.md).
Inputs under DP_DATA_DIR: the snapshot metadata and the collection lists (make fetch-collections); the MILK10k folder
of the main project comes from MILK10K_DATA_DIR, mounted read-only at /milk10k, never copied.

- Taxonomy gate (in silver_sources.py): exit 1 when the map breaks a rule or an image has no mapped label; silver
  writes nothing then, and the run fails without retry (gate=True).
- GX gate (quality/run_source_checks.py): exit 0 -> statistics and the rest run; exit 1 -> fails without retry;
  any other exit -> retried.
- Idempotent: unchanged inputs write no new Iceberg snapshot in bronze or silver (upsert with record_hash), and gold
  appends only changed versions.
- Manual trigger only (no schedule): the inputs change only when the lists are fetched again.
- Local runner only: with DP_RUNNER=kubernetes the DAG is not defined. The full-set run on GKE uses the
  SparkApplications of deploy/k8s/batch/ (deploy/README.md), which read the images from the bucket, not a folder.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from airflow.sdk import DAG
from dp_common.runner import FEAST_SECRET_ENV, FEATURE_JOBS, JOBS, MOUNTS, QUALITY, feast_image, lake_job, spark_submit

SNAPSHOT_METADATA = "/source/isic_archive_snapshot/ISIC_metadata.parquet"
LISTS = "/source/isic_collections"
WITH_MILK10K = {**MOUNTS, "MILK10K_DATA_DIR": ("/milk10k", True)}

if os.environ.get("DP_RUNNER", "docker") != "kubernetes":
    with DAG(
        dag_id="multi_source",
        description="ISIC sources -> one bronze table -> shared taxonomy (gated) -> GX -> dedup -> gold, data cards",
        schedule=None,
        start_date=datetime(2026, 12, 1, tzinfo=UTC),
        catchup=False,
        max_active_runs=1,
        is_paused_upon_creation=True,
        default_args={"retries": 2, "retry_delay": timedelta(minutes=1), "pool": "spark"},
        tags=["lake", "multi-source", "gx"],
        doc_md=__doc__,
    ) as dag:
        bronze = lake_job(
            "bronze_sources",
            spark_submit(f"{JOBS}/bronze_sources.py", "--metadata", SNAPSHOT_METADATA, "--lists", LISTS),
            execution_timeout=timedelta(minutes=30),
        )
        silver = lake_job(
            "silver_sources",
            spark_submit(f"{JOBS}/silver_sources.py", "--milk10k-labels", "/milk10k/train_metadata.csv"),
            gate=True,  # the taxonomy gate: an unmapped label fails again on retry
            bind_mounts=WITH_MILK10K,
            execution_timeout=timedelta(minutes=30),
        )
        gx_gate = lake_job(
            "gx_sources",
            spark_submit(f"{QUALITY}/run_source_checks.py"),
            gate=True,
            execution_timeout=timedelta(minutes=20),
        )
        image_stats = lake_job(
            "source_image_stats",
            spark_submit(f"{JOBS}/source_image_stats.py", "--milk10k-root", "/milk10k", master="local[4]"),
            bind_mounts=WITH_MILK10K,
            execution_timeout=timedelta(minutes=45),
        )
        image_hashes = lake_job(
            "source_image_hashes",
            spark_submit(f"{JOBS}/source_image_hashes.py", "--milk10k-root", "/milk10k", master="local[4]"),
            bind_mounts=WITH_MILK10K,
            execution_timeout=timedelta(minutes=30),
        )
        dedup = lake_job(
            "source_dedup", spark_submit(f"{JOBS}/source_dedup.py"), execution_timeout=timedelta(minutes=30)
        )
        gold = lake_job(
            "gold_sources", spark_submit(f"{JOBS}/gold_sources.py"), execution_timeout=timedelta(minutes=20)
        )
        feast_materialize = lake_job(
            "feast_materialize_sources",
            ["python", f"{FEATURE_JOBS}/materialize.py", "--views", "sources"],
            image=feast_image(),
            secret_env=FEAST_SECRET_ENV,
            bind_mounts={},
            execution_timeout=timedelta(minutes=15),
        )

        bronze >> silver >> gx_gate >> image_stats >> image_hashes >> dedup >> gold >> feast_materialize
