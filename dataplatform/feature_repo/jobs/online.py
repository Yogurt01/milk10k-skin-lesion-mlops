"""Online lookup (make feast-online): the features of one entity, or of three sample keys from gold.

    online.py --entity lesion --id IL_0364539
    online.py --entity image                   three sample keys (first keys of the gold table, sorted)

The sample keys are read from the gold table with PyIceberg (no JVM).
"""

from __future__ import annotations

import argparse
import sys

import _repo  # noqa: F401
import lake_env

VIEWS = {
    "image": ("isic_id", "gold.image_features", ["image_features"]),
    "lesion": ("lesion_id", "gold.lesion_features", ["lesion_features", "lesion_activity"]),
    "patient": ("patient_id", "gold.patient_features", ["patient_features"]),
}


def sample_keys(table: str, key: str, n: int = 3) -> list[str]:
    scan = lake_env.catalog().load_table(table).scan(selected_fields=(key,))
    return sorted(set(scan.to_arrow().column(key).to_pylist()))[:n]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--entity", choices=sorted(VIEWS), default="lesion")
    parser.add_argument("--id", action="append", help="entity key (repeatable); default three sample keys")
    args = parser.parse_args()
    key, table, views = VIEWS[args.entity]
    keys = args.id or sample_keys(table, key)
    store = lake_env.store()
    features = [f"{view}:{field.name}" for view in views for field in store.get_feature_view(view).features]
    result = store.get_online_features(
        features=features, entity_rows=[{key: k} for k in keys], full_feature_names=True
    ).to_dict()
    names = sorted(name for name in result if name != key)
    width = max(len(name) for name in names)
    print(f"online features of {len(keys)} {args.entity} keys ({', '.join(views)}):")
    print(f"{key:<{width}}  " + "  ".join(f"{k:>14}" for k in result[key]))
    for name in names:
        print(f"{name:<{width}}  " + "  ".join(f"{_short(v):>14}" for v in result[name]))
    return 0


def _short(value) -> str:
    if isinstance(value, float):
        return f"{value:.4g}"
    return "null" if value is None else str(value)


if __name__ == "__main__":
    sys.exit(main())
