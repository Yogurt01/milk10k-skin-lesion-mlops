# Tests

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

The PyTest suite in [`tests/`](../tests/README.md) covers the serving code. It has two layers. Fast unit and API tests
need no model files and run on every build. Parity tests check that the API gives the same answers as the released
model, within 0.002 per probability.

## Fast tests

```bash
make setup    # serving venv in serving/.venv with uv (Python 3.12, pinned requirements)
make test     # fast tests: unit and API, no model package needed
make lint     # ruff
```

`make test-report` runs the same tests and writes `reports/junit.xml` and `reports/coverage.xml`. It fails below 90 %
coverage (`COV_MIN`). Jenkins runs it in its Test stage, in parallel with lint and the repository hygiene check
([ci-cd.md](ci-cd.md)). The markers and what each test file checks are listed in [tests/README.md](../tests/README.md).

## Parity tests

The parity tests compare the API with the stored reference predictions of the released model (tolerance 0.002 per
probability). They need six sample lesions from the MILK10k test set, which are dataset images and never in git. With
the dataset downloaded from the [ISIC Archive](https://challenge.isic-archive.com/data/#milk10k) and prepared as in
[training/data/README.md](../training/data/README.md) (a folder with `test_metadata.csv`, `test/derm/`,
`test/clinical/`):

```bash
make sample SAMPLE_DATA_DIR=/path/to/prepared/milk10k   # copies the 6 sample lesions into training/sample/ (gitignored)
make test-all         # every test, incl. parity in-process and through HTTP
make test-container   # parity through HTTP against the running stack from make up
```

Two files hold them:

- [`test_predictor_parity.py`](../tests/test_predictor_parity.py) runs the model in the test process.
- [`test_http_parity.py`](../tests/test_http_parity.py) sends real HTTP requests, to a server it starts or to
  `API_BASE_URL`.

Three of the six sample lesions are intact and are compared with the reference. The other three have their clinical
image removed on purpose, to test how a missing clinical image is handled.

In Jenkins the Parity stage runs `make test-container` against the image the pipeline has just deployed. The
Kubernetes stage runs the same test against a Pod of the new image. The largest difference on the intact sample
lesions is 2.55e-04 everywhere: on the host, in the container, on minikube and on GKE.

## All 479 test lesions

With `MILK10K_DATA_DIR` set to the prepared dataset, `make test-all` also sends all 479 reference test lesions through
HTTP. **479 / 479 are within 0.002**; the largest difference is 1.096e-3 (column `DF`, lesion ISIC_6071998), about
half the tolerance. The run takes about 4 minutes and is not part of `make test` or the pipeline. The commands, the
environment and the per-column results are in [parity_full.md](parity_full.md).

## Screenshot

| | |
|---|---|
| <a href="images/jenkins-tests.png"><img src="images/jenkins-tests.png" alt="Jenkins test result of build 11: 158 tests in 12 test modules, all passed, including the HTTP parity test against the deployed image" width="240"></a> | Jenkins test result of build 11: 158 tests, all passed, including the HTTP parity test against the deployed image |
