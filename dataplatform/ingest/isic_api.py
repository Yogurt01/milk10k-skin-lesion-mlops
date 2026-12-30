"""Read image metadata (no images) of an ISIC collection from the public ISIC Archive API.

The same endpoint and CSV layout as `isic metadata download --collections <id>` of isic-cli: one row per image with
isic_id, attribution, copyright_license, then the flattened acquisition and clinical fields in name order. isic-cli
12.8.0 now refuses to run ("There is a new major version of isic-cli available"), and isic-cli 13.0.0 cannot be
installed from PyPI (its dependency resonant-cli-oauth-client is not published there), so this module calls the API
directly: https://api.isic-archive.com/api/v2/images/search/ (public, no account; 100 rows per page, cursor paging).

A large collection is read in parallel parts, split by licence with the API's `query` parameter; each part's row
count must equal the API's `count`, and the parts must add up to the collection's count.
"""

from __future__ import annotations

import csv
import json
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

API = "https://api.isic-archive.com/api/v2/images/search/"
FIRST_COLUMNS = ["isic_id", "attribution", "copyright_license"]
LICENCES = ("CC-0", "CC-BY", "CC-BY-NC")
USER_AGENT = "dataplatform-ingest"


def search_url(collection: int, query: str | None = None, limit: int = 100) -> str:
    params = {"collections": str(collection), "limit": str(limit)}
    if query:
        params["query"] = query
    return API + "?" + urllib.parse.urlencode(params)


def get_json(url: str, attempts: int = 6) -> dict:
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def flatten(image: dict) -> dict[str, str]:
    """One CSV row: the first columns, then every acquisition and clinical field (None becomes an empty cell)."""
    row = {key: image.get(key) for key in FIRST_COLUMNS}
    for group in ("acquisition", "clinical"):
        row.update(image.get("metadata", {}).get(group, {}) or {})
    return {key: "" if value is None else str(value) for key, value in row.items()}


def pages(url: str) -> Iterator[tuple[int, list[dict]]]:
    """Yield (count, results) per page, following `next` until the last page."""
    while url:
        page = get_json(url)
        yield page["count"], page["results"]
        url = page.get("next")


def fetch_part(collection: int, query: str | None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    count = None
    for page_count, results in pages(search_url(collection, query)):
        count = page_count
        rows.extend(flatten(image) for image in results)
    if count is not None and len(rows) != count:
        raise RuntimeError(f"collection {collection} {query or ''}: {len(rows)} rows read, the API counts {count}")
    return rows


def plan_parts(collection: int, split_above: int) -> list[str | None]:
    """No split for a small collection; one part per licence for a large one (the parts must cover the count)."""
    total = get_json(search_url(collection, limit=1))["count"]
    if total <= split_above:
        return [None]
    queries = [f"copyright_license:{licence}" for licence in LICENCES]
    counts = [get_json(search_url(collection, query, limit=1))["count"] for query in queries]
    if sum(counts) != total:
        raise RuntimeError(f"collection {collection}: licence parts {counts} do not add up to {total}")
    return queries


def write_csv(rows: list[dict[str, str]], target: Path) -> None:
    others = sorted({key for row in rows for key in row} - set(FIRST_COLUMNS))
    rows = sorted(rows, key=lambda row: row["isic_id"])
    part = target.with_name(target.stem + ".part" + target.suffix)
    with part.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIRST_COLUMNS + others, restval="")
        writer.writeheader()
        writer.writerows(rows)
    part.rename(target)


def fetch_collections(collections: list[int], targets: dict[int, Path], workers: int = 4, split_above: int = 20000):
    """Fetch every collection's rows (parts in parallel) and write one CSV per collection; returns rows per id."""
    jobs = [(c, q) for c in collections for q in plan_parts(c, split_above)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda job: (job[0], fetch_part(*job)), jobs))
    counts = {}
    for collection in collections:
        rows = [row for c, part in results if c == collection for row in part]
        if len({row["isic_id"] for row in rows}) != len(rows):
            raise RuntimeError(f"collection {collection}: an image appears in two licence parts")
        write_csv(rows, targets[collection])
        counts[collection] = len(rows)
    return counts
