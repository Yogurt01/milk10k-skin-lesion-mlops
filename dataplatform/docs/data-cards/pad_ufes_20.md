# Data card: pad_ufes_20

Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. Terms: [isic-archive](../sources.md#isic-archive). Taxonomy map version 2. Catalog `lake` on the laptop: all 581,002 metadata rows; image statistics only for the images on this machine (the sample objects and the MILK10k folder), and `has_image_stats` false for the others by design. Duplicate pairs are counted on these images only; the full-set near-duplicate candidates below were computed offline from the hashes table, and gold on the full set is postponed ([postponed.md](../postponed.md)).

| Count | Value |
|---|---:|
| images listed by the source | 2,298 |
| images whose primary source this is | 2,298 |
| lesions, patients (primary images) | 1,891, 1,373 |
| published count | 2,298 |
| bronze rows minus published | 0 |
| list rows not in the snapshot | 0 |
| list attribution differs from the snapshot | 0 |
| list licence differs from the snapshot | 0 |
| images with statistics | 0 |

**Licence**

| Value | Images |
|---|---:|
| CC-BY | 2,298 |

**Modality**

| Value | Images |
|---|---:|
| clinical | 2,298 |

**Label level (3 class, 1 benign/malignant only, 0 none)**

| Value | Images |
|---|---:|
| 3 | 2,298 |

**Shared class (label level 3)**

| Value | Images |
|---|---:|
| BCC | 845 |
| AKIEC | 730 |
| NV | 244 |
| BKL | 235 |
| SCCKA | 192 |
| MEL | 52 |

**Fitzpatrick skin type**

| Value | Images |
|---|---:|
| II | 876 |
| III | 392 |
| I | 153 |
| IV | 62 |
| V | 10 |
| VI | 1 |

**Missing values**

| Value | Images |
|---|---:|
| lesion_id | 0 |
| patient_id | 0 |
| age_approx | 0 |
| sex | 804 |
| anatom_site_1 | 0 |
| diagnosis_1 | 0 |

**Also listed by:** none

**Duplicate pairs (level, sources):** none

**Lesions shared with other sources:** none

**Clinical-dermoscopic pairs:** none

**Near-duplicate candidates on the full set (computed offline from the hashes table)**

Pairs of images of one modality whose 64-bit dHash differ by at most the given bits, over all 581,002 images, with no bucket skipped; candidates to review, not confirmed duplicates.

| Other source | distance 0 | at most 1 bit | at most 3 bits |
|---|---:|---:|---:|
| isic_other | 1 | 11 | 123 |
| milk10k | 1 | 14 | 156 |
| pad_ufes_20 (within the source) | 26 | 42 | 124 |
