# Data card: pad_ufes_20

Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. Terms: [isic-archive](../sources.md#isic-archive). Taxonomy map version 2. Catalog `lakegcs`: the full set on GKE. sha256 and dHash cover every image (`source_image_hashes`), and the duplicate pairs are the full set's, dHash within 1 bit. Image statistics exist for 344,723 of the 581,002 images: the job wrote 38 of its 64 chunks before its time limit, so `has_image_stats` is false for the others ([postponed.md](../postponed.md)).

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
| images with statistics | 1,340 |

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

**Duplicate pairs (level, sources)**

| Value | Pairs |
|---|---:|
| dhash isic_other/pad_ufes_20 | 3 |
| dhash milk10k/pad_ufes_20 | 13 |
| dhash pad_ufes_20/isic_other | 8 |
| dhash pad_ufes_20/milk10k | 1 |
| dhash pad_ufes_20/pad_ufes_20 | 42 |

**Lesions shared with other sources:** none

**Clinical-dermoscopic pairs:** none

**Near-duplicate candidates checked by hand**

30 random dHash pairs at most 1 bit apart, from two different sources (seed 30), were labelled by eye without the lesion ids: not labelled yet.

**Near-duplicate candidates on the full set (computed offline from the hashes table)**

Pairs of images of one modality whose 64-bit dHash differ by at most the given bits, over all 581,002 images, with no bucket skipped; candidates to review, not confirmed duplicates.

| Other source | distance 0 | at most 1 bit | at most 3 bits |
|---|---:|---:|---:|
| isic_other | 1 | 11 | 123 |
| milk10k | 1 | 14 | 156 |
| pad_ufes_20 (within the source) | 26 | 42 | 124 |
