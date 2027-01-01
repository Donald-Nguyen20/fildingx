"""Files whose path is longer than Windows' old limit of 260 characters.

Python reaches them through build_files.fs_path, but the programs that open a document for the
user mostly cannot: such a file is opened as a read-only copy in the temp folder, under its own
name. Qt-free.
"""
import hashlib
import os
import shutil
import stat

import paths
from core.build_files import fs_path

_LIMIT = 260


def exists(path: str) -> bool:
    return os.path.exists(fs_path(path))


def openable(path: str) -> str:
    """path itself, or for one too long to be opened the path of a copy of it."""
    full = os.path.abspath(path)
    if os.name != "nt" or len(full) < _LIMIT:
        return path
    name, ext = os.path.splitext(os.path.basename(full))
    folder = os.path.join(paths.OPEN_COPIES,
                          hashlib.sha1(os.path.normcase(full).encode("utf-8")).hexdigest()[:10])
    # The copy's own path has to be short too: a very long name loses its end.
    copy = os.path.join(folder, name[:max(_LIMIT - 10 - len(folder) - len(ext), 8)] + ext)
    source = os.stat(fs_path(full))
    try:
        had = os.stat(copy)
    except FileNotFoundError:
        os.makedirs(folder, exist_ok=True)
    else:
        if (had.st_size, int(had.st_mtime)) == (source.st_size, int(source.st_mtime)):
            return copy
        os.chmod(copy, stat.S_IWRITE)
    shutil.copy2(fs_path(full), copy)
    os.chmod(copy, stat.S_IREAD)    # a change saved into it would be lost: the program asks where
    return copy


def start(path: str) -> None:
    """Open a file in its own program. Raises OSError, as os.startfile does."""
    os.startfile(openable(path))
