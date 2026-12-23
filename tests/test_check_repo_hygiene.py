"""scripts/check_repo_hygiene.py, diagram folder rule: allowed files, size limit, private data, embedded rasters and
external URLs. Each test writes files into a temporary repository root; one test checks the committed diagrams."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_repo_hygiene", ROOT / "scripts" / "check_repo_hygiene.py")
hygiene = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hygiene)

HOME = str(Path("/", "home", "someone"))
SVG = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">{}</svg>'


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A fake repository root; the machine's own names are replaced by fixed ones."""
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    monkeypatch.setattr(hygiene.Path, "home", classmethod(lambda cls: Path("/", "home", "someuser")))
    monkeypatch.setattr(hygiene.socket, "gethostname", lambda: "somehost-laptop")

    def write(rel: str, text: str = "", size: int | None = None) -> str:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if size is None else "x" * size, encoding="utf-8")
        return rel

    return write


def test_clean_files_pass(repo):
    files = [
        repo("docs/diagrams/a.svg", SVG.format('<image href="data:image/svg+xml;base64,PHN2Zz4="/>')),
        repo("docs/diagrams/a.excalidraw", '{"type": "excalidraw", "source": "https://excalidraw.com"}'),
        repo("docs/diagrams/b.html", "<!doctype html><html><body>" + SVG.format("") + "</body></html>"),
        repo("docs/diagrams/README.md", "Edit on https://excalidraw.com and export SVG."),
    ]
    assert [p for f in files for p in hygiene.diagram_problems(f)] == []


@pytest.mark.parametrize("name", ["a.png", "a.pdf", "notes.md", "a.json"])
def test_only_diagram_files_allowed(repo, name):
    problems = hygiene.diagram_problems(repo(f"docs/diagrams/{name}", "x"))
    assert len(problems) == 1 and "only .excalidraw, .html, .svg" in problems[0]


def test_size_limit(repo):
    assert hygiene.diagram_problems(repo("docs/diagrams/ok.svg", size=hygiene.DIAGRAM_MAX_BYTES)) == []
    problems = hygiene.diagram_problems(repo("docs/diagrams/big.svg", size=hygiene.DIAGRAM_MAX_BYTES + 1))
    assert problems == ["docs/diagrams/big.svg: 1024 KiB is larger than the 1024 KiB diagram limit"]


@pytest.mark.parametrize(
    ("text", "what"),
    [
        (HOME + "/project/x", "absolute home path"),
        ("/Users/someone/x", "absolute home path"),
        ("a.person" + "@" + "example.org", "e-mail address"),  # reserved domain, split so greps stay quiet
        ("ghp_" + "a1B2" * 9, "access token"),
        ("AKIA" + "ABCDEFGHIJ123456", "access token"),
        ("AIza" + "x" * 35, "access token"),
        ("ya29." + "a" * 30, "access token"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.sig", "access token"),
        ("-----BEGIN RSA PRIVATE KEY-----", "private key"),
        ("built on somehost-laptop", "local user, host or folder name"),
        ("by SomeUser", "local user, host or folder name"),
    ],
)
@pytest.mark.parametrize("suffix", [".excalidraw", ".svg", ".html"])
def test_private_data_fails(repo, text, what, suffix):
    problems = hygiene.diagram_problems(repo(f"docs/diagrams/a{suffix}", f"<text>{text}</text>"))
    assert any(p.endswith(what) for p in problems), problems


def test_token_pattern_ignores_base64_data(repo):
    data = "data:font/woff2;base64,QUJD" + "AIza" + "x" * 35 + "AKIA" + "ABCDEFGHIJ123456"
    assert hygiene.diagram_problems(repo("docs/diagrams/a.svg", SVG.format(f"<style>src: url({data})</style>"))) == []


@pytest.mark.parametrize("kind", ["png", "jpeg", "jpg", "gif", "webp", "PNG"])
@pytest.mark.parametrize("suffix", [".excalidraw", ".svg", ".html"])
def test_embedded_raster_fails(repo, kind, suffix):
    problems = hygiene.diagram_problems(repo(f"docs/diagrams/a{suffix}", f'"dataURL": "data:image/{kind};base64,AAAA"'))
    assert any("embedded raster image" in p for p in problems), problems


@pytest.mark.parametrize("suffix", [".svg", ".html"])
@pytest.mark.parametrize("url", ["https://cdn.example.org/lib.js", "http://example.org/font.woff2"])
def test_external_url_fails_in_svg_and_html(repo, suffix, url):
    problems = hygiene.diagram_problems(repo(f"docs/diagrams/a{suffix}", SVG.format(f'<image href="{url}"/>')))
    assert problems == [f"docs/diagrams/a{suffix}: external URL {url} (the page must work offline)"]


def test_namespace_urls_allowed(repo):
    text = SVG.format('<foreignObject><div xmlns="http://www.w3.org/1999/xhtml"></div></foreignObject>')
    assert hygiene.diagram_problems(repo("docs/diagrams/a.svg", text)) == []


def test_rule_applies_only_to_diagram_folders(repo, monkeypatch):
    repo("docs/diagrams/a.svg", SVG.format(f"<text>{HOME}</text>"))
    repo("docs/other.svg", SVG.format(f"<text>{HOME}</text>"))
    monkeypatch.setattr(hygiene, "git_files", lambda untracked: ["docs/diagrams/a.svg", "docs/other.svg"])
    monkeypatch.setattr("sys.argv", ["check_repo_hygiene.py"])
    assert hygiene.main() == 1
    assert hygiene.diagram_problems("docs/diagrams/a.svg") == ["docs/diagrams/a.svg: absolute home path"]


def test_user_name_only_for_personal_home(monkeypatch):
    monkeypatch.setattr(hygiene.socket, "gethostname", lambda: "localhost")
    monkeypatch.setattr(hygiene.Path, "home", classmethod(lambda cls: Path("/var/jenkins_home")))
    assert "jenkins_home" not in hygiene.local_names()
    monkeypatch.setattr(hygiene.Path, "home", classmethod(lambda cls: Path("/", "home", "someuser")))
    assert "someuser" in hygiene.local_names()
    assert "localhost" not in hygiene.local_names()


def test_committed_diagrams_pass():
    folder = ROOT / "docs" / "diagrams"
    files = sorted(str(p.relative_to(ROOT)) for p in folder.iterdir()) if folder.is_dir() else []
    assert [p for f in files for p in hygiene.diagram_problems(f)] == []
