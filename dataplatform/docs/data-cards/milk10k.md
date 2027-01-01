# Data card: milk10k

Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. Terms: [isic-archive](../sources.md#isic-archive). Taxonomy map version 2. Catalog `lakegcs`: the full set on GKE. sha256 and dHash cover every image (`source_image_hashes`), and the duplicate pairs are the full set's, dHash within 1 bit. Image statistics exist for all 581,002 images (64 of 64 chunks, over two sessions).

| Count | Value |
|---|---:|
| images listed by the source | 11,438 |
| images whose primary source this is | 11,438 |
| lesions, patients (primary images) | 5,719, 0 |
| published count | 11,438 |
| bronze rows minus published | 0 |
| list rows not in the snapshot | 0 |
| list attribution differs from the snapshot | 0 |
| list licence differs from the snapshot | 0 |
| images with statistics | 11,438 |

**Licence**

| Value | Images |
|---|---:|
| CC-BY-NC | 11,438 |

**Modality**

| Value | Images |
|---|---:|
| clinical | 5,719 |
| dermoscopic | 5,719 |

**Label level (3 class, 1 benign/malignant only, 0 none)**

| Value | Images |
|---|---:|
| 3 | 10,480 |
| 0 | 958 |

**Shared class (label level 3)**

| Value | Images |
|---|---:|
| BCC | 5,044 |
| NV | 1,492 |
| BKL | 1,088 |
| SCCKA | 946 |
| MEL | 900 |
| AKIEC | 606 |
| DF | 104 |
| INF | 100 |
| VASC | 94 |
| BEN_OTH | 88 |
| MAL_OTH | 18 |

**Fitzpatrick skin type:** none

**Missing values**

| Value | Images |
|---|---:|
| lesion_id | 0 |
| patient_id | 11,438 |
| age_approx | 0 |
| sex | 0 |
| anatom_site_1 | 74 |
| diagnosis_1 | 958 |

**Also listed by:** none

**Duplicate pairs (level, sources)**

| Value | Pairs |
|---|---:|
| dhash milk10k/milk10k | 39 |
| dhash milk10k/isic_other | 187 |
| dhash milk10k/pad_ufes_20 | 13 |
| dhash pad_ufes_20/milk10k | 1 |
| dhash ham10000/milk10k | 47 |
| dhash isic_other/milk10k | 223 |
| dhash bcn20000/milk10k | 1 |

**Lesions shared with other sources**

| Value | Lesions |
|---|---:|
| ham10000+milk10k | 985 |

**Clinical-dermoscopic pairs**

| Value | Pairs |
|---|---:|
| one_each | 5,719 |

**Near-duplicate candidates checked by hand**

30-pair sample, labelled blind by the author (label); label_final after an AI-assisted review. The pairs are 30 random dHash pairs at most 1 bit apart, from two different sources (seed 30). Strict precision counts the pairs showing the same image, lenient precision the same image or the same lesion, both over the pairs not marked unsure. label: strict 0 of 29 (0%), lenient 4 of 29 (14%), 1 unsure; 25 of 29 agree with the lesion ids of the key. label_final: strict 0 of 27 (0%), lenient 1 of 27 (4%), 3 unsure; 26 of 27 agree with the lesion ids of the key. The key puts 0 of the 30 pairs on a shared lesion. The key compares lesion ids: matching ids confirm a shared lesion, but ids are not always linked across collections, so a "different" in the key does not prove that two images show different lesions. Cross-source candidates within 1 bit are for review, not for automatic removal.

**Near-duplicate candidates on the full set (computed offline from the hashes table)**

Pairs of images of one modality whose 64-bit dHash differ by at most the given bits, over all 581,002 images, with no bucket skipped; candidates to review, not confirmed duplicates.

| Other source | distance 0 | at most 1 bit | at most 3 bits |
|---|---:|---:|---:|
| bcn20000 | 0 | 1 | 63 |
| ham10000 | 9 | 47 | 605 |
| isic_other | 22 | 410 | 15,252 |
| milk10k (within the source) | 11 | 39 | 256 |
| pad_ufes_20 | 1 | 14 | 156 |
