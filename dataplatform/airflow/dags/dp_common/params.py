"""Run parameters of lake_batch. dataset_id becomes part of a path (/source/<dataset_id>) and of a job argument, so it
is restricted to the folder-name alphabet of the dataset ids (ingest/dataset_releases.csv): no "/", "..", spaces."""

from __future__ import annotations

import re

DEFAULT_DATASET = "isic2018_task3_train"
DATASET_PATTERN = r"^[a-z0-9_]+$"


def valid_dataset_id(value: str) -> bool:
    return bool(re.fullmatch(DATASET_PATTERN, value))
