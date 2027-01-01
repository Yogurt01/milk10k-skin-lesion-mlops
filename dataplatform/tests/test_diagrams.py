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
    assert sources == svgs == {"overview", "batch-path", "stream-path", "gke-deployment", "multi-source-path"}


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


def dashed_edges(name: str) -> set[tuple[str, str]]:
    text = (DIAGRAMS / f"{name}.mmd").read_text()
    return set(re.findall(r"^\s*(\w+)\s*-\.->(?:\|[^|]*\|)?\s*(\w+)", text, re.M))


def test_dashed_lines_follow_one_rule_per_diagram():
    assert dashed_edges("overview") == {("api", "kafka"), ("flink", "grafana"), ("feast", "mlflow")}  # extensions
    assert dashed_edges("batch-path") == set() and dashed_edges("gke-deployment") == set()
    stream = dashed_edges("stream-path")
    assert stream and all("reg" in edge for edge in stream)  # schema registry only
    assert "dashed line: optional extension" in (DIAGRAMS / "overview.mmd").read_text()
    assert "dashed line: schema registry" in (DIAGRAMS / "stream-path.mmd").read_text()


def test_font_has_a_generic_fallback_in_the_rendered_svg():
    for src in DIAGRAMS.glob("*.mmd"):
        assert '"fontFamily": "Nunito, sans-serif"' in src.read_text().splitlines()[0], src.name
        assert "font-family:Nunito,sans-serif" in src.with_suffix(".svg").read_text(), src.name
