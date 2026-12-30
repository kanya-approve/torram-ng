"""Tests driven by libtorrent's adversarial torrent corpus.

See ``tests/data/libtorrent/README.md``. These torrents carry no content, so
they exercise parsing, path handling and the offset map -- not piece hashing.
"""

import os
import pathlib

import bencode
import pytest

from torram_ng.cli import get_chunk

CORPUS = pathlib.Path(__file__).parent / "data" / "libtorrent"

# Torrents that decode but crash the file/size handling with an unhandled
# KeyError or TypeError rather than a diagnosable error. invalid_file_size
# declares a length of [45] -- a list -- so it only breaks once the size is used.
CRASHING = [
    "invalid_file_size.torrent",
    "invalid_path_list.torrent",
    "invalid_symlink.torrent",
    "missing_path_list.torrent",
    "pad_file_no_path.torrent",
    "symlink_zero_size.torrent",
]


def _decode(name):
    return bencode.bdecode((CORPUS / name).read_bytes())["info"]


def _parsable():
    names = []
    for path in sorted(CORPUS.glob("*.torrent")):
        try:
            info = bencode.bdecode(path.read_bytes())["info"]
            [f["length"] for f in info["files"]] if "files" in info else info["length"]
        except Exception:
            continue
        names.append(path.name)
    return names


PARSABLE = _parsable()


def test_the_corpus_is_present():
    assert len(list(CORPUS.glob("*.torrent"))) == 100


@pytest.mark.parametrize("name", CRASHING)
@pytest.mark.xfail(
    strict=True,
    reason="malformed torrents raise KeyError/TypeError instead of a diagnosable error -- issue #9",
)
def test_malformed_torrents_do_not_crash_file_handling(name):
    """Reading a hostile torrent should fail with something the caller can
    report, not an unhandled KeyError or TypeError from deep inside."""
    info = _decode(name)
    try:
        if "files" in info:
            [os.path.join(*f["path"]) for f in info["files"]]
            sizes = [f["length"] for f in info["files"]]
        else:
            sizes = [info["length"]]
        get_chunk(sizes, 0)
        sum(sizes)
    except (KeyError, TypeError) as exc:
        pytest.fail(f"unhandled {type(exc).__name__}: {exc}")


@pytest.mark.parametrize("name", PARSABLE)
def test_offset_map_is_self_consistent_across_the_corpus(name):
    """For every torrent the tool can read, walking the cumulative file offsets
    must land on each file in turn, and no piece boundary may fall outside the
    file list."""
    info = _decode(name)
    sizes = [f["length"] for f in info["files"]] if "files" in info else [info["length"]]
    if not all(isinstance(s, int) and s >= 0 for s in sizes):
        pytest.skip("malformed file size; a separate parser-validation concern")

    offset = 0
    for index, length in enumerate(sizes):
        if length == 0:
            continue
        assert get_chunk(sizes, offset) == (index, 0), (name, index)
        offset += length

    assert get_chunk(sizes, sum(sizes))[0] == len(sizes)
