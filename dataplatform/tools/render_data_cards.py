"""Write the data cards of a GKE run from its logs: the gold driver log's DATA_CARD lines, with the bronze and
silver reports of the same run, the notes of reference/card_notes.csv and, once labelled, the near-duplicate sample.

Prints file names only. Exit 0 written, 2 an input missing or no card found.

Usage: python3 tools/render_data_cards.py --gold-log <log> --bronze <json> [--silver <json>]
    [--sample <dup-sample report json> --labels <labelled pairs.csv>] --out <folder> [--json-out <folder>]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "spark" / "jobs"))

from source_cards import markdown  # noqa: E402

PREFIX = "DATA_CARD "
LABELS = ("same", "different")


def cards_from_log(text: str) -> list[dict]:
    return [json.loads(line[line.index(PREFIX) + len(PREFIX) :]) for line in text.splitlines() if PREFIX in line]


def notes(path: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            found.setdefault(row["dataset"], []).append(row["note"])
    return found


def sample_summary(report: dict, labels: Path | None) -> dict:
    rows = list(csv.DictReader(labels.open(newline=""))) if labels else []
    given = [r["label"].strip().lower() for r in rows if r.get("label", "").strip().lower() in LABELS]
    return {
        "pairs": report["drawn"],
        "seed": report["seed"],
        "max_distance": report.get("max_distance", 3),
        "labelled": len(given),
        "same": given.count("same"),
    }


def render(cards, bronze, silver, note_map, sample) -> list[dict]:
    sources = bronze["checks"]["sources"]
    out = []
    for c in cards:
        c = dict(c)
        c["bronze"] = sources.get(c["dataset"], {})
        if silver.get("map_version") is not None:
            c["map_version"] = silver["map_version"]
        if note_map.get(c["dataset"]):
            c["notes"] = note_map[c["dataset"]]
        if sample:
            c["dhash_sample"] = sample
        out.append(c)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--gold-log", type=Path, required=True)
    parser.add_argument("--bronze", type=Path, required=True)
    parser.add_argument("--silver", type=Path)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--notes", type=Path, default=ROOT / "reference" / "card_notes.csv")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    for path in (args.gold_log, args.bronze, args.silver, args.sample, args.labels, args.notes):
        if path is not None and not path.is_file():
            print(f"missing input: {path.name}", file=sys.stderr)
            return 2
    cards = cards_from_log(args.gold_log.read_text())
    if not cards:
        print("no DATA_CARD line in the gold log", file=sys.stderr)
        return 2
    silver = json.loads(args.silver.read_text()) if args.silver else {}
    sample = sample_summary(json.loads(args.sample.read_text()), args.labels) if args.sample else None
    rendered = render(cards, json.loads(args.bronze.read_text()), silver, notes(args.notes), sample)
    args.out.mkdir(parents=True, exist_ok=True)
    for c in rendered:
        (args.out / f"{c['dataset']}.md").write_text(markdown(c))
        if args.json_out:
            args.json_out.mkdir(parents=True, exist_ok=True)
            (args.json_out / f"{c['dataset']}.json").write_text(json.dumps(c, indent=2) + "\n")
        print(f"written: {c['dataset']}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
