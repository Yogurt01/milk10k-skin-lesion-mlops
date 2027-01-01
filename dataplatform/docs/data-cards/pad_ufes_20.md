# Data card: pad_ufes_20

Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. Terms: [isic-archive](../sources.md#isic-archive). Taxonomy map version 2. Catalog `lakegcs`: the full set on GKE. sha256 and dHash cover every image (`source_image_hashes`), and the duplicate pairs are the full set's, dHash within 1 bit. Image statistics exist for all 581,002 images (64 of 64 chunks, over two sessions).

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
| images with statistics | 2,298 |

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

30-pair sample, labelled blind by the author (label); label_final after an AI-assisted review. The pairs are 30 random dHash pairs at most 1 bit apart, from two different sources (seed 30). Strict precision counts the pairs showing the same image, lenient precision the same image or the same lesion, both over the pairs not marked unsure. label: strict 0 of 29 (0%), lenient 4 of 29 (14%), 1 unsure; 25 of 29 agree with the lesion ids of the key. label_final: strict 0 of 27 (0%), lenient 1 of 27 (4%), 3 unsure; 26 of 27 agree with the lesion ids of the key. The key puts 0 of the 30 pairs on a shared lesion. The key compares lesion ids: matching ids confirm a shared lesion, but ids are not always linked across collections, so a "different" in the key does not prove that two images show different lesions. Cross-source candidates within 1 bit are for review, not for automatic removal.

**Near-duplicate candidates on the full set (computed offline from the hashes table)**

Pairs of images of one modality whose 64-bit dHash differ by at most the given bits, over all 581,002 images, with no bucket skipped; candidates to review, not confirmed duplicates.

| Other source | distance 0 | at most 1 bit | at most 3 bits |
|---|---:|---:|---:|
| isic_other | 1 | 11 | 123 |
| milk10k | 1 | 14 | 156 |
| pad_ufes_20 (within the source) | 26 | 42 | 124 |
