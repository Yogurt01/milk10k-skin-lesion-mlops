# Data sources and their terms

The sources the lake reads or could read, what their terms allow, and the decision for each. No external set is downloaded before its terms are recorded here. Quotes are verbatim from the page linked next to them. Where a primary page could not be read, the entry says **unverified**, and the decision does not rest on it. The adapters and the shared taxonomy are in [multi-source-design.md](multi-source-design.md).

| Source | Licence or terms | Access | Size | Modality | Labels | Decision |
|---|---|---|---|---|---|---|
| ISIC Archive snapshot and its collections | per image: CC-0, CC-BY or CC-BY-NC, in the metadata; site terms | open, no registration | 581,002 images, 114 GB | dermoscopic, clinical, 3D total-body tiles, a few RCM | diagnosis levels 1-5, age, sex, site, Fitzpatrick type on 12,335 | **use** |
| Derm7pt | CC BY-NC-ND 4.0 (download page) | password request form | 2,045 images | clinical and dermoscopic | diagnosis, seven-point checklist criteria | **excluded**: the licence does not allow sharing adapted material |
| PH2 | **unverified**: the project page did not load | registration form (**unverified**) | 200 images (**unverified**) | dermoscopic (**unverified**) | masks, diagnosis, dermoscopic criteria (**unverified**) | **backlog**: no download until its terms are read on a primary page |
| Fitzpatrick17k | CC BY-NC-SA 3.0 (README); the images belong to two third-party atlases | annotations in the repository; images from their original URLs, some broken, or a link on request | 16,577 images | clinical | 114 conditions, Fitzpatrick type | **backlog** |
| SCIN | SCIN Data Use License | public Cloud Storage bucket | 10,000+ images from 5,000+ contributions | photos taken by the contributors | condition labels, estimated and self-reported Fitzpatrick type, estimated Monk skin tone | **backlog** |
| DDI | Stanford research use agreement | registration and agreement | 656 images, 570 patients | clinical | biopsy-confirmed diagnosis, Fitzpatrick type | **excluded**: no derivative works |

The decision rule: a source is used when its terms allow non-commercial research use, derived tables kept in the private lake, and features computed from it. It is excluded when its terms forbid derivative works or sharing derived tables. It stays in the backlog while its terms are unread, or while it does not fit the time box.

## ISIC Archive

The snapshot already in the lake: `snapshots/ISIC_images.zip` and `snapshots/ISIC_metadata.parquet` on the public `isic-archive` S3 bucket ([data-plan.md](data-plan.md)). Every collection in it, from HAM10000 to MILK10k, comes in through the same files, with its licence per image. Nothing new is downloaded for these collections.

**Site terms** (<https://www.isic-archive.com/terms-conditions>):

- 4.2: "The Images are made available to Users under the Contributor License chosen by the contributor of the Image in question."
- 4.2: "You may use, copy, distribute, display, modify, or otherwise exploit the Images only in conjunction with the applicable Contributor License."
- 4.3: "Any derivative work formed by combining an Annotation with an applicable Image will be licensed under the applicable Contributor license for that Image."
- 3.1: "Site resources may only be used for AI training and evaluation subject to any separate and applicable licenses."
- 3.1, prohibited uses: "Make any reproduction, derivative, duplication, sale, resale or other commercial use of Site or any part of Site." This bullet is not in the shorter copy of the terms at <https://challenge.isic-archive.com/terms-of-use/>, and neither page says which copy governs.

**Licence per image**, from `copyright_license` in the snapshot metadata: CC-BY 280,267, CC-BY-NC 247,918, CC-0 52,817. What each allows (Creative Commons legal code):

| Licence | Sharing | Adapted material | Source |
|---|---|---|---|
| CC-BY-NC 4.0 | 2(a)(1)(A): "reproduce and Share the Licensed Material, in whole or in part, for NonCommercial purposes only" | 2(a)(1)(B): "produce, reproduce, and Share Adapted Material for NonCommercial purposes only." | <https://creativecommons.org/licenses/by-nc/4.0/legalcode.en> |
| CC-BY 4.0 | 2(a)(1)(A): "reproduce and Share the Licensed Material, in whole or in part" | 2(a)(1)(B): "produce, reproduce, and Share Adapted Material." | <https://creativecommons.org/licenses/by/4.0/legalcode.en> |
| CC-0 1.0 | 2: "Affirmer hereby overtly, fully, permanently, irrevocably and unconditionally waives, abandons, and surrenders" its rights | the same waiver | <https://creativecommons.org/publicdomain/zero/1.0/legalcode.en> |

CC-BY-NC 4.0 defines the limit in 1(i): "NonCommercial means not primarily intended for or directed towards commercial advantage or monetary compensation." The lake treats the whole set as non-commercial, and keeps the licence of every image in its rows.

**Collections proposed as their own sources:**

| Collection | Licence, as stated | Source of the statement | Counts on that page |
|---|---|---|---|
| HAM10000 | "Data is provided under the CC BY-NC 4.0 license, attribution should be made by referencing the data descriptor manuscript" | collection 212 in <https://api.isic-archive.com/api/v2/collections/?limit=100> | the 2018 Task 3 training set: "10015 images" (<https://challenge.isic-archive.com/data/>) |
| MILK10k | "CC-BY-NC" | <https://challenge.isic-archive.com/data/> | training "10,480 JPEG images, for 5,240 lesions"; test "958 JPEG images, for 479 lesions" |
| BCN20000 | CC-BY-NC on each of its images in the snapshot; the dataset's own page is **unverified** (the figshare page returned 403, the journal page asked for a login) | snapshot metadata | "19424 dermoscopic images" (<https://arxiv.org/abs/1908.02288>) |
| PAD-UFES-20 | "CC BY 4.0" for the Mendeley release; CC-BY on each of its images in the snapshot | <https://data.mendeley.com/datasets/zr7vgbcyr2/1> | "1,373 patients, 1,641 skin lesions, and 2,298 images" |
| ISIC 2024 (SLICE-3D) | "CC-BY-NC" for the full set; "CC-BY" for the permissive subset | <https://challenge.isic-archive.com/data/> | "401,059 JPEG images"; permissive subset "217,477 JPEG images" |

**Access:** open. The snapshot is on a public bucket, and the image list of each collection (metadata only, no images) comes from the public API, <https://api.isic-archive.com/api/v2/images/search/>. Neither needs an account. `isic-cli` was the planned tool for the lists, but version 12.8.0 now stops with "There is a new major version of isic-cli available. You must upgrade before continuing", and 13.0.0 cannot be installed from PyPI, because its dependency `resonant-cli-oauth-client` is not published there. `make fetch-collections` therefore calls the same API endpoint and writes the same CSV layout ([multi-source.md](multi-source.md)).

**Decision: use.** Each image keeps its own licence. Derived tables stay in the private lake. The repository holds only code, counts and the mapping table.

**MILK10k images.** The main project's prepared MILK10k images (the 11,438 images of collections 425 and 424, from the same archive under the same CC-BY-NC terms) are read where they are, read-only, from the folder named by `MILK10K_DATA_DIR` in `dataplatform/.env`. They are never copied into the repository or the lake bucket; only statistics, hashes and the sha256 of each file are written. A job that needs the folder stops with a message naming the key when it is unset or missing.

## Derm7pt

Seven-point checklist dataset, Simon Fraser University.

- **Licence** (<https://derm.cs.sfu.ca/Download.html>): "This dataset is licensed under the CC BY-NC-ND: Creative Commons Attribution-NonCommercial-NoDerivatives 4.0 International."
- **What NoDerivatives means here** (<https://creativecommons.org/licenses/by-nc-nd/4.0/legalcode.en>):
  - 2(a)(1)(B): "produce and reproduce, but not Share, Adapted Material for NonCommercial purposes only."
  - 3(a): "For the avoidance of doubt, You do not have permission under this Public License to Share Adapted Material."
- **The code repository is licensed differently.** <https://github.com/jeremykawahara/derm7pt/blob/master/LICENSE.txt> reads "This work is licensed under the Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International License". Its README says "The actual images and meta-data are **not** stored in this repo", so that licence covers the code, and the download page's licence covers the data.
- **Access:** "To download the database (images & metadata) please complete the password request form and the username and password login information will be displayed." The form's own terms were not read (**unverified**).
- **Size:** "Thumbnails of all the 2045 images" (download page). The download size and the number of cases are **unverified**.
- **Modality:** "over 2000 clinical and dermoscopy color images" (<https://derm.cs.sfu.ca/Welcome.html>).
- **Labels:** "composed of a diagnosis and seven-point checklist criteria labels" (repository README).
- **Decision: excluded.** The licence lets the lake make adapted tables but not share them, and the exclusion rule covers sources whose terms forbid sharing derived tables. Nothing from Derm7pt is downloaded. Its feature design (the seven-point criteria as structured columns) stays in [multi-source-design.md](multi-source-design.md#8-gold-features-and-data-cards) only.

## PH2

Dermoscopic image database, Hospital Pedro Hispano and the University of Porto.

- **Primary page:** <https://www.fc.up.pt/addi/ph2%20database.html> and <https://www.fc.up.pt/addi/> both returned 404 when this note was written. No licence, terms or download page was read.
- **From a search listing (secondary, unverified):** a registration form before the download, use "for research and benchmarking", 200 dermoscopic images (80 common nevi, 80 atypical nevi, 40 melanomas), with a lesion segmentation, the clinical and histological diagnosis, and several dermoscopic criteria for each image.
- **Decision: backlog.** No download until the terms are read on a primary page.

## Fitzpatrick17k

<https://github.com/mattgroh/fitzpatrick17k>

- **Licence** (README): "This work is licensed under a Creative Commons Attribution-NonCommercial-ShareAlike 3.0 Unported License." The repository's `LICENSE` file returned 404, so only the README states it.
- **ShareAlike** (<https://creativecommons.org/licenses/by-nc-sa/3.0/legalcode>, 4(b)): "You may Distribute or Publicly Perform an Adaptation only under: (i) the terms of this License;"
- **Images:** "Original images collected from Atlas Dermatologico and DermaAmin." The README says "You can download the images from their original source, which is shared in the `url` column of the Fitzpatrick annotations .csv", that "some of the links are broken", and that a link to all the images is available through a form. The README says nothing about who holds the copyright of the images (**unverified**).
- **Size and labels:** "16,577 clinical images", "114 skin conditions", "Fitzpatrick skin type labels" from two annotation services.
- **Decision: backlog.** The rights in the atlas images need a separate check. A URL-based ingest would also have to count its failed downloads.

## SCIN

Skin Condition Image Network, Google Research: <https://github.com/google-research-datasets/scin>

- **Licence:** "The SCIN Dataset is released under SCIN Data Use License." From <https://github.com/google-research-datasets/scin/blob/main/LICENSE>:
  - 2(a)(1): "reproduce and Share the Licensed Material, in whole or in part" and "produce, reproduce, and Share Adapted Material."
  - 3(b): "You may not make any attempt to re-identify or re-link any of the individual data subjects".
  - No non-commercial clause was found in the licence text.
- **Access:** "The data is stored in the dx-scin-public-data bucket on Google Cloud Storage". No registration step was seen.
- **Size:** "5,000+ volunteer contributions (10,000+ images)". The README lists "15 images that are duplicates" and "1 image file is missing". The download size is **unverified**.
- **Modality:** photos donated by "Google Search users in the United States through a voluntary, consented image donation application", so neither clinical nor dermoscopic in the ISIC sense.
- **Labels:** "dermatologist labels of the skin condition and estimated Fitzpatrick skin type (eFST) and layperson estimated Monk Skin tone (eMST) labels", plus "self-reported Fitzpatrick skin type (sFST)".
- **Decision: backlog.** It is the first candidate when there is time. Its terms are the most open of the external sets.

## DDI

Diverse Dermatology Images, Stanford: <https://ddi-dataset.github.io/>

- **Terms** (research use agreement on that page):
  - "Permission is granted to view and use the Diverse Dermatology Images Dataset without charge for personal, non-commercial research purposes only."
  - Clause 4: "YOU MAY NOT DISTRIBUTE, PUBLISH, OR REPRODUCE A COPY of any portion or all of the Diverse Dermatology Images Dataset to others without specific prior written permission from the School of Medicine."
  - Clause 6: "You must not modify, reverse engineer, decompile, or create derivative works from the Diverse Dermatology Images Dataset."
- **Access:** "By registering for downloads from the Diverse Dermatology Images Dataset, you are agreeing to this Research Use Agreement". The portal page itself did not render.
- **Size and labels:** "656 images representing 570 unique patients", "clinical photos", skin tone "labeled based on in-person evaluation", each diagnosis "based on pathology reports from biopsy".
- **Decision: excluded.** Bronze, silver and gold tables are derivative works, which clause 6 forbids.

## Pages that could not be read

| Page | Result |
|---|---|
| <https://www.fc.up.pt/addi/ph2%20database.html>, <https://www.fc.up.pt/addi/> | 404 |
| <https://github.com/mattgroh/fitzpatrick17k/blob/main/LICENSE> | 404 |
| <https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/DBW86T> (HAM10000) | empty response; the licence above is from the ISIC collection record instead |
| <https://figshare.com/articles/journal_contribution/BCN20000_Dermoscopic_Lesions_in_the_Wild/24140028> | 403 |
| <https://www.nature.com/articles/s41597-024-03387-w> (BCN20000) | redirected to a login page |
| <https://www.sciencedirect.com/science/article/pii/S235234092031115X> (PAD-UFES-20) | 403 |
| <https://stanfordaimi.azurewebsites.net/datasets/35866158-8196-48d8-87bf-50dca81df965> (DDI portal) | no content without a browser |
