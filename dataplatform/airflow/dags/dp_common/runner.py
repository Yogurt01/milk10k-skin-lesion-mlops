"""One place that turns "run this command in the Spark job image" into an Airflow task.

Every job task of lake_batch is `lake_job(task_id, argv)`. argv is exactly what the make targets run inside the job
image (`docker compose run spark <argv>`), so a task and its make target run the same code the same way. The feature
store task passes `image=feast_image()` (the Feast image: Java 17 runtime, Spark install, Feast) and its own accounts
(`secret_env=FEAST_SECRET_ENV`, no data folders).

DP_RUNNER=docker (default, local): LakeJobOperator, a DockerOperator that talks to the Docker API through the proxy
  `docker-api-proxy` (it allows only the calls used here, docs/orchestration-design.md section 3). The job container
  joins the Compose network of the lake services, gets the two data folders as bind mounts and the lake credentials
  as private environment (not rendered, not logged). Mounts and credentials are read from the scheduler's environment
  when the task runs, so they are never part of the parsed DAG or its rendered fields.
DP_RUNNER=kubernetes (GKE block): the same image and argv in a KubernetesPodOperator in namespace batch, on the core
  pool, under ServiceAccount lake-jobs (Workload Identity, no token mounted). Credentials come from the task's Secret
  (lake-job-credentials, or feast-job-credentials for the Feast task, docs/gke-design.md 4.6). The two data folders
  become Cloud Storage FUSE mounts: /source is the landing bucket's sample/ prefix (read-only), /reports the lake
  bucket's reports/ prefix. Bucket names and image tags hold the project id, so they come from the scheduler's
  environment (ConfigMap airflow-dp-env, deploy/scripts/k8s_secrets.py), never from the repository. Needs
  apache-airflow-providers-cncf-kubernetes (the kubernetes target of airflow/Dockerfile). The GX gate's exit-code
  contract is local only (a pod's exit code is not read), so on GKE the gate task gets retries=0: an expectation
  failure (exit 1) would fail again. The cost: a transient gate failure is not retried on GKE either; the other tasks
  keep their retries for transient errors.
"""

from __future__ import annotations

import os

from dp_common.gate import DATA_FAILURE, PASS, gate_outcome

SPARK_SUBMIT = "/opt/spark/bin/spark-submit"
JOBS = "/opt/dataplatform/jobs"
QUALITY = "/opt/dataplatform/quality"
INGEST = "/opt/dataplatform/ingest"
FEATURE_JOBS = "/opt/dataplatform/feature_repo/jobs"

DOCKER_URL = "tcp://docker-api-proxy:2375"
# The Compose project's default network (compose.yaml sets DP_JOB_NETWORK from the Makefile's PROJECT).
JOB_NETWORK = os.environ.get("DP_JOB_NETWORK", "milk10k-data_default")
JOB_MEMORY = "3g"  # the Compose spark service's limit
# Not secret: the same values as the Compose spark service.
PLAIN_ENV = {"AWS_REGION": "us-east-1", "S3_ENDPOINT": "http://minio:9000"}
# Job variable -> scheduler variable (from dataplatform/.env). The accounts the make targets give the Spark container:
# lake MinIO user, Iceberg catalog database, read-only clinic account. Never the MinIO root or the clinic owner.
SECRET_ENV = {
    "AWS_ACCESS_KEY_ID": "LAKE_S3_ACCESS_KEY",
    "AWS_SECRET_ACCESS_KEY": "LAKE_S3_SECRET_KEY",
    "CATALOG_DB_USER": "CATALOG_DB_USER",
    "CATALOG_DB_PASSWORD": "CATALOG_DB_PASSWORD",
    "CLINIC_READER_USER": "CLINIC_READER_USER",
    "CLINIC_READER_PASSWORD": "CLINIC_READER_PASSWORD",
}
# Feast tasks: the lake's MinIO user and catalog account (offline store), the registry's own role and Valkey. Never
# the clinic accounts; no host folder is mounted.
FEAST_SECRET_ENV = {
    "AWS_ACCESS_KEY_ID": "LAKE_S3_ACCESS_KEY",
    "AWS_SECRET_ACCESS_KEY": "LAKE_S3_SECRET_KEY",
    "CATALOG_DB_USER": "CATALOG_DB_USER",
    "CATALOG_DB_PASSWORD": "CATALOG_DB_PASSWORD",
    "FEAST_REGISTRY_DB_USER": "FEAST_REGISTRY_DB_USER",
    "FEAST_REGISTRY_DB_PASSWORD": "FEAST_REGISTRY_DB_PASSWORD",
    "VALKEY_PASSWORD": "VALKEY_PASSWORD",
}
# Host folders (absolute paths from .env, never committed) -> mount point and mode.
MOUNTS = {"DP_DATA_DIR": ("/source", True), "DP_REPORTS_DIR": ("/reports", False)}

# GKE: the Secret per account set, and what replaces each host folder: scheduler variable naming the bucket, prefix.
K8S_NAMESPACE = "batch"
K8S_SERVICE_ACCOUNT = "lake-jobs"
K8S_SECRETS = {"lake": "lake-job-credentials", "feast": "feast-job-credentials"}
K8S_BUCKETS = {"DP_DATA_DIR": ("DP_LANDING_BUCKET", "sample"), "DP_REPORTS_DIR": ("DP_LAKE_BUCKET", "reports")}
K8S_JOB_UID = 185  # user spark in the Spark and Feast images: owner of the files on the FUSE mounts
K8S_RESOURCES = {"requests": {"cpu": "1", "memory": "3Gi"}, "limits": {"memory": "3Gi"}}  # JOB_MEMORY, as a pod


def spark_submit(script: str, *args: str, master: str | None = None) -> list[str]:
    return [SPARK_SUBMIT, *(["--master", master] if master else []), script, *args]


def job_image() -> str:
    """The Spark job image tagged with the git short sha of its code (make spark-image; DP_JOB_IMAGE from make up)."""
    return os.environ.get("DP_JOB_IMAGE", "milk10k-data/spark:job-image-not-set")


def feast_image() -> str:
    """The Feast image tagged with the git short sha of its code (make feast-image; DP_FEAST_IMAGE from make up)."""
    return os.environ.get("DP_FEAST_IMAGE", "milk10k-data/feast:feast-image-not-set")


def missing_settings(environ: dict[str, str], secret_env: dict[str, str] = SECRET_ENV, mounts=MOUNTS) -> list[str]:
    """Names (never values) of the scheduler settings a job container needs but that are empty."""
    return [name for name in [*secret_env.values(), *mounts] if not environ.get(name)]


def lake_job(task_id: str, argv: list[str], *, gate: bool = False, image: str | None = None, **kwargs):
    if os.environ.get("DP_RUNNER", "docker") == "kubernetes":
        secret_env = kwargs.pop("secret_env", None)
        bind_mounts = kwargs.pop("bind_mounts", None)
        if gate:
            kwargs["retries"] = 0  # a data failure fails again; see the module docstring
        return _kubernetes_job(
            task_id,
            argv,
            image=image,
            secret=k8s_secret_name(secret_env),
            mounts=MOUNTS if bind_mounts is None else bind_mounts,
            **kwargs,
        )
    return LakeJobOperator(task_id=task_id, command=argv, gate=gate, **({"image": image} if image else {}), **kwargs)


def k8s_secret_name(secret_env: dict | None) -> str:
    """The Kubernetes Secret holding a task's account set: the Feast set has its own, every other task the lake one."""
    return K8S_SECRETS["feast"] if secret_env == FEAST_SECRET_ENV else K8S_SECRETS["lake"]


def k8s_volumes(mounts: dict, environ: dict[str, str]) -> list[tuple[str, str, str, str, bool]]:
    """(volume name, bucket, prefix, mount point, read-only) per host folder the task would get locally."""
    volumes = []
    for name, (target, read_only) in mounts.items():
        bucket_variable, prefix = K8S_BUCKETS[name]
        bucket = environ.get(bucket_variable, f"{bucket_variable.lower().replace('_', '-')}-not-set")
        volumes.append((target.strip("/"), bucket, prefix, target, read_only))
    return volumes


def _kubernetes_job(task_id: str, argv: list[str], *, image: str | None, secret: str, mounts: dict, **kwargs):
    from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
    from kubernetes.client import models as k8s

    volumes, volume_mounts = [], []
    for name, bucket, prefix, target, read_only in k8s_volumes(mounts, dict(os.environ)):
        options = f"implicit-dirs,only-dir={prefix},uid={K8S_JOB_UID},gid={K8S_JOB_UID}"
        volumes.append(
            k8s.V1Volume(
                name=name,
                csi=k8s.V1CSIVolumeSource(
                    driver="gcsfuse.csi.storage.gke.io",
                    read_only=read_only,
                    volume_attributes={"bucketName": bucket, "mountOptions": options},
                ),
            )
        )
        volume_mounts.append(k8s.V1VolumeMount(name=name, mount_path=target, read_only=read_only))
    return KubernetesPodOperator(
        task_id=task_id,
        image=image or job_image(),
        cmds=argv[:1],
        arguments=argv[1:],
        namespace=K8S_NAMESPACE,
        in_cluster=True,
        service_account_name=K8S_SERVICE_ACCOUNT,
        automount_service_account_token=False,
        node_selector={"pool": "core"},
        annotations={"gke-gcsfuse/volumes": "true"} if volumes else None,
        env_vars=dict(PLAIN_ENV),
        env_from=[k8s.V1EnvFromSource(secret_ref=k8s.V1SecretEnvSource(name=secret))],
        volumes=volumes,
        volume_mounts=volume_mounts,
        container_resources=k8s.V1ResourceRequirements(**K8S_RESOURCES),
        labels={"dp.stage": "orchestration", "dp.task": task_id},
        on_finish_action="delete_pod",
        get_logs=True,
        do_xcom_push=False,
        **kwargs,
    )


try:  # the host tests import gate/params without Airflow; the DAG files always have it
    from airflow.providers.docker.exceptions import DockerContainerFailedException
    from airflow.providers.docker.operators.docker import DockerOperator
    from airflow.sdk.exceptions import AirflowException, AirflowFailException
except ImportError:  # pragma: no cover - host only
    DockerOperator = object  # type: ignore[assignment,misc]


class LakeJobOperator(DockerOperator):  # type: ignore[misc,valid-type]
    """DockerOperator for one job of the Spark job image; with gate=True it applies the GX gate's exit-code contract.

    secret_env (job variable -> scheduler variable) and bind_mounts (scheduler variable -> (mount point, read-only)) are
    the accounts and host folders the job gets; the defaults are those of the Spark jobs.
    """

    def __init__(
        self, *, gate: bool = False, secret_env: dict | None = None, bind_mounts: dict | None = None, **kwargs
    ):
        defaults = {
            "image": job_image(),
            "docker_url": DOCKER_URL,
            "api_version": "auto",
            "network_mode": JOB_NETWORK,
            "mem_limit": JOB_MEMORY,
            "environment": dict(PLAIN_ENV),
            "mount_tmp_dir": False,
            # The provider's "success"/"force" remove the container in a finally block, before its exit code can be
            # read; this operator removes it itself after reading the code (execute below).
            "auto_remove": "never",
            "do_xcom_push": False,  # job output goes to the task log only
            "tty": False,
            "labels": {"dp.stage": "orchestration", "dp.task": kwargs["task_id"]},
        }
        super().__init__(**{**defaults, **kwargs})
        self.gate = gate
        self.secret_env = SECRET_ENV if secret_env is None else secret_env
        self.bind_mounts = MOUNTS if bind_mounts is None else bind_mounts

    def execute(self, context):
        from docker.types import Mount

        missing = missing_settings(dict(os.environ), self.secret_env, self.bind_mounts)
        if missing:
            raise AirflowException(f"scheduler settings missing (dataplatform/.env): {', '.join(missing)}")
        self._private_environment = {job: os.environ[source] for job, source in self.secret_env.items()}
        self.mounts = [
            Mount(target=target, source=os.environ[name], type="bind", read_only=read_only)
            for name, (target, read_only) in self.bind_mounts.items()
        ]
        self.log.info("job image %s, command %s", self.image, self.command)
        try:
            super().execute(context)
        except DockerContainerFailedException as error:
            code = self._exit_code()
            if not self.gate:
                raise AirflowException(f"job exited with code {code}") from error
            outcome = gate_outcome(code)
            if outcome == DATA_FAILURE:
                raise AirflowFailException(
                    "GX gate: an expectation failed (exit 1); no retry, gold is not run"
                ) from error
            raise AirflowException(f"GX gate: the checkpoint could not run (exit {code}); retried") from error
        finally:
            self._remove_container()
        if self.gate:
            self.log.info("GX gate: %s (exit 0), gold may run", PASS)

    def _container_id(self) -> str | None:
        return (getattr(self, "container", None) or {}).get("Id")

    def _exit_code(self) -> int:
        container_id = self._container_id()
        if not container_id:
            return -1
        return int(self.cli.inspect_container(container_id)["State"]["ExitCode"])

    def _remove_container(self) -> None:
        container_id = self._container_id()
        if container_id:
            self.cli.remove_container(container_id, force=True)
            self.container = None


__all__ = [
    "FEAST_SECRET_ENV",
    "K8S_SECRETS",
    "PASS",
    "LakeJobOperator",
    "feast_image",
    "job_image",
    "k8s_secret_name",
    "k8s_volumes",
    "lake_job",
    "missing_settings",
    "spark_submit",
]
