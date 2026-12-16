# ISIC 2018 Task 3 training data: licence and citation

Source package: `https://isic-archive.s3.amazonaws.com/challenges/2018/ISIC2018_Task3_Training_Input.zip` (linked from the ISIC Challenge data page, <https://challenge.isic-archive.com/data/>, section 2018, Task 3 "Training Data", 10,015 images).

Licence (challenge page, 2018 datasets): **CC-BY-NC** (Creative Commons Attribution-NonCommercial). Use is non-commercial only. The images are never redistributed from this repository.

## Required attribution (as written on the challenge page)

To comply with the attribution requirements of the CC-BY-NC license, the aggregate "ISIC 2018: Training" data must be cited as:

> HAM10000 Dataset: (c) by ViDIR Group, Department of Dermatology, Medical University of Vienna; <https://doi.org/10.1038/sdata.2018.161>
>
> MSK Dataset: (c) Anonymous; <https://arxiv.org/abs/1710.05006>; <https://arxiv.org/abs/1902.03368>

## Full citations (as written on the challenge page)

When referencing this dataset in manuscripts and publications:

1. Noel Codella, Veronica Rotemberg, Philipp Tschandl, M. Emre Celebi, Stephen Dusza, David Gutman, Brian Helba, Aadi Kalloo, Konstantinos Liopyris, Michael Marchetti, Harald Kittler, Allan Halpern: "Skin Lesion Analysis Toward Melanoma Detection 2018: A Challenge Hosted by the International Skin Imaging Collaboration (ISIC)", 2018; <https://arxiv.org/abs/1902.03368>
2. Tschandl, P., Rosendahl, C. & Kittler, H. The HAM10000 dataset, a large collection of multi-source dermatoscopic images of common pigmented skin lesions. Sci. Data 5, 180161, doi:10.1038/sdata.2018.161 (2018).

## Per-image licence and attribution

The ISIC Archive API returns a licence and an attribution for every image (fields `copyright_license` and `attribution` of an image; `isic metadata download` writes them as CSV columns). The manifest keeps them per image with `licence_level = image`. If the archive returned no licence for an image, the dataset-level licence above is used and `licence_level = dataset`.

For all 10,015 images of this package the archive returns `CC-BY-NC`, and the attribution text it returns ("MILK study team") differs from the citation the challenge page requires.

**Decision:** wherever the data are shown or described (README, docs, the demo video), use the citation the challenge page requires (the HAM10000 and MSK lines above). The per-image attribution from the archive stays in the manifest unchanged, as the archive returned it.

Sources:

- Challenge data page: <https://challenge.isic-archive.com/data/>
- ISIC API schema (`ImageOut`: `copyright_license`, `attribution`): <https://api.isic-archive.com/api/v2/openapi.json>
- isic-cli: <https://github.com/ImageMarkup/isic-cli>
