"""Merging partial copies through the real command line entry point."""

import subprocess
import sys

import pytest

import fixtures

PIECE = 1024
FILES = [(("a.bin",), 10 * PIECE + 300), (("b.bin",), 8 * PIECE)]
FIRST_PIECE = {("a.bin",): 0, ("b.bin",): PIECE - 300}


def holes(missing):
    return {
        path: [(start, PIECE) for i in range(7) if missing(i) for start in [FIRST_PIECE[path] + i * PIECE]]
        for path, _length in FILES
    }


@pytest.mark.parametrize("path", [path for path, _length in FILES], ids="/".join)
def test_merging_complementary_partials_restores_the_file(tmp_path, path):
    torrent, _stream, contents = fixtures.make_torrent("merge", FILES, PIECE)
    (tmp_path / "test.torrent").write_bytes(torrent)
    out = tmp_path / "search" / "out"
    fixtures.write_tree(out / "merge", contents, holes(lambda i: i % 2 == 1))
    fixtures.write_tree(tmp_path / "search" / "other", contents, holes(lambda i: i % 4 == 0))

    options = ["-o", str(out), "-ss", "--minsize", "0"]
    result = subprocess.run(
        [sys.executable, "-m", "torram_ng.cli", str(tmp_path / "test.torrent"), str(tmp_path / "search"), *options],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )

    assert result.returncode == 0, result.stderr
    assert (out / "merge").joinpath(*path).read_bytes() == contents[path]
