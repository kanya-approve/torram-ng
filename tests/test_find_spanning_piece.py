import hashlib
import tracemalloc

import pytest

import fixtures
from torram_ng import cli

COUNT = 200
SIZE = 16 * 1024
FILES_PER_PIECE = 16
PIECE = FILES_PER_PIECE * SIZE


@pytest.fixture
def search(tmp_path):
    """Search for the first piece of 200 files of one size, stored under the given folder and prefix."""
    paths = [(f"{i}.bin",) for i in range(COUNT)]
    _torrent, stream, contents = fixtures.make_torrent("t", [(path, SIZE) for path in paths], PIECE)

    def run(prefix="", wanted=stream[:PIECE]):
        fixtures.write_tree(tmp_path, {(prefix + name,): data for (name,), data in contents.items()})
        files = {SIZE: [str(tmp_path / (prefix + name)) for (name,) in paths]}
        torrent_files = [{"length": SIZE, "path": list(path)} for path in paths]
        return cli.find_spanning_piece(hashlib.sha1(wanted).digest(), 0, PIECE, files, torrent_files)

    return run, stream[:PIECE]


def test_matching_names_are_tried_before_reading_other_files(search, monkeypatch):
    run, piece = search
    reads = []
    read_chunk = cli.read_chunk
    monkeypatch.setattr(cli, "read_chunk", lambda *args: reads.append(args) or read_chunk(*args))
    assert run() == piece
    assert len(reads) == FILES_PER_PIECE


def test_a_failed_search_does_not_keep_every_file_in_memory(search):
    run, _piece = search
    tracemalloc.start()
    try:
        assert run(prefix="renamed-", wanted=b"not in any file") is None
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5 * PIECE
