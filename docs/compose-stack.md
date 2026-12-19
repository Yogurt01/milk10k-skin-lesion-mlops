# The Compose stack

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

One command starts the API and its monitoring on one machine: the API, Prometheus, node-exporter, cAdvisor, Grafana
and Jaeger, defined in [`compose.yaml`](../compose.yaml). nginx and a second API replica are optional profiles. The
tools it needs are in [install-ubuntu.md](install-ubuntu.md); what it costs in memory is in
[memory-budget.md](memory-budget.md).

## Run it

Needs Docker with Compose v2, `curl` and `python3`. From the repository root:

```bash
make up      # creates .env (random Grafana password) if missing, downloads the model package (~1.4 GB, once;
             # sha256-checked), builds the API image, starts the stack and waits until every service is healthy
curl -s localhost:8000/ready
make down    # stops it (Prometheus and Grafana data volumes are kept; `docker compose down -v` removes them)
```

`make up` creates `.env`, fetches the model package, then runs `docker compose up -d --build --wait`. `make down` runs
`docker compose --profile proxy --profile lb down`, so it also stops nginx and the second replica. The
[Makefile](../Makefile) targets `up`, `up-proxy`, `up-lb` and `down` show the exact commands.

## Optional: nginx and a second replica

nginx can run in front of the API, next to it; the API stays on port 8000.

```bash
make up-proxy   # as make up, plus nginx on 127.0.0.1:8080 (Compose profile proxy)
make up-lb      # as make up-proxy, plus a second API replica behind nginx (profile lb; about 2 GiB more)
curl -s localhost:8080/ready
```

`up-proxy` and `up-lb` add `--profile proxy` or `--profile lb` to the same command. nginx buffers each upload in a
64 MiB tmpfs, which is memory, so images are never written to disk. About 3 maximum-size (21 MiB) uploads fit in
flight; more get a 500. Real uploads are far smaller.

## Services

| Service | URL (127.0.0.1 only) | What |
|---|---|---|
| API | http://localhost:8000 | `/health`, `/ready`, `/predict`, `/metrics`, `/docs` ([api.md](api.md)) |
| Prometheus | http://localhost:9090 | scrapes the API, node-exporter, cAdvisor and itself; alert rules at `/alerts` |
| Grafana | http://localhost:3000 | dashboard "MILK10k: machine resources and API"; user `admin`, password = `GRAFANA_ADMIN_PASSWORD` in `.env` |
| Jaeger | http://localhost:16686 | traces of `/predict` (service `milk10k-api`) |
| nginx (optional) | http://localhost:8080 | only with `make up-proxy` or `make up-lb`; config in [nginx/nginx.conf](../nginx/nginx.conf) |

What nginx does in front of the API:

- It passes the API's paths except `/metrics`.
- It answers 413 above 21 MiB, and 429 above 10 requests/s on `/predict`, with a burst of 20.
- It caches `GET /openapi.json` for 1 minute (header `X-Cache-Status`) and never caches `/predict`.
- In profile `lb`, requests reach both API replicas, though not in strict alternation.

The screenshots of the running stack are in [monitoring.md](monitoring.md).

## Model download

`make up` runs `scripts/fetch_model.sh`. It downloads the model package from the GitHub Release
[`model-v1.0.0`](https://github.com/Yogurt01/milk10k-skin-lesion-mlops/releases/tag/model-v1.0.0) into
`artifacts/model_package/final-P1a-kg-onnx/`. Interrupted downloads resume, and files already verified are skipped.

The model package (CC BY-NC 4.0, non-commercial) is not in the image. Compose mounts it read-only. The script pins
the sha256 of `manifest.json` and checks every file against it ([scripts/README.md](../scripts/README.md)).

## Settings and security

- **Settings:** in `.env`, which is gitignored; the template is [`.env.example`](../.env.example). `make env` creates
  it with a random Grafana admin password. Compose refuses to start without one (no `admin/admin` fallback).
- **Network:** the API listens on `127.0.0.1:8000` only (nginx, when started, on `127.0.0.1:8080`). The scrapes and
  the traces use an internal network, `monitoring`.
- **Containers:** images are pinned by tag and digest. Every service drops all capabilities, sets
  `no-new-privileges`, and has a memory limit without swap and log rotation (10 MB × 3).
- **Monitoring configuration:** in [`monitoring/`](../monitoring/README.md). node-exporter and cAdvisor read host
  folders read-only. cAdvisor also reads the Docker and containerd sockets to name containers, which gives it control
  over Docker (see `compose.yaml`).
- **Start order:** Prometheus starts with the API without waiting for its health, so an API that cannot load its model
  still shows up in monitoring (`milk10k_model_ready` 0). Grafana waits for a healthy Prometheus.

The startup times, image sizes and memory of each service were measured in
[serving_measurements.md](serving_measurements.md#9-container-image-compose-model-fetch).
