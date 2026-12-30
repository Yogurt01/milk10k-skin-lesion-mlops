#!/usr/bin/env python3
"""Copy the data cards (Markdown, counts only) from <DP_REPORTS_DIR>/data-cards/ to docs/data-cards/.

The cards hold aggregate counts only, no rows or images (spark/jobs/gold_sources.py). Paths are never printed:
only the copied file names. Usage: python3 tools/copy_data_cards.py <.env> <target folder>
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_milk10k import value  # noqa: E402


def main(argv: list[str]) -> int:
    env_file, target = Path(argv[1]), Path(argv[2])
    reports = value(env_file, "DP_REPORTS_DIR")
    if not reports:
        print("DP_REPORTS_DIR is not set in dataplatform/.env", file=sys.stderr)
        return 2
    cards = sorted((Path(reports) / "data-cards").glob("*.md"))
    if not cards:
        print("no data cards in the reports folder: run make gold-sources first", file=sys.stderr)
        return 2
    target.mkdir(parents=True, exist_ok=True)
    for card in cards:
        shutil.copyfile(card, target / card.name)
        print(f"{target}/{card.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
