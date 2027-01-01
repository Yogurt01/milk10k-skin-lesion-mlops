# Image scan

Trivy scans the platform's four images and four third-party images we only pin (MinIO, Debezium Connect, Kafka and Apicurio Registry) for HIGH and CRITICAL vulnerabilities. The same command runs by hand and in the `Image scan` stage of `ci/Jenkinsfile`:

```
make -C dataplatform scan-images                       # report only
make -C dataplatform scan-images SCAN_FAIL_ON=critical # fail on CRITICAL findings that have a fix
```

Design and policy: [extensions-design.md §4](extensions-design.md#4-image-scan-with-trivy-in-jenkins).

## How it runs

- **Trivy:** 0.77.0, `aquasec/trivy@sha256:6c905f47…`, pinned by digest in the Makefile. Its cosign signature was checked once with cosign 2.6.1 (sigstore bundle format; issuer `https://token.actions.githubusercontent.com`, identity a workflow of `github.com/aquasecurity/trivy`). ghcr.io serves the same digest.
- **Where:** a sibling container on the host Docker daemon, `--memory 1g`, one image at a time, on the host's network (`--network host`). On the default bridge network the database download failed: lookups from the container timed out, and once a lookup worked the registry was reached over IPv6, which has no route on this laptop. The databases live in the named volume `trivy-cache`. They are refreshed once at the start of a run (one retry), then each image is scanned with `--skip-db-update --skip-java-db-update`.
- **Images:** the Makefile tags `JOB_IMAGE`, `FLINK_IMAGE`, `FEAST_IMAGE` and `AIRFLOW_IMAGE`, read from the daemon. The MinIO, Debezium Connect, Kafka and Apicurio references are read from `compose/compose.yaml`; Trivy reads them from the daemon when Compose has pulled them, otherwise from the registry.
- **Reports:** `reports/trivy/` (gitignored; archived by Jenkins), with `<image>.json` (Trivy's report), `<image>.txt` (one line per finding) and `summary.txt`.
- **Exit codes:** 0 done, 1 policy failure, 2 tool error, 3 an image is not built. Jenkins marks exit 3 UNSTABLE, because CI does not build the job images.

## Policy

- The Jenkins stage runs with `SCAN_FAIL_ON=critical`.
- **Images we build** (Spark, Flink, Feast, Airflow): a CRITICAL finding with a fixed version fails the stage. The fix is a lock update, a newer base image or a newer release; an ignore entry is the exception, with its reason.
- **Third-party images we only pin** (MinIO, Debezium Connect, Kafka, Apicurio Registry): report-only. A fix can only come from upstream, so each CRITICAL finding with a fixed version gets an entry in `ci/trivyignore.yaml` with its reason. When the entry expires, check for an upstream release that carries the fix: re-pin, or renew the entry.
- Each entry gives the CVE, the image, the reason, the date it was added and an expiry at most 90 days later. An expired entry fails the stage under `SCAN_FAIL_ON=critical` and is a warning otherwise. The file holds eleven entries: six for pinned images (three for Debezium Connect, one for Kafka, two for Apicurio, below) and five for images we build (Fixes).
- HIGH findings are reported, not enforced.

## Baseline

The first local run, on the images after the slimming work (Trivy databases of that day):

| Image | CRITICAL | with a fix | HIGH | with a fix | Scan time |
|---|---:|---:|---:|---:|---:|
| Spark (`spark:4.1.4-iceberg1.12.0-py3.12`) | 4 | 4 | 104 | 101 | 21 s |
| Flink (`flink:2.3.1-py3.12`) | 2 | 1 | 11 | 9 | 16 s |
| Feast (`feast:0.69.0-py3.12`) | 4 | 4 | 101 | 98 | 18 s |
| Airflow (`airflow:3.4.1-py3.12`) | 6 | 0 | 249 | 47 | 7 s |
| MinIO (pinned digest) | 0 | 0 | 0 | 0 | 2 s |

The counts are findings, one per CVE and package path. The CRITICAL findings:

| CVE | Package | Images | Fixed in | Where it comes from |
|---|---|---|---|---|
| CVE-2022-46337 | `org.apache.derby:derby` 10.16.1.1 | Spark, Feast | 10.16.1.2 | the Spark distribution's jars (base image) |
| CVE-2026-75595 | `io.netty:netty-handler` 4.2.7.Final (two jars) | Spark, Feast | 4.2.17.Final | the Spark distribution's jars (base image) |
| CVE-2026-144304 | `certifi` 2026.6.17 | Spark, Flink, Feast | 2026.10.18 | the locked Python requirements |
| CVE-2026-120506 | `orjson` 3.13.0 | Flink | none yet | the Flink image's Python environment |
| 4 CVEs in `linux-libc-dev`, 1 in `openssh-client`, 1 in `libxml2` | Debian 13 packages | Airflow | none yet | the Airflow base image |

Under `SCAN_FAIL_ON=critical` the baseline would fail on 7 findings (unique CVE, package and image): Derby and Netty in Spark and Feast, and `certifi` in three images. The `certifi` findings go away with a lock update. Derby and Netty come with the Spark release, so they need either a newer Spark image or ignore entries with a reason. Neither is done yet.

**Debezium Connect.** Added after its tag `3.7.1.Final` was pushed again and the first pinned digest was deleted ([versions.md](versions.md)). Both digests have the same 75 findings: 8 CRITICAL and 40 HIGH, all with a fixed version, and 52 MEDIUM and 2 LOW. The CRITICAL ones are CVE-2026-75595 in `netty-handler` 4.1.128.Final and 4.1.133.Final (fixed in 4.1.137.Final) and CVE-2026-111108 and CVE-2026-111115 in `kafka-clients` 3.9.2 and 4.3.1 and `kafka_2.13` 4.3.1 (fixed in 4.3.2). They are accepted in `ci/trivyignore.yaml` until a Debezium release ships the fixes. With them, a scan of the six images on a fresh cache volume took 5 min 51 s, of which the six scans took 99 s, and reported the same 7 blocking findings as the baseline, all in images we build.

**Kafka and Apicurio.** Added to the scan next. The Kafka broker image (`apache/kafka` 4.4.0 on Alpine 3.24.2) has 1 CRITICAL finding and 27 HIGH, all with a fix. The CRITICAL one is CVE-2026-111497 in the Alpine package `brotli-libs` 1.2.0-r1 (fixed in 1.2.1-r0). Apicurio Registry 3.4.1 has 2 CRITICAL and 2 HIGH, all with a fix. The CRITICAL ones are CVE-2026-111108 and CVE-2026-111115 in its `kafka-clients` 3.9.2, the same two CVEs as in Debezium Connect. All three are accepted in `ci/trivyignore.yaml`. With them, the scan of the eight images still reports the same 7 blocking findings as the baseline, all in images we build.

**Resources (first run):** the database download took 236 s; the cache volume then held 3.6 GB. A Trivy container peaked at 322 MiB, against its 1 GiB limit; swap grew by 38 MiB. A second run took 5 s in all, because Trivy keeps the analysed layers in the same volume.

## Jenkins run

Build 2 of the `milk10k-phase2` job ran the stage on the pushed branch, with the Trivy containers on the host's network and a fresh vulnerability database. The build ended SUCCESS in 319 s; the stage scanned all eight images (`SCAN_FAIL_ON=none`) and archived the reports.

| Image | CRITICAL | with a fix | HIGH | with a fix | Scan time |
|---|---:|---:|---:|---:|---:|
| Spark | 5 | 5 | 104 | 101 | 24 s |
| Flink | 3 | 2 | 11 | 9 | 19 s |
| Feast | 5 | 5 | 101 | 98 | 23 s |
| Airflow | 4 | 1 | 272 | 97 | 7 s |
| MinIO (pinned digest) | 0 | 0 | 0 | 0 | 2 s |
| Debezium Connect (pinned digest) | 8 | 8 | 40 | 40 | 19 s |
| Kafka (pinned digest) | 1 | 1 | 27 | 27 | 7 s |
| Apicurio Registry (pinned digest) | 2 | 2 | 2 | 2 | 10 s |

Every CRITICAL finding with a fix in the four third-party images is covered by an entry of the ignore file (six entries, each expiring 90 days after it was added). Under `SCAN_FAIL_ON=critical` the stage would fail on 11 findings, all in images we build:

| CVE | Package | Images | Fixed in |
|---|---|---|---|
| CVE-2022-46337 | `org.apache.derby:derby` 10.16.1.1 | Spark, Feast | 10.16.1.2 |
| CVE-2026-75595 | `io.netty:netty-handler` 4.2.7.Final | Spark, Feast | 4.2.17.Final |
| CVE-2026-144304 | `certifi` 2026.6.17 | Spark, Flink, Feast | 2026.10.18 |
| CVE-2026-111497 | `pyarrow` 22.0.0 (Spark, Feast), 16.1.0 (Flink) | Spark, Flink, Feast | 26.0.1 |
| CVE-2026-146371 | `linux-libc-dev` 6.12.121 | Airflow | 6.12.123-1 |

The `pyarrow` and `linux-libc-dev` findings are new since the baseline: the database of the build day lists them.

## Fixes

What was done about the 11 findings, then the images were rebuilt:

| Finding | Images | What was done |
|---|---|---|
| `certifi` 2026.6.17 | Spark, Flink, Feast | the locked `certifi` was already 2026.11.20; the flagged copy was the one vendored in the `pip` that the uv-installed CPython ships. Nothing uses that `pip` (uv installs every package; the venv has none), so the images remove it |
| `pyarrow` | Spark, Feast | 22.0.0 to 26.0.1 in `pyproject.toml`, re-locked and exported |
| `pyarrow` 16.1.0 | Flink | ignore entry: `apache-flink` 2.3.1 requires `pyarrow<21` |
| `linux-libc-dev` 6.12.121 | Airflow | no newer Airflow image exists (slim 3.4.1 is the newest, at the pinned digest); the image upgrades only this package, pinned, from the base image's own repository, to 6.12.124 |
| Derby, Netty | Spark, Feast | ignore entries: both come with the Spark 4.1.4 distribution |

The Airflow image pins `linux-libc-dev` to one exact version, so a rebuild fails if the base image's repository drops that version; then remove the pin or move to the next Airflow base image once one exists.

A local `make -C dataplatform scan-images SCAN_FAIL_ON=critical` on the rebuilt images exited 0. CRITICAL / with a fix after the fixes: Spark 3 / 3, Flink 2 / 1, Feast 3 / 3, Airflow 3 / 0, every one with a fix covered by an entry. HIGH with a fix fell from 101 to 95 (Spark), 9 to 4 (Flink), 98 to 92 (Feast) and 97 to 6 (Airflow). With the rebuilt images, the image, Flink, DAG and Feast tests passed, and every `demo-<stage>` and `stop-<stage>` ran again, one stage at a time, each exit 0 (`test-feast` too, 16 tests against the lake). The images used on GKE were not rebuilt: the cloud evidence predates these changes.

## Not done yet

- The Jenkins run of the stage with `SCAN_FAIL_ON=critical`. The job builds the pushed branch, so it runs after these changes are pushed.
