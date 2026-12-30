"""The source registry (reference/sources.csv): which sources exist, their terms and whether an adapter may run.

Pure Python (no Spark), shared by the jobs and the host tests. A source runs only with status `use`: the licence
review (docs/sources.md) sets the status, and no adapter reads a source whose terms are not recorded there.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[3] / "reference" / "sources.csv"
IMAGE_REFERENCE = Path("/opt/dataplatform/reference/sources.csv")
STATUSES = ("use", "backlog", "excluded")
KINDS = ("isic_collection", "isic_rest", "external")


@dataclass(frozen=True)
class Source:
    dataset: str
    kind: str
    collection_ids: tuple[int, ...]
    status: str
    licence_expected: tuple[str, ...]
    published_images: int | None
    published_source: str
    terms: str
    adapter_version: str

    @property
    def runs(self) -> bool:
        return self.status == "use"


def registry_path() -> Path:
    return IMAGE_REFERENCE if IMAGE_REFERENCE.is_file() else DEFAULT


def load(path: Path | None = None) -> list[Source]:
    """All rows in file order (the order decides the primary dataset of an image in several sources)."""
    sources = []
    with (path or registry_path()).open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            sources.append(
                Source(
                    dataset=row["dataset"],
                    kind=row["kind"],
                    collection_ids=tuple(int(x) for x in row["collection_ids"].split(";") if x),
                    status=row["status"],
                    licence_expected=tuple(x for x in row["licence_expected"].split(";") if x),
                    published_images=int(row["published_images"]) if row["published_images"] else None,
                    published_source=row["published_source"],
                    terms=row["terms"],
                    adapter_version=row["adapter_version"],
                )
            )
    return sources


def problems(sources: list[Source]) -> list[str]:
    """Rule violations of the registry itself (also a GX-style check in the tests)."""
    found = []
    names = [s.dataset for s in sources]
    if len(set(names)) != len(names):
        found.append("dataset names repeat")
    for s in sources:
        if s.status not in STATUSES:
            found.append(f"{s.dataset}: status {s.status!r}")
        if s.kind not in KINDS:
            found.append(f"{s.dataset}: kind {s.kind!r}")
        if not s.terms.startswith("docs/sources.md#"):
            found.append(f"{s.dataset}: terms must link a section of docs/sources.md")
        if s.runs and not s.adapter_version:
            found.append(f"{s.dataset}: status use without an adapter version")
        if s.kind == "isic_collection" and not s.collection_ids:
            found.append(f"{s.dataset}: an ISIC collection source needs collection ids")
        if s.kind == "external" and s.runs:
            found.append(f"{s.dataset}: no external adapter exists; its status must stay backlog or excluded")
    rest = [s for s in sources if s.kind == "isic_rest"]
    if len(rest) != 1 or sources.index(rest[0]) != len([s for s in sources if s.kind != "external"]) - 1:
        found.append("exactly one isic_rest source, after every ISIC collection source")
    ids = [i for s in sources for i in s.collection_ids]
    if len(set(ids)) != len(ids):
        found.append("a collection id belongs to two sources")
    return found


def runnable(sources: list[Source]) -> list[Source]:
    """The ISIC sources an adapter may read, in registry order; refuses a broken registry."""
    issues = problems(sources)
    if issues:
        raise SystemExit("reference/sources.csv: " + "; ".join(issues))
    return [s for s in sources if s.runs and s.kind != "external"]


def require(sources: list[Source], dataset: str) -> Source:
    """The source named `dataset`, only if its terms allow an adapter to read it."""
    for s in sources:
        if s.dataset == dataset:
            if not s.runs:
                raise SystemExit(f"{dataset}: status {s.status} in reference/sources.csv ({s.terms}); not read")
            return s
    raise SystemExit(f"{dataset}: not in reference/sources.csv")
