"""Materialise the three gold feature views into the online store (make feast-materialize; Airflow feast_materialize).
With --views sources, the multi-source online view instead (make feast-materialize-sources; the multi_source DAG).

Every run covers the whole time range up to now, not only the interval since the last run: gold's event_timestamp is
the source time, so a new gold version can carry a time before the last run's end and an incremental window would
miss it. Re-runs are idempotent: the online store skips a row that is not newer than the stored one. The gold tables
are small (about 27,000 rows), so the full range costs seconds. Exit 0 on success, 1 on any error (retried by Airflow).
"""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime

import _repo  # noqa: F401
import lake_env

GOLD_VIEWS = ["image_features", "lesion_features", "patient_features"]
SOURCE_VIEWS = ["lesion_pair_features"]  # source_image_features is offline only (source_views.py)
START = datetime(2000, 1, 1, tzinfo=UTC)


def main() -> int:
    views = SOURCE_VIEWS if sys.argv[1:] == ["--views", "sources"] else GOLD_VIEWS
    store = lake_env.store()
    end = datetime.now(UTC)
    started = time.time()
    store.materialize(start_date=START, end_date=end, feature_views=views)
    for name in views:
        view = store.get_feature_view(name)
        print(f"{name}: materialised up to {view.most_recent_end_time}")
    print(f"materialise done in {time.time() - started:.1f} s (end {end.isoformat(timespec='seconds')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
