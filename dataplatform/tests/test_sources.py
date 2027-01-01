"""Multi-source rules on the host: the registry, the taxonomy map, modality, dHash bands, the collection-list
fetcher, the MILK10k folder check, and the Feast views against the shared gold DDL (no Spark, no network)."""

from __future__ import annotations

import csv
import itertools
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "spark" / "jobs"))
sys.path.insert(0, str(ROOT / "ingest"))
sys.path.insert(0, str(ROOT / "tools"))

import check_milk10k  # noqa: E402
import fetch_collections  # noqa: E402
import isic_api  # noqa: E402
import source_gold_ddl  # noqa: E402
from sources import common, registry, taxonomy  # noqa: E402

ISIC_IMAGE_TYPES = ["dermoscopic", "clinical: close-up", "clinical: overview", "TBP tile: close-up",
                    "TBP tile: overview", "RCM: tile", "RCM: mosaic", "RCM: macroscopic", None, ""]  # fmt: skip


def test_the_registry_follows_its_rules_and_runs_only_isic_sources_with_status_use():
    sources = registry.load()
    assert registry.problems(sources) == []
    runnable = [s.dataset for s in registry.runnable(sources)]
    assert runnable == ["ham10000", "milk10k", "bcn20000", "pad_ufes_20", "isic2024", "isic_other"]
    status = {s.dataset: s.status for s in sources}
    assert status["derm7pt"] == "excluded" and status["ddi"] == "excluded"
    assert status["ph2"] == status["fitzpatrick17k"] == status["scin"] == "backlog"


def test_an_adapter_refuses_a_source_whose_terms_do_not_allow_it():
    sources = registry.load()
    for name in ("derm7pt", "ph2", "ddi"):
        with pytest.raises(SystemExit, match="not read"):
            registry.require(sources, name)
    assert registry.require(sources, "milk10k").collection_ids == (425, 424)


def test_registry_problems_catch_a_runnable_external_source_and_a_shared_collection(tmp_path):
    rows = list(csv.DictReader((ROOT / "reference" / "sources.csv").open()))
    for row in rows:
        if row["dataset"] == "ph2":
            row["status"], row["adapter_version"] = "use", "1"
        if row["dataset"] == "bcn20000":
            row["collection_ids"] = "212"
    path = tmp_path / "sources.csv"
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    found = registry.problems(registry.load(path))
    assert any("ph2: no external adapter" in p for p in found)
    assert any("a collection id belongs to two sources" in p for p in found)
    with pytest.raises(SystemExit):
        registry.runnable(registry.load(path))


def test_every_term_link_names_a_section_of_the_sources_doc():
    text = (ROOT / "docs" / "sources.md").read_text()
    headings = {line[3:].strip().lower().replace(" ", "-") for line in text.splitlines() if line.startswith("## ")}
    for source in registry.load():
        assert source.terms.split("#")[1] in headings, source.dataset


def test_the_taxonomy_map_is_valid_and_versioned():
    rows = taxonomy.load()
    assert rows and {r["map_version"] for r in rows} == {"2"}
    assert taxonomy.problems(rows) == []
    assert {r["shared_class"] for r in rows if r["shared_class"]} <= set(taxonomy.CLASSES)


def test_the_v1_map_keeps_its_class_for_ham10000_in_v2():
    v1 = list(csv.DictReader((ROOT / "reference" / "diagnosis_map.csv").open()))
    rows = taxonomy.load()
    for row in v1:
        got = taxonomy.lookup(rows, "ham10000", row["diagnosis_1"], row["diagnosis_2"], row["diagnosis_3"])
        assert got is not None and got["shared_class"] == row["diagnosis_milk11"], row


def test_vascular_without_a_third_level_follows_each_source():
    rows = taxonomy.load()
    path = ("Benign", "Benign soft tissue proliferations - Vascular", "")
    assert taxonomy.lookup(rows, "ham10000", *path)["shared_class"] == "VASC"  # HAM10000 vasc
    assert taxonomy.lookup(rows, "milk10k", *path)["shared_class"] == "BEN_OTH"  # MILK10k's own labels


def test_a_dataset_row_overrides_the_generic_row():
    rows = taxonomy.load()
    path = ("Malignant", "Malignant epidermal proliferations", "Squamous cell carcinoma, NOS")
    assert taxonomy.lookup(rows, "ham10000", *path)["shared_class"] == "AKIEC"
    assert taxonomy.lookup(rows, "bcn20000", *path)["shared_class"] == "SCCKA"
    assert taxonomy.lookup(rows, "bcn20000", "Benign", "no such parent", "") is None


@pytest.mark.parametrize(
    "change, message",
    [
        ({"shared_class": "XYZ"}, "is not one of the 11"),
        ({"malignant": "true"}, "malignant must follow the class"),
        ({"label_level": "1"}, "label_level 3 exactly when a class is set"),
        ({"rationale": " "}, "no rationale"),
    ],
)
def test_map_problems_catch_a_broken_row(change, message):
    rows = taxonomy.load()
    nevus = next(r for r in rows if r["diagnosis_3"] == "Nevus")
    broken = [dict(r, **change) if r is nevus else r for r in rows]
    assert any(message in p for p in taxonomy.problems(broken))
    assert any("repeats" in p for p in taxonomy.problems(rows + [nevus]))


def test_a_benign_diagnosis_never_maps_to_a_malignant_class():
    for row in taxonomy.load():
        if row["diagnosis_1"] == "Benign":
            assert row["shared_class"] not in taxonomy.MALIGNANT, row


def test_modality_covers_every_isic_image_type():
    got = {t: common.modality(t) for t in ISIC_IMAGE_TYPES}
    assert got["dermoscopic"] == "dermoscopic" and got["clinical: overview"] == "clinical"
    assert got["TBP tile: close-up"] == "tbp_tile" and got["RCM: mosaic"] == "rcm"
    assert got[None] == got[""] == "unknown"
    assert set(got.values()) <= set(common.MODALITIES)


@pytest.mark.parametrize("count", [4, 8])
def test_banded_blocking_finds_every_pair_below_the_band_count(count):
    rng = random.Random(7)
    for _ in range(300):
        a = rng.getrandbits(64)
        bits = rng.sample(range(64), rng.randrange(count))
        b = a
        for bit in bits:
            b ^= 1 << bit
        ha, hb = f"{a:016x}", f"{b:016x}"
        assert common.hamming(ha, hb) == len(bits)
        assert set(common.bands(ha, count)) & set(common.bands(hb, count))


def test_hamming_counts_bits():
    assert common.hamming("0" * 16, "f" * 16) == 64
    assert common.hamming("00000000000000ff", "0000000000000000") == 8


def test_the_fetcher_reads_every_registry_collection_once_in_order():
    assert fetch_collections.collection_ids(fetch_collections.REGISTRY) == [212, 425, 424, 249, 406, 390]


def test_api_rows_follow_the_isic_cli_csv_layout(tmp_path):
    image = {
        "isic_id": "ISIC_0000001",
        "attribution": "MILK study team",
        "copyright_license": "CC-BY-NC",
        "metadata": {
            "acquisition": {"pixels_x": 600, "image_type": "dermoscopic"},
            "clinical": {"diagnosis_1": "Benign", "age_approx": None, "lesion_id": "IL_0000001"},
        },
    }
    target = tmp_path / "c.csv"
    isic_api.write_csv([isic_api.flatten(image)], target)
    header, row = list(csv.reader(target.open()))
    assert header == ["isic_id", "attribution", "copyright_license", "age_approx", "diagnosis_1", "image_type",
                      "lesion_id", "pixels_x"]  # fmt: skip
    assert row[3] == "" and row[0] == "ISIC_0000001"
    assert not list(tmp_path.glob("*.part*"))


def test_the_api_url_splits_by_licence():
    url = isic_api.search_url(390, "copyright_license:CC-BY")
    assert "collections=390" in url and "query=copyright_license%3ACC-BY" in url and "limit=100" in url


def test_the_milk10k_check_names_the_key_but_never_the_path(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("MILK10K_DATA_DIR=\n")
    assert check_milk10k.main(["x", str(env)]) == 2
    folder = tmp_path / "somewhere-private"
    env.write_text(f"MILK10K_DATA_DIR={folder}\n")
    assert check_milk10k.main(["x", str(env)]) == 2
    (folder / "train" / "derm").mkdir(parents=True)
    (folder / "train" / "clinical").mkdir(parents=True)
    assert check_milk10k.main(["x", str(env)]) == 2
    (folder / "train_metadata.csv").write_text("isic_id\n")
    assert check_milk10k.main(["x", str(env)]) == 0
    out = capsys.readouterr()
    assert "somewhere-private" not in out.out + out.err and "MILK10K_DATA_DIR" in out.err


def test_the_feast_views_read_only_columns_of_the_shared_gold_ddl():
    sys.path.insert(0, str(ROOT / "feature_repo"))
    pytest.importorskip("feast.feature_view")  # the job image has no Feast (its feast/ folder is no package)
    import source_views

    for view, table in ((source_views.source_image_features, "source_image_features"),
                        (source_views.lesion_pair_features, "lesion_pair_features")):  # fmt: skip
        columns = set(source_gold_ddl.column_names(table))
        assert {f.name for f in view.schema} <= columns, table
        assert view.batch_source.table == f"lake.gold.{table}"
    assert source_views.STATS == source_gold_ddl.STATS and source_views.PAIR_STATS == source_gold_ddl.PAIR_STATS


def test_gold_ddl_has_the_lake_convention_and_its_keys_first():
    for name in source_gold_ddl.COLUMNS:
        names = source_gold_ddl.column_names(name)
        assert names[0] == source_gold_ddl.KEYS[name][0]
        assert names[-3:] == ["event_timestamp", "record_hash", "ingested_at"]
        assert "NOT NULL" in source_gold_ddl.ddl("lake.gold", name)
    assert len(set(itertools.chain(*map(source_gold_ddl.column_names, source_gold_ddl.COLUMNS)))) > 30


def test_the_lists_copy_check_finds_a_changed_and_a_missing_file(tmp_path):
    import hashlib
    import json

    import check_collection_lists

    local, copy = tmp_path / "local", tmp_path / "copy"
    local.mkdir()
    copy.mkdir()
    files = {}
    for name, text in (("collection_1.csv", "isic_id\nISIC_0000001\n"), ("collection_2.csv", "isic_id\n")):
        (local / name).write_text(text)
        (copy / name).write_text(text)
        files[name] = {"bytes": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}
    meta = json.dumps({"files": files, "source": "test"})
    (local / "collections.meta.json").write_text(meta)
    (copy / "collections.meta.json").write_text(meta)
    assert check_collection_lists.check(copy, local)[0] == 0
    (copy / "collection_2.csv").write_text("isic_id\nISIC_0000009\n")
    code, lines = check_collection_lists.check(copy, local)
    assert code == 1 and "collection_2.csv: DIFFERENT" in lines
    (copy / "collection_1.csv").unlink()
    assert check_collection_lists.check(copy, local)[0] == 2
    assert not any(str(tmp_path) in line for line in lines)


def test_gke_cards_render_from_the_gold_log_with_notes_and_the_labelled_sample(tmp_path):
    import json

    import render_data_cards

    card = {
        "dataset": "ham10000", "catalog": "lakegcs", "terms": "docs/sources.md#isic-archive",
        "licence_expected": ["CC-BY-NC"], "published": {"images": 10015, "source": "x"}, "bronze": {},
        "listed_images": 11720, "primary_images": 11720, "lesions": 8838, "patients": 0,
        "licence": {"CC-BY-NC": 11720}, "modality": {"dermoscopic": 11719, "unknown": 1}, "label_level": {"3": 11720},
        "shared_class": {"NV": 7737}, "malignant": {}, "fitzpatrick_skin_type": {}, "missing": {"lesion_id": 0},
        "also_listed_by": {}, "duplicates": {"sha256 ham10000/ham10000": 2}, "shared_lesions": {}, "pairs": {},
        "images_with_statistics": 11720, "map_version": None,
    }  # fmt: skip
    log = tmp_path / "gold.log"
    log.write_text("26/12/30 INFO noise\nDATA_CARD " + json.dumps(card) + "\n{\n}\n")
    bronze = tmp_path / "bronze.json"
    bronze.write_text(json.dumps({"checks": {"sources": {"ham10000": {"rows_minus_published": 1705}}}}))
    silver = tmp_path / "silver.json"
    silver.write_text(json.dumps({"map_version": 2}))
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps({"drawn": 4, "seed": 30, "max_distance": 3}))
    labels = tmp_path / "labels.csv"
    labels.write_text("pair,label,label_final\n1,same_image,same_image\n2,Different,same_lesion\n3,same_lesion,unsure\n"
                      "4,unsure,different\n")  # fmt: skip
    key = tmp_path / "key.csv"
    key.write_text("pair,lesion_id_a,lesion_id_b,same_lesion\n1,IL_1,IL_1,True\n2,IL_2,IL_3,False\n"
                   "3,IL_4,IL_5,False\n4,IL_6,IL_7,False\n")  # fmt: skip
    out = tmp_path / "cards"
    args = ["--gold-log", str(log), "--bronze", str(bronze), "--silver", str(silver), "--sample", str(sample)]
    assert render_data_cards.main([*args, "--labels", str(labels), "--key", str(key), "--out", str(out)]) == 0
    text = (out / "ham10000.md").read_text()
    assert "| bronze rows minus published | 1,705 |" in text and "Taxonomy map version 2." in text
    assert "Catalog `lakegcs`: the full set on GKE" in text
    assert "labelled blind by the author (label); label_final after an AI-assisted review" in text
    # label: 3 labelled (1 unsure), 1 same image, 1 same lesion; the key agrees on pairs 1 and 2, not on 3
    assert "label: strict 1 of 3 (33%), lenient 2 of 3 (67%), 1 unsure; 2 of 3 agree with the lesion ids" in text
    assert "label_final: strict 1 of 3 (33%), lenient 2 of 3 (67%), 1 unsure; 2 of 3 agree" in text
    assert "The key puts 1 of the 4 pairs on a shared lesion." in text
    assert 'so a "different" in the key does not prove that two images show different lesions.' in text
    assert "are for review, not for automatic removal." in text
    bad = tmp_path / "bad.csv"
    bad.write_text("pair,label\n1,same\n")
    with pytest.raises(ValueError, match="unknown labels"):
        render_data_cards.main([*args, "--labels", str(bad), "--out", str(out)])
    assert "ISIC 2018 Task 3" in text  # the note of reference/card_notes.csv
    assert render_data_cards.main([*args, "--out", str(out)]) == 0
    assert "not labelled yet." in (out / "ham10000.md").read_text()
    assert render_data_cards.main(["--gold-log", str(tmp_path / "none.log"), "--bronze", str(bronze),
                                   "--out", str(out)]) == 2  # fmt: skip


def test_the_fetcher_keeps_other_lists_in_one_named_folder():
    with pytest.raises(SystemExit):
        fetch_collections.main(["--only", "67", "--subdir", "../elsewhere"])
