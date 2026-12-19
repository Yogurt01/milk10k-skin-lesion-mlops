"""Continuous writer of SYNTHETIC clinic events into clinic-db (stream stage; docs/stream-design.md, section 3).

NOT real patient data. Each step is one clinic visit of an existing (seeded) patient at the writer's event-time clock:
- a new visit (INSERT clinic.visits, visit_type 'follow_up');
- for each of the patient's lesions, a first examination of an image that has no observation yet (INSERT
  clinic.lesion_observations; only real images of the sample package, so isic_id stays NOT NULL and UNIQUE) or a
  re-examination of an existing observation (UPDATE: new visit, new values, observed_at = the visit time);
- or, for a share of the visits, a cancellation: the visit is inserted and then deleted (no examinations).

Event time: clock = anchor + step / rate (anchor = start time unless --anchor is given, so it follows the wall clock).
Out-of-order events are moved back by up to --disorder seconds (inside the watermark bound); --late-fraction of the
visits are moved back by --late-by minutes (behind the watermark, for the late-event path).

Deterministic: every choice comes from random.Random(--seed) over the database state read at start (keys in sorted
order); the same seed, anchor and starting state give the same steps. `plan_step` is a pure function of that state,
which the unit tests use without a database. A digest of all planned steps is printed at the end.

Usage (Flink image, through make):
    python writer.py --rate 1 [--seed 2026] [--max-steps N] [--anchor 2026-12-19T10:00:00Z] [--no-sleep]
Stopped with SIGTERM/SIGINT (make writer-stop): the current step finishes, then a summary is printed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import signal
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULTS = {
    "seed": 2026,
    "rate": 1.0,  # steps (visits) per second
    "disorder": 20.0,  # seconds: events moved back by up to this, inside the watermark bound
    "late_fraction": 0.02,  # share of visits moved behind the watermark
    "late_by": 10.0,  # minutes
    "cancel_fraction": 0.05,  # share of visits inserted, then deleted
    "reexam_share": 0.7,  # per lesion with observations: chance it is re-examined at the visit
}


@dataclass
class State:
    """What the planner needs from the database (all lists sorted, so the plan never depends on query order)."""

    patients: list[str]
    lesions_of: dict[str, list[str]]  # patient_id -> lesion ids
    observations_of: dict[str, list[int]]  # lesion_id -> observation ids
    diameter: dict[int, float]  # observation_id -> current diameter_mm
    unobserved: dict[str, list[str]]  # lesion_id -> isic ids of the sample without an observation


@dataclass
class Exam:
    kind: str  # "insert" (first examination of an image) or "update" (re-examination)
    lesion_id: str
    isic_id: str | None
    observation_id: int | None
    diameter_mm: float
    itch: bool
    bleeding: bool
    changed_recently: bool
    seconds_after_visit: int  # examinations follow the visit within seconds, inside the watermark bound


@dataclass
class Step:
    number: int
    patient_id: str
    visit_at: datetime
    late: bool
    cancelled: bool
    exams: list[Exam] = field(default_factory=list)


def clock(anchor: datetime, step: int, rate: float) -> datetime:
    return anchor + timedelta(seconds=step / rate)


def plan_step(state: State, rng: random.Random, number: int, now: datetime, cfg: dict) -> Step:
    """Decide one step and update `state` as the database will be after it (pure apart from rng and state)."""
    patient_id = rng.choice(state.patients)
    visit_at = now - timedelta(seconds=rng.uniform(0, cfg["disorder"]))
    late = rng.random() < cfg["late_fraction"]
    if late:
        visit_at -= timedelta(minutes=cfg["late_by"])
    visit_at = visit_at.replace(microsecond=(visit_at.microsecond // 1000) * 1000)  # millisecond event times
    cancelled = rng.random() < cfg["cancel_fraction"]
    step = Step(number, patient_id, visit_at, late, cancelled)
    if cancelled:
        return step
    for lesion_id in state.lesions_of.get(patient_id, []):
        itch, bleeding, changed = rng.random() < 0.08, rng.random() < 0.03, rng.random() < 0.12
        seconds = rng.randint(0, 15)
        pool = state.unobserved.get(lesion_id)
        if pool:
            isic_id = pool.pop(0)
            diameter = round(min(40.0, max(2.0, rng.lognormvariate(1.79, 0.45))), 1)
            step.exams.append(Exam("insert", lesion_id, isic_id, None, diameter, itch, bleeding, changed, seconds))
        elif state.observations_of.get(lesion_id) and rng.random() < cfg["reexam_share"]:
            observation_id = rng.choice(state.observations_of[lesion_id])
            diameter = round(min(40.0, max(2.0, state.diameter[observation_id] * rng.uniform(0.97, 1.06))), 1)
            state.diameter[observation_id] = diameter
            step.exams.append(
                Exam("update", lesion_id, None, observation_id, diameter, itch, bleeding, changed, seconds)
            )
    return step


def step_digest(digest, step: Step) -> None:
    digest.update(json.dumps(asdict(step), default=str, sort_keys=True).encode())


# ----------------------------------------------------------------------------------------------- database part
def connect():
    import psycopg  # in the Flink image

    missing = [name for name in ("CLINIC_DB_USER", "CLINIC_DB_PASSWORD") if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"set {' and '.join(missing)} in dataplatform/.env")
    return psycopg.connect(
        host=os.environ.get("CLINIC_DB_HOST", "clinic-db"),
        port=int(os.environ.get("CLINIC_DB_INTERNAL_PORT", "5432")),
        dbname="clinic",
        user=os.environ["CLINIC_DB_USER"],
        password=os.environ["CLINIC_DB_PASSWORD"],
        application_name="clinic-writer",
        autocommit=True,  # each `conn.transaction()` below is then a real transaction: one commit per step
    )


def load_state(conn, package: Path) -> State:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from seed import load_images  # same reader of the sample package as the seed

    with conn.cursor() as cur:
        cur.execute("SELECT patient_id FROM clinic.patients ORDER BY patient_id")
        patients = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT lesion_id, patient_id FROM clinic.lesions ORDER BY lesion_id")
        lesions_of: dict[str, list[str]] = {}
        for lesion_id, patient_id in cur.fetchall():
            lesions_of.setdefault(patient_id, []).append(lesion_id)
        cur.execute(
            "SELECT observation_id, lesion_id, diameter_mm::float8, isic_id FROM clinic.lesion_observations"
            " ORDER BY observation_id"
        )
        observations_of: dict[str, list[int]] = {}
        diameter: dict[int, float] = {}
        observed: set[str] = set()
        for observation_id, lesion_id, diameter_mm, isic_id in cur.fetchall():
            observations_of.setdefault(lesion_id, []).append(observation_id)
            diameter[observation_id] = diameter_mm
            observed.add(isic_id)
    known_lesions = {lesion for lesions in lesions_of.values() for lesion in lesions}
    unobserved: dict[str, list[str]] = {}
    for image in load_images(package):  # sorted by isic_id
        if image.isic_id not in observed and image.lesion_id in known_lesions:
            unobserved.setdefault(image.lesion_id, []).append(image.isic_id)
    return State(patients, lesions_of, observations_of, diameter, unobserved)


def execute(conn, step: Step) -> None:
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "INSERT INTO clinic.visits (patient_id, visit_at, visit_type)"
            " VALUES (%s, %s, 'follow_up') RETURNING visit_id",
            (step.patient_id, step.visit_at),
        )
        visit_id = cur.fetchone()[0]
        for exam in step.exams:
            observed_at = step.visit_at + timedelta(seconds=exam.seconds_after_visit)
            values = (visit_id, exam.diameter_mm, exam.itch, exam.bleeding, exam.changed_recently, observed_at)
            if exam.kind == "insert":
                cur.execute(
                    "INSERT INTO clinic.lesion_observations (visit_id, diameter_mm, itch, bleeding, changed_recently,"
                    " observed_at, lesion_id, isic_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (*values, exam.lesion_id, exam.isic_id),
                )
            else:
                cur.execute(
                    "UPDATE clinic.lesion_observations SET visit_id = %s, diameter_mm = %s, itch = %s, bleeding = %s,"
                    " changed_recently = %s, observed_at = %s WHERE observation_id = %s",
                    (*values, exam.observation_id),
                )
    if step.cancelled:  # a separate transaction: the insert and the delete are two change events
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("DELETE FROM clinic.visits WHERE visit_id = %s", (visit_id,))


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--rate", type=float, default=DEFAULTS["rate"], help="visits per second")
    parser.add_argument("--seed", type=int, default=DEFAULTS["seed"])
    parser.add_argument("--max-steps", type=int, default=0, help="stop after N steps (0: run until stopped)")
    parser.add_argument("--anchor", type=parse_time, default=None, help="event-time start (default: now)")
    parser.add_argument("--no-sleep", action="store_true", help="do not pace steps to the wall clock")
    parser.add_argument("--disorder", type=float, default=DEFAULTS["disorder"], help="seconds")
    parser.add_argument("--late-fraction", type=float, default=DEFAULTS["late_fraction"])
    parser.add_argument("--late-by", type=float, default=DEFAULTS["late_by"], help="minutes")
    parser.add_argument("--cancel-fraction", type=float, default=DEFAULTS["cancel_fraction"])
    parser.add_argument("--dataset", default="isic2018_task3_train")
    parser.add_argument("--source-root", type=Path, default=Path("/source"))
    args = parser.parse_args()
    if args.rate <= 0:
        parser.error("--rate must be positive")
    cfg = dict(
        DEFAULTS,
        disorder=args.disorder,
        late_fraction=args.late_fraction,
        late_by=args.late_by,
        cancel_fraction=args.cancel_fraction,
    )

    stop = False

    def request_stop(signum, frame):  # noqa: ARG001
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    rng = random.Random(args.seed)
    totals: Counter = Counter()
    digest = hashlib.sha256()
    with connect() as conn:
        state = load_state(conn, args.source_root / args.dataset)
        anchor = args.anchor or datetime.now(UTC).replace(microsecond=0)
        start = time.monotonic()
        pool = sum(len(v) for v in state.unobserved.values())
        print(
            f"writer: seed {args.seed}, rate {args.rate}/s, anchor {anchor.isoformat()},"
            f" {len(state.patients)} patients,"
            f" {pool} images without observation",
            flush=True,
        )
        number = 0
        while not stop and (args.max_steps == 0 or number < args.max_steps):
            if not args.no_sleep:
                delay = start + number / args.rate - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                if stop:
                    break
            step = plan_step(state, rng, number, clock(anchor, number, args.rate), cfg)
            execute(conn, step)
            step_digest(digest, step)
            totals["visits"] += 1
            totals["cancelled"] += step.cancelled
            totals["late"] += step.late
            totals["first_exams"] += sum(e.kind == "insert" for e in step.exams)
            totals["reexams"] += sum(e.kind == "update" for e in step.exams)
            number += 1
            if number % 100 == 0:
                print(f"writer: {number} steps " + json.dumps(dict(totals), sort_keys=True), flush=True)
    elapsed = time.monotonic() - start
    print(
        f"writer: stopped after {number} steps in {elapsed:.1f} s ({number / elapsed if elapsed else 0:.2f}/s) "
        + json.dumps(dict(totals), sort_keys=True)
        + f" plan sha256 {digest.hexdigest()[:16]}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
