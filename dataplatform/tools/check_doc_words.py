"""Words kept out of the Markdown of this folder: course-process words and internal task ids.

A hit is allowed only by a line of tools/doc_words_allow.csv (file, a regular expression the line must match, and
the reason), so every exception is explicit and explained. Prints one line per hit that is not allowed.

Usage: python3 tools/check_doc_words.py [<root>]   (default: this folder). Exit 0 clean, 1 hits, 2 a bad allowlist.
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW = ROOT / "tools" / "doc_words_allow.csv"
WORDS = re.compile(
    r"\b(bonus|extras?|grad(e|es|ed|er|ers|ing)|rubric|mentors?|milestones?|checklists?|owners?|owner's)\b"
    r"|\[EXT\]|private/|qa\.md",
    re.IGNORECASE,
)
IDS = re.compile(r"\b(P[123]-[A-Z]{2,6}-\d+|DEL-\d+|DEC-\d+)\b")  # task and decision ids, upper case only


def allowlist(path: Path = ALLOW) -> list[tuple[str, re.Pattern, str]]:
    rows = list(csv.DictReader(path.open(newline=""))) if path.is_file() else []
    out = []
    for row in rows:
        if not row.get("reason", "").strip():
            raise ValueError(f"allowlist entry without a reason: {row}")
        out.append((row["file"], re.compile(row["line_regex"]), row["reason"]))
    return out


def hits(root: Path, allow: list[tuple[str, re.Pattern, str]]) -> list[str]:
    found = []
    for md in sorted(root.rglob("*.md")):
        rel = md.relative_to(root).as_posix()
        if rel.startswith((".venv/", "node_modules/")):
            continue
        for n, line in enumerate(md.read_text(encoding="utf-8").splitlines(), start=1):
            for match in [*WORDS.finditer(line), *IDS.finditer(line)]:
                if any(f in (rel, "*") and rx.search(line) for f, rx, _ in allow):
                    continue
                found.append(f"{rel}:{n}: {match.group(0)!r}: {line.strip()[:120]}")
    return found


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else ROOT
    try:
        allow = allowlist()
    except (ValueError, KeyError, re.error) as exc:
        print(f"bad allowlist: {exc}", file=sys.stderr)
        return 2
    found = hits(root, allow)
    for line in found:
        print(line)
    print(f"doc words: {len(found)} hit(s) not allowed", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
