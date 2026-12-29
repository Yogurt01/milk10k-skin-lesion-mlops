# Feature store: Feast

Feast 0.69.0 serves the gold features. The offline store is the lake: the Spark offline store reads the gold Iceberg tables in place. The online store is the Feast redis online store, served by Valkey (Redis-compatible, BSD-3). The registry is a SQL registry in its own database on `catalog-db`. Entities are `image`, `lesion` and `patient`; there are three gold feature views and one stream view, `lesion_activity`. A small consumer pushes each window of `stream.lesion-activity` to both stores, and Airflow's `feast_materialize` task refreshes the online store from gold. Everything runs in one Feast image: a Java 17 runtime with the Spark install, the lake jars and the Feast packages. Design, decisions and measurements: [feature-store-design.md](feature-store-design.md).

## Run it

Needs gold from `demo-batch`. Valkey keeps no data across restarts (no AOF or RDB file), so each demo materialises before any online lookup.

```bash
make -C dataplatform demo-features    # registry, feast apply, materialise gold into Valkey, an online lookup
make -C dataplatform stop-features
```

`demo-features` runs, in order:

```bash
make -C dataplatform feast-image                     # only when missing: Java 17 runtime + the Spark install + the Feast packages
make -C dataplatform up PROFILE=features             # MinIO, catalog-db, Valkey
make -C dataplatform feast-registry-setup            # registry role and database (also on an older catalog-db volume)
make -C dataplatform feast-apply                     # push table if missing, feast apply, list the objects
make -C dataplatform feast-materialize               # the three gold views into Valkey
make -C dataplatform feast-online ENTITY=lesion      # three sample keys (or ID=<key>); ENTITY=image|lesion|patient
```

### Freshen demo

A clinic change reaches the online store through CDC, a Flink window and the consumer. With `WINDOW=1m` the target is within 150 s; with the default 5-minute window, within about 6.5 min. It needs the stream and the feature store demos once before.

```bash
make -C dataplatform demo-freshen    # stream stage + MinIO, catalog-db, Valkey; the latency marker test, 3 runs
make -C dataplatform stop-freshen    # consumer (offsets committed), writer, push-table upkeep, then the stack
```

`demo-freshen` runs `up PROFILE=freshen` (no Trino, Spark or Airflow), `cdc-setup`, `cdc-register`, `cdc-wait`, `feast-materialize` (the online store starts empty), `flink-submit-table WINDOW=1m WATERMARK=1m`, `writer` (later events move the watermark), `freshen-start` (the consumer: Kafka, then a push to the online and the offline store) and `freshen-latency RUNS=3` (commit to online, then the offline check). `stop-freshen` runs `freshen-stop`, `writer-stop`, `feast-compact` and `down PROFILE=freshen`. Fresh-clone times: [docs index](README.md#fresh-clone-run).

## Targets

| Target | What it does |
|---|---|
| `test-feast` | point-in-time tests against the lake (profile `features` up). The lake test needs lesions with more than one gold version: run the stream demo (the writer adds observations), then the orchestration demo with no `clinic-reseed` in between, before it |
| `freshen-restart-check` | stop the consumer 90 s, start it, then compare the topic with both stores |
| `feast-snapshots` | snapshots, data files and rows of the push table |
| `feast-plan`, `feast-objects` | what `feast apply` would change; the entities, data sources and feature views in the registry |
| `freshen-logs` | the consumer's last lines: windows per push, push time, `push_done - window_end` |
| `freshen-verify` | online values against the latest window per lesion in the topic (only lesions whose latest window was appended after Valkey started; older ones are counted as skipped), every topic window in the push table, retrieval against an as-of answer |
| `freshen-replay-check REPLAY=100` | moves the consumer's offsets back, starts it, then `freshen-verify` (duplicates offline, nothing changed online) |
| `feast-compact EXPIRE_MINUTES=60 KEEP_SNAPSHOTS=5` | rewrites the push table's small files and expires old snapshots; run it after each demo |
| `stats DURATION=900` | `docker stats` sample, as in the other stages |

The DAG's `feast_materialize` task needs the Feast image of the current commit: `make up PROFILE=orchestration` checks it.

## Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root.

| Screenshot | Command |
|---|---|
| Registered objects | profile `features` up: `make -C dataplatform feast-apply` (the end of the output: entities, data sources, feature views) |
| Online lookup | profile `features` up: `make -C dataplatform feast-materialize`, then `make -C dataplatform feast-online ENTITY=lesion` (and `ENTITY=image`, `ENTITY=patient`) |
| Latency marker test | profile `freshen` up, Flink job and writer running, consumer started: `make -C dataplatform freshen-latency RUNS=3` |
| Point-in-time tests | profile `features` up: `make -C dataplatform test-feast` (the fixture table, the push line, the lake test line, `4 passed`) |
| Airflow graph with `feast_materialize` | profile `orchestration` up, one successful run: UI → Dags → `lake_batch` → Runs → a run with state success → Graph |

## Evidence

| Item | Evidence |
|---|---|
| Apply | `feast apply` on the SQL registry: 3 entities, 5 data sources, 4 feature views; `feast plan`: no changes to infrastructure |
| Online lookups | three sample keys per view returned their gold values (nulls only where gold has nulls) |
| Airflow run | `lake_batch` with `feast_materialize` succeeded; the task materialised the three views in 9.0 s; `make test-dags`: 17 passed |
| Freshen latency | `WINDOW=1m`, two series of 3 runs: commit → online 105.4 s, 115.7 s, 125.4 s, and 88.6 s, 101.2 s, 109.1 s (target ≤ 150 s); in all 6 runs the marker window was in the offline store and historical retrieval returned it at `window_end` |
| Restart | consumer stopped 90 s, then started: lag 0; online 1,552 lesions, 0 mismatches with the topic; all 3,795 topic windows in the push table; retrieval of 200 windows, 0 mismatches |
| Replay | offsets moved back 300 records: 300 duplicate rows offline, online unchanged (0 mismatches), retrieval over 100 duplicated windows unchanged (0 mismatches) |
| Point-in-time tests | `make test-feast`: 4 passed: the fixture boundaries, tie-break and TTL; push, then retrieve in the same process; the lake test, 200 rows, 0 mismatches against an independent as-of query; no label from a feature view |
| Push table upkeep | 21 snapshots and 21 files after about 17 minutes of pushes; after `feast-compact`, 5 snapshots and 1 file, rows unchanged |
| Memory | freshen demo peak 3,927 MiB in one sample (with a check container), the demo services 3,144 MiB; Airflow run with `feast_materialize`: the task's container 868 MiB, the largest total 3,472 MiB (during silver) |

## Screenshots

| What it shows | File |
|---|---|
| `feast apply`: entities, data sources and feature views in the registry | [fs-feast-apply.png](images/fs-feast-apply.png) |
| Online lookup of three lesions right after `feast-materialize` | [fs-online-lookup.png](images/fs-online-lookup.png) |
| Latency marker test: 88.6, 101.2, 109.1 s, offline checks 3/3 | [fs-freshen-latency.png](images/fs-freshen-latency.png) |
| Point-in-time tests: fixture cases, push line, lake test with 0 mismatches, 4 passed | [fs-pit-test.png](images/fs-pit-test.png) |
| Airflow graph: `feast_materialize` green between `gold` and `snapshot_report` | [fs-airflow-materialize.png](images/fs-airflow-materialize.png) |

