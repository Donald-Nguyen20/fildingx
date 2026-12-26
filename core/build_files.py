"""Which files under a folder a Create DB build reads, and which of their pages
it reads by OCR.

Shared by the build (core/create_index_v3.py) and the library report
(core/library_report.py), so that the report says exactly what the build read
and what it left out. Qt-free.
"""
import os
import re

# ── Long Windows paths ──────────────────────────────────────────────────────
# Windows refuses a plain path over 260 characters unless long paths are enabled
# system-wide, which they are not on the machines this runs on. Documents buried
# that deep were found by the scan but failed to open, so they were missing from
# the index without a word of explanation. The extended-length prefix lifts the
# cap and both os.* and fitz accept it. Only used past 250 characters so the
# behaviour of every ordinary path is unchanged.
_EXT_PREFIX = '\\\\?\\'          # the literal \\?\
_UNC_PREFIX = '\\\\?\\UNC'       # the literal \\?\UNC


def fs_path(path):
    """Return a path the Windows file APIs accept however long it is."""
    if os.name != 'nt' or len(path) < 250:
        return path
    if path.startswith(_EXT_PREFIX) or path.startswith('\\\\.\\'):
        return path
    full = os.path.abspath(path)
    if full.startswith('\\\\'):      # UNC share: \\server\share\... -> \\?\UNC\server\share\...
        return _UNC_PREFIX + full[1:]
    return _EXT_PREFIX + full


# ── The files a build reads ─────────────────────────────────────────────────
# The formats extract_pages has an extractor for. Every other file is passed
# over and counted in the skip log by its extension.
SUPPORTED = frozenset({'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.csv', '.json',
                       '.html', '.htm', '.md', '.jpg', '.jpeg', '.png', '.tif', '.tiff'})

# What Windows, Office and macOS leave lying around beside the real documents.
# Their extension says .xlsx or .pdf, so the scan picked them up and the
# extractor then failed on every one: sixteen rows in the index whose entire
# content is the string "[Error: File is not a zip file]". "~$name.xlsx" is an
# Excel lock file, written while a workbook is open and deleted when it closes;
# "._name" is a macOS AppleDouble resource fork, created whenever the documents
# pass through a Mac or a Mac-formatted drive; ".DS_Store" holds the folder view
# the macOS Finder writes into every folder it opens -- four of them were
# counted among the files of a format with no extractor. None is a document.
JUNK_RE = re.compile(r'^(?:~\$|\._)|^(?:thumbs\.db|desktop\.ini|\.ds_store)$', re.IGNORECASE)
JUNK_NAMES = '~$*, ._*, .DS_Store, thumbs.db, desktop.ini'     # as the skip log names them

# What a build, or the Create DB window, writes beside a database.
ARTEFACT_SUFFIXES = ('_skipped.txt', '_inprogress.json', '_library_report.xlsx')


def skip_log(db_file):
    return os.path.splitext(db_file)[0] + '_skipped.txt'


def progress_marker(db_file):
    """Beside the database while a build runs: where it is (create_index_v3)."""
    return os.path.splitext(db_file)[0] + '_inprogress.json'


def library_report(db_file):
    """Where the Create DB window offers to save the library report."""
    return os.path.splitext(db_file)[0] + '_library_report.xlsx'


def own_files(db_file):
    """The database and what is written beside it -- never documents. A
    database kept inside the folder it indexes used to take its own skip log for
    one at every build, and counted itself among the files of a format with no
    extractor."""
    return {os.path.normcase(os.path.abspath(p)) for p in
            (db_file, db_file + '-journal', db_file + '-wal', db_file + '-shm',
             skip_log(db_file), progress_marker(db_file), library_report(db_file))}


def is_build_artefact(root, fname) -> bool:
    """A skip log, marker or library report that some build wrote beside its
    database, here: 'rr_skipped.txt' next to 'rr.db'. A folder of test
    databases held three."""
    low = fname.lower()
    for suffix in ARTEFACT_SUFFIXES:
        if low.endswith(suffix):
            return os.path.exists(os.path.join(root, fname[:-len(suffix)] + '.db'))
    return False


def walk(folder, db_file=None):
    """The files under folder as a build sees them: (read, passed_over, junk,
    errors) -- the full paths of the files it reads; {extension: [full paths]}
    of those it has no extractor for; how many junk files it skips by name; and
    the OSError of each folder it could not list."""
    own = own_files(db_file) if db_file else set()
    read, passed_over, junk, errors = [], {}, 0, []
    for root, _, fnames in os.walk(folder, onerror=errors.append):
        for fname in fnames:
            if JUNK_RE.match(fname):
                junk += 1
                continue
            full = os.path.join(root, fname)
            if os.path.normcase(os.path.abspath(full)) in own or is_build_artefact(root, fname):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext in SUPPORTED:
                read.append(full)
            else:
                passed_over.setdefault(ext, []).append(full)
    return read, passed_over, junk, errors


# ── The pages a build reads by OCR ──────────────────────────────────────────
# A PDF page whose text layer holds less than this is a scanned page and gets
# OCR'd. Measured over the 25,518 pages of the commissioning folder: scanned
# pages carry 0-9 characters (52% of all pages), or 10-49 when a stamp or a
# reviewer's note sits on top ("Add this page", "For Review"); pages of real
# text start around 50 (a revision-record table page holds 50-99). A scan whose
# stamp says more than that is told by picture_pages.
PAGE_TEXT_MIN = 50


def scanned_pages(pages):
    """Numbers of the pages in [(page_no, text), ...] whose text layer is too
    thin to be the page's text."""
    return [no for no, t in pages if len((t or '').strip()) < PAGE_TEXT_MIN]


# The most scanned pages a build reads by OCR in one document.
#
# On the CPU, max_pages decides how much of a scanned document exists in the
# index at all, and at the 20 it started on it was discarding 8,804 of the
# 12,565 pages in the 512 documents that come down this path -- 70% of them.
# An O&M manual of 440 pages was indexed from its first 20, then answered
# questions as though that were the whole manual; a procedure on page 150 simply
# did not exist. 150 is where the measured cost curve bends. It leaves 13
# documents truncated instead of 116, and every further step buys very little:
# 200 completes two more files for 576 more pages of OCR, 300 completes four
# more for 1,410. At ~6.2 s per page (measured here, tesseract 5.5) a full
# re-OCR of the 116 affected files costs about nine hours, so the cap is also
# what keeps that job inside one night.
#
# That arithmetic is Tesseract's -- in the commissioning folder its 150 cut three
# files of 239 to 280 pages short. PaddleOCR on the GPU measured 0.79 s per page
# (a 46-page procedure in 35 s), so there the cap only guards against a runaway
# scan. At 1,000 it cut three of the library's commissioning reports short,
# without a word: 380 scanned pages, the last 266 of the Unit 2 performance
# test among them, that no search could find. 3,000 is about 40 minutes for
# one document, and reads the longest scan in the library (1,266 scanned pages)
# whole. A document cut off at it is named in the skip log.
OCR_MAX_PAGES_CPU = 150
OCR_MAX_PAGES_GPU = 3000
# The caps a build stopped at before: Tesseract's throughout, PaddleOCR's 1,000
# until 2026-12-24. A PDF whose OCR read exactly one of them, below the cap in
# force, was most likely cut off at it: an incremental build reads the rest
# (create_index_v3._ocr_left).
OCR_CAPS_BEFORE = (OCR_MAX_PAGES_CPU, 1000)


def ocr_cap(paddle) -> int:
    """The cap for the OCR engine in use: PaddleOCR (paddle) or Tesseract."""
    return OCR_MAX_PAGES_GPU if paddle else OCR_MAX_PAGES_CPU


def pages_cut_off(pdf_path, ocr) -> list:
    """The scanned pages of an indexed PDF that a cap kept OCR from: those after
    the first `ocr` (files.ocr). A build reads a PDF's scanned pages in page
    order and stops at the cap, so this holds for a file whose OCR read exactly
    a cap's number of pages; [] when it had no more. pdf_path as fs_path gives
    it."""
    import fitz
    with fitz.open(pdf_path) as pdf:
        pages = [(i + 1, pdf[i].get_text('text')) for i in range(pdf.page_count)]
    return scanned_pages(pages)[ocr:]
