# Data card: isic_other

Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. Terms: [isic-archive](../sources.md#isic-archive). Taxonomy map version 2. Catalog `lakegcs`: the full set on GKE. sha256 and dHash cover every image (`source_image_hashes`), and the duplicate pairs are the full set's, dHash within 1 bit. Image statistics exist for all 581,002 images (64 of 64 chunks, over two sessions).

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
| images with statistics | 135,541 |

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

**Duplicate pairs (level, sources)**

| Value | Pairs |
|---|---:|
| dhash milk10k/isic_other | 187 |
| dhash isic_other/pad_ufes_20 | 3 |
| dhash pad_ufes_20/isic_other | 8 |
| dhash isic_other/ham10000 | 374 |
| dhash bcn20000/isic_other | 772 |
| dhash ham10000/isic_other | 20,328 |
| dhash isic_other/bcn20000 | 476 |
| dhash isic_other/milk10k | 223 |
| dhash isic2024/isic_other | 1 |
| dhash isic_other/isic2024 | 1 |
| dhash isic_other/isic_other | 263,742 |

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

**Near-duplicate candidates checked by hand**

30-pair sample, labelled blind by the author (label); label_final after an AI-assisted review. The pairs are 30 random dHash pairs at most 1 bit apart, from two different sources (seed 30). Strict precision counts the pairs showing the same image, lenient precision the same image or the same lesion, both over the pairs not marked unsure. label: strict 0 of 29 (0%), lenient 4 of 29 (14%), 1 unsure; 25 of 29 agree with the lesion ids of the key. label_final: strict 0 of 27 (0%), lenient 1 of 27 (4%), 3 unsure; 26 of 27 agree with the lesion ids of the key. The key puts 0 of the 30 pairs on a shared lesion. The key compares lesion ids: matching ids confirm a shared lesion, but ids are not always linked across collections, so a "different" in the key does not prove that two images show different lesions. Cross-source candidates within 1 bit are for review, not for automatic removal.

**Near-duplicate candidates on the full set (computed offline from the hashes table)**

Pairs of images of one modality whose 64-bit dHash differ by at most the given bits, over all 581,002 images, with no bucket skipped; candidates to review, not confirmed duplicates.

| Other source | distance 0 | at most 1 bit | at most 3 bits |
|---|---:|---:|---:|
| bcn20000 | 242 | 1,248 | 14,660 |
| ham10000 | 2,265 | 20,702 | 368,801 |
| isic2024 | 0 | 2 | 469 |
| isic_other (within the source) | 39,370 | 263,742 | 4,785,409 |
| milk10k | 22 | 410 | 15,252 |
| pad_ufes_20 | 1 | 11 | 123 |
