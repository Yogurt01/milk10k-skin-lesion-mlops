"""The Markdown of a data card (pure Python, no Spark): used by gold_sources.py and tools/render_data_cards.py.

A card is the dict that gold_sources.card() returns, optionally with `notes` (reference/card_notes.csv) and
`dhash_sample` (the hand-labelled near-duplicate sample) added by the renderer.
"""

from __future__ import annotations

import csv
from pathlib import Path

NOTES = Path(__file__).resolve().parents[2] / "reference" / "card_notes.csv"
IMAGE_NOTES = Path("/opt/dataplatform/reference/card_notes.csv")
CATALOGS = {
    "lake": "Catalog `lake` on the laptop: all 581,002 metadata rows; image statistics only for the images on this "
    "machine (the sample objects and the MILK10k folder), and `has_image_stats` false for the others by design. "
    "Duplicate pairs are counted on these images only; the full-set near-duplicate candidates below were computed "
    "offline from the hashes table; the cards of the full set come from the GKE run.",
    "lakegcs": "Catalog `lakegcs`: the full set on GKE. sha256 and dHash cover every image "
    "(`source_image_hashes`), and the duplicate pairs are the full set's, dHash within 1 bit. Image statistics "
    "exist for all 581,002 images (64 of 64 chunks, over two sessions).",
}


def notes(path: Path | None = None) -> dict[str, list[str]]:
    """dataset -> its notes (reference/card_notes.csv; the image's copy when the job runs in the image)."""
    path = path or (IMAGE_NOTES if IMAGE_NOTES.is_file() else NOTES)
    found: dict[str, list[str]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            found.setdefault(row["dataset"], []).append(row["note"])
    return found


def markdown(c: dict) -> str:
    def num(value) -> str:
        return f"{value:,}" if isinstance(value, int) and not isinstance(value, bool) else str(value)

    def table(title: str, values: dict, unit: str = "Images") -> str:
        if not values:
            return f"**{title}:** none\n"
        rows = "\n".join(f"| {k} | {num(v)} |" for k, v in values.items())
        return f"**{title}**\n\n| Value | {unit} |\n|---|---:|\n{rows}\n"

    b = c["bronze"]
    lines = [
        f"# Data card: {c['dataset']}",
        "",
        "Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. "
        f"Terms: [{c['terms'].split('#')[1]}](../sources.md#{c['terms'].split('#')[1]}). "
        f"Taxonomy map version {c['map_version']}. {CATALOGS.get(c.get('catalog'), '')}".rstrip(),
        "",
        "| Count | Value |",
        "|---|---:|",
        f"| images listed by the source | {c['listed_images']:,} |",
        f"| images whose primary source this is | {c['primary_images']:,} |",
        f"| lesions, patients (primary images) | {c['lesions']:,}, {c['patients']:,} |",
        f"| published count | {num(c['published']['images'] or 'none')} |",
        f"| bronze rows minus published | {num(b.get('rows_minus_published', 'n/a'))} |",
        f"| list rows not in the snapshot | {num(b.get('list_rows_not_in_snapshot', 'n/a'))} |",
        f"| list attribution differs from the snapshot | {num(b.get('attribution_differs_from_list', 'n/a'))} |",
        f"| list licence differs from the snapshot | {num(b.get('licence_differs_from_list', 'n/a'))} |",
        f"| images with statistics | {c['images_with_statistics']:,} |",
        "",
        table("Licence", c["licence"]),
        table("Modality", c["modality"]),
        table("Label level (3 class, 1 benign/malignant only, 0 none)", c["label_level"]),
        table("Shared class (label level 3)", c["shared_class"]),
        table("Fitzpatrick skin type", c["fitzpatrick_skin_type"]),
        table("Missing values", c["missing"]),
        table("Also listed by", c["also_listed_by"]),
        table("Duplicate pairs (level, sources)", c["duplicates"], "Pairs"),
        table("Lesions shared with other sources", c["shared_lesions"], "Lesions"),
        table("Clinical-dermoscopic pairs", c["pairs"], "Pairs"),
    ]
    sample = c.get("dhash_sample")
    if sample:
        k = sample["max_distance"]
        scope = "from two different sources" if sample.get("cross_source") else "over all sources"
        drawn = (
            f"{sample['pairs']} random dHash pairs at most {k} bit{'s' * (k != 1)} apart, {scope} "
            f"(seed {sample['seed']})"
        )
        if not sample.get("label"):
            text = drawn + ", were drawn to be labelled by eye without the lesion ids: not labelled yet."
        else:
            text = (
                f"{sample['pairs']}-pair sample, labelled blind by the author (label); label_final after an "
                f"AI-assisted review. The pairs are {drawn}. Strict precision counts the pairs showing the same image, "
                "lenient precision the same image or the same lesion, both over the pairs not marked unsure."
            )
            for column in ("label", "label_final"):
                s = sample.get(column)
                if not s:
                    continue
                n, lenient = s["labelled"], s["same_image"] + s["same_lesion"]
                text += (
                    f" {column}: strict {s['same_image']} of {n} ({s['same_image'] / n:.0%}), lenient {lenient} of "
                    f"{n} ({lenient / n:.0%}), {s['unsure']} unsure"
                )
                if "key_checked" in s:
                    text += f"; {s['key_agree']} of {s['key_checked']} agree with the lesion ids of the key"
                text += "."
            first = sample["label"]
            if "key_same_lesion" in first:
                text += f" The key puts {first['key_same_lesion']} of the {sample['pairs']} pairs on a shared lesion."
                text += (
                    " The key compares lesion ids: matching ids confirm a shared lesion, but ids are not always linked"
                    ' across collections, so a "different" in the key does not prove that two images show different'
                    " lesions."
                )
            text += (
                f" Cross-source candidates within {k} bit{'s' * (k != 1)} are for review, not for automatic removal."
            )
        lines += ["**Near-duplicate candidates checked by hand**", "", text, ""]
    offline = c.get("offline_dedup")
    if offline:
        limits = sorted({0, 1, offline["max_distance"]})
        head = " | ".join(f"distance {k}" if k == 0 else f"at most {k} bit{'s' * (k > 1)}" for k in limits)
        rows = [
            f"| {other}{' (within the source)' * (other == c['dataset'])} | "
            + " | ".join(f"{v[f'd<={k}']:,}" for k in limits)
            + " |"
            for other, v in offline["by_source"].items()
        ]
        lines += [
            f"**Near-duplicate candidates on the full set ({offline['note']})**",
            "",
            "Pairs of images of one modality whose 64-bit dHash differ by at most the given bits, over all 581,002 "
            "images, with no bucket skipped; candidates to review, not confirmed duplicates.",
            "",
            *(
                [f"| Other source | {head} |", "|---|" + "---:|" * len(limits), *rows]
                if rows
                else ["No pair within the distance."]
            ),
            "",
        ]
    if c.get("notes"):
        lines += ["**Notes**", "", *[f"- {note}" for note in c["notes"]], ""]
    return "\n".join(lines).rstrip() + "\n"
