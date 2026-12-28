# Data plan: more than 100 GB in the lake

How the platform gets from the 2.77 GB sample (ISIC 2018 Task 3 training) to a full set above 100 GB, where the bytes come from, how they reach Google Cloud Storage, and what the pipeline has to change to read them. Cloud side: [gke-design.md](gke-design.md).

Units: **GB = 10⁹ bytes**, **GiB = 2³⁰ bytes**. Every size below is an exact byte count from the source.

## 1. Where the numbers come from

All ISIC data is served from one public S3 bucket, `isic-archive` in AWS `us-east-1`. It is listed in the AWS Registry of Open Data (<https://github.com/awslabs/open-data-registry/blob/main/datasets/isic-archive.yaml>: "Creative Commons licenses (CC-0, CC-BY, or CC-BY-NC) are defined per-image"). The challenge page (<https://challenge.isic-archive.com/data/>) links 78 files in that bucket.

- **Sizes:** `curl -I` on each of the 78 links, plus an anonymous `ListObjectsV2` of the `snapshots/` and `dois/` prefixes (`Content-Length` and `<Size>`).
- **Bucket facts:**
  - Anonymous reads work, so the bucket is not requester-pays.
  - It answers range requests and has no `robots.txt` (404).
  - With `x-amz-checksum-mode: ENABLED` a HEAD returns `x-amz-checksum-crc32`: type COMPOSITE (a checksum of the part checksums) for the zip, FULL_OBJECT for the parquet. No `crc64nvme` is returned (checked again when the transfer was set up).
  - The zip's ETag is a multipart ETag with 6,800 parts (`…-6800`), not an MD5 sum. The parquet's ETag has no part suffix, so it is its MD5.
- **The snapshot zip:** its central directory was read with HTTP range requests (47 MB read, no image downloaded). Its metadata file (8 MB Parquet) was downloaded and read with pandas.

## 2. Candidates

### 2.1 Archive snapshot (one package with every public image)

| File | Bytes | Last modified | Content |
|---|---:|---|---|
| `snapshots/ISIC_images.zip` | **114,077,787,431** (114.08 GB, 106.24 GiB) | 2026-12-10 | 581,007 members, all **stored without compression**: 580,766 JPEG (96,643,088,976 bytes), 82 TIFF (16,852,558,192), 154 PNG (376,342,347), one metadata CSV (127,962,289), the licence texts and `attribution.txt` |
| `snapshots/ISIC_metadata.parquet` | 8,085,391 | 2026-12-10 | 581,002 rows (one per image, `isic_id` unique), 34 columns in the archive's field names (`isic_id`, `lesion_id`, `patient_id`, `diagnosis_1`…`_5`, `anatom_site_1`…`_5`, `image_type`, `copyright_license`, `attribution`, …) |

What the metadata shows:

- **Licences:** CC-BY 280,267 · CC-BY-NC 247,918 · CC-0 52,817.
- **Image types:**
  - TBP tile close-up 401,059 (the SLICE-3D crops);
  - dermoscopic 152,944;
  - TBP tile overview 16,990;
  - clinical close-up 9,316 and clinical overview 432;
  - RCM 260.
- **`diagnosis_1`:** Benign 530,324 · Malignant 27,295 · Indeterminate 3,326 · null 20,057.
- **`diagnosis_3`:** 58 distinct values, null for 488,443 rows.
- **Keys:** `patient_id` is set on 504,020 rows (10,251 patients); `lesion_id` on 154,115 rows (91,781 lesions).

### 2.2 Challenge packages (image archives only; ground truth and metadata files are a few MB each)

| Package | Bytes | GB |
|---|---:|---:|
| ISIC 2020 Training DICOM (original) | 52,487,701,640 | 52.49 |
| ISIC 2020 Train DICOM corrected | 24,730,152,527 | 24.73 |
| ISIC 2020 Training JPEG | 24,707,698,022 | 24.71 |
| ISIC 2020 Test DICOM (original) | 16,432,212,225 | 16.43 |
| ISIC 2018 Task 1-2 Training | 11,165,358,566 | 11.17 |
| ISIC 2019 Training | 9,771,618,190 | 9.77 |
| ISIC 2020 Test DICOM corrected | 7,209,015,223 | 7.21 |
| ISIC 2020 Test JPEG | 7,201,949,446 | 7.20 |
| ISIC 2017 Training | 6,229,496,702 | 6.23 |
| ISIC 2017 Test v2 | 5,826,753,548 | 5.83 |
| ISIC 2019 Test | 3,823,247,963 | 3.82 |
| ISIC 2018 Task 3 Training (the current sample) | 2,771,732,744 | 2.77 |
| ISIC 2018 Task 1-2 Test | 2,370,457,338 | 2.37 |
| ISIC 2024 Training (SLICE-3D) | 1,237,732,474 | 1.24 |
| ISIC 2017 Validation | 920,895,119 | 0.92 |
| ISIC 2024 Permissive Training | 653,107,434 | 0.65 |
| 2016 packages (all 20 files, data and ground truth) | 4,446,527,436 | 4.45 |
| MILK10k Training | 329,178,994 | 0.33 |

All 78 challenge files together: 183,261,588,997 bytes (183.26 GB). They overlap heavily:

- ISIC 2019 Training contains the 2018 Task 3 images.
- The 2020 DICOM packages hold the same images as the 2020 JPEG packages.
- The 2018 Task 1-2 images are a subset of the archive.

Every challenge image is also in the snapshot.

### 2.3 DOI collections (`dois/`)

72 objects; the largest are:

- `isic-dicm-17k.zip`: 7,374,407,470 bytes;
- melanoma and nevus with confirmed histopathology: 5,754,777,987;
- MEL-SELF dermoscopic: 1,245,854,749;
- ITOBOS 2024 3D TBP: 1,079,234,849.

These collections are also part of the archive, so they add only duplicates of snapshot images.

### 2.4 Licence and citation

- **Licence:** per image, kept per record as today. CC-BY-NC images allow non-commercial use only, so the platform stays non-commercial, and no image is redistributed.
- **Citation:** the snapshot's `attribution.txt` lists the contributing institutions (Memorial Sloan Kettering Cancer Center, Hospital Clínic de Barcelona, University Hospital of Basel, The University of Queensland, ViDIR Group of the Medical University of Vienna, MILK study team, and others). The metadata repeats the attribution per image.
- **Papers:** SLICE-3D (doi 10.1038/s41597-024-03743-w) and the ISIC 2020 dataset (doi 10.1038/s41597-021-00815-z), as the registry entry lists them. The 2018 sample keeps its citation ([isic2018-citation.md](isic2018-citation.md)).

## 3. Chosen set

| Item | Bytes | Why |
|---|---:|---|
| **Archive snapshot** `ISIC_images.zip` + `ISIC_metadata.parquet` | 114,085,872,822 | above 100 GB **and** above 100 GiB on its own: margin 14.09 GB (14 %) and 6.25 GiB (6 %); one adapter, one metadata file, no duplicate images |
| Optional margin package: ISIC 2020 Train DICOM corrected | 24,730,152,527 | only if the decision is to have more margin in GiB; adds a DICOM adapter (DICOM is the medical image format); its 33,126 images (rows in the 2020 ground-truth file) are duplicates of snapshot images |

- **Snapshot only:** 114.09 GB = 106.25 GiB.
- **With the margin package:** 138.82 GB = 129.28 GiB.

**Decision:** the snapshot only. The DICOM package and its adapter are not used.

**How duplicates count.** The spec's rule: the lake size is the total bytes stored, and duplicates across ISIC packages count. The snapshot has none: 581,002 `isic_id`s are unique, one image each. With the DICOM package the same image exists twice in raw form, and both copies count in the stored bytes. Silver keeps one row per `isic_id`; exact copies are found by `sha256`, as on the sample. The size report states both numbers: stored bytes and distinct images.

**What "in the lake" measures.** The unpacked image objects (113,871,989,515 bytes of JPEG, TIFF and PNG) plus the Iceberg tables, in the lake bucket. The zip is never counted. It sits in the landing bucket only until the unpack check has passed (every member's CRC-32, the member count and bytes, the object count), then it is deleted ([gke-design.md](gke-design.md) §3.2). After that, the unpacked objects and the manifest are the durable copy, and the STS job can copy the zip again at no transfer charge. `gcloud storage du -s` on each location gives the numbers; the image bytes alone are 113.87 GB = 106.05 GiB.

## 4. Transfer to Google Cloud Storage

Nothing passes through the laptop. Two ways were compared.

| | A. GCE VM streams from S3 to GCS | **B. Storage Transfer Service, URL list** |
|---|---|---|
| How | an e2-standard-4 VM runs `curl` or `gcloud storage cp` per file, then is deleted | a transfer job reads a TSV list (`TsvHttpData-1.0`: URL and size per row) from the landing bucket and copies each URL into it |
| Credentials | the VM's service account writes to the bucket; no AWS account | the STS service agent writes to the bucket; no AWS account |
| Source egress | free for us: anonymous reads of the open-data bucket, no requester-pays | the same |
| Our cost | VM about $0.134/h for 1-2 h; with streaming no disk beyond the boot disk; ingress to GCS free | **$0**: "Agentless transfers: No charges" (<https://cloud.google.com/storage-transfer/pricing>) |
| Storage after it | GCS Standard in `us-central1` for 114 GB: about $2.3 a month [verify] | the same |
| Time | one 114 GB object at an assumed 50-150 MB/s: about 15-40 min [verify] | measured: 65 min for both files (29.2 MB/s on average); it runs without the laptop |
| Integrity | `Content-Length` check, then the per-member check below | STS fails a file whose size differs from the size in the list; the per-member check below |
| Retries, resume | by hand | built in; failed bytes are not billed |
| Leftovers | a VM and a disk to delete | none (the job stays as a record) |

The S3 source of STS was ruled out: it needs an AWS access key or a federated AWS role, even for a public bucket (<https://cloud.google.com/storage-transfer/docs/source-amazon-s3>). The URL-list source needs only public HTTPS URLs whose host supports range requests, returns `Content-Length` and has no blocking `robots.txt` (<https://cloud.google.com/storage-transfer/docs/create-url-list>). The bucket meets all three.

**Decision: B, with A as the fallback.** It replaces the spec's earlier "via a GCE VM"; the requirements now name Storage Transfer Service with the VM as the fallback. STS costs nothing, needs no VM or disk to clean up, retries by itself, and checks the size. A becomes the fallback if a transfer job fails twice.

**Checksums against a manifest.** Before the transfer, `manifest.full.json` records for each source file the URL, `Content-Length`, ETag, `x-amz-checksum-crc32` with its type and Last-Modified (the HEAD responses above). After it:

1. GCS object size = manifest size, for each file.
2. The zip's own index holds a CRC-32 per member. The unpack job reads every member and checks its CRC-32 (Python's `zipfile` does this on read). It also computes the `sha256` that bronze stores, so all 581,007 members are verified one by one.
3. Member count and summed member bytes equal the numbers in §2.1.

GCS computes only CRC32C and MD5, so the source's CRC64NVME is not compared end to end. It stays in the manifest to show which source version was copied.

## 5. What the pipeline needs to read the full set

| Part | Today (sample) | Full set |
|---|---|---|
| Landing | the package zip unpacked on the laptop, uploaded to MinIO `raw` | the snapshot zip in the GCS landing bucket |
| Unpack | none (files on disk) | **new** job `spark/jobs/unpack_snapshot.py` (Python, standard library; runs in the Spark image, not under Spark): reads the zip through a read-only Cloud Storage FUSE mount of the landing bucket, takes the members in file order in batches of 2,000, reads each by byte range (stored or deflated), checks its size and CRC-32 against the central directory, computes `sha256` and writes `raw/isic_archive/images/<name>` through a FUSE mount of the lake bucket. A batch whose members all pass gets a marker under `unpack-state/isic_archive/members/`, which a restart skips; a failing member is not kept and fails the run |
| Bronze objects | from `manifest.csv` + `manifest.meta.json` | from the unpack job's output list (key, bytes, CRC-32, `sha256`, content type `image/jpeg`, `image/tiff`, `image/png`); `dataset_id` `isic_archive_snapshot` |
| Bronze metadata | from `isic_metadata_collection66.csv` (a subset of the archive fields) | from `ISIC_metadata.parquet` (`spark/jobs/bronze_full.py`, tables in `lakegcs.bronze`): the sample's fields plus the 17 only the snapshot has (`patient_id`, `fitzpatrick_skin_type`, `personal_hx_mm`, `family_hx_mm`, `acquisition_day`, `clin_size_long_diam_mm`, `anatom_site_4`/`_5`, `diagnosis_4`/`_5`, `mel_mitotic_index`, `mel_thick_mm`, `mel_ulcer`, `dermoscopic_type`, `tbp_tile_type`, `image_manipulation`, `rcm_case_id`); `pixels_x` and `pixels_y` are not in the snapshot and stay NULL; `diagnosis_1` is nullable (20,057 nulls). A column the job does not know stops it |
| Release dates | one row per package in `ingest/dataset_releases.csv` | one row for the snapshot, `isic_archive_snapshot`: its S3 Last-Modified, `2026-12-10T03:59:16Z`, with the HEAD response as the source; `event_timestamp` follows the existing convention (dataset release time) |
| Class mapping | `reference/diagnosis_map.csv`: 8 rows keyed on `diagnosis_1`-`_3` | 58 distinct `diagnosis_3` values, and 488,443 rows have none (mostly TBP tiles that carry only `Benign`/`Malignant`). The map is unchanged for now: with `silver.py --full`, an image with no row in the map gets `diagnosis_ham7 = NULL` and is counted (`unmapped_diagnosis_rows`), not dropped. Rows for the 58 values are still to be added |
| SLICE-3D crops | not present | 401,059 TBP close-up tiles, small JPEG crops: no special handling; `image_type` keeps them apart |
| Image statistics | 10,013 images in 89 s on 4 cores | about 581,000 images: by the sample rate about 85 min on 4 cores, about 45 min on 8 [estimate]. The 82 TIFF files (RCM mosaics, 205 MB each on average) are decoded with a pixel limit or skipped with a reason; the job records which (not built yet) |
| Silver | clinic-db join, sha256 dedup | the same job with `--bronze-namespace lakegcs.bronze --silver-namespace lakegcs.silver --full` (nullable diagnosis columns; the snapshot-only metadata columns stay in bronze); the synthetic clinic-db covers only the sample lesions, so `has_clinic_observation` is false for the rest |
| GX | 43 expectations tuned to the sample (row counts, value sets) | a `full` parameter set: row-count bounds from §2.1, `diagnosis_1` value set plus null, the extended `image_type` set, `copyright_license` in the three licences, `isic_id` unique (not built yet) |
| Gold | three feature tables | unchanged code; the run is timed and counted (not built yet) |

Stays as is: the catalog, the convention columns, the bronze → silver → gold job structure, the snapshot report.

## 6. Synthetic top-up (fallback only)

Only if the real set falls short, for example if the snapshot is replaced by a smaller one before the transfer. Then a generator writes clearly labelled `SYNTHETIC` image objects (random JPEG noise at archive-like sizes, `dataset_id = synthetic_topup`, `licence = generated`) until the lake passes 100 GiB, and the size report lists the synthetic bytes separately. With the snapshot at 106 GiB of images it is not needed.

## 7. Cost of the data (estimates, see gke-design.md §6 for the whole budget)

| Item | Amount |
|---|---:|
| Source egress | $0 (anonymous reads of the open-data bucket) |
| Storage Transfer Service | $0 |
| GCS Standard, `us-central1`: landing zip 114 GB + unpacked images 114 GB | about $4.6 a month at $0.020 per GB-month [verify]; about $2.3 once the zip is deleted (gke-runbook.md step 14) |
| Writes of 581,007 image objects (Class A, $0.005 per 1,000) | about $2.9 once |
| Reads for one full processing pass (Class B, $0.0004 per 1,000) | about $0.25 per pass |
| Fallback VM (only if STS fails) | about $0.3 |
