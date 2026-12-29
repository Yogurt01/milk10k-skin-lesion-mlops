"""The snapshot unpack (spark/jobs/unpack_snapshot.py) on small zips: stored and deflated members, restart, damage."""

from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "spark" / "jobs" / "unpack_snapshot.py"
sys.path.insert(0, str(SCRIPT.parent))
import unpack_snapshot  # noqa: E402


def make_zip(path: Path, images: int = 12, size: int = 3000) -> dict[str, bytes]:
    rng = random.Random(7)
    content = {}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(zipfile.ZipInfo("pkg/"), b"")
        for n in range(images):
            name = f"pkg/ISIC_{n:07d}.{'jpg' if n % 3 else 'png'}"
            data = rng.randbytes(size) if n % 2 else bytes(size)  # random (stored) and compressible (deflated)
            method = zipfile.ZIP_STORED if n % 2 else zipfile.ZIP_DEFLATED
            archive.writestr(name, data, compress_type=method)
            content[name] = data
        archive.writestr("pkg/LICENSE.txt", b"CC-BY-NC", compress_type=zipfile.ZIP_DEFLATED)
        content["pkg/LICENSE.txt"] = b"CC-BY-NC"
    return content


def corrupt(path: Path, member: str) -> None:
    """Flip one byte inside the member's data (after its local header)."""
    info = zipfile.ZipFile(path).getinfo(member)
    with path.open("r+b") as handle:
        handle.seek(info.header_offset + 26)
        name_len, extra_len = int.from_bytes(handle.read(2), "little"), int.from_bytes(handle.read(2), "little")
        spot = info.header_offset + 30 + name_len + extra_len + info.compress_size // 2
        handle.seek(spot)
        byte = handle.read(1)
        handle.seek(spot)
        handle.write(bytes([byte[0] ^ 0xFF]))


def run(tmp_path: Path, *extra: str) -> int:
    return unpack_snapshot.main(
        [
            "--zip",
            str(tmp_path / "a.zip"),
            "--out",
            str(tmp_path / "raw"),
            "--state",
            str(tmp_path / "state"),
            "--batch-size",
            "5",
            "--workers",
            "3",
            *extra,
        ]
    )


def summary(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "state" / "summary.json").read_text())


def test_every_member_is_written_checked_and_listed(tmp_path):
    content = make_zip(tmp_path / "a.zip")
    assert run(tmp_path) == 0
    for name, data in content.items():
        folder = "files" if name.endswith(".txt") else "images"
        assert (tmp_path / "raw" / folder / Path(name).name).read_bytes() == data
    result = summary(tmp_path)
    assert result["check"] == "passed"
    assert result["central_directory"]["members"] == 13 and result["central_directory"]["directories_left_out"] == 1
    assert result["image_objects"] == {"count": 12, "bytes": 12 * 3000, "not_in_the_index": [], "missing": []}
    rows = [
        json.loads(line)
        for p in sorted((tmp_path / "state" / "members").glob("*.jsonl"))
        for line in p.read_text().splitlines()
    ]
    assert len(rows) == 13 and {r["content_type"] for r in rows} == {"image/jpeg", "image/png", "text/plain"}


def test_a_restart_skips_marked_batches_and_rechecks_existing_outputs(tmp_path, capsys):
    make_zip(tmp_path / "a.zip")
    assert run(tmp_path) == 0
    (tmp_path / "state" / "members" / "batch-00001.jsonl").unlink()  # as if the run had died inside batch 1
    capsys.readouterr()
    assert run(tmp_path) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"')]
    assert {"batches": 3, "already_done": 2, "workers": 3} in lines
    redone = [line for line in lines if "batch" in line and "checked_existing" in line]
    assert [(r["batch"], r["checked_existing"]) for r in redone] == [(1, 5)]


def test_a_damaged_member_is_not_kept_and_its_batch_is_not_marked(tmp_path):
    make_zip(tmp_path / "a.zip")
    corrupt(tmp_path / "a.zip", "pkg/ISIC_0000005.jpg")  # a stored member, in batch 1
    assert run(tmp_path) == 1
    assert not (tmp_path / "raw" / "images" / "ISIC_0000005.jpg").exists()
    failed = (tmp_path / "state" / "failed" / "batch-00001.jsonl").read_text()
    assert "ISIC_0000005.jpg" in failed and "CRC-32" in failed
    assert not (tmp_path / "state" / "members" / "batch-00001.jsonl").exists()
    assert (tmp_path / "state" / "members" / "batch-00000.jsonl").exists()
    assert run(tmp_path, "--check") == 1 and summary(tmp_path)["check"] == "FAILED"


def test_a_damaged_deflated_member_fails_too(tmp_path):
    make_zip(tmp_path / "a.zip")
    corrupt(tmp_path / "a.zip", "pkg/ISIC_0000004.jpg")
    assert run(tmp_path) == 1
    assert "ISIC_0000004.jpg" in (tmp_path / "state" / "failed" / "batch-00000.jsonl").read_text()


def test_another_batch_size_is_refused_on_the_same_state(tmp_path):
    make_zip(tmp_path / "a.zip")
    assert run(tmp_path) == 0
    assert (
        unpack_snapshot.main(
            [
                "--zip",
                str(tmp_path / "a.zip"),
                "--out",
                str(tmp_path / "raw"),
                "--state",
                str(tmp_path / "state"),
                "--batch-size",
                "4",
            ]
        )
        == 2
    )


def test_names_that_collide_are_refused(tmp_path):
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as archive:
        archive.writestr("x/ISIC_1.jpg", b"1")
        archive.writestr("y/ISIC_1.jpg", b"2")
    assert run(tmp_path) == 2


def test_sigterm_stops_without_marking_the_batch_then_a_restart_finishes(tmp_path):
    make_zip(tmp_path / "a.zip", images=400, size=200_000)
    command = [
        sys.executable,
        str(SCRIPT),
        "--zip",
        str(tmp_path / "a.zip"),
        "--out",
        str(tmp_path / "raw"),
        "--state",
        str(tmp_path / "state"),
        "--batch-size",
        "20",
        "--workers",
        "1",
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    for line in process.stdout:
        if line.startswith('{"batch": 2,'):
            os.kill(process.pid, signal.SIGTERM)
            break
    process.stdout.read()
    assert process.wait(timeout=60) == 3
    marked = len(list((tmp_path / "state" / "members").glob("*.jsonl")))
    assert 3 <= marked < 20
    started = time.monotonic()
    assert subprocess.run(command, capture_output=True, timeout=120).returncode == 0
    assert time.monotonic() - started < 120
    assert summary(tmp_path)["markers"]["members_checked"] == 401


@pytest.mark.parametrize("missing", ["zip"])
def test_a_missing_zip_is_a_usage_error(tmp_path, missing):
    assert run(tmp_path) == 2


def test_members_larger_than_one_read_come_out_whole(tmp_path, monkeypatch):
    """The first read carries the local header and the start of the data; the rest follows in further reads."""
    monkeypatch.setattr(unpack_snapshot, "CHUNK", 1000)
    monkeypatch.setattr(unpack_snapshot, "HEADER_SLACK", 7)  # shorter than the name: the first read holds no data
    content = make_zip(tmp_path / "a.zip", images=6, size=4321)
    assert run(tmp_path) == 0
    for name, data in content.items():
        folder = "files" if name.endswith(".txt") else "images"
        assert (tmp_path / "raw" / folder / Path(name).name).read_bytes() == data
    monkeypatch.setattr(unpack_snapshot, "HEADER_SLACK", 1024)
    corrupt(tmp_path / "a.zip", "pkg/ISIC_0000001.jpg")  # stored, 4,321 bytes: five reads
    for path in (tmp_path / "raw", tmp_path / "state"):
        subprocess.run(["rm", "-rf", str(path)], check=True)
    assert run(tmp_path) == 1


def test_check_names_an_object_that_is_not_in_the_index(tmp_path):
    make_zip(tmp_path / "a.zip")
    assert run(tmp_path) == 0
    (tmp_path / "raw" / "images" / "stray.jpg").write_bytes(b"x")
    assert run(tmp_path, "--check") == 1
    assert summary(tmp_path)["image_objects"]["not_in_the_index"] == ["stray.jpg"]


def test_watchdog_exits_4_when_nothing_progresses(tmp_path):
    """A read that never returns (session 3: a FUSE request) ends the run with exit 4 instead of a silent hang."""
    make_zip(tmp_path / "a.zip", images=4)
    hang = (
        "import sys, time; sys.path.insert(0, sys.argv[1]); import unpack_snapshot as u\n"
        "u.member_chunks = lambda fd, member: iter([time.sleep(3600)])\n"
        "sys.exit(u.main(sys.argv[2:]))\n"
    )
    command = [
        sys.executable,
        "-c",
        hang,
        str(SCRIPT.parent),
        "--zip",
        str(tmp_path / "a.zip"),
        "--out",
        str(tmp_path / "raw"),
        "--state",
        str(tmp_path / "state"),
        "--stall-seconds",
        "1",
    ]
    started = time.monotonic()
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert result.returncode == 4
    assert '"watchdog": "no progress"' in result.stdout
    assert time.monotonic() - started < 30
    assert not list((tmp_path / "state" / "members").glob("batch-*.jsonl"))


def test_gcs_sizes_reads_every_page_and_skips_the_folder_placeholder():
    import io
    import urllib.parse

    pages = {
        None: {
            "items": [{"name": "raw/x/images/", "size": "0"}, {"name": "raw/x/images/a.jpg", "size": "5"}],
            "nextPageToken": "p2",
        },
        "p2": {"items": [{"name": "raw/x/images/b.jpg", "size": "7"}]},
    }
    seen = []

    def opener(request, timeout):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        assert query["prefix"] == ["raw/x/images/"]
        assert request.headers["Authorization"] == "Bearer t"
        token = query.get("pageToken", [None])[0]
        seen.append(token)
        return io.BytesIO(json.dumps(pages[token]).encode())

    assert unpack_snapshot.gcs_sizes("gs://lake/raw/x", token=lambda: "t", opener=opener) == {"a.jpg": 5, "b.jpg": 7}
    assert seen == [None, "p2"]
