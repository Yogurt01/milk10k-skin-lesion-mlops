# Host ports

Phase 1 and phase 2 can be installed side by side, so their host ports must not clash. Container-internal ports stay at the image defaults; only the host side of a mapping is chosen here. Like phase 1, every mapping binds to `127.0.0.1`.

## Used by phase 1

| Host port | Service | Source |
|---:|---|---|
| 8000 | API (FastAPI) | `compose.yaml`, `API_PORT` |
| 8080 | nginx reverse proxy (optional profile) | `compose.yaml`, `NGINX_PORT` |
| 3000 | Grafana | `compose.yaml`, `GRAFANA_PORT` |
| 9090 | Prometheus | `compose.yaml`, `PROMETHEUS_PORT` |
| 16686 | Jaeger UI | `compose.yaml`, `JAEGER_UI_PORT` |
| 8081 | Jenkins | `ci/compose.yaml`, `JENKINS_PORT` |
| 5000 | MLflow UI (on demand, `make mlflow-ui`) | `Makefile`, `MLFLOW_PORT` |

## Phase 2 defaults that would clash

These tools listen on the port below inside their container. Publishing them with the same host port would collide with phase 1, so phase 2 never uses these host ports.

| Container default | Services |
|---:|---|
| 8080 | Trino, Airflow, Spark master UI, Kafka UI, Apicurio Registry (API; health on 9000, not published) |
| 8081 | Flink UI (Confluent's Schema Registry also uses 8081; Apicurio does not) |

## Reserved for phase 2: 18000-18999

One block of 100 per stage: `18<stage digit><two digits>`. The host side is always a variable with this default (for example `${MINIO_API_PORT:-18110}`), so a clash can be fixed in `.env` without editing the Compose file.

This table is a plan, amended as services are added. Checked for S1 on 2026-12-16: MinIO (18110, 18111), the Iceberg catalog database (18112) and Trino (18113) run on these ports (`docker compose ps`); the Spark job container publishes no port.

| Host port | Container port | Service | Stage |
|---:|---:|---|---|
| 18010 | 5432 | clinic-db (PostgreSQL, OLTP source; checked 2026-12-17) | S2 / S3 |
| 18110 | 9000 | MinIO S3 API | S1 |
| 18111 | 9001 | MinIO console | S1 |
| 18112 | 5432 | Iceberg catalog (PostgreSQL) | S1 |
| 18113 | 8080 | Trino | S1 |
| 18210 | 8080 | Spark master UI | S2 |
| 18211 | 7077 | Spark master | S2 |
| 18212 | - | GX Data Docs (host static server on demand, `make gx-docs`, `GX_DOCS_PORT`) | S2 |
| 18310 | 9092 | Kafka (host listener) | S3 |
| 18311 | 8080 | Kafka UI (reserved, not built: no Kafka UI by decision) | S3 |
| 18312 | 8080 | Schema Registry (Apicurio 3.4.1) | S3 |
| 18313 | 8083 | Kafka Connect (Debezium) REST | S3 |
| 18314 | 8081 | Flink UI | S3 |
| 18410 | 8080 | Airflow UI | S4 |
| 18610 | 6379 | Valkey (Feast redis online store; `VALKEY_PORT`) | S6 |
| 18611 | 6566 | Feast feature server (reserved, not built: lookups use the Python SDK) | S6 |

Free for later additions: the rest of each block, and 18700-18999 (S5 port-forwards, S7, S8).
