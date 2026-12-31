"""core/app_data.py -- brings the app's own files together in app_data (paths.DATA_DIR).

Until 2026-12-29 they lay loose beside the program, up to 26 files and folders with the
.exe among them, and whoever took a new release or another computer had to pick out what
to copy. What still lies loose -- left by an older version, or put there by somebody used
to it -- is moved in at each start, before anything reads it (Finding9.py).

Nothing the user made is overwritten or deleted. Where app_data has a file of the same
name and another content, only the user knows which of the two counts: `gather` names it,
the app asks (ui/loose_files.py), and `settle` puts the other one into app_data\\replaced.

Qt-free.
"""
from __future__ import annotations

import contextlib
import filecmp
import logging
import os
import re
import shutil
import time
from typing import NamedTuple

import paths

_LOG = logging.getLogger(__name__)

# What the older versions left there. A file the app has made only since app_data needs
# no line here.
_FILES = (
    "containers_data.json", "container_parents.json", "exe_addons.json", "synonyms.json",
    "file_stats.json", "summaries.json", "nlm_source_map.json", "claude_db.json",
    "db_list.json", "llm_config.json", "ui_state.json", "sync_config.json",
    "gsheet_config.json", "diagnosis_history.json", "obsidian_config.json",
    "databrain_history.db", "notes.xlsm", "ocr_bench_set.json",
)
_FOLDERS = ("images", "mindmaps", "reports", "claude_data", "form_templates")

# What the app makes again when it is gone (paths.CACHE_DIR), and what a making cut
# short left. Not by "dcs_*": the word lists are in dcs_words.
_CACHE = re.compile(r"dcs_(index|map|net|logic)_.+\.(db|tmp)$")

# The repo still holds the one from before app_data, and a git checkout puts it back
# beside the program: by itself that is not worth a question.
_NOT_ASKED = ["ui_state.json"]

_WAITS = (0, 0.2, 0.5)              # seconds before each try: a scanner lets go of a file soon


class Both(NamedTuple):
    """A file that is beside the program and in app_data, and not the same in the two."""
    name: str
    loose: str
    kept: str


def gather() -> list[Both]:
    """Move in what lies loose. Returns the files app_data has another of, for `settle`."""
    if paths.DATA_DIR == paths.HOME_DIR:            # no folder could be made there
        return []
    both: list[Both] = []
    for name in _names(paths.HOME_DIR):
        loose = os.path.join(paths.HOME_DIR, name)
        try:
            if _CACHE.match(name):
                if not _bring(loose, os.path.join(paths.CACHE_DIR, name)):
                    _drop(loose)
            elif name.lower() in _FOLDERS and os.path.isdir(loose):
                _merge(loose, os.path.join(paths.DATA_DIR, name))
            elif name.lower() in _FILES and os.path.isfile(loose):
                kept = os.path.join(paths.DATA_DIR, name)
                if not _bring(loose, kept):
                    both.append(Both(name, loose, kept))
        except OSError as error:                    # the app starts whatever comes of this
            _LOG.warning("%s was left beside the program: %s", loose, error)
    if paths.APP_DIR != paths.HOME_DIR:
        _copy_from_inside()
    return [] if [b.name for b in both] == _NOT_ASKED else both


def settle(both: list[Both], use_loose: bool) -> None:
    """Take the files beside the program for the app's, or keep app_data's. The others
    are kept in app_data\\replaced."""
    folder = os.path.join(paths.DATA_DIR, "replaced")
    os.makedirs(folder, exist_ok=True)
    for name, loose, kept in both:
        aside = _free(os.path.join(folder, name))
        try:
            _move(kept if use_loose else loose, aside)
            if use_loose:
                _move(loose, kept)
        except OSError as error:                    # asked again at the next start
            _LOG.warning("%s was left beside the program: %s", loose, error)


def now_at(path: str) -> str:
    """Where a file the app made is now. A saved answer names the place its report had
    then: before there was an app_data, in an older release, on another computer."""
    if path and not os.path.exists(path):
        parts = re.split(r"[\\/]", path)
        for n, part in enumerate(parts):
            if part.lower() in _FOLDERS:
                inside = os.path.join(paths.DATA_DIR, *parts[n:])
                if os.path.exists(inside):
                    return inside
    return path


def _copy_from_inside() -> None:
    """Settings put beside the .exe inside a Nuitka dist, where an update would wipe them.
    Copied, and only what app_data has none of: that folder is the program's."""
    for name in (*_FILES, *_FOLDERS):
        source, target = os.path.join(paths.APP_DIR, name), os.path.join(paths.DATA_DIR, name)
        if os.path.exists(source) and not os.path.exists(target):
            with contextlib.suppress(OSError):
                _copy(source, target)


# ── one file or folder ───────────────────────────────────────────────────────

def _names(folder: str) -> list[str]:
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def _bring(source: str, target: str) -> bool:
    """Move a file to its place, or drop it where the same is there. False: another is."""
    if not os.path.exists(target):
        _move(source, target)
    elif filecmp.cmp(source, target, shallow=False):
        _drop(source)
    else:
        return False
    return True


def _move(source: str, target: str) -> None:
    """Never over a target that is there: os.rename refuses that on Windows. A file held
    open, Notes.xlsm in Excel, is copied; the next start finds what is left of it."""
    for wait in _WAITS:
        time.sleep(wait)
        try:
            os.rename(source, target)
        except (FileExistsError, FileNotFoundError):        # another copy of the app was quicker
            return
        except OSError:
            continue
        if source.endswith(".db"):          # a change that a crash left half made: SQLite
            with contextlib.suppress(OSError):              # undoes it by the file beside it
                os.rename(source + "-journal", target + "-journal")
        return
    _copy(source, target)


def _copy(source: str, target: str) -> None:
    """It has its name only once it is whole."""
    part = target + ".tmp"
    if os.path.isdir(source):
        shutil.copytree(source, part, dirs_exist_ok=True)
    else:
        shutil.copy2(source, part)
    os.rename(part, target)


def _merge(source: str, target: str) -> None:
    """One folder into another. A file that differs from the target's comes in as "x (2)"."""
    names = os.listdir(source)
    if names and not os.path.exists(target):
        with contextlib.suppress(OSError):          # one of its files is open: one by one
            os.rename(source, target)
            return
        os.makedirs(target)
    for name in names:
        inner, place = os.path.join(source, name), os.path.join(target, name)
        if os.path.isdir(inner):
            _merge(inner, place)
        elif not _bring(inner, place):
            _move(inner, _free(place))
    with contextlib.suppress(OSError):              # something in it is still open
        os.rmdir(source)


def _drop(path: str) -> None:
    with contextlib.suppress(OSError):              # held open: at the next start
        os.remove(path)


def _free(path: str) -> str:
    """The path, or with " (2)" and so on behind its name where that is taken."""
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = "%s (%d)%s" % (stem, n, ext)
        n += 1
    return path
