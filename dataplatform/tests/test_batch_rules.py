"""Unit tests of the batch stage's pure parts: diagnosis map, cleaning, dedup choice, event time, reconciliation,
and the synthetic clinic seed. No Spark, no database (the seed's psycopg import is inside its database functions).
"""

from __future__ import annotations

import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "spark" / "jobs"), str(ROOT / "clinic")]

import batch_rules as rules  # noqa: E402
import seed  # noqa: E402

MAP = ROOT / "reference" / "diagnosis_map.csv"

# (diagnosis_1, diagnosis_2, diagnosis_3) -> images in the ISIC 2018 Task 3 sample (saved query 02, bronze)
SAMPLE = {
    ("Benign", "Benign melanocytic proliferations", "Nevus"): 6705,
    ("Malignant", "Malignant melanocytic proliferations (Melanoma)", "Melanoma, NOS"): 1113,
    ("Benign", "Benign epidermal proliferations", "Pigmented benign keratosis"): 1099,
    ("Malignant", "Malignant adnexal epithelial proliferations - Follicular", "Basal cell carcinoma"): 514,
    ("Malignant", "Malignant epidermal proliferations", "Squamous cell carcinoma, NOS"): 197,
    ("Benign", "Benign soft tissue proliferations - Vascular", None): 142,
    ("Indeterminate", "Indeterminate epidermal proliferations", "Solar or actinic keratosis"): 130,
    ("Benign", "Benign soft tissue proliferations - Fibro-histiocytic", "Dermatofibroma"): 115,
}
# published HAM10000 class sizes (Tschandl et al. 2018, Sci Data 5:180161)
HAM10000 = {"nv": 6705, "mel": 1113, "bkl": 1099, "bcc": 514, "akiec": 327, "vasc": 142, "df": 115}


def test_diagnosis_map_covers_the_sample_and_reproduces_ham10000_counts():
    mapping = {row.key: row for row in rules.load_diagnosis_map(MAP)}
    assert set(SAMPLE) <= set(mapping)
    ham = Counter()
    for key, n in SAMPLE.items():
        ham[mapping[key].diagnosis_ham7] += n
    assert dict(ham) == HAM10000


def test_squamous_cell_carcinoma_nos_maps_to_akiec_with_a_rationale():
    row = {r.key: r for r in rules.load_diagnosis_map(MAP)}[
        ("Malignant", "Malignant epidermal proliferations", "Squamous cell carcinoma, NOS")
    ]
    assert (row.diagnosis_ham7, row.diagnosis_milk11) == ("akiec", "AKIEC")
    assert "Bowen" in row.rationale


def test_every_map_row_has_one_version_and_a_rationale():
    rows = rules.load_diagnosis_map(MAP)
    assert {r.map_version for r in rows} == {1}
    assert all(r.rationale for r in rows)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("1,Benign,x,y,nv,NV,\n", "rationale is empty"),
        ("1,Benign,x,y,zz,NV,why\n", "unknown class code"),
        ("1,Maybe,x,y,nv,NV,why\n", "unknown diagnosis_1"),
        ("1,Benign,x,y,nv,NV,why\n1,Benign,x,y,df,DF,why\n", "duplicate"),
        ("1,Benign,x,y,nv,NV,why\n2,Benign,x,z,df,DF,why\n", "one map_version"),
    ],
)
def test_diagnosis_map_validation(tmp_path, content, message):
    path = tmp_path / "map.csv"
    path.write_text(",".join(rules.MAP_COLUMNS) + "\n" + content)
    with pytest.raises(ValueError, match=message):
        rules.load_diagnosis_map(path)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Head and neck", "head_neck"),
        ("Lower extremity", "lower_extremity"),
        ("Anogenital region", "anogenital_region"),
        ("Trunk", "trunk"),
        ("", None),
        (None, None),
    ],
)
def test_site_general(value, expected):
    assert rules.site_general(value) == expected


def test_clean_sex():
    assert rules.clean_sex(" Male ") == "male"
    assert rules.clean_sex("") is None
    with pytest.raises(ValueError):
        rules.clean_sex("unknown")


def test_dedup_keeps_the_lowest_isic_id():
    assert rules.keep_and_drop(["ISIC_0029861", "ISIC_0024366"]) == ("ISIC_0024366", ["ISIC_0029861"])


def test_combined_event_timestamp_is_the_newest_part():
    release = datetime(2018, 8, 14, tzinfo=UTC)
    visit = datetime(2016, 3, 1, tzinfo=UTC)
    update = datetime(2026, 12, 20, tzinfo=UTC)
    assert rules.combined_event_timestamp(release, visit) == release
    assert rules.combined_event_timestamp(release, update) == update
    assert rules.combined_event_timestamp(release, None) == release
    with pytest.raises(ValueError):
        rules.combined_event_timestamp(None)


def reconciled_counts(**changes):
    counts = {
        "bronze_metadata_rows": 10015,
        "bronze_image_rows": 10015,
        "dup_sha256_rows_dropped": 2,
        "silver_images": 10013,
        "image_clinical_rows": 10013,
        "matched": 9810,
        "images_without_observation": 203,
        "clinic_observations": 9812,
        "observations_on_dropped_duplicates": 2,
        "orphan_observations": 0,
        "lesion_id_mismatches": 0,
    }
    return {**counts, **changes}


def test_reconcile_accepts_the_sample_counts():
    assert rules.reconcile(reconciled_counts()) == []


def test_reconcile_names_each_broken_rule():
    assert rules.reconcile(reconciled_counts(matched=9809)) == [
        "silver images = matched + without observation",
        "clinic observations = matched + on dropped duplicates + orphans",
    ]
    assert "orphan observations = 0" in rules.reconcile(
        reconciled_counts(orphan_observations=1, clinic_observations=9813)
    )


# ------------------------------------------------------------------------------------------------ clinic seed
def fixture_images(lesions: int = 300) -> list[seed.Image]:
    images = []
    number = 24306
    for i in range(lesions):
        for _ in range(1 + i % 3):
            images.append(
                seed.Image(
                    isic_id=f"ISIC_{number:07d}",
                    lesion_id=f"IL_{1000000 + i:07d}",
                    sex=("female", "male", None)[i % 3],
                    age_approx=(None if i % 11 == 0 else 20 + 5 * (i % 12)),
                    body_site="Trunk",
                )
            )
            number += 1
    return images


def test_seed_is_deterministic_and_depends_on_the_seed():
    images = fixture_images()
    assert seed.generate(images, 2026) == seed.generate(images, 2026)
    assert seed.generate(images, 2026) != seed.generate(images, 2027)


def test_seed_keys_and_invariants():
    images = fixture_images()
    tables = seed.generate(images)
    assert {row[0] for row in tables["lesions"]} == {image.lesion_id for image in images}
    observed = [row[3] for row in tables["lesion_observations"]]
    assert len(observed) == len(set(observed))  # one observation per image at most
    assert set(observed) <= {image.isic_id for image in images}
    assert 0 < len(images) - len(observed) < 0.06 * len(images)  # about 2 % without observation
    visits = {row[0]: row for row in tables["visits"]}
    assert all(row[2] <= seed.LAST_VISIT for row in visits.values())
    # an observation belongs to a visit of the lesion's patient, and observation time >= visit time
    patient_of_lesion = {row[0]: row[1] for row in tables["lesions"]}
    for obs in tables["lesion_observations"]:
        visit = visits[obs[1]]
        assert visit[1] == patient_of_lesion[obs[2]]
        assert obs[8] >= visit[2]


def test_seed_patients_never_contradict_the_isic_demographics():
    images = fixture_images()
    tables = seed.generate(images)
    sex_of_lesion = {}
    for image in sorted(images, key=lambda i: i.isic_id):
        sex_of_lesion.setdefault(image.lesion_id, image.sex)
    patients = {row[0]: row for row in tables["patients"]}
    for lesion_id, patient_id, *_ in tables["lesions"]:
        assert patients[patient_id][1] == sex_of_lesion[lesion_id]
