"""The drift view's reference distribution: the class shares the released model predicts on held-out training data.

For each of the 5,240 training lesions, the mean of the three seeds' out-of-fold probabilities (the released
ensemble's seeds), then the argmax class. Writes reference/prediction_reference.csv: one row per class with the count
and the share, after comment lines naming each source file with its sha256. `--check` recomputes and compares.
Design: docs/extensions-design.md §2.4.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [f"training/results/oof/P1a-kg-s{seed}_oof.csv" for seed in (42, 43, 44)]
OUT = ROOT / "dataplatform" / "reference" / "prediction_reference.csv"
CLASSES = ("AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def counts(root: Path = ROOT) -> dict[str, int]:
    sums: dict[str, list[float]] = {}
    for source in SOURCES:
        with open(root / source, newline="") as fh:
            for row in csv.DictReader(fh):
                acc = sums.setdefault(row["isic_id"], [0.0] * len(CLASSES))
                for i, name in enumerate(CLASSES):
                    acc[i] += float(row[name])
    out = dict.fromkeys(CLASSES, 0)
    for acc in sums.values():
        out[CLASSES[max(range(len(CLASSES)), key=acc.__getitem__)]] += 1  # mean = sum / 3: same argmax
    return out


def render(root: Path = ROOT) -> str:
    found = counts(root)
    total = sum(found.values())
    buf = io.StringIO()
    buf.write("# Predicted class shares of the released model on held-out training data (argmax of the mean of the\n")
    buf.write("# three seeds' out-of-fold probabilities); written by dataplatform/tools/prediction_reference.py.\n")
    for source in SOURCES:
        buf.write(f"# source {source} sha256 {sha256(root / source)}\n")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["class", "count", "share"])
    for name in sorted(CLASSES, key=lambda c: (-found[c], c)):
        writer.writerow([name, found[name], f"{found[name] / total:.6f}"])
    return buf.getvalue()


def read_reference(path: Path = OUT) -> dict[str, float]:
    """{class: share} from the reference file (comment lines skipped)."""
    lines = [line for line in path.read_text().splitlines() if not line.startswith("#")]
    return {row["class"]: float(row["share"]) for row in csv.DictReader(lines)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed file differs")
    args = parser.parse_args(argv)
    text = render()
    if args.check:
        same = OUT.is_file() and OUT.read_text() == text
        print("reference file up to date" if same else "reference file differs from the OOF files")
        return 0 if same else 1
    OUT.write_text(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
