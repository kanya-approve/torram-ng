"""Recover torrents made by other clients, from their real content.

See ``tests/data/README.md`` for provenance.
"""

import pathlib
import shutil

import pytest

from test_cli import run

CONTENT = pathlib.Path(__file__).parent / "data" / "with-content"


def recover(tmp_path, torrent):
    result = run(str(CONTENT / torrent), str(tmp_path / "src"), "-o", str(tmp_path / "out"), "-ss", "--minsize", "0")
    assert result.returncode == 0, result.stderr


def files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("torrent", "content"),
    [
        ("btorrent/film-v1.torrent", "btorrent/whole/film"),
        ("webtorrent/numbers.torrent", "webtorrent/numbers"),
        ("rain/sample_torrent.torrent", "rain/sample_torrent"),
    ],
)
@pytest.mark.xfail(strict=True, reason="files with no piece of their own are skipped -- issue #3")
def test_complete_content_is_recovered(tmp_path, torrent, content):
    source = tmp_path / "src" / pathlib.Path(content).name
    shutil.copytree(str(CONTENT / content), str(source))
    if content == "rain/sample_torrent":
        # 10 MiB of zeros, so generated rather than committed.
        (source / "data" / "zero.bin").write_bytes(bytes(10 * 1024 * 1024))

    recover(tmp_path, torrent)

    wanted, got = files(source), files(tmp_path / "out" / source.name)
    assert [name for name in wanted if got.get(name) != wanted[name]] == []


def test_the_best_of_two_damaged_copies_is_used(tmp_path):
    """``spoiled`` has a corrupt piece in a.bin and ``part`` has no b.bin."""
    for copy in ("spoiled", "part"):
        shutil.copytree(str(CONTENT / "btorrent" / copy), str(tmp_path / "src" / copy))

    recover(tmp_path, "btorrent/film-v1.torrent")

    wanted, got = files(CONTENT / "btorrent" / "whole" / "film"), files(tmp_path / "out" / "film")
    for name in ("a.bin", "b.bin"):
        assert got.get(name) == wanted[name], name
