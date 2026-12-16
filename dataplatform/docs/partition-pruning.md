# Partition pruning evidence: `lake.bronze.isic_metadata`

Recorded 2026-12-17 with Trino 484 on the local sample (10,015 rows), snapshot `4456616162412144717`. Re-create with `make -C dataplatform trino-shell` and the statements below.

Partition spec: `PARTITIONED BY (dataset_id, diagnosis_1)` (DDL: `SHOW CREATE TABLE lake.bronze.isic_metadata`). The sample has one dataset and three `diagnosis_1` values, so the table has three partitions, one Parquet file each.

## Result

| Query | Splits (files) read | Rows read | Physical input |
|---|---:|---:|---:|
| `WHERE diagnosis_1 = 'Malignant'` | 1 of 3 | 1,824 | 89.73 kB |
| no filter | 3 of 3 | 10,015 | 477.55 kB |

The filter on the partition column is pushed into the table scan (`constraint on [diagnosis_1]`), and Iceberg plans only the file of the `Malignant` partition (91,887 bytes in the `$files` table below): 2 of 3 files and 82% of the rows are never read.

## 1. Partitions (`$partitions` metadata table)

```sql
SELECT partition, record_count, file_count, total_size FROM lake.bronze."isic_metadata$partitions" ORDER BY record_count DESC;
```

```text
                          partition                           | record_count | file_count | total_size
--------------------------------------------------------------+--------------+------------+------------
 {dataset_id=isic2018_task3_train, diagnosis_1=Benign}        |         8061 |          1 |     379611
 {dataset_id=isic2018_task3_train, diagnosis_1=Malignant}     |         1824 |          1 |      91887
 {dataset_id=isic2018_task3_train, diagnosis_1=Indeterminate} |          130 |          1 |      17516
(3 rows)
```

## 2. Data files (`$files` metadata table)

```sql
SELECT partition, record_count, file_size_in_bytes, file_path FROM lake.bronze."isic_metadata$files" ORDER BY record_count DESC;
```

```text
                          partition                           | record_count | file_size_in_bytes |                                                                                 file_path
--------------------------------------------------------------+--------------+--------------------+----------------------------------------------------------------------------------------------------------------------------------------------------------------------------
 {dataset_id=isic2018_task3_train, diagnosis_1=Benign}        |         8061 |             379611 | s3://lakehouse/warehouse/bronze/isic_metadata/data/dataset_id=isic2018_task3_train/diagnosis_1=Benign/00000-50-65d95ac9-f6f4-4efe-9732-9b50f58aba91-0-00002.parquet
 {dataset_id=isic2018_task3_train, diagnosis_1=Malignant}     |         1824 |              91887 | s3://lakehouse/warehouse/bronze/isic_metadata/data/dataset_id=isic2018_task3_train/diagnosis_1=Malignant/00000-50-65d95ac9-f6f4-4efe-9732-9b50f58aba91-0-00001.parquet
 {dataset_id=isic2018_task3_train, diagnosis_1=Indeterminate} |          130 |              17516 | s3://lakehouse/warehouse/bronze/isic_metadata/data/dataset_id=isic2018_task3_train/diagnosis_1=Indeterminate/00000-50-65d95ac9-f6f4-4efe-9732-9b50f58aba91-0-00003.parquet
(3 rows)
```

## 3. Plan with the partition filter (`EXPLAIN`)

```sql
EXPLAIN SELECT diagnosis_3, count(*) AS images FROM lake.bronze.isic_metadata WHERE diagnosis_1 = 'Malignant' GROUP BY diagnosis_3;
```

```text
                                                Query Plan
----------------------------------------------------------------------------------------------------------
 Trino version: 484
 Fragment 0 [HASH]
     Output layout: [diagnosis_3, count]
     Output partitioning: SINGLE []
     Output[columnNames = [diagnosis_3, images]]
     │   Layout: [diagnosis_3:varchar, count:bigint]
     │   Estimates: {rows: ? (?), cpu: 0, memory: 0B, network: 0B}
     │   images := count
     └─ Aggregate[type = FINAL, keys = [diagnosis_3]]
        │   Layout: [diagnosis_3:varchar, count:bigint]
        │   Estimates: {rows: ? (?), cpu: 26.26k, memory: ?, network: 0B}
        │   count := count(count_4)
        └─ LocalExchange[partitioning = HASH, arguments = [diagnosis_3::varchar]]
           │   Layout: [diagnosis_3:varchar, count_4:bigint]
           │   Estimates: {rows: 1824 (26.26kB), cpu: 26.26k, memory: 0B, network: 0B}
           └─ RemoteSource[sourceFragmentIds = [1]]
                  Layout: [diagnosis_3:varchar, count_4:bigint]

 Fragment 1 [SOURCE]
     Output layout: [diagnosis_3, count_4]
     Output partitioning: HASH [diagnosis_3]
     Aggregate[type = PARTIAL, keys = [diagnosis_3]]
     │   Layout: [diagnosis_3:varchar, count_4:bigint]
     │   Estimates: {rows: 1824 (26.26kB), cpu: ?, memory: ?, network: ?}
     │   count_4 := count(*)
     └─ TableScan[table = lake:bronze.isic_metadata$data@4456616162412144717 constraint on [diagnosis_1]]
            Layout: [diagnosis_3:varchar]
            Estimates: {rows: 1824 (10.23kB), cpu: 10.23k, memory: 0B, network: 0B}
            diagnosis_3 := 16:diagnosis_3:varchar
            14:diagnosis_1:varchar
                :: [[Malignant]]


(1 row)
```

## 4. Executed with the partition filter (`EXPLAIN ANALYZE`): 1 split, 1,824 rows

```sql
EXPLAIN ANALYZE SELECT diagnosis_3, count(*) AS images FROM lake.bronze.isic_metadata WHERE diagnosis_1 = 'Malignant' GROUP BY diagnosis_3;
```

```text
                                                                                   Query Plan
---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
 Trino version: 484
 Queued: 175.30us, Analysis: 14.30ms, Planning: 59.70ms, Execution: 240.34ms, Finishing: 0.00ns
 Fragment 1 [HASH]
     CPU: 6.91ms, Scheduled: 11.35ms, Blocked 1.58s (Input: 768.37ms, Output: 0.00ns), Input: 3 rows (103B); per task: avg.: 3.00 std.dev.: 0.00, Output: 3 rows (103B)
     Peak Memory: 472B, Tasks count: 1; per task: max: 472B
     Output layout: [diagnosis_3, count]
     Output partitioning: SINGLE []
     Aggregate[type = FINAL, keys = [diagnosis_3]]
     │   Layout: [diagnosis_3:varchar, count:bigint]
     │   Estimates: {rows: ? (?), cpu: 26.26k, memory: ?, network: 0B}
     │   CPU: 3.00ms (15.79%), Scheduled: 5.00ms (20.83%), Blocked: 0.00ns (0.00%), Output: 3 rows (103B)
     │   Input avg.: 0.19 rows, Input std.dev.: 208.17%
     │   count := count(count_4)
     └─ LocalExchange[partitioning = HASH, arguments = [diagnosis_3::varchar]]
        │   Layout: [diagnosis_3:varchar, count_4:bigint]
        │   Estimates: {rows: 1824 (26.26kB), cpu: 26.26k, memory: 0B, network: 0B}
        │   CPU: 0.00ns (0.00%), Scheduled: 2.00ms (8.33%), Blocked: 808.00ms (51.27%), Output: 3 rows (103B)
        │   Input avg.: 0.19 rows, Input std.dev.: 387.30%
        └─ RemoteSource[sourceFragmentIds = [2]]
               Layout: [diagnosis_3:varchar, count_4:bigint]
               CPU: 0.00ns (0.00%), Scheduled: 0.00ns (0.00%), Blocked: 768.00ms (48.73%), Output: 3 rows (103B)
               Input avg.: 0.19 rows, Input std.dev.: 387.30%

 Fragment 2 [SOURCE]
     CPU: 16.58ms, Scheduled: 17.63ms, Blocked 0.00ns (Input: 0.00ns, Output: 0.00ns), Input: 1824 rows (52.23kB); per task: avg.: 1824.00 std.dev.: 0.00, Output: 3 rows (103B)
     Peak Memory: 1.11MB, Tasks count: 1; per task: max: 1.11MB
     Output layout: [diagnosis_3, count_4]
     Output partitioning: HASH [diagnosis_3]
     Aggregate[type = PARTIAL, keys = [diagnosis_3]]
     │   Layout: [diagnosis_3:varchar, count_4:bigint]
     │   Estimates: {rows: 1824 (26.26kB), cpu: ?, memory: ?, network: ?}
     │   CPU: 6.00ms (31.58%), Scheduled: 7.00ms (29.17%), Blocked: 0.00ns (0.00%), Output: 3 rows (103B)
     │   Input avg.: 1824.00 rows, Input std.dev.: 0.00%
     │   count_4 := count(*)
     └─ TableScan[table = lake:bronze.isic_metadata$data@4456616162412144717 constraint on [diagnosis_1]]
            Layout: [diagnosis_3:varchar]
            Estimates: {rows: 1824 (10.23kB), cpu: 10.23k, memory: 0B, network: 0B}
            CPU: 10.00ms (52.63%), Scheduled: 10.00ms (41.67%), Blocked: 0.00ns (0.00%), Output: 1824 rows (52.23kB)
            Input avg.: 1824.00 rows, Input std.dev.: 0.00%
            diagnosis_3 := 16:diagnosis_3:varchar
            14:diagnosis_1:varchar
                :: [[Malignant]]
            Input: 1824 rows (52.23kB), Physical input: 89.73kB, Physical input time: 30.06us, Splits: 1, Splits generation wait time: 20.43ms


(1 row)
```

## 5. Executed without a filter (`EXPLAIN ANALYZE`): 3 splits, 10,015 rows

```sql
EXPLAIN ANALYZE SELECT diagnosis_3, count(*) AS images FROM lake.bronze.isic_metadata GROUP BY diagnosis_3;
```

```text
                                                                                     Query Plan
------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
 Trino version: 484
 Queued: 216.89us, Analysis: 18.13ms, Planning: 17.13ms, Execution: 184.45ms, Finishing: 0.00ns
 Fragment 1 [HASH]
     CPU: 9.11ms, Scheduled: 20.88ms, Blocked 1.30s (Input: 639.33ms, Output: 0.00ns), Input: 8 rows (244B); per task: avg.: 8.00 std.dev.: 0.00, Output: 8 rows (244B)
     Peak Memory: 1.20kB, Tasks count: 1; per task: max: 1.20kB
     Output layout: [diagnosis_3, count]
     Output partitioning: SINGLE []
     Aggregate[type = FINAL, keys = [diagnosis_3]]
     │   Layout: [diagnosis_3:varchar, count:bigint]
     │   Estimates: {rows: ? (?), cpu: 142.70k, memory: ?, network: 0B}
     │   CPU: 3.00ms (9.09%), Scheduled: 9.00ms (13.24%), Blocked: 0.00ns (0.00%), Output: 8 rows (244B)
     │   Input avg.: 0.50 rows, Input std.dev.: 122.47%
     │   count := count(count_4)
     └─ LocalExchange[partitioning = HASH, arguments = [diagnosis_3::varchar]]
        │   Layout: [diagnosis_3:varchar, count_4:bigint]
        │   Estimates: {rows: 10015 (142.70kB), cpu: 142.70k, memory: 0B, network: 0B}
        │   CPU: 0.00ns (0.00%), Scheduled: 2.00ms (2.94%), Blocked: 664.00ms (50.96%), Output: 8 rows (244B)
        │   Input avg.: 0.50 rows, Input std.dev.: 234.52%
        └─ RemoteSource[sourceFragmentIds = [2]]
               Layout: [diagnosis_3:varchar, count_4:bigint]
               CPU: 1.00ms (3.03%), Scheduled: 1.00ms (1.47%), Blocked: 639.00ms (49.04%), Output: 8 rows (244B)
               Input avg.: 0.50 rows, Input std.dev.: 234.52%

 Fragment 2 [SOURCE]
     CPU: 29.28ms, Scheduled: 55.78ms, Blocked 0.00ns (Input: 0.00ns, Output: 0.00ns), Input: 10015 rows (215.57kB); per task: avg.: 10015.00 std.dev.: 0.00, Output: 8 rows (244B)
     Peak Memory: 3.23MB, Tasks count: 1; per task: max: 3.23MB
     Output layout: [diagnosis_3, count_4]
     Output partitioning: HASH [diagnosis_3]
     Aggregate[type = PARTIAL, keys = [diagnosis_3]]
     │   Layout: [diagnosis_3:varchar, count_4:bigint]
     │   Estimates: {rows: 10015 (142.70kB), cpu: ?, memory: ?, network: ?}
     │   CPU: 7.00ms (21.21%), Scheduled: 24.00ms (35.29%), Blocked: 0.00ns (0.00%), Output: 8 rows (244B)
     │   Input avg.: 3338.33 rows, Input std.dev.: 102.16%
     │   count_4 := count(*)
     └─ TableScan[table = lake:bronze.isic_metadata$data@4456616162412144717]
            Layout: [diagnosis_3:varchar]
            Estimates: {rows: 10015 (54.59kB), cpu: 54.59k, memory: 0B, network: 0B}
            CPU: 22.00ms (66.67%), Scheduled: 32.00ms (47.06%), Blocked: 0.00ns (0.00%), Output: 10015 rows (215.57kB)
            Input avg.: 3338.33 rows, Input std.dev.: 102.16%
            diagnosis_3 := 16:diagnosis_3:varchar
            Input: 10015 rows (215.57kB), Physical input: 477.55kB, Physical input time: 132.42us, Splits: 3, Splits generation wait time: 5.60ms


(1 row)
```
