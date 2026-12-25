# Image scan

Trivy scans the platform's four images and the pinned MinIO image for HIGH and CRITICAL vulnerabilities. The same command runs by hand and in the `Image scan` stage of `ci/Jenkinsfile`:

```
make -C dataplatform scan-images                       # report only
make -C dataplatform scan-images SCAN_FAIL_ON=critical # fail on CRITICAL findings that have a fix
```

Design and policy: [extensions-design.md §4](extensions-design.md#4-image-scan-with-trivy-in-jenkins).

## How it runs

- **Trivy:** 0.77.0, `aquasec/trivy@sha256:6c905f47…`, pinned by digest in the Makefile. Its cosign signature was checked once with cosign 2.6.1 (sigstore bundle format; issuer `https://token.actions.githubusercontent.com`, identity a workflow of `github.com/aquasecurity/trivy`). ghcr.io serves the same digest.
- **Where:** a sibling container on the host Docker daemon, `--memory 1g`, one image at a time. The databases live in the named volume `trivy-cache`. They are refreshed once at the start of a run (one retry), then each image is scanned with `--skip-db-update --skip-java-db-update`.
- **Images:** the Makefile tags `JOB_IMAGE`, `FLINK_IMAGE`, `FEAST_IMAGE` and `AIRFLOW_IMAGE`, read from the daemon. The MinIO digest is read from `compose/compose.yaml`; Trivy reads it from the daemon when Compose has pulled it, otherwise from the registry.
- **Reports:** `reports/trivy/` (gitignored; archived by Jenkins), with `<image>.json` (Trivy's report), `<image>.txt` (one line per finding) and `summary.txt`.
- **Exit codes:** 0 done, 1 policy failure, 2 tool error, 3 an image is not built. Jenkins marks exit 3 UNSTABLE, because CI does not build the job images.

## Policy

- The first build reports only (`SCAN_FAIL_ON=none`, set in the Jenkins stage).
- After that, `SCAN_FAIL_ON=critical`: a CRITICAL finding with a fixed version fails the stage, unless `ci/trivyignore.yaml` accepts it.
- Each accepted finding gives the CVE, the image, the reason, the date it was added and an expiry at most 90 days later. An expired entry fails the stage. The file is empty now.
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

**Resources (first run):** the database download took 236 s; the cache volume then held 3.6 GB. A Trivy container peaked at 322 MiB, against its 1 GiB limit; swap grew by 38 MiB. A second run took 5 s in all, because Trivy keeps the analysed layers in the same volume.

## Not done yet

- The Jenkins run of the stage. It happens after this work is merged and pushed.
- Switching the stage to `SCAN_FAIL_ON=critical` after that first Jenkins build, with ignore entries for whatever cannot be fixed.
- On this laptop, DNS lookups from containers on the default bridge network timed out a few times, during the database download and the MinIO pull. The retry and the daemon-first MinIO read work around it; Jenkins on the same host can hit it too.
