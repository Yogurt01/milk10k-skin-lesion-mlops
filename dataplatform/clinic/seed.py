"""Seed clinic-db with SYNTHETIC outpatient records keyed to the real ISIC ids of one sample package.

NOT real patient data. Only isic_id, lesion_id and the lesion's sex, age and body site come from the ISIC metadata
(so the synthetic records never contradict the images); patients, visits, dates and observation values are
invented with a fixed random seed and are independent of the diagnosis (no medical signal).

Deterministic: the same input files, SEED and SEED_VERSION give byte-identical tables (no clock, no hash order).
Idempotent: clinic.seed_info stores the seed and the sha256 of the input; a re-run with the same values writes
nothing, otherwise all tables are reloaded in one transaction (--force reloads anyway).

Usage (job image, through make):
    python3 seed.py --dataset isic2018_task3_train [--source-root /source] [--force]
    python3 seed.py --check            row counts and table checksums only
Design: docs/batch-design.md, section 2.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

SEED = 2026
SEED_VERSION = 1
FIRST_VISIT_FROM = datetime(2015, 1, 1, tzinfo=UTC)
FIRST_VISIT_DAYS = 1095  # first visits in 2015-01-01 .. 2017-12-31
LAST_VISIT = datetime(2018, 6, 30, 23, 59, tzinfo=UTC)  # before the dataset release (2018-08-14)
NO_OBSERVATION_SHARE = 0.02  # images "not seen at this clinic"
PATIENT_SIZES = ([1, 2, 3], [0.6, 0.3, 0.1])  # lesions per patient
VISITS_PER_PATIENT = ([1, 2, 3], [0.5, 0.35, 0.15])
SKIN_TYPES = ([1, 2, 3, 4, 5, 6], [0.15, 0.40, 0.30, 0.10, 0.04, 0.01])

MANIFEST_FILE = "manifest.csv"
METADATA_FILE = "isic_metadata_collection66.csv"

COLUMNS = {
    "patients": ["patient_id", "sex", "birth_year", "fitzpatrick_skin_type", "created_at", "updated_at"],
    "lesions": ["lesion_id", "patient_id", "body_site", "first_seen_at", "created_at", "updated_at"],
    "visits": ["visit_id", "patient_id", "visit_at", "visit_type", "created_at", "updated_at"],
    "lesion_observations": [
        "observation_id",
        "visit_id",
        "lesion_id",
        "isic_id",
        "diameter_mm",
        "itch",
        "bleeding",
        "changed_recently",
        "observed_at",
        "created_at",
        "updated_at",
    ],
}
PRIMARY_KEYS = {
    "patients": "patient_id",
    "lesions": "lesion_id",
    "visits": "visit_id",
    "lesion_observations": "observation_id",
}
LOAD_ORDER = ["patients", "lesions", "visits", "lesion_observations"]


@dataclass(frozen=True)
class Image:
    isic_id: str
    lesion_id: str
    sex: str | None
    age_approx: int | None
    body_site: str | None


def load_images(package: Path) -> list[Image]:
    """Real keys from the manifest, sex/age/site from the ISIC metadata (empty → None)."""
    with (package / METADATA_FILE).open(encoding="utf-8", newline="") as handle:
        meta = {row["isic_id"]: row for row in csv.DictReader(handle)}
    images = []
    with (package / MANIFEST_FILE).open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            m = meta[row["isic_id"]]
            images.append(
                Image(
                    isic_id=row["isic_id"],
                    lesion_id=row["lesion_id"],
                    sex=m["sex"] or None,
                    age_approx=int(m["age_approx"]) if m["age_approx"] else None,
                    body_site=m["anatom_site_1"] or None,
                )
            )
    return sorted(images, key=lambda image: image.isic_id)


def input_sha256(package: Path) -> str:
    digest = hashlib.sha256(f"seed={SEED};version={SEED_VERSION}\n".encode())
    for name in (MANIFEST_FILE, METADATA_FILE):
        digest.update((package / name).read_bytes())
    return digest.hexdigest()


def generate(images: list[Image], seed: int = SEED) -> dict[str, list[tuple]]:
    """All rows of the four tables, in load order. Pure function of the images and the seed."""
    rng = random.Random(seed)
    by_lesion: dict[str, list[Image]] = defaultdict(list)
    for image in images:
        by_lesion[image.lesion_id].append(image)
    # a lesion's attributes are those of its canonical image (lowest isic_id)
    canonical = {lesion: sorted(imgs, key=lambda i: i.isic_id)[0] for lesion, imgs in by_lesion.items()}

    groups: dict[tuple, list[str]] = defaultdict(list)
    for lesion_id in sorted(canonical):
        c = canonical[lesion_id]
        groups[(c.sex or "", c.age_approx if c.age_approx is not None else -1)].append(lesion_id)

    patients, lesions, visits, observations = [], [], [], []
    patient_no = visit_no = observation_no = 0
    for key in sorted(groups):
        members = groups[key]
        rng.shuffle(members)
        while members:
            size = rng.choices(*PATIENT_SIZES)[0]
            patient_lesions, members = sorted(members[:size]), members[size:]
            patient_no += 1
            patient_id = f"PT_{patient_no:06d}"
            sex, age = key[0] or None, (key[1] if key[1] >= 0 else None)

            # visits: a first visit, then follow-ups 30-180 days apart, all before LAST_VISIT
            first = FIRST_VISIT_FROM + timedelta(
                days=rng.randrange(FIRST_VISIT_DAYS), hours=rng.randint(7, 16), minutes=rng.randrange(60)
            )
            visit_times = [first]
            for _ in range(rng.choices(*VISITS_PER_PATIENT)[0] - 1):
                follow_up = visit_times[-1] + timedelta(days=rng.randint(30, 180), minutes=rng.randrange(-120, 120))
                if follow_up <= LAST_VISIT:
                    visit_times.append(follow_up)
            visit_ids = []
            for n, at in enumerate(visit_times):
                visit_no += 1
                visit_ids.append(visit_no)
                visits.append((visit_no, patient_id, at, "first" if n == 0 else "follow_up", at, at))

            birth_year = 2018 - age - rng.randint(0, 4) if age is not None else None
            skin_type = rng.choices(*SKIN_TYPES)[0]
            patients.append((patient_id, sex, birth_year, skin_type, first, first))

            for lesion_id in patient_lesions:
                start = rng.randrange(len(visit_ids))
                base_diameter = min(40.0, max(2.0, rng.lognormvariate(math.log(6.0), 0.45)))
                lesions.append(
                    (
                        lesion_id,
                        patient_id,
                        canonical[lesion_id].body_site,
                        visit_times[start],
                        visit_times[start],
                        visit_times[start],
                    )
                )
                for image in sorted(by_lesion[lesion_id], key=lambda i: i.isic_id):
                    index = rng.randrange(start, len(visit_ids))
                    diameter = Decimal(f"{base_diameter * rng.uniform(0.95, 1.10):.1f}")
                    itch, bleeding, changed = rng.random() < 0.08, rng.random() < 0.03, rng.random() < 0.12
                    observed = visit_times[index] + timedelta(minutes=rng.randint(0, 40))
                    if rng.random() < NO_OBSERVATION_SHARE:
                        continue
                    observation_no += 1
                    observations.append(
                        (
                            observation_no,
                            visit_ids[index],
                            lesion_id,
                            image.isic_id,
                            diameter,
                            itch,
                            bleeding,
                            changed,
                            observed,
                            observed,
                            observed,
                        )
                    )
    return {"patients": patients, "lesions": lesions, "visits": visits, "lesion_observations": observations}


def counts(tables: dict[str, list[tuple]]) -> dict[str, int]:
    return {name: len(tables[name]) for name in LOAD_ORDER}


# ----------------------------------------------------------------------------------------------- database part
def connect():
    import psycopg  # only in the job image

    def env(name: str) -> str:
        value = os.environ.get(name, "")
        if not value:
            raise SystemExit(f"{name} is not set: add it to dataplatform/.env (see .env.example)")
        return value

    return psycopg.connect(
        host=os.environ.get("CLINIC_DB_HOST", "clinic-db"),
        port=int(os.environ.get("CLINIC_DB_INTERNAL_PORT", "5432")),
        dbname="clinic",
        user=env("CLINIC_DB_USER"),
        password=env("CLINIC_DB_PASSWORD"),
        options="-c TimeZone=UTC",
    )


def table_report(conn) -> dict:
    """Row count and an md5 over all rows (ordered by primary key, UTC text form) per table."""
    report = {}
    with conn.cursor() as cur:
        for name in LOAD_ORDER:
            pk = PRIMARY_KEYS[name]
            cur.execute(
                f"SELECT count(*), md5(coalesce(string_agg(t::text, E'\\n' ORDER BY {pk}), '')) FROM clinic.{name} t"
            )
            rows, checksum = cur.fetchone()
            report[name] = {"rows": rows, "md5": checksum}
    return report


def write(conn, tables: dict[str, list[tuple]], sha: str, force: bool) -> str:
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT seed, seed_version, input_sha256 FROM clinic.seed_info WHERE id = 1 FOR UPDATE")
        current = cur.fetchone()
        if current == (SEED, SEED_VERSION, sha) and not force:
            return "unchanged (same seed and input): nothing written"
        cur.execute("TRUNCATE clinic.lesion_observations, clinic.visits, clinic.lesions, clinic.patients")
        for name in LOAD_ORDER:
            with cur.copy(f"COPY clinic.{name} ({', '.join(COLUMNS[name])}) FROM STDIN") as copy:
                for row in tables[name]:
                    copy.write_row(row)
        for name in ("visits", "lesion_observations"):
            pk = PRIMARY_KEYS[name]
            cur.execute(
                f"SELECT setval(pg_get_serial_sequence('clinic.{name}', '{pk}'), (SELECT max({pk}) FROM clinic.{name}))"
            )
        cur.execute(
            "INSERT INTO clinic.seed_info (id, seed, seed_version, input_sha256, row_counts, seeded_at) "
            "VALUES (1, %s, %s, %s, %s, now()) ON CONFLICT (id) DO UPDATE SET seed = EXCLUDED.seed, "
            "seed_version = EXCLUDED.seed_version, input_sha256 = EXCLUDED.input_sha256, "
            "row_counts = EXCLUDED.row_counts, seeded_at = EXCLUDED.seeded_at",
            (SEED, SEED_VERSION, sha, json.dumps(counts(tables))),
        )
    return "reloaded" if current else "seeded"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dataset", default="isic2018_task3_train")
    parser.add_argument("--source-root", type=Path, default=Path("/source"))
    parser.add_argument("--force", action="store_true", help="reload even when seed and input are unchanged")
    parser.add_argument("--check", action="store_true", help="print row counts and checksums only")
    args = parser.parse_args()

    with connect() as conn:
        if args.check:
            print(json.dumps({"tables": table_report(conn)}, indent=2))
            return 0
        package = args.source_root / args.dataset
        images = load_images(package)
        tables = generate(images)
        outcome = write(conn, tables, input_sha256(package), args.force)
        summary = {
            "dataset": args.dataset,
            "seed": SEED,
            "seed_version": SEED_VERSION,
            "outcome": outcome,
            "images": len(images),
            "images_without_observation": len(images) - len(tables["lesion_observations"]),
            "generated": counts(tables),
            "tables": table_report(conn),
        }
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
