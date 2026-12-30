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
        return cli.find_spanning_piece(hashlib.sha1(wanted).digest(), 0, PIECE, files, torrent_files, b"", PIECE)

    return run, stream[:PIECE]


def test_matching_names_are_tried_before_reading_other_files(search, monkeypatch):
    run, piece = search
    reads = []
    read_chunk = cli.read_chunk
    monkeypatch.setattr(cli, "read_chunk", lambda *args: reads.append(args) or read_chunk(*args))
    assert run() == piece
    assert len(reads) == 2 * FILES_PER_PIECE


def test_a_failed_search_does_not_keep_every_file_in_memory(search):
    run, _piece = search
    tracemalloc.start()
    try:
        assert run(prefix="renamed-", wanted=b"not in any file") is None
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5 * PIECE


def test_a_file_is_recognised_by_the_pieces_only_it_contains(tmp_path):
    """200 files have 40,000 pairs, more than are tried."""
    piece_length = 64
    size = 2 * piece_length + 16
    paths = [(f"{i:03}.bin",) for i in range(200)]
    _torrent, stream, contents = fixtures.make_torrent("t", [(path, size) for path in paths], piece_length)
    renamed = {(f"{199 - i:03}.renamed",): contents[path] for i, path in enumerate(paths)}
    fixtures.write_tree(tmp_path, renamed)
    pieces = b"".join(hashlib.sha1(stream[i : i + piece_length]).digest() for i in range(0, len(stream), piece_length))
    files = {size: [str(tmp_path / name) for (name,) in sorted(renamed)]}
    torrent_files = [{"length": size, "path": list(path)} for path in paths]
    index = size // piece_length
    offset = index * piece_length
    wanted = stream[offset : offset + piece_length]

    found = cli.find_spanning_piece(
        hashlib.sha1(wanted).digest(), offset, piece_length, files, torrent_files, pieces, piece_length
    )
    assert found == wanted


def test_a_copy_damaged_everywhere_else_can_complete_a_piece(tmp_path):
    piece_length = 1024
    size = 2 * piece_length + 512
    _torrent, stream, contents = fixtures.make_torrent("t", [(("a",), size), (("b",), size)], piece_length)
    a = contents[("a",)]
    copies = {
        "good-start": a[: 2 * piece_length] + bytes(512),
        "good-end": bytes(2 * piece_length) + a[2 * piece_length :],
        "renamed-b": contents[("b",)],
    }
    fixtures.write_tree(tmp_path, {(name,): data for name, data in copies.items()})
    pieces = b"".join(hashlib.sha1(stream[i : i + piece_length]).digest() for i in range(0, len(stream), piece_length))
    files = {size: [str(tmp_path / name) for name in copies]}
    torrent_files = [{"length": size, "path": ["a"]}, {"length": size, "path": ["b"]}]

    found = cli.find_spanning_piece(
        pieces[40:60], 2 * piece_length, piece_length, files, torrent_files, pieces, piece_length
    )
    assert found == stream[2 * piece_length : 3 * piece_length]
