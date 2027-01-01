"""The Markdown of this folder has no course-process words or task ids, except the allowlisted lines, each with a
reason (tools/check_doc_words.py, tools/doc_words_allow.csv)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_doc_words", ROOT / "tools/check_doc_words.py")
words = importlib.util.module_from_spec(spec)
spec.loader.exec_module(words)


def test_docs_have_no_hits_outside_the_allowlist():
    assert words.hits(ROOT, words.allowlist()) == []


def test_every_allowlist_entry_has_a_reason_and_is_used():
    allow = words.allowlist()
    assert allow
    lines = [
        (md.relative_to(ROOT).as_posix(), line)
        for md in ROOT.rglob("*.md")
        if not md.relative_to(ROOT).as_posix().startswith((".venv/", "node_modules/"))
        for line in md.read_text(encoding="utf-8").splitlines()
    ]
    for file, rx, reason in allow:
        assert reason.strip()
        assert any(file in (rel, "*") and rx.search(line) for rel, line in lines), (file, rx.pattern)


def test_a_process_word_and_a_task_id_are_found(tmp_path):
    (tmp_path / "a.md").write_text("Approved by the owner.\nSee P2-BAT-02.\nAn upgrade and a gradient.\n")
    found = words.hits(tmp_path, [])
    assert len(found) == 2
    assert re.search(r"a\.md:1: 'owner'", found[0]) and re.search(r"a\.md:2: 'P2-BAT-02'", found[1])


def test_the_allowlist_admits_only_its_file(tmp_path):
    (tmp_path / "b.md").write_text("the schema owner\n")
    allow = [("docs/other.md", re.compile("schema owner"), "a database role")]
    assert len(words.hits(tmp_path, allow)) == 1
    allow = [("b.md", re.compile("schema owner"), "a database role")]
    assert words.hits(tmp_path, allow) == []
