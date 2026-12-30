# Multi-source design: ISIC collections and external sets as separate sources

The goal is several skin-lesion sources in one lake. Each source gets its own adapter, all of them share one diagnosis taxonomy, and some add features of their own. This note is the design, with the facts it rests on. What was built, how to run it and what it measured are in [multi-source.md](multi-source.md), which also lists where the build differs from this plan. The terms of each source and the decision to use it are in [sources.md](sources.md).

| Layer | What changes |
|---|---|
| Bronze | one adapter per source writes a shared table, `bronze.source_images`, and keeps the source's own metadata |
| Silver | diagnoses mapped to one shared taxonomy (a versioned table in the repository), modality, dedup across sources, clinical–dermoscopic pairs |
| Gold | shared features plus source-specific ones, a data card per source, served through Feast |
| Orchestration | a new DAG, `multi_source`; `lake_batch` and its tests stay as they are |

## 1. What the snapshot holds

Read from the local copy of `ISIC_metadata.parquet`, the same file as on the landing bucket (8,085,391 bytes; its MD5 equals the ETag recorded in the transfer manifest).

**There is no collection column.** The parquet has 34 columns: ids, `attribution`, `copyright_license`, patient data, five diagnosis levels, `image_type` and acquisition details. Collections are a concept of the ISIC API: it lists 63 public collections, and one image can be in several of them (HAM10000 and the 2018 challenge set, for example). The closest grouping inside the file is `attribution`, with 26 values:

| Attribution | Images | Lesions | Licence | Modality | `diagnosis_1` | `diagnosis_3` | Fitzpatrick |
|---|---:|---:|---|---|---:|---:|---:|
| Memorial Sloan Kettering Cancer Center | 151,434 | 20,223 | CC-BY 149,818, CC-0 1,616 | TBP tile 129,068, dermoscopic 20,830, clinical 1,276, RCM 260 | 151,366 | 4,157 | 5,588 |
| Hospital Clínic de Barcelona, Department of Dermatology | 115,197 | 11,193 | CC-BY-NC | TBP tile 105,724, dermoscopic 9,473 | 115,197 | 387 | 0 |
| University Hospital of Basel (ISIC 2024) | 65,218 | 3,004 | CC-BY-NC | TBP tile 65,218 | 65,218 | 146 | 0 |
| Frazer Institute, University of Queensland | 51,768 | 9,056 | CC-BY | TBP tile 51,768 | 51,768 | 216 | 0 |
| Diamantina Institute, University of Queensland | 35,174 | 10,279 | CC-BY 32,086, CC-0 3,088 | dermoscopic 35,174 | 34,725 | 185 | 0 |
| ViDIR Group, Medical University of Vienna | 32,456 | 14,411 | CC-BY-NC | dermoscopic 19,815, TBP tile 12,640, none 1 | 32,443 | 19,644 | 0 |
| Courtesy of ACEMID MIA | 28,665 | 1,792 | CC-0 | TBP tile 28,665 | 28,665 | 64 | 0 |
| Anonymous | 19,640 | 2,800 | CC-0 19,441, CC-BY 199 | dermoscopic 19,540, clinical 100 | 19,596 | 19,456 | 0 |
| Hospital Clínic de Barcelona | 19,593 | 5,596 | CC-BY-NC | dermoscopic 19,593 | 18,063 | 17,910 | 0 |
| Hospital Clínic de Barcelona and Frazer Institute | 16,954 | 0 | CC-BY | TBP tile 16,954 | 0 | 0 | 0 |
| Imperial College London | 12,345 | 0 | CC-BY | dermoscopic 12,345 | 12,345 | 12,333 | 0 |
| MILK study team | 11,438 | 5,719 | CC-BY-NC | dermoscopic 5,719, clinical 5,719 | 10,480 | 10,322 | 0 |
| University of Athens, Andreas Syggros Hospital | 9,777 | 1,968 | CC-BY | TBP tile 7,976, dermoscopic 1,801 | 9,777 | 1,821 | 0 |
| MEL-SELF Trial | 3,008 | 837 | CC-BY | dermoscopic 3,008 | 3,008 | 19 | 1,821 |
| Sydney Melanoma Diagnostic Center, Royal Prince Alfred Hospital | 2,437 | 2,437 | CC-BY-NC | dermoscopic 2,437 | 2,437 | 433 | 1,915 |
| Federal University of Espírito Santo (UFES) | 2,298 | 1,891 | CC-BY | clinical 2,298 | 2,298 | 2,298 | 1,494 |
| Hospital Italiano de Buenos Aires | 1,635 | 1,257 | CC-BY | dermoscopic 1,280, clinical 355 | 1,635 | 1,584 | 1,517 |
| International Dermoscopy Society | 666 | 0 | CC-BY-NC | dermoscopic 666 | 666 | 666 | 0 |
| University Hospital Basel, repeated dermoscopic images | 585 | 116 | CC-BY-NC | dermoscopic 585 | 585 | 245 | 0 |
| Department of Dermatology, Medical University of Vienna | 328 | 0 | CC-BY-NC | dermoscopic 328 | 328 | 328 | 0 |
| 6 smaller contributors (187, 150, 36, 7, 5 and 1 images) | 386 | 187 | CC-BY 379, CC-0 7 | dermoscopic 350, TBP tile 36 | 345 | 345 | 0 |
| **Total** | **581,002** | | CC-BY 280,267, CC-BY-NC 247,918, CC-0 52,817 | TBP tile 418,049, dermoscopic 152,944, clinical 9,748, RCM 260, none 1 | 560,945 | 92,559 | 12,335 |

Modality comes from `image_type`: `dermoscopic`; `clinical: close-up` and `clinical: overview`; `TBP tile: close-up` and `TBP tile: overview` (crops from 3D total-body photography); and three RCM types (reflectance confocal microscopy). Diagnosis columns: `diagnosis_1` is Benign, Malignant or Indeterminate (560,945 rows), `diagnosis_2` has 25 values (95,735 rows), `diagnosis_3` 58 values (92,559 rows), and `diagnosis_4` and `diagnosis_5` refine further (16,918 and 7,779 rows). 465,210 images have only `diagnosis_1`, 3,176 stop at `diagnosis_2`, and 20,057 have no diagnosis.

Four findings shape the design:

- **Attribution is not a stable key.** The 10,015 images of the sample (the 2018 challenge collection, HAM10000) have the attribution "ViDIR Group, …" in the snapshot. The collection CSV that `isic-cli` returned for the sample says "MILK study team" for all 10,015, and `diagnosis_3` differs on 142 of them. Adapters therefore select images by collection membership, and not by attribution.
- **Some counts reconcile exactly with the published ones.**
  - MILK study team: 11,438 images = 10,480 training + 958 test images; 5,719 lesions = 5,240 + 479.
  - UFES: 2,298 images, the PAD-UFES-20 release. Its lesion ids do not match: 1,891 in ISIC, against 1,641 lesions on the release page.
  - `TBP tile: close-up`: 401,059, the ISIC 2024 training set. Its CC-BY and CC-0 rows add up to 217,477, the permissive subset.
- **Lesions cross sources.** 985 MILK10k lesions share their `lesion_id` with ViDIR images (2,155 dermoscopic images), and 1,895 of those images are in the HAM10000 sample. Any training split across sources must group by lesion.
- **The v1 diagnosis map covers little of the full set.** It maps the 7 HAM10000 classes, and full-set silver left 501,777 of 581,002 images unmapped ([gke-sessions.md](gke-sessions.md)). Full-set silver also found 0 sha256 duplicates, where the 2018 sample package has 2. So the snapshot's bytes for those images differ from the package, and exact hashes alone miss re-encoded copies.

## 2. ISIC collections as sources

| Dataset | ISIC collection | Images (snapshot check) | Licence | Modality | Why its own adapter |
|---|---|---:|---|---|---|
| `ham10000` | 212 (HAM10000); the 2018 challenge list (66) is already on disk | 10,015, matched against the list on disk | CC-BY-NC | dermoscopic | the current sample; the existing path becomes this adapter |
| `milk10k` | 425 (training) and 424 (benchmark) | 11,438, 5,719 lesions | CC-BY-NC | one clinical close-up and one dermoscopic image per lesion, for every lesion | pairing; the class set of the main project's model; lesions shared with HAM10000 |
| `bcn20000` | 249 | 19,593 with the attribution "Hospital Clínic de Barcelona"; the paper gives 19,424, so the list decides | CC-BY-NC | dermoscopic | a second large dermoscopic set with full diagnoses |
| `pad_ufes_20` | 406 | 2,298 | CC-BY | clinical smartphone photos | Fitzpatrick type on 1,494 images; a permissive licence; also released on Mendeley, the dedup example |
| `isic2024` | 390 (2024 training) | 401,059 TBP tiles | CC-BY 188,812, CC-0 28,665, CC-BY-NC 183,582 | TBP tiles | mixed licences inside one source; almost all benign (1,065 have `diagnosis_3`); full set on GKE only |
| `isic_other` | none: what no chosen collection covers | the rest of 581,002 | per image | per image | per-source counts must add up to the snapshot |

Membership lists are a metadata download only, saved in the data folder with their sha256, like the sample's. The plan was `isic-cli metadata download --collections <id>`, as for the sample; `isic-cli` 12.8.0 now refuses to run until it is upgraded, and 13.0.0 cannot be installed (a dependency is missing from PyPI), so `make fetch-collections` reads the same lists from the public ISIC API ([sources.md](sources.md#isic-archive)). Attribution and `image_type` rules stay as a cross-check: they reconcile for `milk10k`, `pad_ufes_20` and `isic2024`, and not for `ham10000` or `bcn20000`.

The smaller collections (MSK subsets, DERM12345, HIBA, MEL-SELF, the challenge sets) stay in `isic_other`. Each can become a source later by adding a row to the registry, with no new code.

## 3. Shared bronze schema

`bronze.source_images`, partitioned by `dataset`, holds one row per image per source. An ISIC image in two chosen collections has two rows; silver resolves that.

| Column | Type | Content |
|---|---|---|
| `dataset` | STRING NOT NULL | the source name from the registry (`ham10000`, `milk10k`, …) |
| `source_id` | STRING NOT NULL | the image id inside the source (`isic_id` for ISIC; the case and image name for external sets) |
| `image_key` | STRING NOT NULL | `<dataset>:<source_id>`, the Feast join key across sources |
| `isic_id`, `lesion_id`, `patient_id` | STRING | the ISIC ids where they exist, NULL otherwise |
| `licence` | STRING NOT NULL | the licence of this image (CC-0, CC-BY, CC-BY-NC, or the dataset licence for external sets) |
| `licence_level` | STRING NOT NULL | `image` or `dataset`: where the licence came from |
| `attribution` | STRING NOT NULL | as the source gives it |
| `modality` | STRING NOT NULL | `dermoscopic`, `clinical`, `tbp_tile`, `rcm` or `unknown`, derived by the adapter |
| `image_type_original` | STRING | the source's own value |
| `diagnosis_original` | STRING | the source's label path (`diagnosis_1` / `_2` / `_3` for ISIC), unmapped |
| `original_metadata` | MAP<STRING, STRING> | every source column, as text, untouched |
| `object_uri`, `sha256`, `bytes` | STRING, STRING, BIGINT | the image object when the lake holds it, NULL otherwise (metadata-only runs) |
| `adapter`, `adapter_version` | STRING NOT NULL | which code wrote the row |
| `event_timestamp`, `ingested_at`, `ingest_run_id`, `source_file`, `source_file_sha256`, `source_package_sha256`, `record_hash` | | the lake convention ([lake-design.md](lake-design.md) section 5) |

The existing `bronze.isic_metadata` and `bronze.isic_image_objects` stay. The ISIC adapter reads the same snapshot files, joins the membership list, and writes the shared table.

## 4. Adapter interface and where adapters live

- `reference/sources.csv` is the registry, versioned next to `diagnosis_map.csv`. Each row holds:
  - `dataset`, `kind` (`isic_collection` or `external`), `collection_ids`, `expected_images`;
  - `licence_expected`, `status` (`use`, `backlog` or `excluded`), `terms` (an anchor in [sources.md](sources.md)), `adapter_version`.
- `spark/jobs/sources/` holds the adapters, in the Spark image like the other jobs: `base.py` (the interface), `isic_collection.py`, and later `derm7pt.py` and `ph2.py`. The job `spark/jobs/bronze_sources.py --dataset <name>` (or `--all`) runs them.

```python
class Adapter(Protocol):
    dataset: str
    version: str

    def expected_count(self) -> int: ...  # from the membership list or the source's own index
    def read(self, spark) -> DataFrame: ...  # the source rows with their original columns
    def to_bronze(self, raw: DataFrame) -> DataFrame: ...  # the shared schema of section 3
```

- **Rules the job enforces.**
  - It refuses a source whose registry status is not `use`. This keeps "no download before the terms are recorded" in code, with a test.
  - After the write, the rows for the dataset must equal `expected_count()`, or it exits 1.
  - It writes with the same MERGE on `record_hash` as the current bronze, so a second run inserts 0 rows.
- **Where it runs.** Locally against catalog `lake`, on GKE against `lakegcs` ([gke-design.md](gke-design.md)), with no code difference.

## 5. Shared diagnosis taxonomy

- **Target classes.** The 11 MILK10k classes (AKIEC, BCC, BEN_OTH, BKL, DF, INF, MAL_OTH, MEL, NV, SCCKA, VASC). The main project's model predicts these, and silver already carries them as `diagnosis_milk11`. Two more columns go with them:
  - `diagnosis_1`, the ISIC level (Benign, Malignant, Indeterminate);
  - `label_level`: 3 when a class is known, 1 when only benign or malignant is known, 0 when there is no label. The 465,210 images with only `diagnosis_1` get level 1, not a guessed class.
- **Mapping table.** `reference/taxonomy_map.csv`, version 2. The v1 `diagnosis_map.csv` stays for the current silver tables.
  - Columns: `map_version`, `source_family` (`isic`, `derm7pt`, `ph2`, …), `source_label` (the ISIC path `diagnosis_1|diagnosis_2|diagnosis_3`, or the external label), `shared_class`, `label_level`, `malignant`, `rationale`.
  - For ISIC: one row for each of the 58 `diagnosis_3` values, one for each `diagnosis_2` value that appears without a `diagnosis_3`, and one per `diagnosis_1` value.
  - Earlier choices stay: for example, HAM10000's Bowen's disease images map to AKIEC.
- **Unmapped labels fail.** A label with no row fails the GX gate (section 10), not a silent NULL. Silver keeps the original text next to the shared class.

## 6. Dedup across sources

Three levels, cheapest first:

| Level | Same… | How | Data |
|---|---|---|---|
| 1 | image id | the same `isic_id` in two chosen collections | metadata only |
| 2 | file | the same sha256 (already in the image-object tables) | the image objects |
| 3 | picture, different file | the 64-bit dHash already in `silver.image_stats`, Hamming distance at most a threshold set on known pairs; candidates blocked on 4 bands of 16 bits and the same modality, so no full cross product of 581,002 images | the image statistics |

- **Lesion-level links.** A shared `lesion_id` across sources (the 985 MILK10k and HAM10000 lesions) is recorded as a link, not a duplicate. It defines the groups for training splits.
- **Outputs.** `silver.source_duplicates` (pairs, level, distance), and a dedup report with counts per source pair and level: a JSON file in the reports folder plus a Trino query.
- **Canonical row.** The kept row is the first source in registry order. Within a source it is the lowest id, as today.
- **Known pairs for the threshold.**
  - The 2 sample duplicates.
  - MILK10k against the HAM10000 images of the same lesions.
  - PAD-UFES-20, if its Mendeley release is ever read: PNG files under their own names, the same 2,298 images.

## 7. Clinical–dermoscopic pairs

`silver.lesion_image_pairs` holds `dataset`, `lesion_id`, the clinical `image_key`, the dermoscopic `image_key`, and the rule that made the pair.

- **MILK10k.** Every one of its 5,719 lesions has exactly one clinical close-up and one dermoscopic image in the snapshot, so it gives 5,719 pairs.
- **The rest of the snapshot.** 7,229 lesions in all have both modalities: the 5,719 of MILK10k, 1,212 at MSK and 298 at Buenos Aires.
  - Where a lesion has more than one image of a modality, each clinical image is paired with the dermoscopic image nearest in `acquisition_day`, with ties broken by the lowest id.
  - These pairs are flagged with `pair_rule = 'nearest_day'`.
- **Derm7pt** would add its own pairs, if it is used ([sources.md](sources.md#derm7pt)).

## 8. Gold features and data cards

- **Shared** (`gold.source_image_features`, key `image_key`):
  - dataset, modality, licence;
  - age, sex, site, and Fitzpatrick type where present;
  - the image statistics where the image is in the lake.
- **Labels.** `gold.source_image_labels` holds the shared class, `label_level` and `malignant`, separate from the features as today.
- **Source-specific:**
  - MILK10k: `gold.lesion_pair_features`, keyed by `lesion_id`. It has the image statistics of both images and their difference (colour, luminance, sharpness), clinical minus dermoscopic.
  - MSK, the Sydney set, MEL-SELF, Buenos Aires and PAD-UFES-20: the Fitzpatrick type, which exists only there (12,335 images in all).
  - ISIC 2024: `tbp_tile_type` (3D: XP, 3D: white, 2D).
  - Derm7pt (seven-point criteria as structured columns) and PH2 (mask area, perimeter, eccentricity, border irregularity) are designed but wait on their terms ([sources.md](sources.md)).
- **Feast.**
  - A new entity, `source_image` (join key `image_key`), with feature views `source_image_features` and `lesion_pair_features`.
  - Both use the existing Trino offline source and Valkey online store.
  - The current views (`image_features`, `lesion_features`, `patient_features`, `lesion_activity`) do not change.
- **Data card per source.** A job writes a Markdown file and a JSON file for each dataset into the reports folder, from silver and gold. Contents:
  - source link, licence mix, attribution;
  - images, lesions and patients;
  - modality mix and label mix (shared class and `label_level`);
  - Fitzpatrick distribution where present, missing values per column;
  - overlaps with other sources, from the dedup report;
  - the map version and the snapshot instant.
  - The cards hold counts only, no rows or images. A copy of each goes in `docs/data-cards/`.

## 9. Data card example fields

| Field | `milk10k` from the snapshot |
|---|---|
| images, lesions | 11,438, 5,719 |
| licence | CC-BY-NC 11,438 |
| modality | clinical 5,719, dermoscopic 5,719 |
| labelled | 10,480 with `diagnosis_1` (the 958 benchmark images have none) |
| overlaps | 985 lesions shared with HAM10000 |

## 10. GX checks on the mapping

A suite on `reference/taxonomy_map.csv` and one on the silver table, run as a gate in the same way as `gx_gate`:

- the map: `(source_family, source_label)` is unique for each `map_version`; `shared_class` is one of the 11 classes or NULL with `label_level` below 3; `label_level` is 0, 1 or 3; `malignant` agrees with the class;
- silver: every label seen in bronze has a map row (unmapped = 0); the rows per dataset equal the registry's `expected_images`; an image with `diagnosis_1` = Malignant never gets a benign class; `modality` is in the allowed set; and every `isic_id` in more than one dataset appears once in the canonical table.

An exit of 1 fails the run, as with the batch gate ([orchestration.md](orchestration.md)).

## 11. DAG and Feast

New DAG `multi_source`, with the same runner as `lake_batch` (local Docker or GKE pods):

```text
bronze_sources (every registry row with status use, counts reconciled in the same job)
  → silver_sources (taxonomy gate, pairs, lesion overlap) → gx_sources (gate)
  → source_image_stats → source_dedup → gold_sources (and the data cards) → feast_materialize_sources
```

As built, one bronze job runs every adapter, because the `isic_other` adapter needs the lists of all the others; `feast apply` stays the existing make target.

`lake_batch` stays as it is. Its task graph and the fault-run check are pinned by tests. The new DAG reads the same bronze and `silver.image_stats` and does not write them.

## 12. Run plan

**Local first, in three steps:**

1. **Metadata path on the whole snapshot metadata.** The parquet is 8 MB with 581,002 rows. Steps: adapters, counts, taxonomy, level-1 dedup, pairs, data cards, for every dataset. It needs no images, and the stack is the batch stack (peak 2.9-3.9 GiB, [batch.md](batch.md)).
2. **Image path on the sample.** The 10,015 local HAM10000 images: image statistics, then dedup levels 2 and 3, with the 2 known pairs as a check. At 8.9 ms per image ([batch.md](batch.md)) that takes about 2 minutes.
3. **Optional images for the other sources.** If the main project's prepared MILK10k images (`MILK10K_DATA_DIR`) are on the machine, reading them in place gives the pair features and the MILK10k–HAM10000 near-duplicate check without a download [verify: their names and bytes against the snapshot]. Small image samples of `bcn20000` and `pad_ufes_20` would each be a new download through `isic-cli`.

**GKE, only if a reserve session is used:**

- **What it reads.** The full-set bronze in `lakegcs` (581,002 rows) and the images in the lake bucket.
- **Metadata path.** Adapters, silver, the gate, dedup levels 1 and 2, pairs, gold and Feast: several short Spark jobs, about 0.5 cluster-hours of jobs.
- **Image statistics on the full set.** These are needed for dedup level 3 and the pair features. They are the planned `full-image-stats` job of the reserve session ([gke-design.md](gke-design.md)).
  - At the local rate of 8.9 ms per image on 4 threads, 581,002 images take about 1.4 hours. On the Spot executors it was 67.5 ms per image and core, about 3.6 h on 3 cores; the dedup now reads `source_image_hashes`, which is planned at 30-40 min ([gke-runbook.md](gke-runbook.md#plan-for-the-next-run)).
  - Reading 581,002 objects costs about $0.23 of Class B operations at $0.0004 per 1,000 ([gke-runbook.md](gke-runbook.md)).
- **Cost.** About 2-3 cluster-hours in one session, at $0.40 an hour plus $0.06 an hour of Spot: about $1.0-1.5. That is inside the reserve session's planned "up to 3 h, up to $1.4", and the project total would stay near USD 12-13 of the USD 100 budget.
- **Not worth a session on its own.** Without the image statistics, the metadata path gives the same answers locally, because the local metadata file is the full set's metadata.

## 13. Effort and what to cut

Against the time box of 8-10 hours:

| Work | Hours |
|---|---:|
| Licence and access review: this note's [sources.md](sources.md), and reviewing its decisions | 1.5 (about 1 done) |
| ISIC adapters: registry, interface, ISIC adapter, membership lists, count reconciliation, tests | 2.5 |
| Derm7pt and PH2 adapters | 0 while they wait on their terms; about 2 if allowed |
| Taxonomy v2, dedup levels 1-3 on the sample, pairs, GX suite | 3.0 |
| Gold features, Feast views, data cards | 2.0 |
| Docs, the not-done list, evidence | 0.5 |
| **Total** | **9.5** (11.5 with Derm7pt and PH2) |

If it runs over, cut in this order:

1. dedup level 3 beyond the sample;
2. the `isic2024` adapter (its images stay in `isic_other`);
3. the GKE run;
4. the Feast view for the pair features (the gold table stays);
5. data cards for `isic_other`.

Each cut goes into [postponed.md](postponed.md) with its reason.
