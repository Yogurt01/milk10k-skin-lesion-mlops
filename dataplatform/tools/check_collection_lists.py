"""Check a copy of the collection lists (downloaded back from the landing bucket) against collections.meta.json.

Each list's sha256 and size must equal the values recorded when it was fetched, and the copy's collections.meta.json
must equal the local one byte for byte. Prints file names and results only, never a path. Exit 0 all equal, 1 a
difference, 2 a file missing.

Usage: python3 tools/check_collection_lists.py <copy folder> <local folder (DP_DATA_DIR/isic_collections)>
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

META = "collections.meta.json"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check(copy: Path, local: Path) -> tuple[int, list[str]]:
    lines, code = [], 0
    meta = json.loads((local / META).read_text())
    names = [*sorted(meta["files"]), META]
    for name in names:
        target = copy / name
        if not target.is_file():
            lines.append(f"{name}: missing in the copy")
            code = max(code, 2)
            continue
        if name == META:
            same = sha256(target) == sha256(local / META)
        else:
            entry = meta["files"][name]
            same = sha256(target) == entry["sha256"] and target.stat().st_size == entry["bytes"]
        lines.append(f"{name}: {'sha256 equal' if same else 'DIFFERENT'}")
        if not same:
            code = max(code, 1)
    return code, lines


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    code, lines = check(Path(argv[1]), Path(argv[2]))
    print("\n".join(lines))
    print(f"lists copy: {'equal' if code == 0 else 'NOT equal'} ({len(lines)} files)")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
