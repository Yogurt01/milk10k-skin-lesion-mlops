#!/usr/bin/env python3
"""Fail (exit 2) unless MILK10K_DATA_DIR in dataplatform/.env names the main project's prepared MILK10k folder.

The multi-source jobs read that folder in place, mounted read-only (docs/multi-source.md). The value is a local
path: it is never printed, only the key name.

Usage: python3 tools/check_milk10k.py [path to .env]
"""

from __future__ import annotations

import sys
from pathlib import Path

KEY = "MILK10K_DATA_DIR"
EXPECTED = ("train_metadata.csv", "train/derm", "train/clinical")


def value(env_file: Path, key: str = KEY) -> str:
    if not env_file.is_file():
        return ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, sep, rest = line.strip().partition("=")
        if sep and name.strip() == key:
            return rest.strip().strip("'\"")
    return ""


def problem(env_file: Path) -> str | None:
    folder = value(env_file)
    if not folder:
        return f"{KEY} is not set in dataplatform/.env (see .env.example)"
    path = Path(folder).expanduser()
    if not path.is_dir():
        return f"{KEY} in dataplatform/.env names a folder that does not exist"
    missing = [name for name in EXPECTED if not (path / name).exists()]
    if missing:
        return f"{KEY} has no {', '.join(missing)}: not the prepared MILK10k folder"
    return None


def main(argv: list[str]) -> int:
    issue = problem(Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1] / ".env")
    if issue:
        print(issue, file=sys.stderr)
        return 2
    print(f"{KEY}: folder found (mounted read-only)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
