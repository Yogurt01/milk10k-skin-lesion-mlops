# Data card: isic_other

Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. Terms: [isic-archive](../sources.md#isic-archive). Taxonomy map version 2. Catalog `lake` on the laptop: all 581,002 metadata rows; image statistics only for the images on this machine (the sample objects and the MILK10k folder), and `has_image_stats` false for the others by design. Duplicate pairs are counted on these images only: the dedup, the near-duplicate sample and gold on the full set are postponed ([postponed.md](../postponed.md)).

| Count | Value |
|---|---:|
| images listed by the source | 135,541 |
| images whose primary source this is | 135,541 |
| lesions, patients (primary images) | 50,890, 8,000 |
| published count | none |
| bronze rows minus published | None |
| list rows not in the snapshot | None |
| list attribution differs from the snapshot | 0 |
| list licence differs from the snapshot | 0 |
| images with statistics | 0 |

**Licence**

| Value | Images |
|---|---:|
| CC-BY | 89,157 |
| CC-0 | 24,152 |
| CC-BY-NC | 22,232 |

**Modality**

| Value | Images |
|---|---:|
| dermoscopic | 116,560 |
| tbp_tile | 16,990 |
| clinical | 1,731 |
| rcm | 260 |

**Label level (3 class, 1 benign/malignant only, 0 none)**

| Value | Images |
|---|---:|
| 1 | 65,629 |
| 3 | 51,969 |
| 0 | 17,943 |

**Shared class (label level 3)**

| Value | Images |
|---|---:|
| NV | 37,106 |
| MEL | 4,275 |
| BEN_OTH | 3,032 |
| BKL | 2,935 |
| BCC | 2,103 |
| AKIEC | 843 |
| SCCKA | 773 |
| VASC | 384 |
| DF | 330 |
| INF | 100 |
| MAL_OTH | 88 |

**Fitzpatrick skin type**

| Value | Images |
|---|---:|
| II | 4,242 |
| I | 2,794 |
| III | 1,382 |
| IV | 860 |
| V | 813 |
| VI | 750 |

**Missing values**

| Value | Images |
|---|---:|
| lesion_id | 47,886 |
| patient_id | 34,878 |
| age_approx | 14,743 |
| sex | 31,359 |
| anatom_site_1 | 38,783 |
| diagnosis_1 | 17,943 |

**Also listed by:** none

**Duplicate pairs (level, sources):** none

**Lesions shared with other sources**

| Value | Lesions |
|---|---:|
| isic2024+isic_other | 2,004 |
| bcn20000+isic_other | 66 |

**Clinical-dermoscopic pairs**

| Value | Pairs |
|---|---:|
| nearest_day | 1,257 |
| one_each | 283 |
