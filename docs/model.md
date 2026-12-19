# The model

> **Research model, not a medical device.** It was developed for the ISIC MILK10k research benchmark; its output is
> not a diagnosis and must not be used for clinical decisions.

For each lesion in the [ISIC MILK10k](https://challenge.isic-archive.com/data/#milk10k) benchmark, the model combines
a dermoscopic image, a clinical close-up and four metadata fields. It predicts P(malignant) and an 11-class
diagnosis. The released model, `final-P1a-kg`, is an ensemble of 15 networks: 3 seeds × 5 folds. Each network has
two ResNet18 encoders, one per image, and a small Transformer that fuses them with the metadata.

The trained package lives in [`training/`](../training/README.md): code, configuration, fixed folds, results, an
experiment log and the [model card](../training/MODEL_CARD.md). It was kept unchanged while the MLOps parts were
built around it.

## Results

| | Pooled OOF score | pAUC80 | Macro-AUC₁₁ | FairGap |
|---|---:|---:|---:|---:|
| `final-P1a-kg` (released) | 0.6505 | 0.5716 | 0.8911 | 0.1693 |

These are cross-validated out-of-fold numbers. The official MILK10k test labels are not public, so there is no test
score. The metric and the experiments behind the recipe are explained in
[training/README.md](../training/README.md#the-metric) and
[training/docs/experiment_log.md](../training/docs/experiment_log.md).

## Notebooks

| Step | Notebook |
|---|---|
| 1. Exploratory data analysis | [01_data_overview](../training/notebooks/01_data_overview.ipynb), [02_eda](../training/notebooks/02_eda.ipynb) |
| 2. Data processing (cleaning, split) | [03_preprocessing_and_features](../training/notebooks/03_preprocessing_and_features.ipynb) (folds built in 01) |
| 3. Modelling (training and evaluation) | [04_modeling_and_training](../training/notebooks/04_modeling_and_training.ipynb), [05_evaluation](../training/notebooks/05_evaluation.ipynb), [06_experiments_summary](../training/notebooks/06_experiments_summary.ipynb) |
| 4. Preparing for deployment | [07_inference](../training/notebooks/07_inference.ipynb) (inference and parity), [08_export_for_deployment](../notebooks/08_export_for_deployment.ipynb) (ONNX export and model package) |

The notebooks are stored with their outputs, so they can be read on GitHub without running them. Running them needs
the MILK10k data and the checkpoints ([training/README.md](../training/README.md#quick-start),
[notebooks/README.md](../notebooks/README.md)).

## From checkpoints to the served package

Notebook 08 exports the 15 checkpoints to ONNX and writes the model package with a sha256 manifest. It then checks
the torch-free serving path: on the 3 intact sample lesions, the full ONNX ensemble matches the stored reference
within 2.55e-4. The package is published as the GitHub Release
[`model-v1.0.0`](https://github.com/Yogurt01/milk10k-skin-lesion-mlops/releases/tag/model-v1.0.0), and `make up`
downloads it ([compose-stack.md](compose-stack.md#model-download)).

The reasons for this choice over the PyTorch, smaller and GPU variants are measured in
[serving_measurements.md](serving_measurements.md#6-what-it-means-for-serving). The choice kept the 0.6505 score and
the stored reference predictions, at about 2.0 GiB and 0.70 s per lesion on 4 CPU threads.

## Run history in MLflow

The training runs were not tracked with MLflow while they ran. Afterwards, [`scripts/mlflow_import.py`](../scripts/mlflow_import.py)
imports their recorded history into a local SQLite store:

- the 37 runs of [`experiments_scores.csv`](../training/results/experiments_scores.csv);
- the per-epoch curves of the 15 fold runs, nested under their seed runs;
- the final config and metrics.

Release 1.0.0 is registered as model version 1. Its source is the GitHub Release, and the store holds a catalogue
entry only, no model files.

`make mlflow-import` creates its own venv and the store in `artifacts/mlflow/` (gitignored; a second run adds
nothing). `make mlflow-ui` opens the UI on `127.0.0.1:5000` until Ctrl-C. Nothing runs in the background, and the
stack, Jenkins and Kubernetes do not use it.

| | |
|---|---|
| <a href="images/mlflow-runs.png"><img src="images/mlflow-runs.png" alt="MLflow 3.18.0, experiment milk10k-run-history, run P1a-kg-noiseoff-s42: description says it was imported after training and MLflow did not track the runs live, created by milk10k-import, status Finished, 11 metrics and the OOF file reference" width="240"></a> | An imported run. Its description says it was imported after training |
| <a href="images/mlflow-model-version.png"><img src="images/mlflow-model-version.png" alt="MLflow model registry: model milk10k with the disclaimer and the CC BY-NC 4.0 licence, version 1 tagged release 1.0.0 with the GitHub Release URL, the manifest sha256 and OOF score 0.6505" width="240"></a> | Model `milk10k` version 1, tagged with the release, the manifest sha256 and the OOF score |
