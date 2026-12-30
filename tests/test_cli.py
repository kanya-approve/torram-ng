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
    (src / "mostly-good.bin").write_bytes(b"\0" + good[1:])
    (src / "bad.bin").write_bytes(b"\0" * len(good))
    os.link(str(src / "bad.bin"), str(src / "bad-link.bin"))
    destination = tmp_path / "aligned.bin"
    destination.write_bytes(b"\1" * len(good))

    def choose(answer):
        return run(str(tmp_path / "test.torrent"), str(tmp_path), "-o", str(tmp_path), answers=answer + "\n")

    listing = choose("S").stdout
    assert f" * {destination} [" in listing
    shown = re.findall(r"^ (\d+) (.+) \[\d+ of \d+\]", listing, re.MULTILINE)
    assert len(shown) == 2

    for number, path in shown:
        result = choose(number)
        assert result.returncode == 0, result.stderr
        assert filecmp.cmp(path, str(destination), shallow=False), number


def test_sub_piece_file_is_recovered(complete_source):
    _recover(complete_source)
    source, produced = (complete_source / d / "tiny.txt" for d in ("src", "out/gauntlet"))
    assert produced.read_bytes() == source.read_bytes()


def test_complete_source_verifies_every_piece(complete_source):
    result = _recover(complete_source)
    rates = re.findall(r"\[(\d+) of (\d+)\]", result.stdout)
    assert len(rates) == 4
    assert all(good == total for good, total in rates), rates


def _small_files(tmp_path, count, size=10, piece_length=1024):
    paths = [(f"{i}.txt",) for i in range(count)]
    torrent, _stream, contents = fixtures.make_torrent("small", [(path, size) for path in paths], piece_length)
    (tmp_path / "test.torrent").write_bytes(torrent)
    return paths, contents


def _assert_recovered(tmp_path, contents):
    for path, content in contents.items():
        assert (tmp_path / "out" / "small").joinpath(*path).read_bytes() == content, path


def test_many_small_files_of_one_size_are_told_apart(tmp_path):
    """With a damaged second copy, trying every combination would take 40**20 hashes."""
    paths, contents = _small_files(tmp_path, 20)
    fixtures.write_tree(tmp_path / "src" / "good", contents)
    fixtures.write_tree(tmp_path / "src" / "damaged", contents, {path: [(i % 10, 1)] for i, path in enumerate(paths)})
    _recover(tmp_path)
    _assert_recovered(tmp_path, contents)


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("t", ("..", "..", "escaped.bin")),
        ("t", ("../../escaped.bin",)),
        ("t", ("{root}/escaped.bin",)),
        ("../escaped", ("a.bin",)),
        ("../escaped.bin", None),
    ],
    ids=["parent-components", "slash-in-component", "absolute", "parent-in-name", "single-file-name"],
)
def test_hostile_paths_cannot_write_outside_the_output_directory(tmp_path, name, path):
    if path is not None:
        path = tuple(part.format(root=tmp_path) for part in path)
    torrent, stream, _contents = fixtures.make_torrent(name, [(path, 4096)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "data.bin").write_bytes(stream)
    out = tmp_path / "out"
    (out / "t").mkdir(parents=True)

    def outside():
        return {p for p in tmp_path.rglob("*") if out not in p.parents}

    before = outside()
    result = run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), "-o", str(out), "-ss", "--minsize", "0")

    assert outside() == before
    assert result.returncode == 0, result.stderr
    assert "Skipping unsafe path" in result.stdout


def test_a_harmless_slash_in_a_file_name_is_recovered(tmp_path):
    torrent, stream, _contents = fixtures.make_torrent("t", [(("AC/DC.mp3",), 4096)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "data.bin").write_bytes(stream)
    out = tmp_path / "out"

    run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), "-o", str(out), "-ss", "--minsize", "0")

    assert (out / "t" / "AC" / "DC.mp3").read_bytes() == stream


def test_renamed_files_sharing_a_piece_are_recovered(tmp_path):
    _paths, contents = _small_files(tmp_path, 3)
    fixtures.write_tree(tmp_path / "src", {("renamed-" + path[0],): data for path, data in contents.items()})
    _recover(tmp_path)
    _assert_recovered(tmp_path, contents)


def test_a_piece_is_mixed_from_two_damaged_copies(tmp_path):
    paths, contents = _small_files(tmp_path, 14)
    fixtures.write_tree(tmp_path / "src" / "a", contents, {path: [(0, 10)] for path in paths[::2]})
    fixtures.write_tree(tmp_path / "src" / "b", contents, {path: [(0, 10)] for path in paths[1::2]})
    _recover(tmp_path)
    _assert_recovered(tmp_path, contents)


def test_an_unrecoverable_shared_piece_is_searched_once(tmp_path):
    """Searching again for each of the 100 files runs past the timeout."""
    paths, contents = _small_files(tmp_path, 100, 10000, 1024 * 1024)
    fixtures.write_tree(tmp_path / "src", contents, {paths[0]: [(0, 10)]})
    assert _recover(tmp_path).returncode == 0


def test_a_file_with_extra_data_is_replaced(tmp_path):
    paths, contents = _small_files(tmp_path, 2)
    fixtures.write_tree(tmp_path / "src", contents)
    fixtures.write_tree(tmp_path / "out" / "small", {paths[1]: contents[paths[1]] + b"extra"})
    _recover(tmp_path)
    _assert_recovered(tmp_path, contents)


def test_a_candidate_found_later_can_complete_a_shared_piece(tmp_path):
    a, b = ("a.bin",), ("b.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 1500), (b, 2000)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    fixtures.write_tree(tmp_path / "src", contents, {b: [(0, 100)]})
    fixtures.write_tree(tmp_path / "out" / "small", {b: contents[b][:600]})
    _recover(tmp_path)
    assert (tmp_path / "out" / "small" / "b.bin").read_bytes() == contents[b]


def test_small_files_are_created_in_the_current_directory_by_default(tmp_path, monkeypatch):
    _paths, contents = _small_files(tmp_path, 2)
    fixtures.write_tree(tmp_path / "src", contents)
    (tmp_path / "out").mkdir()
    monkeypatch.chdir(tmp_path / "out")
    result = run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), "-ss")
    assert result.returncode == 0, result.stderr
    _assert_recovered(tmp_path, contents)


def test_a_broken_symlink_does_not_stop_recovery(tmp_path):
    _paths, contents = _small_files(tmp_path, 2)
    fixtures.write_tree(tmp_path / "src", contents)
    os.symlink("x" * 10, str(tmp_path / "src" / "broken"))
    result = _recover(tmp_path)
    assert result.returncode == 0, result.stderr
    _assert_recovered(tmp_path, contents)


def test_a_perfect_file_with_the_right_name_is_the_only_one_checked(tmp_path):
    paths, contents = _small_files(tmp_path, 5, 2048)
    fixtures.write_tree(tmp_path / "src", contents)
    result = _recover(tmp_path)
    checked = re.findall(r"^ \d+ (.+) \[\d of 2\]", result.stdout, re.MULTILINE)
    assert checked == [str(tmp_path / "src" / name) for (name,) in paths]
    _assert_recovered(tmp_path, contents)


def test_other_files_are_checked_when_the_right_name_is_damaged(tmp_path):
    paths, contents = _small_files(tmp_path, 5, 2048)
    fixtures.write_tree(tmp_path / "src", contents, {paths[0]: [(0, 10)]})
    fixtures.write_tree(tmp_path / "src", {("renamed.txt",): contents[paths[0]]})
    _recover(tmp_path)
    _assert_recovered(tmp_path, contents)


def test_a_perfect_destination_is_kept_without_checking_other_files(tmp_path):
    _paths, contents = _small_files(tmp_path, 5, 2048)
    fixtures.write_tree(tmp_path / "src", contents)
    fixtures.write_tree(tmp_path / "src" / "out" / "small", contents)
    result = run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), "-o", str(tmp_path / "src" / "out"), "-ss")
    assert result.stdout.count("[2 of 2]") == 5
    assert result.stdout.count("Skipping...") == 5


def test_a_finished_file_is_not_copied_again_with_a_file_extension(tmp_path):
    _paths, contents = _small_files(tmp_path, 2, 2048)
    fixtures.write_tree(tmp_path / "src", contents)
    fixtures.write_tree(tmp_path / "out" / "small", contents)
    run(str(tmp_path / "test.torrent"), str(tmp_path), "-o", str(tmp_path / "out"), "-ss", "--fileext", ".!qB")
    assert not list((tmp_path / "out").rglob("*.!qB"))


def test_a_shared_piece_is_searched_again_after_a_repair(tmp_path, monkeypatch):
    """Repairing a.bin restores its length, and its last bytes really are zeros."""
    det_bytes = fixtures.det_bytes
    monkeypatch.setattr(fixtures, "det_bytes", lambda n, seed: det_bytes(n - 100, seed) + bytes(100))
    a, b = ("a.bin",), ("b.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 2500), (b, 1500)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    out = tmp_path / "src" / "out"
    fixtures.write_tree(out / "small", {a: contents[a][:2400]}, {a: [(0, 1)]})
    fixtures.write_tree(tmp_path / "src" / "copy", {a: contents[a][:1024] + b"\1" * 1476, b: contents[b]})

    result = run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), "-o", str(out), "-ss")

    assert (out / "small" / "a.bin").read_bytes() == contents[a]
    assert "[2 of 2]" in result.stdout.split("Processing file: b.bin")[1]


@pytest.mark.parametrize(
    ("existing_end", "options", "answers", "is_kept"),
    [
        (b"\1" * 500, ["-ss"], "", True),
        (b"\1" * 500, [], "\n", True),
        (b"\1" * 500, [], "1\n", False),
        (bytes(500), ["-ss"], "", False),
        (b"", ["-ss"], "", False),
    ],
    ids=["automatic", "accepted-suggestion", "typed-number", "zeros", "too-short"],
)
def test_existing_data_that_cannot_be_checked(tmp_path, existing_end, options, answers, is_kept):
    """b.bin is missing, so the last 500 bytes of a.bin share a piece that cannot be checked."""
    a = ("a.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 2548), (("b.bin",), 2000)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    out = tmp_path / "src" / "out"
    fixtures.write_tree(out / "small", {a: bytes(1024) + contents[a][1024:2048] + existing_end})
    fixtures.write_tree(tmp_path / "src" / "copy", {a: contents[a]})

    result = run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), "-o", str(out), *options, answers=answers)

    assert result.returncode == 0, result.stderr
    assert (out / "small" / "a.bin").read_bytes() == contents[a][:2048] + (
        existing_end if is_kept else contents[a][2048:]
    )


@pytest.mark.parametrize("make", [lambda p: os.symlink("missing", str(p)), lambda p: p.mkdir()], ids=["link", "folder"])
def test_a_broken_link_or_folder_named_like_the_output_is_ignored(tmp_path, make):
    paths, contents = _small_files(tmp_path, 2, 2048)
    fixtures.write_tree(tmp_path / "src", contents, {paths[0]: [(1024, 10)]})
    fixtures.write_tree(tmp_path / "out" / "small", contents, {paths[0]: [(0, 10)]})
    make(tmp_path / "out" / "small" / "0.txt.bak")
    result = _recover(tmp_path)
    assert result.returncode == 0, result.stderr
    _assert_recovered(tmp_path, contents)


@pytest.mark.parametrize("extension", ["", ".!qB"])
def test_a_too_short_output_is_found_when_no_file_has_the_right_size(tmp_path, extension):
    a, b = ("a.bin",), ("b.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 500), (b, 1548)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    fixtures.write_tree(tmp_path / "src", {a: contents[a]})
    out = tmp_path / "out" / "small"
    fixtures.write_tree(out, {("b.bin" + extension,): contents[b][:524]})
    options = ["-o", str(tmp_path / "out"), "-ss", "--fileext", extension]
    result = run(str(tmp_path / "test.torrent"), str(tmp_path / "src"), *options)
    assert result.returncode == 0, result.stderr
    assert (out / ("a.bin" + extension)).read_bytes() == contents[a]


def test_too_short_outputs_respect_the_minimum_size(tmp_path):
    paths, contents = _small_files(tmp_path, 1, 2048)
    fixtures.write_tree(tmp_path / "out" / "small", {paths[0]: contents[paths[0]][:1500]})
    result = run(str(tmp_path / "test.torrent"), str(tmp_path), "-o", str(tmp_path / "out"), "--minsize", "4096")
    assert result.returncode == 0, result.stderr
    assert "Processing file" not in result.stdout


def test_a_too_short_output_helps_recover_the_file_before_it(tmp_path):
    a, b = ("a.bin",), ("b.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 500), (b, 1548)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    fixtures.write_tree(tmp_path / "src", contents, {b: [(0, 524)]})
    fixtures.write_tree(tmp_path / "out" / "small", {b: contents[b][:524]})
    _recover(tmp_path)
    _assert_recovered(tmp_path, contents)


@pytest.mark.parametrize("size", [1500, 2500], ids=["shorter", "longer"])
@pytest.mark.parametrize("output_exists", [True, False])
def test_typing_a_number_copies_that_whole_file(tmp_path, size, output_exists):
    a = ("a.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 2048)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    out = tmp_path / "out" / "small"
    chosen = (contents[a] + b"\2" * 500)[:size]
    fixtures.write_tree(out, {("a.bin.bak",): chosen})
    if output_exists:
        fixtures.write_tree(out, {a: b"\1" * 2048})
    options = [str(tmp_path / "test.torrent"), str(out), "-o", str(tmp_path / "out")]
    listing = run(*options, answers="S\n").stdout
    number = re.search(r"^ (\d+) .*a\.bin\.bak ", listing, re.MULTILINE).group(1)
    result = run(*options, answers=number + "\n")
    assert result.returncode == 0, result.stderr
    assert (out / "a.bin").read_bytes() == chosen


def test_typing_the_number_of_the_output_itself_changes_nothing(tmp_path):
    a = ("a.bin",)
    torrent, _stream, contents = fixtures.make_torrent("small", [(a, 2048)], 1024)
    (tmp_path / "test.torrent").write_bytes(torrent)
    out = tmp_path / "out" / "small"
    fixtures.write_tree(out, {a: contents[a] + b"extra"})
    result = run(str(tmp_path / "test.torrent"), str(out), "-o", str(tmp_path / "out"), answers="0\n")
    assert result.returncode == 0, result.stderr
    assert (out / "a.bin").read_bytes() == contents[a] + b"extra"
