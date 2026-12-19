# Screenshots only

This folder holds PNG screenshots used as evidence in the phase 2 docs (terminal output, the MinIO console, GX Data Docs, the Flink UI).
The root `.gitignore` lets `*.png` here be committed; other image types stay ignored.

- Never put lesion images, dataset files or any other data here (ISIC data is CC-BY-NC and is never committed).
- Before adding a screenshot, check that it shows no user name, host name, absolute path, e-mail address or credential value.
  Run make with `-C dataplatform`: the Makefile sets `--no-print-directory`, so make does not print the checkout path.
- Phase 1 screenshots live in `docs/images/` at the repository root.
