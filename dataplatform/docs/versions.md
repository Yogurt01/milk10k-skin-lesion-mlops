# Pinned versions (lake stage)

Checked on 2026-12-16 against the registries and release pages below. Images are pinned by **index digest** (multi-arch manifest list), so the same reference works on amd64 and arm64; the amd64 manifest digest is listed for checking with `docker inspect`. Jars are pinned by version and checksum.

## Container images

| Component | Version | Pinned reference | Source |
|---|---|---|---|
| MinIO server | `RELEASE.2026-12-14T00-10-59Z` (from `minio --version`; image built 2026-12-15) | `cgr.dev/chainguard/minio@sha256:28f164c066f5ed71e8735361910308da83c38782dd239e9a1218f515063a4f9c` (amd64 `sha256:a27aa0c25e345469d280f6d9019d4ec9391542584b97ea3ef75ea1a25a8b5e64`) | <https://images.chainguard.dev/directory/image/minio/versions> (tag `latest`) |
| MinIO client image (not used) | not stamped: `mc --version` prints `DEVELOPMENT.GOGET`; image built 2026-12-15 | `cgr.dev/chainguard/minio-client@sha256:22eb4134f7aeea47620be87eb369e39734a19aa4bd7914d58391e70c7b483dd0` (amd64 `sha256:533e1779571ac2dcae80e7a758ede7ed2a8876b2e30ee65da6270c5c2c9d38a7`) | <https://images.chainguard.dev/directory/image/minio-client/versions> (tag `latest`) |
| Trino | 484 (latest stable; released 2026-10-16, image 2026-11-30; Java 25 in the image) | `trinodb/trino@sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1` (tag `484`; amd64 `sha256:53ae4217c7cf8447d620ac5d84c3d1f5b1f60677d1fd369ee5b6572fb08bceae`) | <https://github.com/trinodb/trino/releases/tag/484>, <https://hub.docker.com/r/trinodb/trino/tags> |
| Spark (base of the job image) | 4.1.4, Scala 2.13, Java 17 (17.0.21), Python 3, Ubuntu 22.04 | `spark@sha256:040e86d283e691901993de44750ba6a37226272f6c551700b4e6a7389959e52f` (tag `4.1.4-scala2.13-java17-python3-ubuntu`; amd64 `sha256:c2a5af8e5bf90d2093a057dd6712eaa11884aa47e8544987cff7d92fd885b36a`) | <https://hub.docker.com/_/spark> (Docker Official Image), <https://dlcdn.apache.org/spark/> |
| Spark (base of the job image, since the image split) | the same Spark 4.1.4 build in the variant **without the system Python** (Scala 2.13, Java 17, Ubuntu); the jobs never used the system Python 3.10 (they run on CPython 3.12.14 in `/opt/venv`), and this variant saves its 351 MB `apt-get install python3 python3-pip` layer | `spark@sha256:79ad1cae2e24519eed7409eb40bf7e2ef67dcde5a2fd14bf15ea076ed1f3c597` (tag `4.1.4-scala2.13-java17-ubuntu`; the index digest read from Docker Hub, where the `-python3-` tag still resolves to the digest pinned above) | <https://hub.docker.com/_/spark> |
| PostgreSQL (Iceberg JDBC catalog) | 18.7 on Alpine 3.25 | `postgres@sha256:5a7b763f3942d5a6fb42d1d966db8b86de69dfb6ebe7a95670231bc110622a9d` (tag `18.7-alpine3.25`) | <https://hub.docker.com/_/postgres> (Docker Official Image) |

The MinIO client image is pinned here for reference only: by decision the `minio-init` service runs on the MinIO **server** image (same digest as `minio`), which contains `bash` and `mc`; one image, one digest to re-pin.

Digests were read with `docker buildx imagetools inspect <image>:<tag>`; image users with `docker buildx imagetools inspect --format '{{json .Image}}'`: MinIO and mc run as UID `65532`, Trino as `trino`, Spark as `spark`. No Bitnami images.

## Jars (added to the Spark job image)

| Jar | Version | Bytes | Published checksum (Maven Central) | Source |
|---|---|---:|---|---|
| `iceberg-spark-runtime-4.1_2.13` | 1.12.0 | 48,309,426 | sha512 `ac1e2cb00970309f0c6bf241fabf334aef373c1f3e3b443181d429d5f2c0903ace47df9cfc1d55c95807a096cf405ae0a8868831b9e9eb5696dfdb6380587f38` | <https://repo1.maven.org/maven2/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/> |
| `iceberg-aws-bundle` (S3FileIO and the AWS SDK v2) | 1.12.0 | 69,034,612 | sha512 `b01456f80142c8837004e31329a0f40db8a9d44917a4a694cb7d8d6d3a68cb20c61e6f7788fa1bdcb95c0edf724322b49667d6f9ef60fc9cc46da5c24ce5c7de` | <https://repo1.maven.org/maven2/org/apache/iceberg/iceberg-aws-bundle/1.12.0/> |
| `postgresql` (JDBC driver) | 42.7.15 | 1,223,422 | sha1 `b914f940d45e3a661e9faab38b0091f432b65c27` (Maven publishes no sha256/sha512 for it; the sha256 pinned in the Dockerfile was computed after the sha1 check) | <https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.15/> |
| `iceberg-gcp-bundle` (Google Cloud Storage client for `GCSFileIO`; the `GCSFileIO` class itself is in the runtime jar) | 1.12.0 | 72,090,879 | sha1 `12c25b525de69a71f56c1174b8390477d9898d3f` (matched; sha256 pinned in the Dockerfile `8ca80292913a5868ccad3d87dc9b1f27aedfe25dd90ec1bcf2b0cc98cf5ee286`) | <https://repo1.maven.org/maven2/org/apache/iceberg/iceberg-gcp-bundle/1.12.0/> |
| `gcs-connector` shaded (Hadoop `gs://` file system, for raw objects read by path on GKE) | 4.0.12 (published 2026-12-03, the newest) | 44,548,159 | sha1 `43de75d003e00fa8a6760aca9e1c50d66aadbc66` (matched; sha256 pinned `9dbbe8f0c97cf4b39a23f16960ff9e1c1bfd2a3fa3d7a0e22a31ab44450fad38`) | <https://repo1.maven.org/maven2/com/google/cloud/bigdataoss/gcs-connector/4.0.12/>; checked locally: `GoogleHadoopFileSystem` loads with Spark's Hadoop 3.4.2 client jars and Java 17; a real `gs://` read is a session-1 check |

Python packages of the lake-stage job image (since the batch stage: exported from `dataplatform/uv.lock`, see below): boto3 1.45.1, botocore 1.45.1, s3transfer 0.19.4, jmespath 1.1.0, python-dateutil 3.0.0, six 1.17.0, tzdata 2026.6, urllib3 2.8.1 (<https://pypi.org/project/boto3/1.45.1/>).

Trino needs no added jar: Trino 484 bundles Iceberg **1.12.0** (`dep.iceberg.version` in its `pom.xml` at tag 484, <https://github.com/trinodb/trino/blob/484/pom.xml>) and the PostgreSQL driver (runtime dependency of `plugin/trino-iceberg`). Both engines therefore use the same Iceberg library version.

## Why these versions

- **Trino 484, not 483:** 484 is the newest GitHub release (2026-10-16) and Docker tag. Note: Maven Central lists `trino-server` only up to 476 (Trino stopped publishing it there), so the GitHub release list and Docker Hub are the sources of truth.
- **Iceberg 1.12.0:** newest release (2026-09-30, <https://github.com/apache/iceberg/releases/tag/apache-iceberg-1.12.0>); 1.11.0 is the previous one.
- **Spark 4.1.4, not 4.2 or 4.3:** Spark 4.3.0 and 4.2.1 exist, but Iceberg 1.12.0 publishes Spark runtimes only for 3.5, 4.0 and 4.1 (Maven Central returns 404 for `iceberg-spark-runtime-4.2_2.13` and `-4.3_2.13`; <https://iceberg.apache.org/multi-engine-support/> lists 4.1 as maintained since 1.11.0). 4.1.4 is the newest 4.1 patch release. Java 17 rather than 21: it is the default variant of the official 4.1.4 image.
- **PostgreSQL 18.7, not 19.0:** 19.0 is also published (`postgres:19.0-alpine3.25@sha256:c11abae8b93955fd349fc6aa13cb13b950b8dd7a9317ed11d48f87446a2e641b`). The catalog holds a few rows; the mature 18.x line is the safer pick. It can still be changed.
- **MinIO from Chainguard (D7):** only `latest` and `latest-dev` are free; every dated tag needs a subscription, so the digest of today's `latest` is pinned. The server image is not shell-less: it contains `bash`, coreutils and `mc`. The client image `minio-client:latest` has no shell (checked: `docker run --entrypoint /bin/sh` fails).

## Chainguard free tier and digests (spec Q5)

Read on 2026-12-16:

- Pulling by digest is the documented way to pin a build: "A digest identifies one build and keeps identifying that same build even after the tag that pointed to it has moved on" (<https://www.chainguard.dev/docs/chainguard/containers/troubleshooting/container-version-troubleshooting.md>). A pinned digest "stops receiving patches" (same page).
- **Free images and old digests (checked against Chainguard's documentation):** free images are public and can be pulled without authentication; they are limited to the latest builds, tagged `latest` and `latest-dev` (images categories page, <https://edu.chainguard.dev/chainguard/containers/about/images-categories/>). Pulling by digest works on every tier, and old digests are not deleted (Chainguard blog, "How I learned to stop worrying and love the latest tag", <https://www.chainguard.dev/unchained/how-i-learned-to-stop-worrying-and-love-the-latest-tag>). So the pinned digest stays pullable; it only stops receiving patches.
- **Checked in practice:** the first GKE session pulled the pinned digest directly from `cgr.dev` on the cluster nodes, without a login and without a mirror ([gke-sessions.md](gke-sessions.md), session 1).
- **Mirroring:** the Starter (self-serve) plan says "The self-serve plans' terms don't allow mirroring Chainguard images into a repository manager, such as JFrog Artifactory" (<https://www.chainguard.dev/docs/chainguard/containers/reference/starter.md>). Nothing found for anonymous free pulls copied to Google Artifact Registry. Working assumption for S5: pull from `cgr.dev` directly, do not mirror.
- **Rate limits:** unauthenticated access is "subject to applicable rate limits and usage restrictions", no numbers given (<https://www.chainguard.dev/legal/terms-of-use>, section 5.1).
- Mitigation: the digest is recorded here and in the Compose file; the image stays in the local Docker cache. If a pull by digest fails later, re-pin to the then-current `latest` digest, record the change here, and re-run the lake checks.

## Re-pin procedure for the Chainguard MinIO digest

Old digests are not deleted (above), so a re-pin is for picking up patches, or for the case that a pull by digest fails anyway (`manifest unknown`). Then:

1. Read the digest of today's `latest` (index digest, multi-arch):
   `docker buildx imagetools inspect cgr.dev/chainguard/minio:latest` → the line `Digest: sha256:...`.
2. Read the version it contains: `docker run --rm cgr.dev/chainguard/minio@sha256:<new> --version`.
3. Change the digest in the `x-minio-image` anchor at the top of `dataplatform/compose/compose.yaml` (used by `minio` and `minio-init`) and in the GKE manifests that use the same image: `deploy/k8s/lake/minio.yaml`, `deploy/k8s/lake/minio-init.yaml`, `deploy/k8s/batch/minio-check.yaml` and `deploy/k8s/batch/fuse-check.yaml` (`grep -rl chainguard/minio deploy/k8s` lists them). Update the MinIO row of the table above (version, digest, amd64 digest from step 1, date).
4. Re-run the checks: `make -C dataplatform config PROFILE=lake`; `make -C dataplatform down PROFILE=lake && make -C dataplatform up PROFILE=lake` (MinIO healthy, `minio-init` exit 0, re-run idempotent); `docker inspect milk10k-data-minio-1 --format '{{.Config.Image}} {{.Config.User}}'` (new digest, `65532:65532`); `make -C dataplatform catalog-check` (both engines still read and write through MinIO); and, once bronze exists, the ingest re-run (0 uploads, 0 rows).
5. Commit the changed files with a one-line message (e.g. "Re-pin the MinIO image to the current digest").

Same steps for the other images when a newer release is adopted (Trino, Spark, PostgreSQL); for Spark also rebuild with `make -C dataplatform spark-image`. The S5 GKE values must use the same digest as Compose.

## Built image

| Image | Tag | Built from | Content added |
|---|---|---|---|
| Spark job image | `milk10k-data/spark:4.1.4-iceberg1.12.0` (local only, not pushed) | `dataplatform/spark/Dockerfile` (`FROM` the Spark digest above) | the three jars above, fetched from Maven Central with `ADD --checksum=sha256:...` (sha256 of the iceberg jars checked against Maven's sha512, of the driver against Maven's sha1, on 2026-12-16): `iceberg-spark-runtime-4.1_2.13-1.12.0.jar` `3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82`, `iceberg-aws-bundle-1.12.0.jar` `dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957`, `postgresql-42.7.15.jar` `9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881`; `spark-defaults.conf`, `log4j2.properties`; boto3 and its dependencies (hash-checked) |

## Batch stage (built 2026-12-17)

**Python in the job image: CPython 3.12.14** (batch design §9.7). The base Spark image ships Python 3.10.12, which is end-of-life (final release 3.10.22, October 2026). The image keeps the pinned Spark 4.1.4 base (Java 17, the three jars), and installs CPython 3.12.14 with uv into `/opt/python`, a venv `/opt/venv` with the locked packages, and sets `PYSPARK_PYTHON` / `PYSPARK_DRIVER_PYTHON` to it (checked: driver and Python workers report 3.12.14; a pandas UDF and an Iceberg write run; the bronze re-run on 3.12 writes nothing and keeps both snapshot ids, so the row hashes did not change).

| Component | Version | Pinned reference | Source |
|---|---|---|---|
| uv (build stage only; removed from the final image) | 0.12.5 | `ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1` | <https://github.com/astral-sh/uv/pkgs/container/uv> |
| CPython (job image and host environment's minor) | 3.12.14 | `uv python install 3.12.14`: a python-build-standalone build whose sha256 is checked by uv 0.12.5 against its built-in list | <https://www.python.org/downloads/release/python-31214/>, <https://github.com/astral-sh/python-build-standalone/releases> |
| Job image | `milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12` (local, 3.5 GB) | built from `dataplatform/spark/Dockerfile` | |

**Python packages** come from the uv project `dataplatform/pyproject.toml` + `dataplatform/uv.lock` (53 packages for the host with the `dev` and `spark` groups); `make -C dataplatform lock` exports `spark/requirements.txt` (45 packages at first, every one with `--hash=sha256:...`, no pyspark or ruff; since 2026-12-17 49 with the `test` group, pytest 9.2.0 and its three dependencies, so `make test-image` runs the tests in the image), installed in the image with `uv pip install --require-hashes --no-deps`; `make -C dataplatform check-lock` fails when the two drift. Checked on 2026-12-17 against PyPI and GitHub:

| Package | Version | Why / constraint | Source |
|---|---|---|---|
| GX Core `great-expectations` | 1.25.0 (2026-11-12) | newest; `requires-python >=3.10,<3.15`; extra `spark`: `pyspark>=2.3.2,<4.2` (Spark 4.1.4 inside the range); Spark 4 support since 1.19.0 (2026-07-13, "[FEATURE] Spark 4 support (#11969)"); Apache-2.0 | <https://pypi.org/project/great-expectations/1.25.0/>, <https://github.com/fivetran/great_expectations/releases> |
| Pillow | 13.0.0 (2026-10-16) | newest | <https://pypi.org/project/pillow/13.0.0/> |
| numpy | 2.3.5 | last 2.3.x; held with pandas 2.3 (released in the Spark 4.1 time frame); PySpark 4.1.4 needs ≥ 1.21 | <https://pypi.org/project/numpy/2.3.5/> |
| pandas | 2.3.3 (2025-09-29) | last 2.x: pandas 3 (new default string dtype, copy-on-write) is not used with PySpark 4.1 [support of pandas 3 by PySpark 4.1 unverified]; PySpark 4.1.4 needs ≥ 2.2.0 | <https://pypi.org/project/pandas/2.3.3/> |
| pyarrow | 26.0.1 | first release with the fix of CVE-2026-111497 (its bundled brotli), found by the image scan; was 22.0.0 from the Spark 4.1 time frame; PySpark 4.1.4 needs ≥ 15.0.0 | <https://pypi.org/project/pyarrow/26.0.1/> |
| psycopg (binary) | 3.3.10 | clinic seed (S2) and writer (S3) | <https://pypi.org/project/psycopg/> |
| boto3 | 1.45.1 | unchanged from the lake stage | <https://pypi.org/project/boto3/1.45.1/> |
| PySpark (host only: tests, editor) | 4.1.4 | same as the image; the image uses its own `/opt/spark/python` (py4j 0.10.9.9) | <https://pypi.org/project/pyspark/4.1.4/> |
| pytest (group `test`: host and the Spark test image; exported to `spark/requirements-test.txt`, not in the runtime job image), ruff (host, group `dev`) | 9.2.0, 0.17.4 | same versions as phase 1 | |
| PostgreSQL for clinic-db | 18.7-alpine3.25, same digest as catalog-db | one image to pin; logical replication (S3) is available | see the container table above |

Part A first proposed Python 3.10 with numpy 2.2.6, pandas 2.3.3, pyarrow 25.0.1 and Pillow 12.3.0 (newest 3.10 wheels; that set also resolved, 57 packages); replaced by the 3.12 set above.

**GX maintenance (2026-12-17).** GitHub `great-expectations/great_expectations` answers "Moved Permanently"; the project lives at `fivetran/great_expectations` (same repository, created 2017, not archived, Apache-2.0, last push 2026-12-15, 12 releases between 2026-06-26 and 2026-11-12). FICO acquired GX Cloud (GX blog, 2026-05-06: <https://greatexpectations.io/blog/an-update-from-great-expectations/>); Fivetran became steward of the GX Core open-source project (press release 2026-05-13: <https://www.fivetran.com/press/fivetran-to-become-steward-of-the-great-expectations-open-source-community-and-gx-core-project>). Verdict: maintained and open source; the steward change is a risk to watch, not a blocker.

## Stream stage (pinned 2026-12-17, spike-checked; built 2026-12-19)

Checked on 2026-12-17 against the project pages, Docker Hub / Quay and Maven Central (`maven-metadata.xml`; the Maven search index lagged and showed Flink only up to 2.2.1). Every image below was pulled by digest and ran together in a throw-away spike (design: [stream-design.md](stream-design.md) §11).

| Component | Version | Pinned reference | Source |
|---|---|---|---|
| Apache Kafka broker (KRaft, combined broker + controller) | 4.4.0 (Java 25, Alpine 3.24) | `apache/kafka@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f` | <https://kafka.apache.org/downloads>, <https://hub.docker.com/r/apache/kafka> |
| Debezium Connect (Kafka Connect worker + PostgreSQL connector, pgoutput) | 3.7.1.Final; ships Kafka Connect / clients 4.3.1, Java 21, PostgreSQL JDBC 42.7.13, Apicurio converter 3.2.5; no Confluent converter | `quay.io/debezium/connect:3.7.1.Final@sha256:fc78a4c351028b987eb7e64b52d402433b465a7fbb6612cc41564d6db30d4f54` (re-pinned, see below; the moving tag `3.7` has another digest) | <https://debezium.io/releases/3.7/> (Java 17+, Kafka Connect 3.1+, PostgreSQL 14-18, pgoutput), <https://quay.io/repository/debezium/connect> |
| Apicurio Registry (schema registry, Confluent-compatible API `/apis/ccompat/v7`) | 3.4.1 (Apache-2.0; UBI 10, Java 21) | `apicurio/apicurio-registry@sha256:b60915d376d026340cb677286017e4f1df9351a3e4f95acbe63e0d43ab7dd962` (the `3.4.x-snapshot` tags are snapshots: not used) | <https://github.com/Apicurio/apicurio-registry/releases>, <https://hub.docker.com/r/apicurio/apicurio-registry> |
| Apache Flink (session cluster: JobManager + TaskManager) | 2.3.1, Scala 2.12, Java 17, Ubuntu 24.04 | `flink@sha256:d2241f443a23b2283a8e95286cc604f48a6d6e3d721157c65f758e49d321bf11` (tags `2.3.1`, `2.3.1-java17`, `2.3.1-scala_2.12-java17`) | <https://flink.apache.org/downloads/>, <https://hub.docker.com/_/flink> |
| PyFlink | `apache-flink` 2.3.1 on CPython 3.12.14 (uv, same build as the Spark image) | `flink/uv.lock` (separate uv project, see below) | <https://pypi.org/project/apache-flink/2.3.1/> |
| PostgreSQL for clinic-db | 18.7 (unchanged), now with `wal_level=logical` | digest in the container table above | |

**Jars added to the Flink image** (`/opt/flink/lib`; fetched from Maven Central with `ADD --checksum=sha256:...`; sha256 computed after checking each jar against Maven's `.sha1` on 2026-12-17):

| Jar | Version | sha256 | Bundles | Source |
|---|---|---|---|---|
| `flink-sql-connector-kafka-5.1.0-2.3.jar` | 5.1.0-2.3 (connector 5.1.0 supports Flink 2.2.x and 2.3.x) | `08630bfc4bf1e82cf8d65fbdb04a97967216fc44acd4215708f9a5256fd2928a` | kafka-clients 4.2.0 | <https://repo1.maven.org/maven2/org/apache/flink/flink-sql-connector-kafka/5.1.0-2.3/> |
| `flink-sql-avro-confluent-registry-2.3.1.jar` | 2.3.1 | `9a79c5ecbdaa172ad342e2fff9df5b2e123f05d847d7018884120312fa4f4018` | flink-avro 2.3.1, Avro 1.11.4, Confluent `kafka-schema-registry-client` 7.5.3 (formats `avro-confluent`, `debezium-avro-confluent`) | <https://repo1.maven.org/maven2/org/apache/flink/flink-sql-avro-confluent-registry/2.3.1/> |

**Client/broker compatibility.** The broker is 4.4.0; Connect uses clients 4.3.1 and the Flink connector 4.2.0. Kafka clients and brokers are bidirectionally compatible since 0.10.2, and all three are 4.x (no removed protocol versions between them); the spike ran all three against the 4.4.0 broker.

**Python environment of the Flink image.** `apache-flink` 2.3.1 requires `pyarrow>=5,<21` and `pandas>=1.3,<2.3`; adding it to `dataplatform/pyproject.toml` fails (`uv lock`: "apache-flink>=2.3.1 depends on pyarrow>=5.0.0,<21.0.0 ... your project depends on pyarrow==22.0.0 ... unsatisfiable"). It lives in its own uv project `dataplatform/flink/` (60 packages locked; resolved: apache-flink 2.3.1, apache-flink-libraries 2.3.1, apache-beam 2.61.0, pyarrow 16.1.0, pandas 2.2.3, numpy 2.1.3, protobuf 5.29.6, py4j 0.10.9.7, pemja 0.5.8, fastavro 1.14.0, avro 1.12.2, psycopg 3.3.10). `make -C dataplatform lock` exports `flink/requirements.txt` (54 packages, every one hash-pinned, runtime only: pytest is in the `test` group and not exported, so it never ships in the Flink image); `make -C dataplatform check-lock` checks both projects. Four dependencies have no wheel and are built from their hash-checked sdists during the image build (pure Python: crcmod 1.7, dill 0.3.1.1, docopt 0.6.2, hdfs 2.7.3).

**Not adopted.**

| Candidate | Why not |
|---|---|
| Confluent Schema Registry `confluentinc/cp-schema-registry:8.4.1` (`sha256:fbc6b579ae0df2a978871653f868f6a6c398ebb305e53745a7b36dd13b8adc87`) | Debezium images ship no Confluent converter since 2.0 (about 20 jars to add: kafka-connect-avro-converter, kafka-avro-serializer, kafka-schema-registry-client, common-config, ... ); the licence is mixed (the repository's `core/LICENSE` is Apache-2.0, while Confluent's FAQ lists Schema Registry under the Confluent Community License, whose only restriction is a competing SaaS: a portfolio would be allowed either way); the Apicurio path works end to end (spike). <https://www.confluent.io/confluent-community-license-faq/>, <https://github.com/confluentinc/schema-registry> |
| Kafka UI (`kafbat/kafka-ui`, Apache-2.0) | another JVM (about 250-400 MB [verify]) inside the 6 GB budget; topics, lag and messages are shown with the Kafka CLI in the broker image, jobs and watermarks in the Flink UI, schemas in the registry API. Not built (decided 2026-12-19); port 18311 stays reserved. <https://github.com/kafbat/kafka-ui> |
| Flink 2.3.1 on Java 21 (`sha256:62722dcb41153c6bc260e434dbe642ac05195734eef889963018f0ed39c27adf`) | Java 17 is the image default and the same Java as the Spark image |

**Debezium re-pin.** The first pin, `@sha256:254bbc0b…`, stopped resolving in GKE session 4b ([gke-sessions.md](gke-sessions.md#session-4b)): Quay pushed `3.7.1.Final` again (`@sha256:fc78a4c3…`, a rebuild 13 days newer with the same Debezium 3.7.1.Final and Kafka 4.3.1) and deleted the manifest that no tag pointed to any more. A cached local copy hid it from Compose. Compose and the GKE manifests now pin `3.7.1.Final@sha256:fc78a4c3…`, tag and digest together so the next re-pin starts from the tag, and `tests/test_gke_stream.py` checks that every third-party image on GKE is the same reference as in Compose. Trivy found the same 75 findings in both digests ([image-scan.md](image-scan.md)). Not done, kept as an option: a copy of the image in the project's Artifact Registry, which a deletion upstream cannot break.

## Orchestration stage

Checked against PyPI, Docker Hub (`docker buildx imagetools inspect`) and the Airflow repository when the stage was designed, then built and run with these versions. Design and evidence: [orchestration-design.md](orchestration-design.md).

| Component | Version | Pinned reference | Source |
|---|---|---|---|
| Apache Airflow | **3.4.1** (released 2026-12-11; the newest stable release on PyPI when pinned, newer only `3.4.1rc*` pre-releases; requires Python `>=3.11,!=3.15.*`) | base image below | <https://pypi.org/project/apache-airflow/3.4.1/> |
| Airflow image (base of our thin image) | `slim-3.4.1-python3.12`: Python 3.12.16, user `airflow` (uid 50000, gid 0), 288 MiB compressed / 1.34 GB unpacked; contains `uv` 0.13.13, `psql`, providers `standard` 1.22.1, `common-sql` 3.2.0, `common-io`, `common-compat`, `smtp`; **no** PostgreSQL driver and no Docker provider | `apache/airflow@sha256:905da62be50f8121ff4ee61efd567bf196ac575dd86f5fce487fdb53ef06f4f8` (index; amd64 `sha256:2ca7b6b3fad9e0750e14dbc916a3b1678a9b28fb177e0b76c042050a51e2d0e6`) | <https://hub.docker.com/r/apache/airflow/tags>, <https://airflow.apache.org/docs/docker-stack/index.html> |
| Patched package in our Airflow image | `linux-libc-dev` 6.12.124-1+deb13u0+dhi0 (the base has 6.12.121, with CVE-2026-146371; no newer Airflow image exists) | `apt-get install --only-upgrade` pinned to that version in `airflow/Dockerfile` | the base image's own Debian repository; [image-scan.md](image-scan.md#fixes) |
| Regular image (not used) | `3.4.1-python3.12`: 657 MiB compressed (all common providers) | `apache/airflow@sha256:b988b8debfe3aa993395fb5d276547e50c0e4dd38f53ecac457cb38586b8e3e7` (amd64 `sha256:3279dee69259e0f1f0009c42a46fde793572d36dd1fa78632cdc0654a0dcdabb`) | same |
| Constraints file | `constraints-3.4.1/constraints-3.12.txt` (generated 2026-12-11, 719 pins, sha256 `dbd0a9fe315eab527fe1bca014421bb03e046dc4e8b007e45ed067565f1a3c8e`) | committed as `airflow/constraints-3.12.txt`, sha256 checked by `make check-lock` | <https://raw.githubusercontent.com/apache/airflow/constraints-3.4.1/constraints-3.12.txt> |
| Our Airflow image | `milk10k-data/airflow:3.4.1-py3.12`, 1.40 GB unpacked (base 1.34 GB); test stage `…-py3.12-test` 1.41 GB (adds pytest 9.2.0 with hashes from `airflow/requirements-test.txt`) | built from `airflow/Dockerfile` | `make airflow-image`, `make airflow-test-image` |
| Spark job image with code | `milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12-<git short sha>` (3.51 GB; the same image plus a layer with `spark/jobs`, `quality`, `ingest`, `reference`; label `org.opencontainers.image.revision`) | `make spark-image` tags it | `spark/Dockerfile`, `.dockerignore` |
| Provider: Docker | `apache-airflow-providers-docker` 4.6.1 (`docker` 7.2.0) | constraints file | <https://pypi.org/project/apache-airflow-providers-docker/4.6.1/> |
| Provider: PostgreSQL | `apache-airflow-providers-postgres` 7.1.2 (`psycopg2-binary` 2.9.13, `asyncpg` 0.32.0) for the metadata database | constraints file | <https://pypi.org/project/apache-airflow-providers-postgres/7.1.2/> |
| Provider: Kubernetes (GKE block, not now) | `apache-airflow-providers-cncf-kubernetes` 12.0.0 (`kubernetes` 37.0.3) | constraints file | same file |
| Metadata database | PostgreSQL 18.7, the digest already pinned above (Airflow 3.4 is tested with PostgreSQL 14-18) | `postgres@sha256:5a7b763f…` | <https://airflow.apache.org/docs/apache-airflow/stable/installation/prerequisites.html> |
| Docker API proxy | `wollomatic/socket-proxy` 1.14.0 (released 2026-11-21; Go, method + path regex allowlist, `-allowfrom`, `-allowbindmountfrom`; runs as 65534:65534) | `wollomatic/socket-proxy@sha256:fead157c4de4092461267092be49c993c2e6dd296a54c89ed04b8c870016b045` (amd64 `sha256:61e9b90f544813b7f2d5b63ecc927679a4e5da06a2929d092843c6ee5ff3c0c1`) | <https://github.com/wollomatic/socket-proxy/releases/tag/1.14.0> |

**How the Airflow image is pinned.** The Airflow project supports pip and uv installs with its constraints file ("Only pip and uv installation is currently officially supported"; since Airflow 3.1 the constraints files contain no developer tools such as pytest). So the image is pinned the way Airflow is tested: the slim base by digest, plus `uv pip install "apache-airflow==3.4.1" apache-airflow-providers-docker==4.6.1 apache-airflow-providers-postgres==7.1.2 --constraint airflow/constraints-3.12.txt`, with the constraints file committed and its sha256 checked by `check-lock`. A uv lock of Airflow (about 700 packages) was rejected: it would re-resolve a tree that Airflow already tests and pins, and no job code runs in this image (the jobs run in the Spark image), so the image stays thin. pytest for the DAG tests comes in a separate test stage, pinned with hashes (no Airflow constraint covers it). The docker-stack docs say the images are multi-platform AMD/ARM; the 3.4.1 index lists only `linux/amd64` (plus attestations), which is enough for this laptop.

**Image constraints against the official file.** The slim image ships its own `constraints.txt` (in the airflow user's home), a variant without providers. Installing with the full official file (above) pins about 20 packages of the slim image at other versions. Checked in the built image: `sqlalchemy` 2.0.58 → 2.0.59, `fastapi` 0.165.1 → 0.165.2, `cachetools` 6.2.6 → 8.0.5, `importlib_metadata` 8.9.0 → 10.2.0, `opentelemetry-api` 1.45.3 → 1.46.1; the `uv` binary stays 0.13.13, because nothing installs it. The full file is used, because it is the set Airflow tests together with the providers; `uv pip check` passes in the build.

**Not adopted:** CeleryExecutor (needs Redis and a worker container, about 0.5-1 GB more, for parallelism one laptop cannot use), the FAB auth manager (another provider package with Flask-AppBuilder; the default SimpleAuthManager is enough for one local admin), the `tecnativa/docker-socket-proxy` (HAProxy; allows whole API sections such as `CONTAINERS` + `POST`, no per-path or bind-mount filter).

## Feature store stage (spike-checked, then built)

Checked against PyPI (JSON API), Docker Hub (`docker buildx imagetools inspect`) and the upstream repositories. The Feast facts below were read in the source of the 0.69.0 wheel (sha256 `f5703db35314d52c485f8364ee204c3a890701fd0eed1d5f922a1d49b0d6ff0e`) and tried in a throw-away spike, then in the build. Design: [feature-store-design.md](feature-store-design.md).

| Component | Version | Pinned reference | Source |
|---|---|---|---|
| Feast | **0.69.0** (the newest stable release on PyPI; newer only `0.69.1.dev*` pre-releases; requires Python `>=3.11`; Apache-2.0) with the extras `spark` (`pyspark>=4.0.0`) and `redis` (`redis>=4.2.2,<8`, `hiredis>=2,<4`) | `uv.lock`, dependency group `feast`; `feast/requirements.txt` (hashed) | <https://pypi.org/project/feast/0.69.0/>, <https://github.com/feast-dev/feast/releases> |
| PyIceberg (Feast's `IcebergSource` reads and appends through it) | **0.12.0** with the extras `pyarrow` and `sql-postgres` (`sqlalchemy>=2.0.18,<3`, `psycopg2-binary>=2.9.6`); no `s3fs`: PyArrow's own S3 file IO is used; no `pyiceberg-core` either, so the push table has no partition transform | `uv.lock`, group `feast` | <https://pypi.org/project/pyiceberg/0.12.0/> |
| Kafka client of the freshen consumer | `confluent-kafka` **2.16.2** (cp312 manylinux wheel with librdkafka) | `uv.lock`, group `feast` | <https://pypi.org/project/confluent-kafka/2.16.2/> |
| Avro decoder | `fastavro` 1.14.0 (the version already in `flink/uv.lock`) | `uv.lock`, group `feast` | <https://pypi.org/project/fastavro/1.14.0/> |
| Online store server (Feast redis online store, served by Valkey) | **Valkey 9.2.2** (`9.2.2-alpine`, Alpine 3.25; BSD-3-Clause) | `valkey/valkey@sha256:ae04a5023e8dcdcf6aee74542ca38e1e55769bad888e7b2fb99c232b6a63b21a` (index; amd64 `sha256:f5b61579b758a1fbaba19e06b7d75159a3ef280a7a856d3018aa11fab34447eb`) | <https://hub.docker.com/r/valkey/valkey>, <https://github.com/valkey-io/valkey/blob/9.2.2/COPYING> |
| Redis (compared, not adopted) | 8.12.2 (`8.12.2-alpine`); Redis 8 is under RSALv2, SSPLv1 or AGPLv3 at the user's choice, Redis 7.2 and older stay BSD-3 | `redis@sha256:7c001f908c1ff6b7cb87fabf75dce17abea4de0f4a4a1e26d94a43a7c2a4ddb2` (index) | <https://github.com/redis/redis/blob/8.12.2/LICENSE.txt> |

**Why Valkey.** Feast's online store type `redis` talks the Redis protocol through `redis-py` (or, optionally, `valkey-glide`); it needs no Redis module. Valkey is the BSD-licensed fork of Redis 7.2 and speaks the same protocol, so the store is configured as `type: redis` against a Valkey server. The spike ran `feast materialize`, `get_online_features` and a push against Valkey 9.2.2 with `redis-py` 7.4.1, and so does the build (`compose.yaml`, service `valkey`).

**Python environment.** Feast fits the existing uv project: adding `feast[spark,redis]==0.69.0`, `pyiceberg[pyarrow,sql-postgres]==0.12.0`, `confluent-kafka==2.16.2` and `fastavro==1.14.0` to a copy of `dataplatform/pyproject.toml` locks without moving any existing pin (`uv lock`: 53 → 107 packages; pyarrow 22.0.0, pandas 2.3.3, numpy 2.3.5, pyspark 4.1.4 and boto3 1.45.1 unchanged; resolved among others redis 7.4.1, hiredis 3.5.0, sqlalchemy 2.1.10, dask 2026.11.0, fastapi 0.168.3, protobuf 7.37.1, psycopg2-binary 2.9.13). PyIceberg's `s3fs` extra does not fit: s3fs needs a botocore range that excludes the botocore of boto3 1.45.1, so `uv lock` reports the project as unsatisfiable. A separate uv project, as for PyFlink, is therefore not needed. The build adds the four packages as the dependency group `feast` of the same project (107 packages in `uv.lock`); `make check-lock` also compares `feast/requirements.txt` with the lock. The group is left out of `spark/requirements.txt`, so the Spark job image does not change.

**Image size.** The spike installed these packages on top of the Spark job image: +754 MB, of which 477 MB is the PyPI `pyspark` wheel that the `spark` extra pulls in. The job image already has PySpark in `/opt/spark/python`, so the build leaves that package out (`uv export --no-emit-package pyspark`, `FEAST_UV_EXPORT` in the Makefile). Measured: the Feast image `milk10k-data/feast:0.69.0-py3.12` is 3,900 MB, the job image it is built from 3,511 MB, so +389 MB (the estimate was about 280 MB). `PYTHONPATH` points at the job image's `pyspark.zip` and `py4j` zip.

## GKE block (checked, not built yet)

Read from the release APIs, Helm repository indexes, chart sources and Google's release-note feeds when the GKE design was written; nothing below has been installed. Design: [gke-design.md](gke-design.md).

| Component | Version | Facts that matter here | Source |
|---|---|---|---|
| GKE | REGULAR channel; its default for new clusters is **1.36.6-gke.1146000** (STABLE: 1.35.9-gke.1673001), as of the release notes of 2026-12-10 | the cluster follows the channel (no pinned minor version), as in phase 1; the version actually created is read with `gcloud container clusters describe` in the first session | <https://cloud.google.com/feeds/gke-regular-channel-release-notes.xml>, <https://cloud.google.com/feeds/gke-stable-channel-release-notes.xml> |
| Terraform | **1.17.3** (released 2026-12-02) | phase 1 requires `>= 1.17.0, < 2.0.0`; the same range | <https://github.com/hashicorp/terraform/releases/tag/v1.17.3> |
| Terraform google provider | **8.12.0** (the newest release in the registry) | the version phase 1 pins | <https://registry.terraform.io/providers/hashicorp/google/8.12.0> |
| Spark Operator (kubeflow) | chart and app **2.6.1** (released 2026-12-08) | the controller image is built on `apache/spark:4.2.1-scala2.13-java21-ubuntu`, so it submits with a Spark 4.2.1 client while our driver image runs Spark 4.1.4 (checked first in session 1); the mutating webhook is on by default and generates its own certificate (no cert-manager) | <https://github.com/kubeflow/spark-operator/releases/tag/v2.6.1>, `Dockerfile` and `charts/spark-operator-chart/values.yaml` at that tag, <https://kubeflow.github.io/spark-operator/index.yaml> |
| Flink Kubernetes Operator | **1.16.1** (Helm chart from the Apache download area, file date 2026-09-17; operator image `ghcr.io/apache/flink-kubernetes-operator:1c895a3` in the chart) | its `FlinkVersion` enum lists `v2_3` (and `v2_4`), so Flink 2.3.1 is supported; the chart's webhook (`webhook.create: true` by default) needs cert-manager; with `webhook.create=false` no cert-manager is needed | <https://downloads.apache.org/flink/flink-kubernetes-operator-1.16.1/>, `FlinkVersion.java` on branch `release-1.16` |
| cert-manager (not used) | 1.22.0 (released 2026-12-17) | only needed if the Flink operator's webhook were enabled | <https://github.com/cert-manager/cert-manager/releases/tag/v1.22.0> |
| Apache Airflow Helm chart | **1.22.0** (the newest release; `appVersion` and default image 3.2.2) | our Airflow is 3.4.1: set `airflowVersion: "3.4.1"` and our image; the chart's templates only branch on `>= 3.0.0` (counted in the 1.22.0 templates); the chart on Airflow's main branch (2.0.0, `appVersion` 3.4.1) is unreleased and not used; the bundled PostgreSQL (Bitnami subchart) is switched off | <https://airflow.apache.org/index.yaml>, <https://downloads.apache.org/airflow/helm-chart/1.22.0/> |
| Airflow Kubernetes provider | `apache-airflow-providers-cncf-kubernetes` 12.0.0 | already pinned in the committed constraints file (Orchestration stage above) | constraints file |
| Kafka on GKE | `apache/kafka` **4.4.0**, the digest already pinned (Stream stage) | one KRaft broker as a StatefulSet | as above |
| Strimzi (compared, not adopted) | 1.4.0 (released 2026-12-14) | supports Kafka 4.3.0-4.3.2 and 4.4.0, KRaft only; adds an operator and its own Kafka images | <https://github.com/strimzi/strimzi-kafka-operator/releases/tag/1.4.0>, `kafka-versions.yaml` at that tag |
| MinIO on GKE | the Chainguard digest already pinned (Lake stage), own manifests | the MinIO operator repository was archived (last push 2026-03-20, last release v7.1.1) and so was the server repository (last push 2026-04-24, last release `RELEASE.2025-10-15T17-29-55Z`); no Bitnami chart | <https://github.com/minio/operator>, <https://github.com/minio/minio> |
| Valkey on GKE | 9.2.2, the digest already pinned (Feature store stage) | one replica, no volume | as above |
| Storage Transfer Service | service, no version | agentless transfers "No charges"; the S3 source needs AWS credentials; the URL-list source (`TsvHttpData-1.0`) needs public HTTPS with range requests and `Content-Length` | <https://cloud.google.com/storage-transfer/pricing>, <https://cloud.google.com/storage-transfer/docs/source-amazon-s3>, <https://cloud.google.com/storage-transfer/docs/create-url-list> |

The jars for the full-set warehouse on GCS (`iceberg-gcp-bundle` 1.12.0, the shaded Hadoop GCS connector 4.0.12) are pinned with checksums in the Spark image rows above.

Image preparation and Cloud Build (built locally, not pushed; nothing created in Google Cloud):

| Component | Version | Facts that matter here | Source |
|---|---|---|---|
| Eclipse Temurin JRE (base of the Feast image) | 17.0.21.1+2, Ubuntu 24.04 | `eclipse-temurin@sha256:f6a19c1962bad247c71c7a265ea3bd4798a09791fd09b5b43ef91cca6c70902e` (tag `17.0.21.1_2-jre-noble`; `17-jre-noble` resolved to the same index digest); the Java build of the Flink base image | <https://hub.docker.com/_/eclipse-temurin> |
| Cloud Build docker builder | the image `latest` pointed to when the configs were written | `gcr.io/cloud-builders/docker@sha256:0141d23845dcca94e67dad1edc3dab4feed7f880e55d10e5acf93545c5889fb0`; buildx v0.23.0 inside; `DOCKER_BUILDKIT=1` for `RUN --mount`, `ADD --checksum` and the per-Dockerfile ignore file | <https://gcr.io/v2/cloud-builders/docker/tags/list> |
| Cloud Build machine | default pool, `e2-standard-2` | the free tier: 2,500 build-minutes per month per billing account, for this type only; then $0.006 per minute | <https://cloud.google.com/build/pricing> |
| Airflow image for GKE | target `kubernetes`: the local image + `apache-airflow-providers-cncf-kubernetes` 12.0.0 (constraints file) + the DAGs | 1.53 GB on disk, 0.33 GB compressed; `uv pip check` passes; `lake_batch` parses with `DP_RUNNER=kubernetes` | `airflow/Dockerfile` |
| Airflow chart check | chart 1.22.0 with `deploy/helm/airflow-values.yaml` | `helm lint` passes; `helm template` renders with Airflow 3.4.1 (`make gke-helm-check`) | <https://airflow.apache.org> chart repository |
| Terraform on the laptop | 1.17.2 | inside the roots' `>= 1.17.0, < 2.0.0`; `fmt` and `validate` pass with google provider 8.12.0 (lock files committed) | local |

## Extensions (built)

| Component | Version | Pinned in | Note |
|---|---|---|---|
| Trivy | 0.77.0, `aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36` | `Makefile` (`TRIVY_IMAGE`) | cosign signature checked once (sigstore bundle format, issuer `https://token.actions.githubusercontent.com`, identity a workflow of `github.com/aquasecurity/trivy`); ghcr.io serves the same digest |
| cosign (one-time check only) | 2.6.1, `ghcr.io/sigstore/cosign/cosign@sha256:68839b7f13dac5a6744a5d8818e984dd39183374e37855c19e14d623d9bc9037` | not pinned in a file | run by hand for the signature check above |
| Kafka client in the API image with events | `confluent-kafka==2.16.2`, the hashes of `uv.lock` | `events/api-requirements.txt` | the main project's API image does not install it |
| MLflow (lineage) | 3.18.0, the main project's venv and store | the main project's `scripts/requirements-mlflow.txt` | used, not changed |
| Prometheus client (exporter) | 0.24.1 | `uv.lock` (Feast image) | no new package |

## Local tooling at the time of pinning

Docker Engine 29.10.2, Docker Compose v5.8.1.
