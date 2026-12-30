"""How much torram writes, and which files it touches."""

import builtins
import os

import pytest

import fixtures
from torram_ng import cli

PIECE = 1024
PATH = ("a.bin",)


@pytest.fixture
def recover(tmp_path, monkeypatch):
    torrent, _stream, contents = fixtures.make_torrent("t", [(PATH, 8 * PIECE)], PIECE)
    (tmp_path / "test.torrent").write_bytes(torrent)
    writes = []

    def spying_open(name, mode="r", *args, **kwargs):
        f = builtins.open(name, mode, *args, **kwargs)
        if mode == "r+b":
            write = f.write
            f = _Spy(f, lambda data: (writes.append(len(data)), write(data))[1])
        return f

    monkeypatch.setattr(cli, "open", spying_open, raising=False)

    def setup(**bad_pieces):
        for name, bad in bad_pieces.items():
            root = tmp_path / "out" / "t" if name == "destination" else tmp_path / "src" / name
            fixtures.write_tree(root, contents, {PATH: [(i * PIECE, PIECE) for i in bad]})
        return contents[PATH]

    def start():
        cli.main([str(tmp_path / "test.torrent"), str(tmp_path), "-o", str(tmp_path / "out"), "-ss", "--minsize", "0"])
        return writes

    return setup, start, tmp_path / "out" / "t" / "a.bin"


class _Spy:
    def __init__(self, f, write):
        self._f, self.write = f, write

    def __getattr__(self, name):
        return getattr(self._f, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._f.close()


@pytest.mark.parametrize(
    ("copies", "pieces_written"),
    [
        ({"destination": [2], "x": []}, 1),
        ({"destination": [2, 5], "x": [0, 5], "y": [0, 2]}, 2),
        ({"x": [2], "y": [5, 6]}, 1),
        ({"x": []}, 0),
    ],
    ids=["one-good-copy", "merge", "merge-without-destination", "nothing-to-fix"],
)
def test_only_missing_pieces_are_written(recover, copies, pieces_written):
    setup, start, destination = recover
    content = setup(**copies)
    assert start() == [PIECE] * pieces_written
    assert destination.read_bytes() == content


def test_a_hardlinked_destination_stays_hardlinked(recover, tmp_path):
    setup, start, destination = recover
    content = setup(destination=[2, 5], x=[0, 5], y=[0, 2])
    os.link(str(destination), str(tmp_path / "library.bin"))
    start()
    assert (tmp_path / "library.bin").read_bytes() == content
    assert os.path.samefile(str(destination), str(tmp_path / "library.bin"))


def test_a_file_whose_name_starts_like_the_destination_is_untouched(recover):
    setup, start, destination = recover
    content = setup(destination=[2, 5], x=[0, 5], y=[0, 2])
    backup = destination.with_name("a.bin.bak")
    backup.write_bytes(b"\1" * 8 * PIECE)
    start()
    assert backup.read_bytes() == b"\1" * 8 * PIECE
    assert destination.read_bytes() == content


def test_a_merged_destination_is_cut_to_length(recover):
    setup, start, destination = recover
    content = setup(destination=[2, 5], x=[0, 5], y=[0, 2])
    with destination.open("ab") as f:
        f.write(b"extra")
    start()
    assert destination.read_bytes() == content


def test_a_piece_with_no_good_copy_keeps_the_destinations_bytes(recover):
    setup, start, destination = recover
    content = setup(destination=[2, 5], x=[0, 5, 7], y=[0, 2, 7])
    with destination.open("r+b") as f:
        f.seek(7 * PIECE)
        f.write(b"\1" * PIECE)
    start()
    assert destination.read_bytes() == content[: 7 * PIECE] + b"\1" * PIECE


@pytest.mark.parametrize("copies", [{}, {"destination": [2]}, {"destination": [2], "x": []}])
def test_a_good_backup_next_to_the_destination_is_used(recover, copies):
    setup, start, destination = recover
    content = setup(**copies)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.with_name("a.bin.bak").write_bytes(content)
    start()
    assert destination.read_bytes() == content
