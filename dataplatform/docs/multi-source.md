# Multi-source lake: ISIC collections as separate sources

Every image of the ISIC snapshot gets one bronze row per source that lists it. One shared taxonomy maps all diagnoses, and a gate stops silver on any image left unmapped. Dedup runs across sources, clinical and dermoscopic images are paired per lesion, gold gets source features, Feast serves them, and each source has a data card. The design and the facts behind it are in [multi-source-design.md](multi-source-design.md), the terms of each source in [sources.md](sources.md). The numbers below come from one local run on the full snapshot metadata (581,002 images) and on the images that are on this machine.

![Multi-source path: the tasks of the multi_source DAG with the taxonomy and GX gates](diagrams/multi-source-path.svg)

## Run it

```bash
make -C dataplatform fetch-collections   # once: the six image lists (metadata only), about 50 min
make -C dataplatform demo-multi-source   # the jobs below, then feast apply and the online view
make -C dataplatform stop-multi-source
```

What it needs:

- **The snapshot metadata.** `isic_archive_snapshot/ISIC_metadata.parquet` in `DP_DATA_DIR` ([data-plan.md](data-plan.md)). `make check-sources-input` checks it and the lists.
- **The MILK10k folder.** `MILK10K_DATA_DIR` in `dataplatform/.env` names the main project's prepared MILK10k folder. The jobs read it in place, mounted read-only at `/milk10k`, and never copy it. `make check-milk10k` stops with a message naming the key, never the path, when it is unset or the folder is missing.
- **The sample lake.** The statistics read the 10,015 sample images that `demo-lake` or `demo-batch` put in MinIO.

The stack is the `features` profile (MinIO, catalog-db, Valkey). The jobs run in the service `spark-sources`, which is the `spark` service plus the MILK10k mount, with 2 GiB of driver heap. The same chain is the Airflow DAG `multi_source` (manual trigger, the same runner and pool as `lake_batch`, which is unchanged).

| Target | What it writes | Time |
|---|---|---:|
| `bronze-sources` | `bronze.source_images`: one row per image per source; per-source checks | 167 s (again: 156 s, 0 rows written) |
| `silver-sources` | `silver.source_images` (one row per image, taxonomy v2), `silver.lesion_image_pairs`, `silver.source_lesion_overlap`; exit 1 on an unmapped image | 112 s |
| `gx-sources` | GX checkpoints of the map and the three silver tables | 33 s |
| `source-image-stats` | `silver.source_image_stats`: statistics, dHash and sha256 of every image that can be read | 181 s |
| `source-dedup` | `silver.source_duplicates` at three levels | 30 s |
| `gold-sources` | `gold.source_image_features`, `gold.source_image_labels`, `gold.lesion_pair_features`; the data cards | 64 s |
| `feast-apply`, `feast-materialize-sources` | entity `source_image`, two feature views; the online view into Valkey | 50 s, 13 s |

## Sources and counts

Sources are rows of [`reference/sources.csv`](../reference/sources.csv). Only rows with status `use` run, and an adapter refuses a source whose terms are not cleared (`excluded` or `backlog`). The ISIC sources share one adapter, which reads the source's collection lists. `isic_other` takes every snapshot image that no other list names.

| Source | Collections | Bronze rows | Published | Difference | Image objects in the lake |
|---|---|---:|---:|---:|---:|
| `ham10000` | 212 | 11,720 | 10,015 | +1,705 | 10,015 (the sample) |
| `milk10k` | 425, 424 | 11,438 | 11,438 | 0 | 0 (folder: 11,438) |
| `bcn20000` | 249 | 18,946 | 19,424 | −478 | 0 |
| `pad_ufes_20` | 406 | 2,298 | 2,298 | 0 | 0 |
| `isic2024` | 390 | 401,059 | 401,059 | 0 | 0 |
| `isic_other` | none | 135,541 | none | none | 0 |
| **Total** | | **581,002** | | | |

- **The totals add up.** The rows sum to 581,002, the snapshot's rows, with 581,002 distinct ids. No image is in two lists.
- **Published counts differ for two sources.** These differences are recorded in the data cards and in `bronze-counts.json`, not corrected:
  - HAM10000's collection 212 lists 11,720 images, not the 10,015 of the 2018 training set. The other 1,705 are the challenge's test (1,512, collection 67) and validation (193, collection 73) images, matched id by id; a model scored on that test set must leave them out of training;
  - BCN20000's collection 249 lists 18,946 images, not the paper's 19,424.
- **Attribution differs from the lists.** On all 11,720 `ham10000` rows the list's attribution differs from the snapshot's, and on 65,218 `isic2024` rows. The licence differs on none.
- **One list held line breaks.** Two free-text fields of collection 390 contain line breaks inside quotes. The lists are read in multi-line mode, which a first run showed is needed (401,061 rows, 2 of them not ISIC ids, until it was set).

## Taxonomy v2 and the gate

[`reference/taxonomy_map.csv`](../reference/taxonomy_map.csv) maps every (diagnosis 1, 2, 3) path of the snapshot to the 11 MILK10k classes. It has 77 rows: 75 generic and 2 for one dataset. A dataset row wins over the generic one. A row with only `diagnosis_1` gives benign or malignant without a class (label level 1), and a row with no diagnosis gives level 0. Each row carries its rationale, and 4 rows are marked [verify] there.

- **Rules.** `sources.taxonomy.problems()` checks the map: unique keys, a known class, malignant matching the class, a benign path never in a malignant class. The same rules are GX expectations in `quality/source_suites.py`.
- **Label levels.** Of 581,002 images: 95,250 at level 3 (a class), 465,695 at level 1, 20,057 at level 0, and 0 unmapped.
- **Agreement with MILK10k.** All 10,480 MILK10k training images get the class that MILK10k's own labels give them (10,480 of 10,480). The 958 benchmark images have no labels in that folder, so they were not compared.
- **The HAM10000 rows keep their map v1 class.** One dataset row exists for this. "Vascular" with no third level is VASC for HAM10000 (its `vasc`) and BEN_OTH elsewhere, as MILK10k labels its 4 images of that path. A first run without that row showed 180 HAM10000 images as BEN_OTH in the data card. The tests now pin map v1 for HAM10000.
- **The gate, shown.** With the Nevus row removed from a copy of the map, `silver_sources.py --map <copy>` stops with exit 1 and names the path (52,585 unmapped images), and no table changes.
- **GX.** `gx-sources`: 4 suites, 24 expectations, 0 failed, with the expected image count 581,002 read from bronze.

## Pairs and lesions shared across sources

- **Pairs.** A pair is one clinical and one dermoscopic image of a lesion within one source. There are 7,259 pairs: `milk10k` 5,719, one for each of its lesions, and `isic_other` 1,540, of which 283 are one of each and 1,257 the nearest acquisition day. A first version paired across sources, and 985 MILK10k clinical images got a HAM10000 dermoscopic image; pairs are now kept within a source.
- **Shared lesions.** `silver.source_lesion_overlap` lists 3,055 lesions with images in more than one source (8,872 images): `ham10000`+`milk10k` 985, `isic2024`+`isic_other` 2,004, `bcn20000`+`isic_other` 66. Its `split_group` (`lesion:<id>`) is also the split group in `gold.source_image_labels`, so a grouped split keeps a shared lesion on one side.

## Dedup

| Level | What it compares | Pairs found |
|---|---|---|
| `isic_id` | the same ISIC image listed by two sources | 0 (no image is in two lists) |
| `sha256` | the same file bytes under two ids | 2: the two known pairs of the sample, both on one lesion |
| `dhash` | 64-bit dHash within one modality, at most 3 bits apart | 7,631: `ham10000`/`ham10000` 6,859 (74 on one lesion), `ham10000`/`milk10k` 516 (65 on one lesion), `milk10k`/`milk10k` 256 (0 on one lesion) |

- **Hashes.** The sha256 and dHash come from `silver.source_image_hashes` (`source_image_hashes.py`), not from the image statistics. The sha256 is taken from the raw bytes, and the dHash from a reduced decode: a JPEG is decoded in greyscale at the largest DCT reduction (up to 1/8) that keeps at least 64 pixels on its shorter side; other formats take the statistics' decode. The 600×450 sample images decode at 1/4 (150×113). The job writes per chunk (64 fixed chunks), so a stopped run keeps its finished chunks and a rerun skips them; rows of an older hash version are computed again. Against the statistics' dHash, 10,439 of the 21,453 hashes changed (`ham10000` 4,562, `milk10k` 5,877): 7,063 by 1 bit, 2,471 by 2, 695 by 3, 210 by 4 to 8. The candidate set changed with them: 7,558 pairs before, 7,631 after, 5,649 in both. The two known exact duplicates are still found at distance 0. A first version reduced every JPEG to the smallest decode that gives the 9×8 input (1/8); it changed 15,920 hashes here, and on the small `isic2024` tiles of the full set 589 of 600, by up to 21 bits. With the 64-pixel minimum it is 319 of 600, by up to 7 bits.
- **Blocking.** The hash is split into 4 bands of 16 bits, and only images that share a band and a modality are compared. With bands = distance + 1, no pair within the distance is lost. That gave 1,061,539 comparisons (a pair that shares two bands is compared twice; the largest bucket held 576 images) and no skipped bucket. The distance is filtered inside the join, so only the close pairs are kept: the comparisons grow with the square of the images that share a band.
- **The first threshold was too loose.** Distance 7 with 8 bands gave 155,520 pairs and 17.5 million candidates. Even at distance 0, 44 HAM10000 pairs are different lesions: a 9×8 dHash collides on dermoscopic images. So this level is a list of candidates to review. No image is dropped.
- **Precision of the cross-source candidates.** On the full set, 30 random pairs from two different sources within 1 bit (seed 30; 26 at 1 bit, 4 at 0) were drawn on GKE as thumbnails, with the lesion ids in a separate key: a 30-pair sample, labelled blind by the author (label); label_final after an AI-assisted review. Strict precision counts the pairs showing the same image, lenient precision the same image or the same lesion, both over the pairs not marked unsure. label: strict 0 of 29 (0 %), lenient 4 of 29 (14 %), 1 unsure. label_final: strict 0 of 27 (0 %), lenient 1 of 27 (4 %), 3 unsure; 5 labels changed in the review. The key puts none of the 30 pairs on a shared lesion, so the labels agree with it for 25 of 29 and 26 of 27 pairs. The key compares lesion ids: matching ids confirm a shared lesion, but ids are not always linked across collections, so a "different" in the key does not prove that two images show different lesions. The 4 pairs at distance 0 are all different images. Cross-source candidates within 1 bit are for review, not for automatic removal. The labels and the key stay outside the repo.
- **Shared lesions.** Of the 859 MILK10k dermoscopic images on lesions shared with HAM10000, 65 are within 3 bits of a HAM10000 image of the same lesion, which suggests the same picture in both sets. Another 584 are 4-16 bits away and 210 are further. No clinical image is within 3 bits.

Image statistics exist for 21,453 images: the 10,015 sample objects in MinIO (sha256 checked against bronze) and the 11,438 images of the MILK10k folder. They took 7.5 ms per image on 4 cores. They stay limited to these images: on the full set `has_image_stats` is false by design, for the images of every other source, and the gold image features are empty there. The dHash level over all 581,002 images is a GKE step ([gke-runbook.md](gke-runbook.md#15c-session-5-the-multi-source-jobs-on-the-full-set)). The first GKE run of it read about 114,000 images at 44.5 images per second on 3 executor cores (67.5 ms per image and core, against 30 ms locally) and was stopped at its time limit before it wrote anything. The dedup now reads the hashes job instead, which writes per chunk. Its first GKE run, on 6 executor cores (3 on the Spot node, 3 on `core`), committed 55 of the 64 chunks (499,304 images) at 54.8 ms per image and core, about three times the planned time per image, before one executor ran out of memory ([gke-runbook.md](gke-runbook.md#what-session-6-changed)). The second run hashed the other 81,698 images, so `silver.source_image_hashes` covers all 581,002, and a rerun wrote nothing ([gke-runbook.md](gke-runbook.md#what-session-7-changed)). The full-set dedup job was stopped by its no-progress watchdog after the blocking, which skipped 27 buckets of more than 2,000 images; no pair was written. The full-set candidates were then computed offline from the hashes table (below). On the full set the bronze and silver tables equal the local ones source by source, and the GX checks pass.

### Full set, computed offline from the hashes table

`tools/offline_dedup.py` reads the Parquet data files of `silver.source_image_hashes` and `silver.source_images`, copied out of the lake bucket, and writes its report and the pairs to the reports folder; it writes nothing to the lake. It is the independent check of the Spark dedup job. The search uses the same bands as the job but compares every bucket in full, so no pair within the distance is lost, and a test checks it against a brute-force search. For 581,002 images it took 22 s and 1.7 GB of memory on the laptop.

```bash
python3 -I tools/offline_dedup.py --export <export folder> --out <reports folder> [--cards <data-cards folder>]
```

It found 5,287,887 pairs within 3 bits: 44,309 at distance 0, 255,502 at 1, 1,162,225 at 2 and 3,825,851 at 3. The job's blocking found 1,691,860, without the skipped buckets. Pairs of one modality, by source pair; "same" counts the pairs whose two images carry one lesion id.

| Cross-source pairs (no `isic2024`) | Distance 0 (same) | At most 1 bit (same) | At most 3 bits (same) |
|---|---:|---:|---:|
| `ham10000`/`milk10k` | 9 (8) | 47 (28) | 605 (80) |
| `ham10000`/`isic_other` | 2,265 (0) | 20,702 (0) | 368,801 (0) |
| `isic_other`/`milk10k` | 22 (0) | 410 (0) | 15,252 (0) |
| `bcn20000`/`isic_other` | 242 (6) | 1,248 (10) | 14,660 (18) |
| `bcn20000`/`ham10000` | 1 (0) | 11 (0) | 429 (0) |
| `milk10k`/`pad_ufes_20` | 1 (0) | 14 (0) | 156 (0) |
| `isic_other`/`pad_ufes_20` | 1 (0) | 11 (0) | 123 (0) |
| `bcn20000`/`milk10k` | 0 | 1 (0) | 63 (0) |

| Within one source (no `isic2024`) | Distance 0 (same) | At most 1 bit (same) | At most 3 bits (same) |
|---|---:|---:|---:|
| `isic_other` | 39,370 (2,028) | 263,742 (2,437) | 4,785,409 (5,016) |
| `bcn20000` | 2,144 (100) | 11,895 (268) | 80,382 (813) |
| `ham10000` | 63 (10) | 599 (28) | 9,050 (73) |
| `milk10k` | 11 (0) | 39 (0) | 256 (0) |
| `pad_ufes_20` | 26 (0) | 42 (0) | 124 (0) |

| Pairs with an `isic2024` image | Distance 0 (same) | At most 1 bit (same) | At most 3 bits (same) |
|---|---:|---:|---:|
| `isic2024`/`isic2024` | 154 (0) | 1,048 (0) | 12,108 (0) |
| `isic2024`/`isic_other` | 0 | 2 (0) | 469 (0) |

- **Where the pairs are.** `isic_other` holds 4.79 million of the 5.29 million pairs within 3 bits, and `isic2024` few: its tiles are not the source of the volume. At 3 bits the level is a list to review, not a duplicate count; distance 0 and 1 are the levels to look at first.
- **HAM10000 and MILK10k.** At distance 0, 8 of the 9 pairs are on one lesion; at 1 bit, 28 of 47. Locally (the HAM10000 download and the MILK10k folder) the same rule gave 516 pairs within 3 bits, 65 on one lesion; on the archive's copies it gives 605, 80 on one lesion.
- **No exact duplicate by sha256.** No two of the 581,002 archive files share a sha256, while the local run found 2 pairs. Both are HAM10000 images that exist under two ids (`ISIC_0024777`/`ISIC_0029938` and `ISIC_0024366`/`ISIC_0029861`), not MILK10k copies. The HAM10000 download stores each pair as two byte-identical files without metadata (218,552 and 255,190 bytes). The archive re-encodes the image (25,222 and 25,591 bytes), so its pixels differ from the download's, and writes each id into its own XMP metadata. The two archive objects of a pair therefore differ in 8 and 6 bytes and decode to identical pixels. On the archive these pairs are found at dHash distance 0; a sha256 of the file bytes cannot find exact duplicates there.

### Threshold for the full-set job

The full-set dedup job keeps pairs within 1 bit, with 2 bands of 32 bits: 299,811 pairs, 44,309 of them at distance 0. Within 3 bits the full set has 5,287,887 pairs, 4,785,409 of them inside `isic_other`, so 3 bits no longer picks out near duplicates at this size. Distance 0 alone would lose most of the HAM10000/MILK10k pairs on one lesion (8 at distance 0, 28 within 1 bit). With 2 bands and 1 bit, every pair within the distance shares a band, and the largest bucket holds 992 images, so no bucket is skipped.

Run locally on the copied tables (`local[3]`, 4 GiB driver), the job took 44 s: 6,998,126 band comparisons, 299,811 pairs. Its pairs equal the offline search's pairs within 1 bit: none missing on either side, no distance different. On GKE the job took 5 min 15 s and wrote the same 299,811 pairs; per source pair, the counts and the same-lesion split equal the offline search.

The same job with the old settings (4 bands, 3 bits, buckets above 2,000 skipped) also finished locally, in 102 s. Its longest task took 30.5 s, in a band join. The merge of the 1,691,860 pairs ran as one task of 5.0 s, and no task finished for at most 24.1 s. What stopped it on GKE is not known; the first local run, at a 3 GB container limit, was killed for memory right after the blocking. The new settings need about 1/16 of the band comparisons and write less than a fifth of the pairs.

## Gold, Feast and the data cards

- **`gold.source_image_features`** has 581,002 rows, entity `source_image` (`<dataset>:<isic_id>`). It holds source, modality, licence, age, sex, site, Fitzpatrick type, TBP tile type, the number of sources, whether the lesion is shared, and the image statistics where they exist. It is a Feast view kept offline only, a training-set view: 581,002 entities would need about 400 MB in Valkey, whose local limit is 192 MB. Read back with `get_historical_features`.
- **`gold.lesion_pair_features`** holds one row per pair of silver `lesion_image_pairs`, keyed by `lesion_id` and `clinical_isic_id`: 7,259 on the full set (milk10k 5,719, isic_other 1,540). It holds the statistics of the clinical and the dermoscopic image of a pair, and their difference; where an image has no statistics they are empty and `has_stats` is false. A lesion can have several pairs (11 `isic_other` lesions have 2 to 7). It is an online view on the entity `lesion`, materialised in 8.0 s when it had the 5,719 MILK10k rows; for a lesion with several pairs the online store keeps one of them.
- **`gold.source_image_labels`** holds the class, label level, malignant flag and split group. Labels are never a feature view. A map change appends versions: the VASC fix added 180.
- **Columns for the model.** `source_image_features` also has `lesion_id` and `object_uri`, and `lesion_pair_features` has the two image ids. `source_image_labels` also has `diagnosis_1` to `diagnosis_3`, `diagnosis_confirm_type`, `isic2018_split` (`test` or `validation` for the 1,705 ISIC 2018 Task 3 images, from collections 67 and 73), `exact_duplicate`, `near_dup_min_distance` (the smallest dHash distance within the dedup threshold) and `near_dup_cross_source`. These are keys, provenance, labels and flags: none is in a Feast view.
- **Export.** `gold_export.py` writes the latest row of every entity as Parquet, under a version derived from the three tables' snapshot ids, then `manifest.json`. The manifest gives the row counts, the schema with a role per column (key, feature, label, group, provenance, not_a_feature, synthetic), the sha256 and size of each file, the snapshot ids, the silver tables each snapshot was built from, and the non-null count of each column per dataset. Columns marked `not_a_feature` (the source, the licence, the tile and dermoscopic type, the duplicate counts, the file size and the image statistics) can stand in for the label, the split or the source. Fitzpatrick type is a feature column with no value for MILK10k, and the manifest shows it (0 non-null). The export can be read with pyarrow alone. Locally, on the 581,002 copied rows with a 3 GiB driver, gold took 67 s and the export 20 s: 7 files and the manifest; read back with boto3 and pyarrow, every sha256 and row count matched. On GKE, gold on the full set took 7 min 55 s and the export `gold-935e104fdb37` 1 min 55 s, read back from the lake bucket in the same way with every check passing. There, `lesion_pair_features` had 2,601 rows: an inner join kept a pair only where both images had statistics, and it also took 573 `isic_other` pairs. The table now keeps every MILK10k pair (5,719) with a left join: the statistics columns are empty and `has_stats` is false where an image has none, and the manifest gives the rows and the missing values per column and dataset (`rows_by_dataset`, `missing_by_dataset`). On the full local set it has 5,719 rows, all with statistics (the MILK10k folder). On GKE, the next gold run took MILK10k pairs only, as the same change also filtered the pairs to MILK10k: its export `gold-0a99197370d9` has 6,292 pair rows, the 5,719 MILK10k pairs and the 573 `isic_other` rows of the run before, which gold, as it only appends, still held as latest. Now gold takes every silver pair, and each build records its entities in `gold.build_entities`; the export keeps only the latest build's entities, while the gold tables keep their history. The manifest gives each table's build id and `latest_rows_not_in_build`. On the full local set gold took 51 s and the export 27 s, with 7,259 pair rows. On GKE, gold took 8 min 12 s and the export `gold-cc6dd6abf21a` 2 min 16 s: 7,259 pair rows, equal to silver per dataset, all with statistics, and no rows left out; read back with every check passing.
- **No change to the existing views.** `image_features`, `lesion_features`, `patient_features` and `lesion_activity` keep their definitions. `feast plan` lists only the registry's own timestamps.
- **Data cards.** `gold-sources` writes one card per source as JSON and Markdown under `DP_REPORTS_DIR/data-cards/`, and `make data-cards-docs` copies the Markdown to [data-cards/](data-cards/) only when run by hand. The cards in the repository hold the full-set counts of the GKE runs and the labelled sample, so `demo-multi-source` leaves them as they are; a local run on the sample would replace them. The cards hold counts only: listed and primary images, lesions, patients, the published count and the difference, list mismatches, licence, modality, label levels, classes, Fitzpatrick types, missing values, duplicate pairs, shared lesions and pairs.

| Card | Images | Notable |
|---|---:|---|
| [ham10000](data-cards/ham10000.md) | 11,720 | +1,705 against the published 10,015; all at label level 3 |
| [milk10k](data-cards/milk10k.md) | 11,438 | 5,719 pairs; 985 lesions shared with HAM10000 |
| [bcn20000](data-cards/bcn20000.md) | 18,946 | −478 against the paper |
| [pad_ufes_20](data-cards/pad_ufes_20.md) | 2,298 | CC-BY; all clinical (smartphone) and all at label level 3 |
| [isic2024](data-cards/isic2024.md) | 401,059 | three licences in one source; 400,066 at label level 1 |
| [isic_other](data-cards/isic_other.md) | 135,541 | everything no chosen list names |

## Where the build differs from the plan

| Plan | Built | Why |
|---|---|---|
| lists through `isic-cli` | the public API, same CSV layout (`ingest/isic_api.py`) | `isic-cli` 12.8.0 refuses to run without an upgrade, and 13.0.0 cannot be installed. The sample download now falls back to the API in the same way |
| `ham10000` from collection 66 (10,015) | collection 212 (11,720) | the source is HAM10000's own collection. The difference is in its card |
| one bronze task per source | one bronze job for all | `isic_other` needs every other list |
| dHash up to 7 bits | up to 3 bits, 4 bands | distance 7 matched many different lesions (above) |
| the full set at up to 3 bits | up to 1 bit, 2 bands | 5.29 million pairs within 3 bits on the full set ([threshold](#threshold-for-the-full-set-job)) |
| both source views online | `source_image_features` offline only | Valkey's local memory limit |

## Not done

- **Derm7pt and PH2.** Derm7pt is excluded (CC BY-NC-ND 4.0), and its feature design stays in the plan. PH2 stays in the backlog until its terms are read on a primary page ([sources.md](sources.md)).
- **The full set's images.** Statistics, dHash and the pair features of the non-MILK10k pairs need the images in the lake bucket. The GKE sessions ran bronze, silver, the GX checks and the sha256 and dHash on the full set. The full-set candidates were computed offline from the hashes table. The last session ran the dedup, the near-duplicate sample, gold and its export on the full set. The statistics wrote 38 of their 64 chunks (344,723 images) before their time limit, and the next session wrote the other 26 (236,279 images): every image of the full set has statistics ([gke-runbook.md](gke-runbook.md#what-session-9-changed)).
- **Not measured or checked:**
  - the precision of the dHash candidates beyond the 30-pair sample (within one source, or at 2-3 bits);
  - whether all MILK10k archive files are byte-identical to the MILK10k folder's: 100 of them (50 clinical, 50 dermoscopic, a seeded random draw) have the same sha256, size (600 × 450), JPEG quality estimate (75) and pixels; the other 11,338 are not compared;
  - the labels of the 958 MILK10k benchmark images.
