import functools
import hashlib
import io
import itertools
import os
import pathlib
import re
import shutil
import stat
import sys
import bencode

from torram_ng import __version__ as VERSION


DELUGE_DIR = '~/.config/deluge/state'
QBITTORRENT_RESUME_CONF = '~/.config/qBittorrent/qBittorrent-resume.conf'
FILES_DIR = '~'
MINIMUM_FILESIZE_TO_SEARCH = 0
MAX_PIECE_COMBINATIONS = 25000
MAX_FALLBACK_COMBINATIONS = 1000


class AnsiFormatter(object):
    aaa = {'RED': "\033[31m",
           'BOLD': "\033[1m",
           'YELLOW': "\033[33m",
           'INVERT': "\033[40m\033[37m",
           'GREEN': "\033[32m",
           'BLUE': "\033[34m",
           'BLACK2': "\033[90m",
           'BLACK1': "\033[37m",
           'BLACK0': "\033[97m",
           }

    def format(self, txt, *code):
        return ''.join([self.aaa[c] for c in code]) + txt + "\033[0m"


class BaseFormatter(object):
    def format(self, txt, *code):
        return txt


fmt = BaseFormatter()
args = None


class FileInfo():
    def __init__(self):
        self.isOriginal = False
        self.isHardlink = False


def suggest_method(file_infos):
    fullest_file_idx = None
    fullest_file_rate = 0
    downladed_file_rate = 0
    mixed_pieces = []

    # calculate per file
    for idx, file_info in enumerate(file_infos):
        if len(file_info.chunks) == 0:
            return 'S'
        num_of_success = file_info.num_of_good_chunks
        rate = float(num_of_success) / len(file_info.chunks)
        if file_info.isOriginal:
            downladed_file_rate = rate
        if rate > fullest_file_rate:
            fullest_file_rate = rate
            fullest_file_idx = idx

    # calculate mixed
    if len(file_infos) > 1:
        for aa in zip(*[fi.chunks for fi in file_infos]):
    #        print aa, type(aa), any(aa)
            mixed_pieces.append(any(aa))
        num_of_success = functools.reduce(lambda x, y: x + int(y), mixed_pieces, 0)

        if float(num_of_success) / len(mixed_pieces) > fullest_file_rate:
            pattern = 'Got [{0} of {1} good pieces from {2} files.'
            print(fmt.format(pattern.format(num_of_success, len(mixed_pieces), len(file_infos)), 'RED', 'BOLD'))
            return 'M'

    if downladed_file_rate >= fullest_file_rate:
        return 'S'
    return str(fullest_file_idx)


def get_similatity_rate_and_color(success_blocks, all_blocks):
    if all_blocks == 0:
        return 'BLACK2', 'Bad'

    rate = float(success_blocks) / all_blocks
    if rate > 0.9:
        return 'GREEN', 'Excellent'
    if rate > 0.5:
        return 'YELLOW', 'Good'
    if rate > 0.01:
        return 'YELLOW', 'Poor'
    else:
        return 'BLACK2', 'Bad'


def get_file_sizes(info):
    global args
    if 'files' in info:     # yield pieces from a multi-file torrent
        return [fi['length'] for fi in info['files'] if fi['length'] > int(args.minsize)]
    else:       # yield pieces from a single file torrent
        return [info['length']]


def get_possible_files(rootdir, sizes):
    """Find duplicate files in directory tree."""
    filesizes = {}
    # Build up dict with key as filesize and value is list of filenames.
    for path, dirs, files in os.walk(rootdir):
        for filename in files:
            filepath = os.path.join(path, filename)
            if os.path.islink(filepath):
                continue
            filesize = os.lstat(filepath).st_size
            if args.verbose >= 2:
              print("File registered: %s (%d bytes)" % (filepath, filesize))
            if filesize in sizes:
                filesizes.setdefault(filesize, []).append(filepath)
    return filesizes


def remove_hard_links(files):
    inode_to_filename = {}
    for filename in files:
        stat_info = os.stat(filename)
        inode_to_filename[(stat_info[stat.ST_DEV], stat_info[stat.ST_INO])] = filename
    return inode_to_filename.values()


def load_qbittorrent_conf(hash):
    """Load qBittorrent settings."""
    from PyQt4 import QtCore

    settings = QtCore.QSettings(os.path.expanduser(QBITTORRENT_RESUME_CONF), QtCore.QSettings.IniFormat)

    root = settings.value('torrents').toPyObject()
    record = root[QtCore.QString(hash)]
    path = record[QtCore.QString('save_path')]

    if isinstance(path, QtCore.QString):
        path = str(path)

    return path


def check_file_chunk(hash, offset, length, filename):
    return hashlib.sha1(read_chunk(filename, offset, length)).digest() == hash


def get_chunk(filesizes, global_offset):
    """
    Returns file offset using global continuous file

    >>> get_chunk([], 0)
    (0, 0)
    >>> get_chunk([100], 0)
    (0, 0)
    >>> get_chunk([100], 100)
    (0, 0)
    >>> get_chunk([50,50,30], 100)
    (2, 0)
    """
    file_offset = 0
    file_idx = 0

    # Find file idx
    for filesize in filesizes:
        if file_offset + filesize > global_offset:
            break

        file_offset += filesize
        file_idx += 1

    return (file_idx, global_offset - file_offset)


def read_chunk(filename, offset, length):
    with open(filename, "rb") as sfile:
        sfile.seek(offset)
        return sfile.read(length)


def find_spanning_piece(hash, offset, length, files, torrent_files, pieces, piece_length):
    sizes = [f['length'] for f in torrent_files]
    file_idx, file_offset = get_chunk(sizes, offset)
    file_idxs = []
    ranges = []
    candidates = []
    candidates_by_root = []
    while length > 0 and file_idx < len(sizes):
        size = min(length, sizes[file_idx] - file_offset)
        if size > 0:
            path = os.path.join(*torrent_files[file_idx]['path'])
            same_size = files.get(sizes[file_idx], [])
            file_idxs.append(file_idx)
            ranges.append((file_offset, size))
            candidates.append(same_size)
            candidates_by_root.append({c[:-len(path)]: c for c in same_size if c.endswith(os.sep + path)})
            length -= size
        file_idx += 1
        file_offset = 0

    def whole_copies():
        for root in dict.fromkeys(root for by_root in candidates_by_root for root in by_root):
            if all(root in by_root for by_root in candidates_by_root):
                yield [by_root[root] for by_root in candidates_by_root]

    def mix(parts):
        distinct = []
        for part, (start, size) in zip(parts, ranges):
            by_digest = {}
            for c in part:
                by_digest.setdefault(hashlib.sha1(read_chunk(c, start, size)).digest(), c)
            distinct.append(by_digest.values())
        # shortcut: a piece with many damaged small files can go unverified, raise the limit if that happens
        yield from itertools.islice(itertools.product(*distinct), MAX_PIECE_COMBINATIONS)

    def has_own_piece(candidate, file_idx):
        file_start = sum(sizes[:file_idx])
        file_end = file_start + sizes[file_idx]
        own_pieces = [i for i in range(file_start // piece_length, file_end // piece_length)
                      if i * piece_length >= file_start]
        for i in own_pieces[:1] + own_pieces[-1:]:
            if check_file_chunk(pieces[i * 20:i * 20 + 20], i * piece_length - file_start, piece_length, candidate):
                return True
        return False

    def recognised():
        for file_idx, same_size in zip(file_idxs, candidates):
            yield [c for c in same_size if has_own_piece(c, file_idx)] or same_size

    same_paths = [by_root.values() for by_root in candidates_by_root]
    previous = []
    hashes = [hashlib.sha1()]
    # recognised() can leave out a badly damaged copy that is good in this piece
    fallback = itertools.islice(mix(candidates), MAX_FALLBACK_COMBINATIONS)
    for paths in itertools.chain(whole_copies(), mix(same_paths), mix(recognised()), fallback):
        unchanged = 0
        while unchanged < len(previous) and paths[unchanged] == previous[unchanged]:
            unchanged += 1
        del hashes[unchanged + 1:]
        for path, (start, size) in zip(paths[unchanged:], ranges[unchanged:]):
            longer = hashes[-1].copy()
            longer.update(read_chunk(path, start, size))
            hashes.append(longer)
        if hashes[-1].digest() == hash:
            return b''.join(read_chunk(path, start, size) for path, (start, size) in zip(paths, ranges))
        previous = paths
    return None


def construct_file(file_infos, file_length, dest_filename):
    best = max(file_infos, key=lambda fi: fi.num_of_good_chunks)
    is_new = not os.path.exists(dest_filename)
    if is_new:
        shutil.copyfile(best.path, dest_filename)

    with open(dest_filename, 'r+b') as f:
        for chunk_idx, (offset, length) in enumerate(best.ranges):
            source = next((fi for fi in file_infos if fi.chunks[chunk_idx]), best)
            if is_new and source is best:
                continue
            f.seek(offset)
            existing = f.read(length)
            is_verified = source.chunks[chunk_idx]
            is_empty = not existing.strip(b'\0')
            if not (is_verified or is_empty):
                continue
            chunk = read_chunk(source.path, offset, length)
            if existing != chunk:
                f.seek(offset)
                f.write(chunk)
        f.truncate(file_length)


def ensure_dir_exists(f):
    d = os.path.dirname(f)
    if not os.path.exists(d):
        os.makedirs(d)


def get_file_name(file_info):
    if 'path' in file_info:
        return os.path.join(*file_info['path'])
    return file_info['name']


def is_unsafe_path(relative_path):
    path = pathlib.PurePath(relative_path)
    return path.anchor or '..' in path.parts


def guess_file(file_info, file_idx, files, pieces, piece_length, torrent_files, basedir, spanning_piece):
    global args
    global fmt
    global save_path

    file_name = get_file_name(file_info)
    relative_path = os.path.join(basedir, file_name)
    if is_unsafe_path(relative_path):
        print("Skipping unsafe path: %r" % (relative_path,))
        return

    file_length = file_info['length']
    destination_path = os.path.join(save_path, basedir, file_name)
    output_path = destination_path + args.file_ext
    existing_paths = (destination_path, output_path)

    if file_length in files:
        print("Processing file: " + fmt.format(str(file_name), 'BLUE', 'BOLD'))
        file_infos = []

        if args.autoskip and len(files[file_length]) == 1 and files[file_length][0] in existing_paths:
            print("Only one file found. Thus, skipping...")
            return

        uniq_filenames = remove_hard_links(files[file_length])

        file_start = sum(f['length'] for f in torrent_files[:file_idx])
        file_end = file_start + file_length
        total_length = sum(f['length'] for f in torrent_files)

        def search_order(file):
            if file in existing_paths:
                return 0
            if file.endswith(os.sep + file_name):
                return 1
            return 2

        for file in sorted(files[file_length], key=search_order):
            file_info = FileInfo()
            file_info.path = file

            if file in existing_paths:
                number_to_show = ' * '
                file_info.isOriginal = True
            else:
                number_to_show = ' ' + str(len(file_infos)) + ' ' if file in uniq_filenames else ' - '
            if file in uniq_filenames:
                first_piece = file_start // piece_length
                pieces.seek(first_piece * 20)
                sys.stdout.write(fmt.format(number_to_show, 'BLACK0', 'BOLD') + str(file))

                num_of_checks = 0
                num_of_successes = 0
                pieces_list = []
                file_info.ranges = []
                is_too_long = os.path.getsize(file) > file_length
                for piece_start in range(first_piece * piece_length, file_end, piece_length):
                    hash = pieces.read(20)
                    piece_end = min(piece_start + piece_length, total_length)
                    start = max(piece_start, file_start)
                    end = min(piece_end, file_end)
                    offset, length = start - file_start, end - start

                    if is_too_long and end == file_end:
                        hash_result = False
                    elif (start, end) == (piece_start, piece_end):
                        hash_result = check_file_chunk(hash, offset, length, file)
                    else:
                        piece = spanning_piece(hash, piece_start, piece_end - piece_start)
                        hash_result = piece is not None and \
                            piece[start - piece_start:end - piece_start] == read_chunk(file, offset, length)

                    file_info.ranges.append((offset, length))
                    pieces_list.append(hash_result)
                    num_of_checks += 1
                    if hash_result:
                        num_of_successes += 1

                file_info.chunks = pieces_list
                file_info.num_of_good_chunks = num_of_successes
                file_infos.append(file_info)

                color_code, result_message = get_similatity_rate_and_color(num_of_successes, num_of_checks)
                pattern = ' [{0} of {1}] ({2})'
                print(fmt.format(pattern.format(num_of_successes, num_of_checks, result_message), color_code))
                if num_of_successes == num_of_checks:
                    break
            else:
                sys.stdout.write(fmt.format(number_to_show, 'BLACK0', 'BOLD') + str(file) + " hardlink -> skipped\n")

        suggestion = suggest_method(file_infos)
        output_existed = os.path.exists(output_path)
        while True:
            user_input = ''
            if args.autoskip < 2 and not (suggestion == 'S' and args.autoskip > 0):
                user_input = input(fmt.format('Choose file number or [S]kip/co[M]bine/[A]uto [<N>/S/M/A] ({0}) '.format(suggestion), 'INVERT'))

            is_typed = user_input != ''
            if not is_typed:
                user_input = suggestion
            if re.match('^[0-9]+$', user_input):
                chosen = file_infos[int(user_input)]
                print('Copying:', destination_path, chosen.path)
                ensure_dir_exists(destination_path)
                if not is_typed:
                    construct_file([chosen], file_length, output_path)
                elif not (output_existed and os.path.samefile(chosen.path, output_path)):
                    shutil.copyfile(chosen.path, output_path)
                break
            elif user_input.upper() == 'M':
                print('Creating mixed file from multiple sources')
                ensure_dir_exists(destination_path)
                construct_file(file_infos, file_length, output_path)
                break
            elif user_input.upper() == 'S':
                print('Skipping...')
                break
            elif user_input.upper() == 'A':
                print('Autoselect default option')
                args.autoskip = 2
            else:
                print('Mmmm?')

        if output_existed and user_input.upper() != 'S':
            # The repaired file may now complete a piece that an earlier search could not
            spanning_piece.cache_clear()

    else:
        if args.verbose > 0:
            print("Skipping file: %s (%d bytes)" % (file_name, file_length))


def add_incomplete_file_with_different_size(filepath, list):
    directory, name = os.path.split(filepath)
    if os.path.isdir(directory):
        for filename in os.listdir(directory):
            if filename.startswith(name):
                curr_filepath = os.path.join(directory, filename)
                if os.path.isfile(curr_filepath) and curr_filepath not in list:
                    list.append(curr_filepath)


def run():
    global args
    global save_path

    # Open torrent file
    torrent_file = open(args.torrentfile, "rb")
    metainfo = bencode.bdecode(torrent_file.read())
    info = metainfo['info']
    pieces = io.BytesIO(info['pieces'])

    hash = hashlib.sha1(bencode.bencode(info)).hexdigest()
    print("Hash:", hash)

    sizes = get_file_sizes(info)
    print('Sizes', sizes)

    if args.autodetect_output_dir:
        save_path = load_qbittorrent_conf(hash)
        print(save_path)
    else:
        save_path = args.output_dir

    # Get possible files
    print('Searching for file pretenders...')
    files = get_possible_files(os.path.expanduser(args.root), sizes)

    torrent_files = info.get('files', [info])

    basedir = info['name'] if 'files' in info else ''
    for f in torrent_files:
        relative_path = os.path.join(basedir, get_file_name(f))
        if f['length'] in sizes and not is_unsafe_path(relative_path):
            candidates = files.get(f['length'], [])
            add_incomplete_file_with_different_size(os.path.join(save_path, relative_path), candidates)
            if candidates:
                files[f['length']] = candidates

    # Files sharing a piece reuse one search
    @functools.lru_cache(maxsize=2)
    def spanning_piece(hash, offset, length):
        return find_spanning_piece(
            hash, offset, length, files, torrent_files, info['pieces'], info['piece length'])

    # Check files one by one
    if 'files' in info:
        file_idx = 0
        for f in info['files']:
            guess_file(f, file_idx, files, pieces, info['piece length'], torrent_files, info['name'], spanning_piece)
            file_idx += 1
    else:
        guess_file(info, 0, files, pieces, info['piece length'], torrent_files, '', spanning_piece)


def main(argv=None):
    global args
    global fmt

    from argparse import ArgumentParser

    parser = ArgumentParser(prog='torram-ng', description='Recreate download directory for .torrent file from fully and partially downloaded file(s).')
    parser.add_argument('torrentfile', metavar='torrentFile', help='.torrent file to analyze')
    parser.add_argument('root', metavar='root', help='Directory to recursively search files in')
    parser.add_argument('--symlink', action='store_true',
                        help='Use symlinks instead of copying files. '
                             '(Caution: You may lose your data if files are not actually identical.)')
    parser.add_argument('--minsize', default=MINIMUM_FILESIZE_TO_SEARCH,
                        help='Minimum file size in bytes to be recoverable. Default: ' + str(MINIMUM_FILESIZE_TO_SEARCH))
    parser.add_argument('-v', '--verbose', action='count', default=0,
                        help='Be verbose (multiple levels: use -vv or -vvv to see more)')
    parser.add_argument('-o', '--output_dir', dest='output_dir', default='.',
                        help='Output directory where to place recreated files. Default: the current directory')
    parser.add_argument('-a', '--autodetect_output_dir', dest='autodetect_output_dir', action='store_true',
                        help='Autodetect output directory (only qBittorrent currently supported)')
    parser.add_argument('-c', '--use_color', dest='use_color', action='store_true', help='Output format: [ansi, ascii]')
    parser.add_argument('-s', '--autoskip', dest='autoskip', action='count', default=0,
                        help='Dont ask questions if there is only one viable choice. Use -ss to behave even more automated')
    parser.add_argument('--fileext', dest='file_ext', default='',
                        help='Extension to be added to output files (ex, .!qB for incomplete qBittorrent files)')
    parser.add_argument('--version', action='version', version=VERSION)
    args = parser.parse_args(argv)

    if args.use_color:
        fmt = AnsiFormatter()
    else:
        fmt = BaseFormatter()

    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
