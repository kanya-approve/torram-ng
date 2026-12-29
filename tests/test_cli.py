"""End-to-end tests through the real command line entry point.

Every subprocess call carries a timeout: the tool has a known input loop that can
spin forever (issue #10), and a hanging test suite is worse than a failing one.
"""

import filecmp
import os
import re
import subprocess
import sys

import pytest

import fixtures
from torram_ng import __version__

TIMEOUT = 60


def run(*argv, answers=""):
    return subprocess.run(
        [sys.executable, "-m", "torram_ng.cli", *argv],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        input=answers,
    )


@pytest.fixture
def complete_source(tmp_path, torrent_a):
    """A pristine, byte-for-byte complete copy of every file in torrent A."""
    torrent, _stream, contents = torrent_a
    (tmp_path / "test.torrent").write_bytes(torrent)
    fixtures.write_tree(tmp_path / "src", contents)
    return tmp_path


def test_version():
    result = run("--version")
    assert result.returncode == 0
    assert result.stdout.strip() == __version__


def test_help_lists_the_positional_arguments():
    result = run("--help")
    assert result.returncode == 0
    assert "torrentFile" in result.stdout
    assert "root" in result.stdout


def test_missing_arguments_exits_nonzero():
    result = run()
    assert result.returncode != 0


def _recover(base):
    return run(
        str(base / "test.torrent"),
        str(base / "src"),
        "-o",
        str(base / "out"),
        "-ss",
        "--minsize",
        "0",
    )


def test_recovery_from_complete_source_succeeds(complete_source):
    result = _recover(complete_source)
    assert result.returncode == 0, result.stderr


def test_recovered_files_are_byte_identical(complete_source):
    _recover(complete_source)
    out = complete_source / "out" / "gauntlet"

    for relative in ("a.bin", os.path.join("subdir", "b.bin"), "unicode-café-日本語.bin"):
        produced = out / relative
        assert produced.exists(), relative
        assert filecmp.cmp(str(complete_source / "src" / relative), str(produced), shallow=False), relative


def test_unicode_path_round_trips_through_recovery(complete_source):
    _recover(complete_source)
    assert (complete_source / "out" / "gauntlet" / "unicode-café-日本語.bin").exists()


def test_choosing_a_displayed_number_copies_that_candidate(tmp_path, torrent_b):
    torrent, _stream, contents = torrent_b
    (tmp_path / "test.torrent").write_bytes(torrent)
    good = contents[("aligned.bin",)]
    src = tmp_path / "src"
    src.mkdir()
    (src / "good.bin").write_bytes(good)
    (src / "bad.bin").write_bytes(b"\0" * len(good))
    os.link(str(src / "bad.bin"), str(src / "bad-link.bin"))

    def choose(answer):
        return run(str(tmp_path / "test.torrent"), str(src), "-o", str(tmp_path / "out"), answers=answer + "\n")

    shown = re.findall(r"^ (\d+) (.+) \[\d+ of \d+\]", choose("S").stdout, re.MULTILINE)
    assert len(shown) == 2

    for number, path in shown:
        result = choose(number)
        assert result.returncode == 0, result.stderr
        assert filecmp.cmp(path, str(tmp_path / "out" / "aligned.bin"), shallow=False), number


def test_sub_piece_file_is_recovered(complete_source):
    _recover(complete_source)
    source, produced = (complete_source / d / "tiny.txt" for d in ("src", "out/gauntlet"))
    assert produced.read_bytes() == source.read_bytes()


def test_complete_source_verifies_every_piece(complete_source):
    result = _recover(complete_source)
    rates = re.findall(r"\[(\d+) of (\d+)\]", result.stdout)
    assert len(rates) == 4
    assert all(good == total for good, total in rates), rates


def test_many_small_files_of_one_size_are_told_apart(tmp_path):
    """With a damaged second copy, trying every combination would take 40**20 hashes."""
    paths = [(f"{i}.txt",) for i in range(20)]
    torrent, _stream, contents = fixtures.make_torrent("small", [(path, 10) for path in paths], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    fixtures.write_tree(tmp_path / "src" / "good", contents)
    fixtures.write_tree(tmp_path / "src" / "damaged", contents, {path: [(i % 10, 1)] for i, path in enumerate(paths)})

    _recover(tmp_path)

    for path in paths:
        assert (tmp_path / "out" / "small").joinpath(*path).read_bytes() == contents[path]


@pytest.mark.xfail(
    strict=True,
    reason="zero-length files are excluded by the `> minsize` test -- issue #11",
)
def test_zero_length_file_is_created(complete_source):
    _recover(complete_source)
    assert (complete_source / "out" / "gauntlet" / "empty.dat").exists()
