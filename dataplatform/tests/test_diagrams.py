"""Diagrams: every Mermaid source has its rendered SVG, every SVG is embedded in a doc, the labels are SVG text (no
HTML in foreignObject), and make diagrams uses a Mermaid CLI image pinned by digest with no network."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIAGRAMS = ROOT / "docs/diagrams"


def test_every_source_has_an_svg_and_every_svg_a_source():
    sources = {p.stem for p in DIAGRAMS.glob("*.mmd")}
    svgs = {p.stem for p in DIAGRAMS.glob("*.svg")}
    assert sources == svgs == {"overview", "batch-path", "stream-path", "gke-deployment"}


def test_every_svg_is_embedded_in_a_doc():
    docs = [ROOT / "README.md", *(ROOT / "docs").glob("*.md")]
    text = "\n".join(p.read_text() for p in docs)
    for svg in DIAGRAMS.glob("*.svg"):
        assert re.search(rf"!\[[^\]]+\]\((?:docs/)?diagrams/{svg.name}\)", text), svg.name


def test_labels_are_svg_text():
    for svg in DIAGRAMS.glob("*.svg"):
        assert "foreignObject" not in svg.read_text(), svg.name
    for source in DIAGRAMS.glob("*.mmd"):
        assert '"htmlLabels": false' in source.read_text().splitlines()[0], source.name


def test_mermaid_cli_is_pinned_and_offline():
    makefile = (ROOT / "Makefile").read_text()
    assert re.search(r"^MERMAID_IMAGE := minlag/mermaid-cli:[0-9.]+@sha256:[0-9a-f]{64}$", makefile, re.M)
    recipe = makefile.split("\ndiagrams:", 1)[1].split("\n\n", 1)[0]
    assert "--network none" in recipe and "$(MERMAID_IMAGE)" in recipe
