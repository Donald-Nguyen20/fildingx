"""
create_index_v3.py
==================
Cải tiến so với v2.1:
  1. Schema mới: thêm doc_number, lot, discipline, system_code, revision,
                 is_scanned, ocr, page_count, file_size_kb, indexed_date
                 (ocr = 1 only when the text came from OCR; see extract_pages)
  2. OCR tự động cho PDF dạng ảnh:
       - Tài liệu (commissioning, O&M, training): OCR toàn bộ trang
       - Bản vẽ kỹ thuật (P&ID, plan, drawing): OCR title block (nhanh hơn)
  3. FTS5 (Full-Text Search) – tìm kiếm nhanh hơn LIKE ~10-50x
  4. Parse metadata từ tên file theo quy ước VP1-[unit]-L[lot]-[disc]-[sys]-[no]
  5. Incremental index – bỏ qua file đã index, chỉ thêm file mới
  6. Hiển thị thêm cột: Lot, Discipline, Doc Number, Revision trong kết quả
  7. Results also show Source (OCR / Text / Scanned) and Pages -- the pages
     whose chunks match the search term
"""

import os, re, sys, io, sqlite3, json, csv, warnings, unicodedata, collections
from datetime import datetime
from typing import NamedTuple

try:
    from core import (build_files, doc_naming, doc_source, fts_search, kks, office_text,
                      picture_pages, text_layer)
except ImportError:                  # run as a script from inside core/
    import build_files, doc_naming, doc_source, fts_search, kks, office_text
    import picture_pages, text_layer

# Which files and pages a build reads, kept in build_files so the library
# report says the same; here under the names this file has always used.
_fs_path = build_files.fs_path
progress_marker = build_files.progress_marker
PAGE_TEXT_MIN, scanned_pages = build_files.PAGE_TEXT_MIN, build_files.scanned_pages
OCR_MAX_PAGES_CPU, OCR_MAX_PAGES_GPU = build_files.OCR_MAX_PAGES_CPU, build_files.OCR_MAX_PAGES_GPU

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QVBoxLayout, QHBoxLayout, QGridLayout,
    QWidget, QLabel, QLineEdit, QPushButton, QFileDialog, QTableWidget,
    QTableWidgetItem, QMessageBox, QProgressBar, QCheckBox, QComboBox,
    QGroupBox, QHeaderView, QStatusBar, QSplitter, QDialog, QListWidget
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QPixmap

warnings.filterwarnings("ignore")

def _use_bundled_tesseract():
    """Ưu tiên Tesseract đóng gói kèm app (build.ps1 copy vào thư mục 'tesseract').
    Chạy từ source không có thư mục này → giữ nguyên, dùng tesseract trên PATH."""
    import paths
    base = paths.bundle_dir() or os.path.dirname(os.path.abspath(__file__))
    tess_dir = os.path.join(base, 'tesseract')
    if os.path.isfile(os.path.join(tess_dir, 'tesseract.exe')):
        os.environ['PATH'] = tess_dir + os.pathsep + os.environ.get('PATH', '')
        os.environ['TESSDATA_PREFIX'] = os.path.join(tess_dir, 'tessdata')

_use_bundled_tesseract()

# ─────────────────────────────────────────────────────────────────────────────
#  APP STYLESHEET  (modern navy/slate professional theme)
# ─────────────────────────────────────────────────────────────────────────────
APP_STYLE = """
/* ── Window shell ── */
QMainWindow {
    background-color: #1E293B;
}
QWidget#centralWidget {
    background-color: #1E293B;
}

/* ── App header bar ── */
QWidget#appHeader {
    background-color: #1E293B;
    border-bottom: 2px solid #3B82F6;
}

/* ── Content area (light slate) ── */
QWidget#contentArea {
    background-color: #F1F5F9;
}
QWidget {
    color: #1E293B;
    font-family: 'Segoe UI', Arial, sans-serif;
    font-size: 13px;
}

/* ── Group boxes ── */
QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    margin-top: 8px;
    padding-top: 6px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 8px;
    background-color: #FFFFFF;
    color: #1D4ED8;
    font-size: 12px;
}

/* ── Inputs ── */
QLineEdit {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    padding: 5px 8px;
    color: #1E293B;
    selection-background-color: #3B82F6;
}
QLineEdit:focus      { border: 1.5px solid #3B82F6; }
QLineEdit:read-only  { background: #F8FAFC; color: #475569; }

QComboBox {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    padding: 5px 8px;
    min-width: 110px;
    color: #1E293B;
}
QComboBox:focus { border: 1.5px solid #3B82F6; }
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    selection-background-color: #DBEAFE;
    selection-color: #1D4ED8;
}

/* ── Buttons ── */
QPushButton {
    background-color: #1D4ED8;
    color: #FFFFFF;
    border: none;
    border-radius: 5px;
    padding: 6px 14px;
    font-weight: 600;
    min-width: 72px;
}
QPushButton:hover    { background-color: #1E40AF; }
QPushButton:pressed  { background-color: #1E3A8A; }
QPushButton:disabled { background-color: #94A3B8; color: #E2E8F0; }
QPushButton#btnStart { background-color: #15803D; }
QPushButton#btnStart:hover   { background-color: #166534; }
QPushButton#btnStart:pressed { background-color: #14532D; }
QPushButton#btnStop  { background-color: #DC2626; }
QPushButton#btnStop:hover    { background-color: #B91C1C; }
QPushButton#btnStop:pressed  { background-color: #991B1B; }

/* ── Checkbox ── */
QCheckBox { color: #334155; spacing: 6px; background: transparent; }
QCheckBox::indicator {
    width: 15px; height: 15px;
    border: 1.5px solid #94A3B8;
    border-radius: 3px;
    background: #FFFFFF;
}
QCheckBox::indicator:checked {
    background-color: #1D4ED8;
    border-color: #1D4ED8;
}

/* ── Progress bar ── */
QProgressBar {
    background-color: #E2E8F0;
    border: none;
    border-radius: 5px;
    text-align: center;
    color: #475569;
    font-size: 11px;
    min-height: 14px;
    max-height: 14px;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                                stop:0 #60A5FA, stop:1 #1D4ED8);
    border-radius: 5px;
}

/* ── Table ── */
QTableWidget {
    background: #FFFFFF;
    gridline-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    alternate-background-color: #F8FAFC;
    font-size: 12px;
}
QTableWidget::item:selected {
    background-color: #DBEAFE;
    color: #1E293B;
}
QHeaderView::section {
    background-color: #1E293B;
    color: #F1F5F9;
    font-weight: 600;
    font-size: 12px;
    padding: 7px 8px;
    border: none;
    border-right: 1px solid #334155;
}
QHeaderView::section:last { border-right: none; }

/* ── Status bar ── */
QStatusBar {
    background-color: #0F172A;
    color: #94A3B8;
    font-size: 11px;
    padding: 2px 8px;
}

/* ── Labels (transparent bg so parent color shows) ── */
QLabel { color: #334155; background: transparent; }
"""

# ─────────────────────────────────────────────────────────────────────────────
#  SCHEMA
# ─────────────────────────────────────────────────────────────────────────────
SCHEMA_FILES = """
CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT,
    path          TEXT UNIQUE,
    type          TEXT,
    content       TEXT,
    doc_number    TEXT,
    lot           TEXT,
    discipline    TEXT,
    system_code   TEXT,
    revision      TEXT,
    is_scanned    INTEGER DEFAULT 0,
    ocr           INTEGER DEFAULT 0,
    page_count    INTEGER DEFAULT 0,
    file_size_kb  INTEGER DEFAULT 0,
    indexed_date  TEXT,
    drawing_dpi   INTEGER DEFAULT 0
)
"""
# files.drawing_dpi: the "OCR drawings" resolution the file's drawing sheets
# were read at, 0 when none was read, -1 when one was read before the
# resolution was recorded. An incremental build reads a file again when it is
# asked for a finer one (see _finer_drawings), so a folder can be built quickly
# at 300 dpi and its drawings alone brought up to 600 later.
UNRECORDED_DRAWING_DPI = 300    # what -1 is taken for: the lower of the two settings
# The SHEET_RULES a PDF's drawing sheets were last looked for under, with "OCR
# drawings" on. A table of its own rather than a column: the update trigger on
# files would rewrite a file's full-text entry for every mark.
SCHEMA_SHEET_CHECKS = ("""
CREATE TABLE IF NOT EXISTS sheet_checks (
    file_id INTEGER PRIMARY KEY,
    rules   INTEGER
)
""",)
# The LAYER_RULES a PDF's text layer was last checked for damage under, by
# itself for the same reason.
SCHEMA_LAYER_CHECKS = ("""
CREATE TABLE IF NOT EXISTS layer_checks (
    file_id INTEGER PRIMARY KEY,
    rules   INTEGER
)
""",)
# The picture_pages.RULES a PDF was last looked through under for pages that are a
# picture of a page beside a little text, by itself for the same reason, and the
# numbers of those read by OCR for it, as JSON: nothing else tells them from a page
# of text (reread_scans).
SCHEMA_PICTURE_CHECKS = ("""
CREATE TABLE IF NOT EXISTS picture_checks (
    file_id INTEGER PRIMARY KEY,
    rules   INTEGER,
    pages   TEXT
)
""",)
# The reader (ocr_engine.generation) a file's pages were last read by OCR with,
# by itself for the same reason; a file with none was read before there was a
# choice. And, for "Read old scans again" (reread_scans), the pages read so far
# of a file it has not finished: they wait here until the whole file is read, so
# a stop costs no page and the file goes on being found as it was.
SCHEMA_OCR_CHECKS = ("""
CREATE TABLE IF NOT EXISTS ocr_checks (
    file_id INTEGER PRIMARY KEY,
    reader  INTEGER
)
""", """
CREATE TABLE IF NOT EXISTS reread_pages (
    file_id INTEGER,
    page    INTEGER,
    reader  INTEGER,
    text    TEXT,
    places  TEXT,
    PRIMARY KEY (file_id, page)
)
""")
SCHEMA_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    name, doc_number, system_code, content,
    content='files', content_rowid='id',
    tokenize='unicode61'
)
"""
SCHEMA_TRIGGER_INSERT = """
CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_fts(rowid, name, doc_number, system_code, content)
    VALUES (new.id, new.name, new.doc_number, new.system_code, new.content);
END
"""
SCHEMA_TRIGGER_DELETE = """
CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, name, doc_number, system_code, content)
    VALUES ('delete', old.id, old.name, old.doc_number, old.system_code, old.content);
END
"""

# ── Chunks (bảng mới – dùng cho Cowork/Claude) ───────────────────────────────
SCHEMA_CHUNKS = """
CREATE TABLE IF NOT EXISTS chunks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id     INTEGER REFERENCES files(id) ON DELETE CASCADE,
    chunk_index INTEGER,
    heading     TEXT,
    content     TEXT,
    char_start  INTEGER,
    char_end    INTEGER,
    page_start  INTEGER,
    page_end    INTEGER
)
"""
# Added after the first databases were built; init_db() adds them to an older
# chunks table, since CREATE TABLE IF NOT EXISTS leaves an existing one alone.
CHUNK_PAGE_COLUMNS = ('page_start', 'page_end')
SCHEMA_CHUNKS_IDX = """
CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id)
"""
SCHEMA_CHUNKS_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    heading, content,
    content='chunks', content_rowid='id',
    tokenize='unicode61'
)
"""
SCHEMA_CHUNKS_TRIGGER_I = """
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, heading, content)
    VALUES (new.id, new.heading, new.content);
END
"""
SCHEMA_CHUNKS_TRIGGER_D = """
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, heading, content)
    VALUES ('delete', old.id, old.heading, old.content);
END
"""

# An external-content FTS5 table needs an UPDATE trigger as well as INSERT and
# DELETE. Without one, any UPDATE on files/chunks leaves the index describing
# the old text and the row becomes unfindable by its new content.
SCHEMA_TRIGGER_UPDATE = """
CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, name, doc_number, system_code, content)
    VALUES ('delete', old.id, old.name, old.doc_number, old.system_code, old.content);
    INSERT INTO files_fts(rowid, name, doc_number, system_code, content)
    VALUES (new.id, new.name, new.doc_number, new.system_code, new.content);
END
"""
SCHEMA_CHUNKS_TRIGGER_U = """
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, heading, content)
    VALUES ('delete', old.id, old.heading, old.content);
    INSERT INTO chunks_fts(rowid, heading, content)
    VALUES (new.id, new.heading, new.content);
END
"""

# Optional semantic layer: one embedding per chunk and a note of the model that
# wrote them. Empty until a Create DB run ticks Semantic; a keyword-only database
# simply carries empty tables. The delete trigger keeps vectors in step with the
# chunks, since re-indexing a file drops its chunks and inserts new ids.
SCHEMA_CHUNK_VECTORS = """
CREATE TABLE IF NOT EXISTS chunk_vectors (
    chunk_id INTEGER PRIMARY KEY,
    vector   BLOB
)
"""
SCHEMA_SEMANTIC_META = """
CREATE TABLE IF NOT EXISTS semantic_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
)
"""
SCHEMA_VECTORS_TRIGGER_D = """
CREATE TRIGGER IF NOT EXISTS chunk_vectors_ad AFTER DELETE ON chunks BEGIN
    DELETE FROM chunk_vectors WHERE chunk_id = old.id;
END
"""

# Metadata lookups the assistant issues constantly. Without these, every
# "which documents have this doc_number / system_code" query is a full scan.
SCHEMA_FILES_IDX = (
    "CREATE INDEX IF NOT EXISTS idx_files_doc    ON files(doc_number)",
    "CREATE INDEX IF NOT EXISTS idx_files_system ON files(system_code)",
    "CREATE INDEX IF NOT EXISTS idx_files_lotdis ON files(lot, discipline)",
)

# Which file is the latest revision of its document. Kept out of `files` on
# purpose: files_au re-indexes a row's whole content on any UPDATE, so writing a
# flag into every row would rewrite the full-text index for the whole library.
# Rebuilt from the file names at the end of every indexing run.
SCHEMA_DOC_REVISIONS = (
    """
CREATE TABLE IF NOT EXISTS doc_revisions (
    file_id     INTEGER PRIMARY KEY,
    doc_id      TEXT,
    revision    TEXT,
    rev_rank    INTEGER,
    is_latest   INTEGER
)
""",
    "CREATE INDEX IF NOT EXISTS idx_docrev_doc ON doc_revisions(doc_id)",
)

# KKS equipment tags found in the chunk text, one row per tag per chunk.
# tag is as written; tag_norm has the spaces and dashes taken out. The pattern
# lives in core/kks.py, which DB Search uses to look a typed tag up.
SCHEMA_KKS = (
    """
CREATE TABLE IF NOT EXISTS kks_tags (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tag         TEXT,
    tag_norm    TEXT,
    file_id     INTEGER,
    chunk_id    INTEGER,
    page        INTEGER
)
""",
    "CREATE INDEX IF NOT EXISTS idx_kks_norm ON kks_tags(tag_norm)",
    "CREATE INDEX IF NOT EXISTS idx_kks_file ON kks_tags(file_id)",
)

# Where an OCR'd page shows each KKS tag, so DB Search can show the spot when a
# result is selected. One row per place -- a tag drawn twice on a sheet has two
# -- with x0..y1 as fractions (0-1) of the page as rendered, which hold at any
# resolution. Text-layer pages have no rows: their text says where it is, and
# DB Search reads that from the file. A database built before this table, or a
# page Tesseract read, simply has none.
SCHEMA_TAG_BOXES = (
    """
CREATE TABLE IF NOT EXISTS tag_boxes (
    file_id     INTEGER,
    page        INTEGER,
    tag_norm    TEXT,
    x0 REAL, y0 REAL, x1 REAL, y1 REAL
)
""",
    "CREATE INDEX IF NOT EXISTS idx_tagbox_file ON tag_boxes(file_id, tag_norm)",
)

# ─────────────────────────────────────────────────────────────────────────────
#  METADATA PARSER  (từ tên file theo quy ước VP1)
# ─────────────────────────────────────────────────────────────────────────────
# Pattern: VP1-[unit]-L[1-4]-[Disc]-[SysCode]-[Number][_RevXX]
_DOC_RE = re.compile(
    r'VP1-[^-]+-L(\d)-([A-Za-z])-([A-Za-z0-9]+)-\d+',
    re.IGNORECASE
)
# Revision, in the order it is looked for: an explicit "Rev" marker anywhere in
# the name, then the bare token straight after the document number
# ("...-10019-B.pdf", "..._10019_C_..."), then the as-built "AB0" anywhere.
#
# The explicit pattern used to need a "_" or "-" in front of "Rev" and took
# every letter and digit after it, so "Rev.AB0Schematic" was stored as the
# revision and "Manual Rev 2" had none. It now ends where the token does --
# (?![A-Z0-9]) rather than \b, because "_" is a word character and \b after
# "Rev.AB0_..." or "_REV B_" never matches.
_REV_EXPLICIT = re.compile(
    r'(?<![A-Z])REV(?:ISION)?[.\s_\-]*([A-Z]{1,2}\d{0,2}|\d{1,2})(?![A-Z0-9])',
    re.IGNORECASE
)
_REV_BARE = re.compile(
    r'^[-_ ]([A-Z]{1,2}\d{0,2}|\d{1,2})(?=[\s_.]|$)',
    re.IGNORECASE
)
# Words that sit where a revision would and are not one: "-HP Cleanup",
# "-LP Extraction", "-HV Test", "-IO Signal Check", "-1 OM Manual", "Rev.No.2".
_NOT_REVISIONS = frozenset({'HP', 'LP', 'HV', 'MV', 'LV', 'IO', 'AC', 'DC', 'NO', 'OM'})
_DOC_NO_RE = re.compile(
    r'(VP1-[^_\s]+?-\d+)',
    re.IGNORECASE
)

DISCIPLINE_MAP = {
    'A': 'Architectural', 'C': 'Civil/Structural',
    'E': 'Electrical',    'F': 'Commissioning',
    'G': 'General',       'I': 'Instrumentation & Control',
    'M': 'Mechanical',    'P': 'Piping',
    'Q': 'Quality',       'R': 'Process/PFD',
    'L': 'Layout',
}

def parse_metadata(filename):
    """Trả về dict: doc_number, lot, discipline, system_code, revision"""
    stem = os.path.splitext(filename)[0]
    meta = {'doc_number': '', 'lot': '', 'discipline': '', 'system_code': '', 'revision': ''}

    m = _DOC_RE.search(stem)
    if m:
        meta['lot']         = f"L{m.group(1)}"
        meta['discipline']  = m.group(2).upper()
        meta['system_code'] = m.group(3).upper()

    m2 = _DOC_NO_RE.search(stem)
    if m2:
        meta['doc_number'] = m2.group(1)

    meta['revision'] = _parse_revision(filename, stem, m2)
    return meta


def _clean_rev(rev):
    """Upper case, with full-width digits ("３") folded to ASCII."""
    return unicodedata.normalize('NFKC', rev or '').upper()


def _parse_revision(filename, stem, doc_no_match=None):
    for m in _REV_EXPLICIT.finditer(stem):
        rev = _clean_rev(m.group(1))
        if rev not in _NOT_REVISIONS:
            return rev

    doc = doc_naming.parse(filename)
    if doc is not None:
        rev = _clean_rev(doc.revision)
    elif doc_no_match is not None:
        # A VP1 number doc_naming does not recognise, e.g. "VP1-L1-Training-00001_RB_".
        m = _REV_BARE.match(stem[doc_no_match.end():])
        rev = _clean_rev(m.group(1)) if m else ''
    else:
        rev = ''
    if rev and rev not in _NOT_REVISIONS:
        return rev

    if 'AB0' in stem.upper():
        return 'AB0'
    return ''


# Revision order, lowest first: the lettered issues A..Z (with "B1" a re-issue
# of B), then the numbered ones 0, 1, 2..., then as-built AB0, AB1... "R2" is
# read as 2 and "RB" as B. Anything else -- "AE", "AA" -- gets no rank and is
# never called the latest. The order is this indexer's assumption, not a rule
# taken from a document-control procedure.
_RANK_TIER   = 1_000_000
_RANK_AB     = re.compile(r'AB(\d{1,2})')
_RANK_NUMBER = re.compile(r'R?(\d{1,2})')
_RANK_LETTER = re.compile(r'R?([A-Z])(\d{0,2})')


def _rev_rank(rev):
    """A sortable number for a revision from _parse_revision, or None."""
    if not rev:
        return None
    m = _RANK_AB.fullmatch(rev)
    if m:
        return 2 * _RANK_TIER + int(m.group(1)) * 1000
    m = _RANK_NUMBER.fullmatch(rev)
    if m:
        return _RANK_TIER + int(m.group(1)) * 1000
    m = _RANK_LETTER.fullmatch(rev)
    if m:
        sub = m.group(2)
        return (ord(m.group(1)) - 64) * 1000 + (int(sub) + 1 if sub else 0)
    return None


def rebuild_doc_revisions(conn):
    """Recompute doc_revisions from the file names; return how many rows it holds.

    Files that name the same document are compared by revision: the highest
    rank is the latest (two files sharing it, a PDF and its DWG say, are both
    latest) and the rest are not. A file whose revision has no rank is left
    NULL rather than guessed, and so is a file with no document number. A
    document held by one file only is latest whatever its revision says.

    The revision is parsed again from the name rather than read from
    files.revision, so a database indexed before the parser was fixed gets the
    corrected values here without its files rows being rewritten (see
    SCHEMA_DOC_REVISIONS for why they are not). Committing is left to the caller.
    """
    rows = []
    for file_id, name, doc_number in conn.execute(
            "SELECT id, name, doc_number FROM files WHERE name != 'BASE_PATH'"):
        doc = doc_naming.parse(name or '')
        doc_id = doc.doc_id if doc is not None else ((doc_number or '').upper() or None)
        rev = parse_metadata(name or '')['revision']
        rows.append((file_id, doc_id, rev, _rev_rank(rev)))

    by_doc = collections.defaultdict(list)
    for file_id, doc_id, _rev, rank in rows:
        if doc_id:
            by_doc[doc_id].append((file_id, rank))
    latest = {}
    for members in by_doc.values():
        if len(members) == 1:
            latest[members[0][0]] = 1
            continue
        top = max((rank for _, rank in members if rank is not None), default=None)
        for file_id, rank in members:
            latest[file_id] = None if rank is None else int(rank == top)

    cur = conn.cursor()
    cur.execute("DELETE FROM doc_revisions")
    cur.executemany(
        "INSERT INTO doc_revisions (file_id, doc_id, revision, rev_rank, is_latest) "
        "VALUES (?,?,?,?,?)",
        [(file_id, doc_id, rev, rank, latest.get(file_id))
         for file_id, doc_id, rev, rank in rows]
    )
    return len(rows)

# ─────────────────────────────────────────────────────────────────────────────
#  SCANNED PDF DETECTOR  &  OCR
# ─────────────────────────────────────────────────────────────────────────────
DRAWING_KEYWORDS = {
    'p&id', 'pid', 'plan', 'section', 'elevation', 'detail',
    'arrangement', 'general arrangement', 'layout', 'schematic',
    'foundation', 'reinforcement', 'isometric', 'single line',
    'wiring', 'cable', 'duct', 'piping', 'boring log', 'geological',
}

def _is_drawing_file(filename):
    low = filename.lower()
    return any(kw in low for kw in DRAWING_KEYWORDS)

def _preprocess(img, scale=1):
    """Tăng chất lượng ảnh trước OCR. scale=2 giúp đọc font nhỏ/kỹ thuật tốt hơn."""
    from PIL import ImageFilter, ImageEnhance
    img = img.convert('L')
    if scale > 1:
        img = img.resize((img.width * scale, img.height * scale), resample=1)  # LANCZOS
    img = ImageEnhance.Contrast(img).enhance(2.0)
    img = img.filter(ImageFilter.SHARPEN)
    img = img.filter(ImageFilter.SHARPEN)   # sharpen 2 lần cho font CAD
    return img

def _page_image(page, dpi):
    """One PDF page rasterised to a PIL image, via PyMuPDF.

    This used to go through pdf2image, which is a thin wrapper around the
    poppler binary -- a non-Python install that has to be unpacked and put on
    PATH by hand. PyMuPDF renders the same pages and is already a dependency:
    extract_content below opens every PDF with it to read the text layer, so
    dropping poppler removes the only part of this OCR chain that pip could not
    install.

    It also removes a silent failure. The pdf2image import sat outside the try
    blocks below, so on a machine without it the ModuleNotFoundError escaped to
    the caller's handler, which returned is_scanned=0 -- every scanned PDF was
    stored carrying the literal text "[Error: No module named 'pdf2image']" and
    labelled as though it had a perfectly good text layer. Nothing reported a
    problem and there was no way to filter those files out afterwards to retry.
    """
    from PIL import Image
    pix = page.get_pixmap(dpi=dpi)
    # The pixels straight from the pixmap. Encoding them to PNG and decoding
    # that again gave the same image (checked pixel for pixel) for 0.16 s a
    # page -- 16% of the time an OCR'd page takes on the GPU.
    mode = {(1, 0): "L", (2, 1): "LA", (3, 0): "RGB", (4, 1): "RGBA"}.get(
        (pix.n, int(bool(pix.alpha))))
    if mode:
        return Image.frombytes(mode, (pix.width, pix.height), pix.samples)
    return Image.open(io.BytesIO(pix.tobytes("png")))   # e.g. CMYK: let PNG convert

# The OCR caps, OCR_MAX_PAGES_CPU and _GPU, and why they are what they are, are
# in build_files.


def _quiet_mupdf():
    """Keep MuPDF's complaints about malformed PDFs off the console. It prints
    a line per problem -- 3D annotations, colour profiles, broken xrefs -- by
    the hundred in a large build, burying anything that matters; the messages
    are still kept, for _mupdf_notes to put in the skip log."""
    try:
        import fitz
        fitz.TOOLS.mupdf_display_errors(False)
        fitz.TOOLS.mupdf_display_warnings(False)
        fitz.TOOLS.mupdf_warnings(reset=True)
    except Exception:
        pass


def _mupdf_notes():
    """MuPDF's messages since the last call, each once, and clear them."""
    try:
        import fitz
        text = fitz.TOOLS.mupdf_warnings(reset=True)
    except Exception:
        return []
    notes = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line and line not in notes:
            notes.append(line)
    return notes


class IndexingStopped(BaseException):
    """Raised by an on_page callback to abandon the document being read.

    A BaseException, so the extractors' `except Exception` handlers -- which
    turn real failures into "[OCR Error: ...]" text that is then indexed --
    let it through, and a stopped document is not stored half-read."""


def _tag_places(boxes, place) -> list:
    """[(tag_norm, x0, y0, x1, y1)] for the tags on one OCR'd page, for the
    tag_boxes table. place turns a rectangle in the boxes' frame into
    fractions of the page (see ocr_engine.ocr_image_read)."""
    return [(kks.norm(tag), *place(*rect)) for tag, rect in kks.located_tags(boxes)]


def _ocr_pages(pdf_path, max_pages=None, only=None, on_page=None, places=None, left=None):
    """OCR the pages of a printed document (commissioning, O&M, training).

    only, a set of page numbers, limits it to those pages -- the scanned pages
    of a PDF that is partly text layer; max_pages then caps how many of them
    are read, by default OCR_MAX_PAGES_GPU or _CPU for the engine in use, and
    left, a list, is given the page numbers the cap leaves unread.
    on_page(done, of) is called after each page; it may raise IndexingStopped.
    places, a dict, is given {page number: _tag_places} for the pages
    PaddleOCR read. Returns (pages, error): pages is a list of (page number,
    text), and error is set -- with pages empty -- when nothing at all could
    be read.
    """
    try:
        import fitz
        try:
            from core import ocr_engine
        except ImportError:
            import ocr_engine
        paddle = ocr_engine.use_paddle()
        if not paddle:
            import pytesseract
        if max_pages is None:
            max_pages = OCR_MAX_PAGES_GPU if paddle else OCR_MAX_PAGES_CPU
        pages, failed, first_err = [], 0, ''
        with fitz.open(pdf_path) as pdf:
            todo = [i for i in range(len(pdf)) if only is None or i + 1 in only]
            if left is not None:
                left.extend(i + 1 for i in todo[max_pages:])
            todo = todo[:max_pages]
            for i in todo:
                # Caught per page, not per document. The whole loop used to sit
                # inside the handler below, so a single unreadable page threw
                # away every page already read and the function returned
                # "[OCR Error: ...]" in place of the text. At 20 pages that lost
                # two minutes of work; at 150 it would lose a quarter of an hour
                # -- and index the document as a failure although 149 pages of
                # it had been read perfectly well.
                try:
                    if paddle:
                        boxes, place = ocr_engine.ocr_image_read(_page_image(pdf[i], 200))
                        text = '\n'.join(b[4] for b in boxes)
                        if places is not None:
                            places[i + 1] = _tag_places(boxes, place)
                    else:
                        text = pytesseract.image_to_string(
                            _preprocess(_page_image(pdf[i], 200), scale=2),
                            lang='eng', config='--psm 3 --oem 3')
                    text = kks.fix_ocr_text(text)
                except Exception as e:
                    failed += 1
                    first_err = first_err or f'{type(e).__name__}: {e}'
                    # Left in the text on purpose. A page dropped silently is
                    # indistinguishable from a page that was blank, which is the
                    # mistake this file has already been bitten by once.
                    text = f'[OCR failed on page {i + 1}: {e}]'
                pages.append((i + 1, text))
                if on_page is not None:
                    on_page(len(pages), len(todo))
        if pages and failed == len(pages):
            # Nothing was read. Report it as a document-level failure so
            # _write_skip_log lists the file and it can be retried, rather than
            # storing a page of error markers as if it were the document.
            return [], f"[OCR Error: all {failed} page(s) failed; {first_err}]"
        return pages, ''
    except Exception as e:
        return [], f"[OCR Error: {e}]"

def _rgb(frame):
    """A PIL image or TIFF frame as RGB, including 16-bit greyscale scans."""
    try:
        return frame.convert("RGB")
    except ValueError:
        return frame.convert("I").point(lambda v: v / 256).convert("L").convert("RGB")


def _ocr_titleblock(pdf_path):
    """OCR title block (góc dưới phải) – dùng cho bản vẽ kỹ thuật.
    DPI 300 + upscale 2x + psm 11 để đọc chính xác tag/code kiểu 10HFE30 BR001.
    """
    # psm 11: sparse text – tốt cho title block có text rải rác nhiều ô
    _CFG = '--psm 11 --oem 3'
    try:
        import fitz
        try:
            from core import ocr_engine
        except ImportError:
            import ocr_engine
        paddle = ocr_engine.use_paddle()
        if not paddle:
            import pytesseract
        with fitz.open(pdf_path) as pdf:
            if not len(pdf):
                return ''
            img = _page_image(pdf[0], 300)
        w, h = img.size
        # Crop: 55% bên phải, 38% phía dưới → vùng title block
        crop = img.crop((int(w * 0.45), int(h * 0.62), w, h))
        if paddle:
            text = ocr_engine.ocr_image_paddle(crop)
        else:
            text = pytesseract.image_to_string(_preprocess(crop, scale=2),
                                               lang='eng', config=_CFG)
        return f"[TITLE BLOCK]\n{kks.fix_ocr_text(text)}"
    except Exception as e:
        return f"[OCR Error: {e}]"

# Which pages are scans -- PAGE_TEXT_MIN, scanned_pages -- is in build_files.
# Scan samples this many pages of a longer PDF, evenly spread, to decide its
# "Cần OCR" count; reading every page of the folder's 316 PDFs took 87 s.
SCAN_SAMPLE_PAGES = 15


def mostly_scanned(n_scanned, n_pages):
    """is_scanned: at least half of the pages are scans."""
    return n_pages > 0 and n_scanned * 2 >= n_pages

# ─────────────────────────────────────────────────────────────────────────────
#  CONTENT EXTRACTORS
# ─────────────────────────────────────────────────────────────────────────────
# ── Drawing sheets (the "OCR drawings" tick) ─────────────────────────────────
# A P&ID exported from AutoCAD draws its text in SHX fonts, as strokes: its text
# layer holds the title block and nothing else (an A1 sheet: 126 words, no tag,
# 20,425 vector paths), so the page-by-page rule above never OCRs it. Measured
# over 152 A3-and-larger pages of the drawing folders: 48 were scans, about 40
# drew their text (a content stream of 300 KB and more, under 400 words, under
# 5 tags), 15 carried their tags as text, and the rest -- process flow and
# electrical diagrams of 500-1,000 words -- were real text without KKS tags.
# Telling them apart costs about 45 ms a page.
SHEET_MIN_SIDE = 1150        # pt; A3 is 1,191
SHEET_SCAN_MIN_SIDE = 1680   # pt; a scanned page this size (A2) is a drawing even
                             # when the file name does not say so
SHEET_STREAM_KB = 300
SHEET_WORDS_MAX = 400
SHEET_TAGS_MAX = 5
# Those rules also pass real-text sheets that happen to be sparse -- grounding
# layouts of 350 words read as "drawn", and OCR'd at 600 dpi only re-read their
# own text, 30 s a page. So a drawn sheet is first OCR'd at SHEET_PROBE_DPI,
# and read in full only when that finds tags its text layer lacks. Measured
# (new tag system parts found by the probe): the A1 test P&ID 20, a P&ID with
# real notes but drawn tags 4, grounding and process-flow sheets 0; the probe
# takes 1-6 s a sheet. At 200 dpi it caught no sheet that 150 misses.
#
# Linework can also sit in a Form XObject, with next to nothing in the page's
# own content stream: the Lot 1 drawings are exported that way. Such a sheet is
# always probed, however many words and tags its layer holds, because those say
# nothing about what is drawn: VP1-C-L1-P-L-25007 Rev.AB0 sheet 3 has 1,425
# words and 29 tags as text and 178 valve tags as strokes. Measured on 75
# sheets the rules above turned away: of the 24 with such a form the probe
# opened 5, holding 62 tags, passed over two holding 18, and opened none
# without a tag. To the other 51, OCR added 15 tags in all that _layer_tags
# had not already found in their text.
SHEET_PROBE_DPI = 150
SHEET_PROBE_MIN_TAGS = 2
# A sheet whose text layer is no more than a stamp is probed when it holds
# linework of any weight, drawn in the page or in a form. The Lot 1 isometrics
# (VP1-C-L1-P-GEN-15025) print "ASME B31.1 NBEP / SUPPORT : N/A / AS-BUILT /
# (390 / 3,713)", sometimes with a one-line note -- 51-300 characters, over
# PAGE_TEXT_MIN, so not a scan -- and draw their pipe, valve tags and
# "CONT. ON" lines in a 157-295 KB form, under SHEET_STREAM_KB: 412 of their
# sheets were never read. Over the library, of the 1,569 large pages under 300
# characters that no other rule reads, 644 hold under 100 KB of linework and
# 898 over 150, with 27 between; the 925 at 100 KB or more, in 101 files, are
# isometrics, instrument hook-ups, control logic and outline drawings -- and
# the probe sets aside any without tags.
SHEET_SPARSE_TEXT = 300      # characters
SHEET_SPARSE_KB = 100
# 300 and 600 dpi each read tags on a drawn sheet that the other misses:
# VP1-C-L1-P-L-25007 Rev.AB0 sheet 3 gave 525 full tags at 300, 485 at 600 and
# 567 together; the Lot 3 auxiliary boiler P&ID 12, 27 and 32. What only one of
# them reads is mostly real: of the 133 tags and system codes on 25007 that
# only one reading found, 127 are named by another document, and the 8 on the
# boiler sheet that no document names were all checked right on the sheet. On
# 30 random sheets of the library the 300 reading added 39 tags to 111 (one
# cause-and-effect matrix read none at 600 and 14 at 300); of the 38 looked
# up, 30 are named elsewhere and 7 are 00FCB15, in no document, most likely
# 00ECB15 with its E read as F. So a
# sheet read finer than MERGE_DPI is read at MERGE_DPI too, for 0.6 to 0.7 of
# the time again: the text stays the finer reading's, and the coarser one adds
# the tags it alone found to the [KKS] line and the tag places.
MERGE_DPI = 300
# Raised when the rules above change so that sheets they used to pass over are
# now read. sheet_checks holds the number each PDF was last read or looked at
# under; an incremental build looks again at the older ones (_sheets_missed).
#   1  sheets drawn in a form, or beside no more than a stamp of text; tags the
#      text layer holds as two labels
#   2  drawn sheets the probe turned away while it counted system parts alone:
#      a single line diagram names one board on every tag, so "20BBA13GS111"
#      and its 44 others were one part, under SHEET_PROBE_MIN_TAGS, and the
#      sheet was never read. The probe has compared whole tags since
#      WHOLE_TAG_PROBE; a file read under rules 1 from that day on has nothing
#      more to give (0 of 70 such sheets tried, against 18 of 70 read before).
#   3  sheets that were read, but with tags whose 0 OCR gave as an O, so that
#      they were no tags then and have no place in tag_boxes: read again for
#      their places alone (_misread_pages).
SHEET_RULES = 3
WHOLE_TAG_PROBE = '2026-12-15'
# A file that had pages read by OCR is not read again whole for the sheets
# these rules add: only they are read and added to it (add_sheets). Reading
# VP1-C-L1-P-GEN-15025 again for its 617 new sheets would OCR its 3,089 others
# again for the same text, about ten hours; adding them took 31 s to find and
# 12 s a sheet to read on the test copy.


# Raised when text_layer decodes more, or calls more pages lost: layer_checks
# holds the number each PDF's text layer was last checked under, and an
# incremental build looks again at the older ones (_damaged_layer, repair_layer).
#   1  pages whose text layer is a font's glyph numbers are decoded, or read by
#      OCR where they cannot be; until 2026-12-24 the numbers were stored as text
LAYER_RULES = 1


def _paddle_ready():
    """Sheets need PaddleOCR: putting tags together needs each label's box,
    which Tesseract's plain text does not give."""
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine
    return ocr_engine.use_paddle()


def _ocr_reader(load=False):
    """Which text reader OCR uses, as ocr_checks numbers them."""
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine
    return ocr_engine.generation(load)


def _form_kb(pdf, page):
    """Size of the drawing operators in the page's Form XObjects, in KB."""
    return sum(len(pdf.xref_stream(x[0]) or b'') for x in page.get_xobjects()) // 1024


def _stream_kb(pdf, page):
    """Size of the drawing operators in the page's own content stream, in KB."""
    return sum(len(pdf.xref_stream(x) or b'') for x in page.get_contents()) // 1024


def _drawn_on_page(pdf, page, text):
    """True for a sheet whose text layer is sparse beside its own linework."""
    if len(text.split()) >= SHEET_WORDS_MAX:
        return False
    if len({m.group(0) for m in kks.KKS_RE.finditer(text)}) >= SHEET_TAGS_MAX:
        return False
    return _stream_kb(pdf, page) >= SHEET_STREAM_KB


def _sparse_sheet(pdf, page, text):
    """True for a sheet whose text layer is no more than a stamp beside
    linework of any weight, wherever it is drawn."""
    return (len(text.strip()) < SHEET_SPARSE_TEXT
            and _stream_kb(pdf, page) + _form_kb(pdf, page) >= SHEET_SPARSE_KB)


def _sheet_kind(pdf, page, text, drawing_name=False):
    """'scan' or 'vector' for a page to OCR as a drawing sheet, else None."""
    long_side = max(page.rect.width, page.rect.height)
    if long_side < SHEET_MIN_SIDE:
        return None
    if len(text.strip()) < PAGE_TEXT_MIN:
        # A scanned A3 page of a report is still read as a page, at 200 dpi.
        return 'scan' if (drawing_name or long_side >= SHEET_SCAN_MIN_SIDE) else None
    if (_drawn_on_page(pdf, page, text) or _form_kb(pdf, page) >= SHEET_STREAM_KB
            or _sparse_sheet(pdf, page, text)):
        return 'vector'
    return None


def _scan_dpi(page, dpi):
    """A scanned sheet is rendered no finer than it was scanned, nor below 300."""
    try:
        px = max((max(im[2], im[3]) for im in page.get_images(full=True)), default=0)
        native = px / (max(page.rect.width, page.rect.height) / 72)
    except Exception:
        native = 0
    return int(min(dpi, max(300, native)))


# A P&ID with a real text layer still writes a tag as two labels, the system
# part over the equipment part, and the layer hands them over as separate lines
# -- "10LCA32", "AA001" -- which KKS_RE does not read as one tag. Two lines
# like that are what makes a sheet worth _layer_tags' look at the labels'
# positions (0.04 s a sheet). The fire protection P&IDs break it up further and
# write KKS's "=" before it: "=00SGC43", "AA", "006", or all six of "=", "00",
# "SGC", "43", "AA", "302" side by side.
_LOOSE_SYSTEM = re.compile(r'^[ \t]*=?(?:00|10|20)[A-HJ-NP-Z]{3}\d{2}[ \t]*$', re.MULTILINE)
_LOOSE_PART = re.compile(r'^[ \t]*[A-HJ-NP-Z]{2}(?:\d{3})?[ \t]*$', re.MULTILINE)
# Tag pieces and what they may make up once joined: an equipment part, a system
# part, or the whole tag.
_PIECE = re.compile(r'=|=?[0-9A-HJ-NP-Z]{1,7}')
_JOINED = re.compile(r'=?(?:(?:00|10|20)[A-HJ-NP-Z]{3}\d{2}(?:[A-HJ-NP-Z]{2}\d{3})?'
                     r'|[A-HJ-NP-Z]{2}\d{3})')


def _has_loose_labels(text):
    """True when the text holds a system part and an equipment part, each
    alone on its line."""
    return bool(_LOOSE_PART.search(text) and _LOOSE_SYSTEM.search(text))


def _join_pieces(boxes):
    """boxes with the pieces of a tag that touch each other on one line of
    print made one box again; anything else as it was."""
    starts = {}                          # left edge, in steps of 5 pt -> boxes
    for i, b in enumerate(boxes):
        if _PIECE.fullmatch(b[4]):
            starts.setdefault(int(b[0] // 5), []).append(i)
    after = {}                           # a piece -> the piece it runs on into
    for i in (i for found in starts.values() for i in found):
        x0, y0, x1, y1, _ = boxes[i]
        slack = 0.45 * (y1 - y0)
        near = (j for k in range(int((x1 - slack) // 5), int((x1 + slack) // 5) + 1)
                for j in starts.get(k, ()) if j != i and boxes[j][0] > x0)
        after[i] = min((j for j in near if abs(boxes[j][0] - x1) < slack
                        and abs(boxes[j][1] - y0) < slack and abs(boxes[j][3] - y1) < slack),
                       key=lambda j: abs(boxes[j][0] - x1), default=None)
    used, out = set(), []
    follows = set(after.values())
    for i in after:
        if i in follows:
            continue
        run = [i]
        while after[run[-1]] is not None:
            run.append(after[run[-1]])
        while len(run) > 1:              # the longest stretch that is a tag
            cut = next((n for n in range(len(run), 1, -1)
                        if _JOINED.fullmatch(''.join(boxes[j][4] for j in run[:n]))), 0)
            if cut and not used.intersection(run[:cut]):
                part = [boxes[j] for j in run[:cut]]
                out.append((min(b[0] for b in part), min(b[1] for b in part),
                            max(b[2] for b in part), max(b[3] for b in part),
                            ''.join(b[4] for b in part)))
                used.update(run[:cut])
            run = run[cut or 1:]
    return [b for i, b in enumerate(boxes) if i not in used] + out


def _layer_tags(page, text, lines=None):
    """(tags, spots) for the full tags a sheet's text layer holds only as two
    labels: the 'SYSTEM EQUIPMENT' strings its text does not already spell out,
    and every tag's place for the tag_boxes table. Both empty when there are none.
    lines, for a damaged layer, are its decoded ones (text_layer.Layer.lines).

    The labels are put together by kks.pair_tags, as on an OCR'd sheet, but the
    characters are the layer's own, so nothing is misread. Text coordinates are
    of the unrotated page while the pairing goes by what is above what, hence
    the rotation matrix: half of the sheets that gain tags here are stored
    turned by 90 or 270 degrees. Measured over the library's 57,000 current
    large sheets: 584 gain 5,405 tags, 4,354 of them named by another document
    too. On 19 P&IDs also read by OCR at 300 dpi, OCR added 5 tags to it."""
    if max(page.rect.width, page.rect.height) < SHEET_MIN_SIDE:
        return [], []
    boxes = _layer_labels(page, lines)
    spelt = {kks.norm(m.group(0))[:12] for m in kks.KKS_RE.finditer(text)}
    tags = [t for t in kks.pair_tags(boxes) if kks.norm(t) not in spelt]
    return (tags, _tag_places(boxes, _page_share(page, 72))) if tags else ([], [])


def _layer_labels(page, lines=None):
    """The labels of a page's text layer as OCR gives them: boxes (x0, y0, x1, y1,
    text), in points on the page as it is shown, the pieces of one tag in one box.
    lines as for _layer_tags."""
    import fitz
    if lines is None:
        lines = [(*line['bbox'], ' '.join(span['text'] for span in line['spans']))
                 for block in page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE)['blocks']
                 for line in block.get('lines', ())]
    boxes = []
    for *box, label in lines:
        if label.strip():
            r = fitz.Rect(box) * page.rotation_matrix
            boxes.append((r.x0, r.y0, r.x1, r.y1, label.strip()))
    return [(*b[:4], b[4].lstrip('=')) for b in _join_pieces(boxes)]


def _page_share(page, dpi):
    """Turns a rectangle in pixels of page rendered whole at dpi -- the frame
    of the boxes ocr_engine.read_regions gives back -- into page fractions."""
    w, h = page.rect.width * dpi / 72, page.rect.height * dpi / 72
    return lambda x0, y0, x1, y1: (x0 / w, y0 / h, x1 / w, y1 / h)


def _ocr_sheets(pdf_path, sheets, dpi, on_page=None, places=None, decoded=None):
    """OCR whole drawing sheets: {page no: text} for the sheets actually read;
    places, a dict, is given {page no: _tag_places} for the same sheets.

    sheets maps a page number to its _sheet_kind. A scanned sheet is read at
    dpi (no finer than its scan); a drawn one is probed first at
    SHEET_PROBE_DPI and read at dpi only when the probe finds tags its text
    layer lacks, in one piece or as two labels -- otherwise it is left out and
    keeps its text layer; decoded, {page no: text}, is that layer where it had to
    be decoded. One whose layer is 'lost' is read at dpi without a probe. Each
    sheet is rendered tile by tile from one display list (an A1 sheet at 600
    dpi would be about 800 MB as one image, and re-reading 20,000 paths for
    every tile is slow), read by PaddleOCR, side-by-side labels OCR read as
    one line split (kks.split_labels), and its two-line tags put back
    together by kks.pair_tags; they close the page's text as a
    "[KKS] tag | tag ..." line. A sheet read finer than MERGE_DPI is read
    again at MERGE_DPI for the tags only that reading finds. Measured on the
    MAW P&ID (A1, RTX 4060): 79 distinct full tags in 9.5 s at 300 dpi, 92 in
    16 s at 600. on_page(done, of, what) follows tile by tile and may raise
    IndexingStopped.
    """
    import fitz
    import numpy as np
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine

    def read(page, dl, at_dpi, tick):
        zoom = at_dpi / 72
        matrix = fitz.Matrix(zoom, zoom)

        def render(x0, y0, x1, y1):
            pix = dl.get_pixmap(matrix=matrix, alpha=False,
                                clip=fitz.Rect(x0 / zoom, y0 / zoom, x1 / zoom, y1 / zoom))
            a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
            return np.ascontiguousarray(a[..., :3])

        return ocr_engine.read_regions(int(page.rect.width * zoom),
                                       int(page.rect.height * zoom), render, tick)

    out = {}
    with fitz.open(pdf_path) as pdf:
        order = sorted(sheets)
        for k, no in enumerate(order, 1):
            page = pdf[no - 1]

            def tick(done, of, what='tile', _k=k):
                if on_page is not None:
                    on_page(done, of, f"drawing {_k}/{len(order)}, {what}")

            try:
                dl = page.get_displaylist()
                if sheets[no] == 'vector':
                    probe = kks.split_labels(read(page, dl, SHEET_PROBE_DPI,
                                                  lambda d, n: tick(d, n, 'probe')))
                    # Compared by system part and by whole tag: a sheet can
                    # name every system in its layer and draw all its valves.
                    t = (decoded or {}).get(no) or page.get_text('text')
                    layer = ({kks.norm(m.group(0)) for m in kks.KKS_RE.finditer(t)}
                             | {kks.norm(tag) for tag in _layer_tags(page, t)[0]})
                    parts = {p[:7] for p in (kks.fix_ocr_part(b[4]) for b in probe)
                             if p and len(p) >= 7} - {tag[:7] for tag in layer}
                    whole = ({kks.norm(tag)[:12] for tag in kks.pair_tags(probe)}
                             - {tag[:12] for tag in layer})
                    if max(len(parts), len(whole)) < SHEET_PROBE_MIN_TAGS:
                        continue          # drawn, but no tags in it: the text layer stands
                    at_dpi = dpi
                elif sheets[no] == 'lost':
                    at_dpi = dpi
                else:
                    at_dpi = _scan_dpi(page, dpi)
                with ocr_engine.drawing_mode(at_dpi):   # not for the 150-dpi probe
                    boxes = kks.split_labels(read(page, dl, at_dpi, tick))
                body = kks.fix_ocr_text('\n'.join(b[4] for b in ocr_engine.reading_order(boxes)))
                tags = set(kks.pair_tags(boxes))
                spots = _tag_places(boxes, _page_share(page, at_dpi))
                if at_dpi > MERGE_DPI:
                    # The coarser reading adds its tags, never its text.
                    with ocr_engine.drawing_mode(MERGE_DPI):
                        coarse = kks.split_labels(read(
                            page, dl, MERGE_DPI, lambda d, n: tick(d, n, f'{MERGE_DPI} dpi tile')))
                    tags |= set(kks.pair_tags(coarse))
                    have = {s[0] for s in spots}
                    spots += [s for s in _tag_places(coarse, _page_share(page, MERGE_DPI))
                              if s[0] not in have]
                tags = sorted(tags)
                out[no] = body + ('\n[KKS] ' + ' | '.join(tags) if tags else '')
                if places is not None:
                    places[no] = spots
            except Exception as e:
                out[no] = f'[OCR failed on sheet {no}: {e}]'
    return out


def _large(page):
    return max(page.rect.width, page.rect.height) >= SHEET_MIN_SIDE


# ── Pictures pasted on a sheet (picture_pages.insets) ────────────────────────
# What OCR read of them stands after the page's own text, opened by picture_pages.MARK.
# By that line such a page is told from one OCR read whole: its layer still stands for
# the rest of it (_after_layer, _inset_pages).
# Read as a scanned page is, whole up to ocr_engine.SINGLE_MAX pixels. Table 1 of
# VP1-C-L2-P-LAB-00001 gave its 58 tags at 100, 150 and 200 dpi alike, and 44 of
# them at 300 dpi, in tiles: a tag 420 px wide is cut where two of them meet, over
# 250 px. So a larger picture's tiles share PICTURE_OVERLAP instead, 76 mm of it. One
# past PICTURE_MAX, 1.5 m of a survey map, is read coarser: it is drawn in one piece.
PICTURE_DPI = 200
PICTURE_OVERLAP = 600
PICTURE_MAX = 12000


def _read_picture(image):
    """What OCR reads of a picture in a Word or PowerPoint file, closed by the "[KKS]"
    line of the tags in it as _ocr_sheets does; '' for one with next to no text, a
    photograph or a logo, which only its lines are looked for in."""
    import numpy as np
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine
    if len(ocr_engine.find_lines(np.array(image))) < picture_pages.INSET_LINES:
        return ''
    boxes = kks.split_labels(ocr_engine.ocr_image_read(image, PICTURE_OVERLAP)[0])
    tags = sorted(kks.pair_tags(boxes))
    return (kks.fix_ocr_text('\n'.join(b[4] for b in boxes))
            + ('\n[KKS] ' + ' | '.join(tags) if tags else ''))


def _pasted(pdf, nos, on_page=None):
    """picture_pages.insets of the pages nos that are large enough for a sheet."""
    tick = None if on_page is None else (
        lambda done, of: on_page(done, of, 'looking for pasted pictures, sheet'))
    return picture_pages.insets(pdf, [no for no in nos if _large(pdf[no - 1])], tick)


def _ocr_insets(pdf_path, found, on_page=None, places=None, layer=None, placed=()):
    """OCR the pictures pasted on sheets that stand by their text layer: {page no:
    text}, opened by picture_pages.MARK and closed by the "[KKS]" line of the tags in them
    as _ocr_sheets does. found is picture_pages.insets' answer. What the layer has of a
    picture already, a label typed over it, is left out.

    places is given {page no: _tag_places} for the pages with tags in their pictures,
    and with them the places of the layer's own tags, but on the pages placed, where
    they are known: what goes by the places of a page (tag_supply, on a single line
    diagram) takes them for all it has. layer: the text_layer.Layer of a damaged one.

    A picture that cannot be read is passed over; an error is raised when none can."""
    import fitz
    from PIL import Image
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine
    out, failed, first_err = {}, 0, None
    total = sum(map(len, found.values()))
    done = 0
    with fitz.open(pdf_path) as pdf:
        for no in sorted(found):
            page, texts, tags, spots = pdf[no - 1], [], set(), []
            words, share = picture_pages.layer_words(page), _page_share(page, 72)
            for x0, y0, x1, y1 in found[no]:
                w, h = x1 - x0, y1 - y0
                try:
                    zoom = min(PICTURE_DPI / 72, PICTURE_MAX / max(w, h))
                    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False,
                                          clip=fitz.Rect(x0, y0, x1, y1), colorspace=fitz.csRGB)
                    boxes, at = ocr_engine.ocr_image_read(
                        Image.frombytes('RGB', (pix.width, pix.height), pix.samples),
                        PICTURE_OVERLAP)
                except Exception as e:
                    failed, first_err = failed + 1, first_err or e
                    continue

                def on_sheet(*box, _at=at, _x=x0, _y=y0, _w=w, _h=h):
                    a, b, c, d = _at(*box)       # shares of the picture
                    return _x + a * _w, _y + b * _h, _x + c * _w, _y + d * _h

                boxes = kks.split_labels([
                    b for b in boxes if not picture_pages.layers_own(on_sheet(*b[:4]), words)])
                texts += [b[4] for b in boxes]
                tags.update(kks.pair_tags(boxes))
                spots += _tag_places(boxes, lambda *box: share(*on_sheet(*box)))
                done += 1
                if on_page is not None:
                    on_page(done, total, 'pasted picture')
            if not any(t.strip() for t in texts):
                continue
            out[no] = (f"{picture_pages.MARK}\n" + kks.fix_ocr_text('\n'.join(texts))
                       + ('\n[KKS] ' + ' | '.join(sorted(tags)) if tags else ''))
            if places is not None and spots:
                if no not in placed:
                    lines = (layer.lines(page) if layer is not None and no in layer.fixed
                             else None)
                    spots += _tag_places(_layer_labels(page, lines), share)
                places[no] = places.get(no, []) + spots
    if failed and failed == total:
        raise first_err
    return out


def _pictured(pdf, layers, drawing_name, dpi, on_page=None):
    """{page no: 'page' or 'scan'} for the pages of layers, {page no: text layer},
    that are a picture of a page (picture_pages): 'scan' for one to read as a drawing
    sheet at dpi, as _sheet_kind would were there no text beside it."""
    tick = None if on_page is None else (
        lambda done, of: on_page(done, of, 'looking for scans, page'))
    return {no: _picture_kind(pdf, no, drawing_name, dpi)
            for no in picture_pages.find(pdf, layers, tick)}


def _picture_kind(pdf, no, drawing_name, dpi):
    """How _pictured has a page read: 'scan', a drawing sheet, or 'page'."""
    return (dpi and _sheet_kind(pdf, pdf[no - 1], '', drawing_name)) or 'page'


def _layer_pages(pdf, on_page=None):
    """([(page no, text)], text_layer.Layer or None): the text layer of every
    page, a damaged one decoded where it can be. The Layer says which pages were,
    and which are lost to it."""
    pages, damaged = [], []
    for i, page in enumerate(pdf):
        t, unnamed = text_layer.page_text(page)
        pages.append((i + 1, t))
        # Under PAGE_TEXT_MIN it is a scan with a stamp, read by OCR anyway.
        if len(t.strip()) >= PAGE_TEXT_MIN and (unnamed or text_layer.garbled(t)):
            damaged.append(i + 1)
    if not damaged:
        return pages, None
    layer = text_layer.Layer(pdf, damaged, _layer_tick(on_page))
    return [(no, layer.fixed.get(no, t)) for no, t in pages], layer


def _with_layer_tags(pdf, pages, layer):
    """(pages, {page no: spots}): the text layer's pages, each closed by the
    "[KKS]" line of the tags its labels spell in two parts (_layer_tags), and
    those tags' places. layer: the text_layer.Layer of a damaged one, or None."""
    decoded = layer.fixed if layer is not None else {}
    pages, spots = list(pages), {}
    for i, (no, t) in enumerate(pages):
        if not _has_loose_labels(t):        # no need to load the page
            continue
        tags, at = _layer_tags(pdf[no - 1], t,
                               layer.lines(pdf[no - 1]) if no in decoded else None)
        if tags:
            pages[i] = (no, f"{t.rstrip()}\n[KKS] {' | '.join(tags)}")
            spots[no] = at
    return pages, spots


def _layer_tick(on_page):
    return None if on_page is None else (
        lambda done, of: on_page(done, of, 'damaged text layer, page'))


def extract_content(file_path, use_ocr=True):
    """
    Trả về (content_text, is_scanned, page_count)
    """
    content, is_scanned, _ocr, page_count, _pages = extract_pages(file_path, use_ocr)
    return content, is_scanned, page_count


def extract_pages(file_path, use_ocr=True, on_page=None, drawing_dpi=0, places=None,
                  info=None):
    """extract_content plus the text of each page: (content, is_scanned, ocr,
    page_count, pages). on_page(done, of[, what]) follows the OCR of a PDF's
    scanned pages and may raise IndexingStopped to abandon the file. places,
    a dict, is given {page number: [(tag_norm, x0, y0, x1, y1)]} -- where each
    page PaddleOCR read shows its tags, for the tag_boxes table. info, a dict,
    is given 'drawing_dpi' when drawing sheets were read, for files.drawing_dpi,
    'sheet_rules' when a PDF's sheets were looked for and none failed, for
    sheet_checks, 'ocr_left' -- the page numbers -- when the OCR cap left pages
    unread, for the skip log, 'layer_rules' when a PDF's text layer was checked
    for damage and nothing of it is left to read, for layer_checks, 'layer', the
    pages of a damaged one that were (decoded, read by OCR), 'pictures', the
    page numbers, when it was looked through for pictures of a page (picture_pages),
    for picture_checks, 'insets', those of the sheets with a picture pasted on them
    that was read, and 'pictures_error' when either failed.

    A page whose text layer is a font's glyph numbers instead of text is decoded
    where that can be proved right, and read by OCR where it cannot
    (text_layer); with OCR off it keeps the layer as it is. A page that is a
    picture with a little text beside it (picture_pages) is read by OCR as a
    scanned one is, and keeps that text before what OCR reads. So does a sheet with
    pictures pasted on it, of which only the pictures are read (_ocr_insets).

    drawing_dpi, when set (the "OCR drawings" tick), also OCRs whole drawing
    sheets at that resolution -- pages _sheet_kind recognises, including AutoCAD
    sheets whose text is drawn -- and an image's text is read with its tags
    put back together (see _ocr_sheets).

    A Word or PowerPoint file (office_text) gives info 'office_rules', the
    office_text.RULES it was read under, below 0 when its pictures were not looked
    at, 'pictures', the slides with a picture that was read, and 'pictures_error'.

    is_scanned is 1 when at least half of a PDF's pages are scans (see
    PAGE_TEXT_MIN), and for an image. ocr counts the pages whose text the OCR
    engine produced: the scanned pages of a PDF (all of them, or only those of
    a mostly-text PDF) and the sheets with a picture on them that was read; 1 for a
    drawing's title block or an image; the slides with a picture that was read, in Word
    the pictures; and 0 for a text-layer PDF, scans left un-OCR'd, every other
    born-digital format and any extraction error. So is_scanned says "looks scanned",
    ocr "how much we read by OCR".

    pages is a list of (page number, text) for PDFs, slide decks and images,
    and None for formats that have no pages or when extraction failed. The
    content is exactly the pages joined with newlines. A drawing sheet's text
    may end in a "[KKS] tag | tag ..." line: the tags its labels spell in two
    parts, put together from the text layer (_layer_tags) or by OCR.
    """
    ext = os.path.splitext(file_path)[1].lower()
    file_path = _fs_path(file_path)   # survive paths over the Windows 260 cap

    # ── PDF ──────────────────────────────────────────────────────────────────
    if ext == '.pdf':
        try:
            import fitz
            sheets, lost, decoded, pictured, insets = {}, {}, {}, {}, {}
            with fitz.open(file_path) as pdf:
                page_count = len(pdf)
                pages, layer = _layer_pages(pdf, on_page)
                if layer is not None:
                    decoded = layer.fixed
                    lost = dict(layer.lost) if use_ocr else {}
                    if info is not None and decoded:
                        info['layer'] = (len(decoded), 0)
                if info is not None and (use_ocr or layer is None or not layer.lost):
                    info['layer_rules'] = LAYER_RULES        # until a page is left unread
                # Judged on the text the PDF has: a page whose layer is lost is no
                # scan, though it is read as one.
                thin = scanned_pages(pages)
                if lost:
                    pages = [(no, lost.get(no, t)) for no, t in pages]
                drawing_name = _is_drawing_file(os.path.basename(file_path))
                if use_ocr and (drawing_dpi or not drawing_name) and _paddle_ready():
                    # With "OCR drawings" off a drawing keeps to its title block.
                    skip = set(thin) | set(lost)
                    info = {} if info is None else info
                    try:
                        pictured = _pictured(
                            pdf, {no: t for no, t in pages if no not in skip},
                            drawing_name, drawing_dpi, on_page)
                        info['pictures'] = sorted(pictured)
                        insets = _pasted(pdf, [no for no, _ in pages
                                               if no not in skip and no not in pictured], on_page)
                    except Exception as e:       # the text there is stays, and is indexed
                        info['pictures_error'] = f'{type(e).__name__}: {e}'
                if drawing_dpi and use_ocr and _paddle_ready():
                    if info is not None:
                        info['sheet_rules'] = SHEET_RULES    # until a sheet fails
                    for no, t in pages:
                        kind = _sheet_kind(pdf, pdf[no - 1], t, drawing_name)
                        if no in lost:
                            kind = 'lost' if _large(pdf[no - 1]) else None
                        if kind:
                            sheets[no] = kind
                # Judged, like thin, on the text as the PDF has it, before the
                # tags below are added to it.
                pages, layer_spots = _with_layer_tags(pdf, pages, layer)
            if places is not None:
                places.update(layer_spots)
            text = '\n'.join(t for _, t in pages)

            # Decided page by page. The whole file used to count as text layer
            # once it held 50 characters anywhere, so a 156-page scan whose one
            # typed page was the cover went un-OCR'd and was indexed as 680
            # characters -- seven such files, 1,375 pages, in a single folder.
            scanned = 1 if mostly_scanned(len(thin), page_count) else 0
            if not thin and not sheets and not lost and not pictured and not insets:
                return text, 0, 0, page_count, pages        # text layer throughout
            if not use_ocr:
                return text, scanned, 0, page_count, pages  # scans left un-OCR'd

            # Caught here rather than left to the handler below, which answers
            # is_scanned=0. A mostly scanned PDF has no usable text layer no
            # matter what OCR then does with it, and recording it as though it
            # had one is the one error there is no recovering from: the file
            # looks indexed, reads as empty, and cannot be listed again to retry.
            # A mostly-text PDF whose scanned pages fail keeps its text layer.
            try:
                rest = set(thin) | set(lost)
                if not sheets and drawing_name:
                    # A drawing with no sheet large enough for _sheet_kind to
                    # catch -- an A4 schematic, a small scanned diagram. Its
                    # tags are drawn on the sheet, not in a text layer.
                    if not scanned:
                        # Its few scanned pages are read as pages. They used to be
                        # passed over: 27 of the 122 of "Technical Data Sheet for MV
                        # Busduct", a drawing by the "duct" in its name.
                        if not drawing_dpi:
                            if not lost:
                                return text, 0, 0, page_count, pages
                            rest = set(lost)
                    elif not drawing_dpi:
                        # "OCR drawings" off: a drawing keeps only its title block.
                        tb = _ocr_titleblock(file_path)
                        if tb.startswith('[OCR Error:'):
                            return tb, 1, 0, page_count, None
                        return tb, 1, 1, page_count, [(1, tb)]
                    else:
                        # "OCR drawings" on: OCR every page as a sheet, at the chosen
                        # resolution capped per page to its own scan dpi.
                        sheets = {no: 'scan' for no, _ in pages}
                for no, kind in pictured.items():
                    if kind == 'page':
                        rest.add(no)
                    else:                    # a drawn sheet is then read without the probe
                        sheets[no] = 'lost' if sheets.get(no) == 'vector' else kind
                by_page = {}
                rest -= set(sheets)
                if rest:
                    left = []
                    read, error = _ocr_pages(file_path, only=rest, on_page=on_page,
                                             places=places, left=left)
                    if left and info is not None:
                        info['ocr_left'] = left      # past the cap: named in the skip log
                        if set(left) & set(lost):
                            info.pop('layer_rules', None)
                    if error and not sheets:
                        if scanned:
                            return error, 1, 0, page_count, None
                        return text, 0, 0, page_count, pages
                    by_page.update(read)
                if sheets:
                    read_sheets = _ocr_sheets(file_path, sheets, drawing_dpi, on_page, places,
                                              decoded)
                    by_page.update(read_sheets)
                    # A failed sheet does not count: a later build should try it again.
                    if info is not None:
                        failed = [t.startswith('[OCR failed') for t in read_sheets.values()]
                        if not all(failed):
                            info['drawing_dpi'] = drawing_dpi
                        if any(failed):
                            info.pop('sheet_rules', None)
                    if places is not None:
                        # A sheet with both: OCR's places, and the layer's for
                        # the tags OCR did not read.
                        for no, spots in layer_spots.items():
                            ocrd = places.get(no, [])
                            if ocrd is not spots:
                                read = {s[0] for s in ocrd}
                                places[no] = ocrd + [s for s in spots if s[0] not in read]
                # Of the sheets that stand by their text layer after all -- the probe
                # turns some away -- the pictures pasted on them.
                insets = {no: at for no, at in insets.items() if no not in by_page}
                pasted = {}
                if insets:
                    try:
                        pasted = _ocr_insets(file_path, insets, on_page, places, layer,
                                             layer_spots)
                        info['insets'] = sorted(pasted)
                    except Exception as e:
                        info['pictures_error'] = f'{type(e).__name__}: {e}'
                merged = []
                for no, layer in pages:
                    if no in pasted:
                        merged.append((no, f"{layer.rstrip()}\n{pasted[no]}"))
                    elif no not in by_page:
                        merged.append((no, layer))
                    elif layer.strip():
                        # Keep the little the layer had (a stamp, a note) verbatim;
                        # OCR may read it less exactly.
                        merged.append((no, f"{layer.strip()}\n{by_page[no]}"))
                    else:
                        merged.append((no, by_page[no]))
                n_ocr = len(pasted) + sum(
                    1 for t in by_page.values() if not t.startswith('[OCR failed'))
                if info is not None and lost:
                    info['layer'] = (len(decoded), sum(
                        1 for no in lost if not by_page.get(no, '[OCR failed').startswith('[OCR failed')))
                return ('\n'.join(t for _, t in merged), scanned, n_ocr,
                        page_count, merged)
            except Exception as e:
                if info is not None:
                    info.pop('sheet_rules', None)
                if scanned:
                    return f"[OCR Error: {e}]", 1, 0, page_count, None
                return text, 0, 0, page_count, pages

        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    # ── WORD, POWERPOINT ─────────────────────────────────────────────────────
    elif ext in office_text.EXTENSIONS:
        try:
            read = office_text.read(
                file_path, _read_picture if use_ocr and _paddle_ready() else None,
                on_page and (lambda done, of: on_page(done, of, 'picture')))
            if info is not None:
                # Below 0: read under these rules, but for the pictures.
                info['office_rules'] = office_text.RULES * (-1 if read.left else 1)
                info['pictures'] = read.pictured
                if read.error:
                    info['pictures_error'] = read.error
            return (read.content, 0, len(read.pictured) or read.n_pictures, read.n_slides,
                    read.pages)
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    # ── EXCEL ────────────────────────────────────────────────────────────────
    elif ext == '.xlsx':
        try:
            from openpyxl import load_workbook
            wb = load_workbook(file_path, read_only=True, data_only=True)
            rows = []
            for sheet in wb.sheetnames:
                ws = wb[sheet]
                rows.append(f"[Sheet: {sheet}]")
                for row in ws.iter_rows(values_only=True):
                    cells = [str(c) for c in row if c is not None and str(c).strip() not in ('', 'None')]
                    if cells:
                        rows.append('\t'.join(cells))
            return '\n'.join(rows), 0, 0, 0, None
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    # ── IMAGES ───────────────────────────────────────────────────────────────
    elif ext in ('.jpg', '.jpeg', '.png', '.tif', '.tiff'):
        # An image is all scan. It used to go to Tesseract even with PaddleOCR on
        # the GPU, and on a machine without tesseract.exe every image was stored
        # as an "[Error: ...]" line. A multi-page TIFF is read frame by frame.
        try:
            from PIL import Image, ImageSequence
            try:
                from core import ocr_engine
            except ImportError:
                import ocr_engine
            paddle = ocr_engine.use_paddle()
            if not paddle:
                import pytesseract
            cap = OCR_MAX_PAGES_GPU if paddle else OCR_MAX_PAGES_CPU
            with Image.open(file_path) as img:
                frames = [_rgb(f) for _, f in zip(range(cap), ImageSequence.Iterator(img))]
                n_frames = getattr(img, 'n_frames', 1)
            if n_frames > cap and info is not None:
                info['ocr_left'] = list(range(cap + 1, n_frames + 1))
            pages = []
            for no, frame in enumerate(frames, 1):
                tags = []
                if paddle:
                    boxes, place = ocr_engine.ocr_image_read(frame)
                    text = '\n'.join(b[4] for b in boxes)
                    if drawing_dpi:              # a scanned drawing: its tags as well
                        tags = kks.pair_tags(boxes)
                    if places is not None:
                        places[no] = _tag_places(boxes, place)
                else:
                    text = pytesseract.image_to_string(_preprocess(frame), lang='eng',
                                                       config='--psm 3')
                text = kks.fix_ocr_text(text)
                pages.append((no, text + ('\n[KKS] ' + ' | '.join(tags) if tags else '')))
                if on_page is not None:
                    on_page(no, len(frames))
            return '\n'.join(t for _, t in pages), 1, len(pages), len(pages), pages
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    # ── TEXT / CSV / JSON / HTML ──────────────────────────────────────────────
    elif ext == '.txt':
        try:
            with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                return f.read(), 0, 0, 0, None
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    elif ext == '.csv':
        try:
            rows = []
            with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                for row in csv.reader(f):
                    rows.append(', '.join(row))
            return '\n'.join(rows), 0, 0, 0, None
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    elif ext == '.json':
        try:
            with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                data = json.load(f)
            return json.dumps(data, indent=2, ensure_ascii=False), 0, 0, 0, None
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    elif ext in ('.html', '.htm', '.md'):
        try:
            from bs4 import BeautifulSoup
            with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                return BeautifulSoup(f, 'html.parser').get_text(), 0, 0, 0, None
        except Exception as e:
            return f"[Error: {e}]", 0, 0, 0, None

    return None, 0, 0, 0, None   # định dạng không hỗ trợ


# ─────────────────────────────────────────────────────────────────────────────
#  DATABASE HELPERS
# ─────────────────────────────────────────────────────────────────────────────
# How long a build waits for the database when another program is reading it.
# A commit needs it to itself for a moment, and SQLite's own 5 s were not
# enough: one query of three minutes over chunks, from another program, ended
# a build of many hours with "database is locked".
BUILD_WAIT = 600


def init_db(db_file, wait=5):
    conn = sqlite3.connect(db_file, timeout=wait)
    cur  = conn.cursor()
    # Connection-level only, so nothing about the database file changes: a
    # reader that opens it with mode=ro still sees an ordinary rollback-journal
    # database. WAL would be faster here but it persists in the file, and both
    # db_query.py and the Data Brain tab open this database read-only.
    # FULL, not NORMAL: in rollback-journal mode NORMAL leaves a small chance
    # that a power cut at the wrong moment corrupts the file -- a build runs for
    # hours, often overnight -- and its extra syncs cost nothing beside OCR.
    cur.execute("PRAGMA synchronous=FULL")
    cur.execute("PRAGMA temp_store=MEMORY")
    cur.execute("PRAGMA cache_size=-65536")      # 64 MB of page cache
    cur.execute(SCHEMA_FILES)
    # files.ocr was added later; an older database gets it here (0 = unknown /
    # not OCR'd -- a rebuild fills it in properly).
    if 'ocr' not in {row[1] for row in cur.execute("PRAGMA table_info(files)")}:
        cur.execute("ALTER TABLE files ADD COLUMN ocr INTEGER DEFAULT 0")
    if 'drawing_dpi' not in {row[1] for row in cur.execute("PRAGMA table_info(files)")}:
        cur.execute("ALTER TABLE files ADD COLUMN drawing_dpi INTEGER DEFAULT 0")
        # A PDF whose text ends a page with the [KKS] line had sheets read by
        # "OCR drawings", at a resolution nobody wrote down.
        cur.execute("UPDATE files SET drawing_dpi = -1 WHERE type = '.pdf' "
                    "AND instr(content, char(10) || '[KKS] ') > 0")
    cur.execute(SCHEMA_FTS)
    cur.execute(SCHEMA_TRIGGER_INSERT)
    cur.execute(SCHEMA_TRIGGER_DELETE)
    cur.execute(SCHEMA_TRIGGER_UPDATE)
    cur.execute(SCHEMA_CHUNKS)
    have = {row[1] for row in cur.execute("PRAGMA table_info(chunks)")}
    for col in CHUNK_PAGE_COLUMNS:
        if col not in have:
            cur.execute(f"ALTER TABLE chunks ADD COLUMN {col} INTEGER")
    cur.execute(SCHEMA_CHUNKS_IDX)
    cur.execute(SCHEMA_CHUNKS_FTS)
    cur.execute(SCHEMA_CHUNKS_TRIGGER_I)
    cur.execute(SCHEMA_CHUNKS_TRIGGER_D)
    cur.execute(SCHEMA_CHUNKS_TRIGGER_U)
    cur.execute(SCHEMA_CHUNK_VECTORS)
    cur.execute(SCHEMA_SEMANTIC_META)
    cur.execute(SCHEMA_VECTORS_TRIGGER_D)
    for stmt in (SCHEMA_FILES_IDX + SCHEMA_DOC_REVISIONS + SCHEMA_KKS + SCHEMA_TAG_BOXES
                 + SCHEMA_SHEET_CHECKS + SCHEMA_LAYER_CHECKS + SCHEMA_PICTURE_CHECKS
                 + SCHEMA_OCR_CHECKS + SCHEMA_INTERRUPTED):
        cur.execute(stmt)
    conn.commit()
    return conn

def get_indexed_state(conn):
    """path -> (file_size_kb, indexed_date, drawing_dpi, id, pages read by OCR,
    sheet rules, page count, layer rules, OCR reader, picture rules) for everything
    already indexed. A file read under sheet rules 1 by the probe that compares whole tags
    counts as read under 2."""
    cur = conn.cursor()
    cur.execute("SELECT path, file_size_kb, indexed_date, drawing_dpi, id, ocr, "
                "CASE WHEN s.rules = 1 AND indexed_date >= ? THEN 2 ELSE s.rules END, "
                "page_count, l.rules, o.reader, p.rules FROM files "
                "LEFT JOIN sheet_checks s ON s.file_id = id "
                "LEFT JOIN layer_checks l ON l.file_id = id "
                "LEFT JOIN ocr_checks o ON o.file_id = id "
                "LEFT JOIN picture_checks p ON p.file_id = id",
                (WHOLE_TAG_PROBE,))
    return {row[0]: (row[1], row[2], row[3] or 0, row[4], row[5] or 0, row[6] or 0,
                     row[7] or 0, row[8] or 0, row[9] or 0, row[10] or 0)
            for row in cur.fetchall()}


def mark_sheets(conn, file_id, rules):
    """Record the SHEET_RULES a file's sheets were looked for under; 0 = not."""
    conn.execute("INSERT OR REPLACE INTO sheet_checks (file_id, rules) VALUES (?, ?)",
                 (file_id, rules))


def mark_layer(conn, file_id, rules):
    """Record the LAYER_RULES a PDF's text layer was checked under; 0 = not."""
    conn.execute("INSERT OR REPLACE INTO layer_checks (file_id, rules) VALUES (?, ?)",
                 (file_id, rules))


def mark_pictures(conn, file_id, rules, pages=()):
    """Record the picture_pages.RULES a PDF was looked through under, 0 = not, and
    the pages read by OCR for it; of a Word or PowerPoint file the office_text.RULES
    it was read under, below 0 without its pictures, and the slides with one read."""
    conn.execute("INSERT OR REPLACE INTO picture_checks (file_id, rules, pages) "
                 "VALUES (?, ?, ?)", (file_id, rules, json.dumps(sorted(pages))))


def mark_reader(conn, file_id, reader):
    """Record the reader a file's pages were read by OCR with (ocr_checks). Any
    of them read ahead for "Read old scans again" are of no more use."""
    conn.execute("INSERT OR REPLACE INTO ocr_checks (file_id, reader) VALUES (?, ?)",
                 (file_id, reader))
    conn.execute("DELETE FROM reread_pages WHERE file_id = ?", (file_id,))


def _finer_drawings(full_path, state, dpi):
    """True when a file the index already holds unchanged should still be read
    again: its drawing sheets were read at a lower "OCR drawings" resolution
    than dpi -- including not at all (drawing_dpi 0), a drawing that was
    indexed with "OCR drawings" off and so kept only its title block -- and
    reading them at dpi can see more. A drawn sheet always can; a scanned one
    only up to the resolution it was scanned at, so a 300-dpi scan is not read
    again for nothing. The 0 case is limited to files whose name marks them a
    drawing, so unchanged text documents and scanned reports (also 0) are not
    reopened on every incremental run. Unreadable counts as yes."""
    was = state[2] if state and len(state) > 2 else 0
    if not dpi or not full_path.lower().endswith('.pdf'):   # "OCR drawings" off
        return False
    if was < 0:
        was = UNRECORDED_DRAWING_DPI
    drawing_name = _is_drawing_file(os.path.basename(full_path))
    if not was:
        # Its drawing sheets were never read. Read them now, but only for a
        # file the name marks a drawing -- otherwise every unchanged text
        # document and scanned report at drawing_dpi 0 would be opened and its
        # pages scanned on every incremental run, for nothing. One that was
        # looked at had no sheet to read; what newer rules find in it,
        # _sheets_missed adds.
        if not drawing_name or state[5]:
            return False
    elif was >= dpi:
        return False
    try:
        import fitz
        with fitz.open(_fs_path(full_path)) as pdf:
            pages, any_sheet = [], False
            for i in range(pdf.page_count):
                page = pdf[i]
                t = page.get_text('text')
                pages.append((i + 1, t))
                kind = _sheet_kind(pdf, page, t, drawing_name)
                if kind:
                    any_sheet = True
                if kind == 'vector' or (kind == 'scan' and
                                        _scan_dpi(page, dpi) > _scan_dpi(page, was)):
                    return True
            # A drawing with no sheet _sheet_kind catches (an A4 schematic): the
            # build OCRs every page as a scan when "OCR drawings" is on, so read
            # it again when those scans can be read finer than they were.
            if drawing_name and not any_sheet:
                thin = scanned_pages(pages)
                if mostly_scanned(len(thin), len(pages)):
                    return any(_scan_dpi(pdf[no - 1], dpi) > _scan_dpi(pdf[no - 1], was)
                               for no in thin)
        return False
    except Exception:
        return True


def _misread_pages(conn, file_id):
    """The pages OCR read whose stored text holds SHEET_PROBE_MIN_TAGS whole
    tags or more that only kks.fix_ocr_text's repair for a one-piece tag
    reads, and that have no place in tag_boxes."""
    placed = {}
    for no, tag in conn.execute(
            "SELECT page, substr(tag_norm, 1, 12) FROM tag_boxes WHERE file_id = ?", (file_id,)):
        placed.setdefault(no, set()).add(tag)

    def tags(text):
        return {n[:12] for n in (kks.norm(m.group(0)) for m in kks.KKS_RE.finditer(text))
                if len(n) >= 12}
    found = {}
    for no, text in conn.execute("SELECT page_start, content FROM chunks "
                                 "WHERE file_id = ? AND page_start = page_end", (file_id,)):
        if no in placed:
            fixed = kks.fix_ocr_text(text)
            if fixed != text:
                found.setdefault(no, set()).update(tags(fixed) - tags(text) - placed[no])
    return {no for no, got in found.items() if len(got) >= SHEET_PROBE_MIN_TAGS}


def _sheets_missed(conn, full_path, state, dpi):
    """What to do with an unchanged PDF that was read under older SHEET_RULES,
    when the present ones find more in it -- see SHEET_RULES: a list of the
    page numbers to look at, to read only those (add_sheets); 'all', to read
    it again whole, when it was never looked at and OCR read none of its pages
    before, so that nothing is read twice either way; else None. A file with
    nothing more is marked as looked at, so this happens once a file.

    Only with "OCR drawings" on, at no lower resolution than the file was read
    at: reading it again must not lose what OCR gave it."""
    if not dpi or not full_path.lower().endswith('.pdf') or state[5] >= SHEET_RULES:
        return None
    was = UNRECORDED_DRAWING_DPI if state[2] < 0 else state[2]
    if dpi < was or not _paddle_ready():
        return None
    row = conn.execute("SELECT content FROM files WHERE id = ?", (state[3],)).fetchone()
    content = row[0] or '' if row else ''
    misread = _misread_pages(conn, state[3])
    if state[5] == 2 and not misread:    # no need to open it
        mark_sheets(conn, state[3], SHEET_RULES)
        return None
    first = not state[5]                 # not looked at under rules 1 either
    labels = first and _has_loose_labels(content)
    # A drawn sheet is read only for its tags, so one that was read has places.
    read = {no for no, in conn.execute(
        "SELECT DISTINCT page FROM tag_boxes WHERE file_id = ?",
        (state[3],))} - _inset_pages(conn, state[3])
    missed = []
    try:
        import fitz
        with fitz.open(_fs_path(full_path)) as pdf:
            drawing_name = _is_drawing_file(os.path.basename(full_path))
            for i in range(pdf.page_count):
                box = pdf.page_cropbox(i)
                if max(box.width, box.height) < SHEET_MIN_SIDE:
                    continue
                page = pdf[i]
                # Every sheet the first rules passed over has this much linework.
                if (not labels and i + 1 not in misread
                        and _stream_kb(pdf, page) + _form_kb(pdf, page) < SHEET_SPARSE_KB):
                    continue
                t = page.get_text('text')
                if i + 1 in misread:
                    if _sheet_kind(pdf, page, t, drawing_name):
                        missed.append(i + 1)
                elif state[5] < 2 and len(t.strip()) >= PAGE_TEXT_MIN and (
                        i + 1 not in read if _drawn_on_page(pdf, page, t)
                        else first and _sheet_kind(pdf, page, t, drawing_name) == 'vector'):
                    missed.append(i + 1)
                elif (labels and _has_loose_labels(t)
                      and any(tag not in content for tag in _layer_tags(page, t)[0])):
                    missed.append(i + 1)
    except Exception:
        return None                      # not marked: looked at again next time
    if not missed:
        mark_sheets(conn, state[3], SHEET_RULES)
        return None
    return 'all' if first and not state[4] else missed


def _ocr_left(full_path, state, use_ocr):
    """The scanned pages of an indexed, unchanged PDF that a lower OCR cap than
    the one in force left unread: (to read, still left) -- the pages to add
    (add_scanned_pages), as many as the cap now allows, and those past it -- or
    None. A PDF whose OCR read exactly one of the caps of before
    (OCR_CAPS_BEFORE) was most likely cut off at it, so its scanned pages after
    the first files.ocr are the ones left. Three of the library's reports were
    cut off at 1,000. One that had just that many scanned pages gives None and
    is looked at again by every build, at the cost of reading its text layer:
    about a second for each of the library's two such manuals."""
    ocr = state[4] if state else 0
    if (not use_ocr or ocr not in build_files.OCR_CAPS_BEFORE
            or not full_path.lower().endswith('.pdf') or state[6] <= ocr):
        return None
    room = build_files.ocr_cap(_paddle_ready()) - ocr
    if room <= 0:
        return None
    try:
        left = build_files.pages_cut_off(_fs_path(full_path), ocr)
    except Exception:
        return None                      # unreadable now: the build reads it as it is
    return (left[:room], left[room:]) if left else None


def _damaged_layer(conn, full_path, state):
    """True when an indexed, unchanged PDF not yet checked under LAYER_RULES holds
    text a damaged layer leaves (text_layer.suspect), for repair_layer to look
    at. One that holds none is marked as checked without being opened."""
    if state[7] >= LAYER_RULES or not full_path.lower().endswith('.pdf'):
        return False
    row = conn.execute("SELECT content FROM files WHERE id = ?", (state[3],)).fetchone()
    if row and text_layer.suspect(row[0]):
        return True
    mark_layer(conn, state[3], LAYER_RULES)
    return False


class _Look(NamedTuple):
    """What add_pictures looks at in a PDF (_maybe_pictures)."""
    pages: list          # may be a picture of a page
    sheets: list         # may have a picture pasted on
    first: bool          # never looked through before


def _office_again(state, use_ocr):
    """Whether an indexed, unchanged Word or PowerPoint file says more than the index
    holds: read under older office_text.RULES, or without its pictures while OCR was off."""
    return abs(state[9]) < office_text.RULES or state[9] < 0 and use_ocr and _paddle_ready()


def _maybe_pictures(conn, full_path, state, use_ocr, dpi):
    """What in an indexed, unchanged PDF not yet looked through under
    picture_pages.RULES may say something in a picture, as a _Look for add_pictures:
    the pages the index holds little text of -- of a PDF looked through under rules 1
    only those it holds turned, which they misjudged -- and the sheets with a picture
    on them. None when there is nothing to look at, and the PDF is then marked as
    looked through. Needs PaddleOCR, which finds the lines, and for a drawing "OCR
    drawings" at no lower resolution than it was read at. A Word or PowerPoint file
    that says more now is read again whole: 'all'."""
    if full_path.lower().endswith(office_text.EXTENSIONS):
        return 'all' if _office_again(state, use_ocr) else None
    if (not use_ocr or state[9] >= picture_pages.RULES
            or not full_path.lower().endswith('.pdf') or not _paddle_ready()):
        return None
    was = UNRECORDED_DRAWING_DPI if state[2] < 0 else state[2]
    if dpi < was or not dpi and _is_drawing_file(os.path.basename(full_path)):
        return None
    held = collections.Counter()
    for no, n in conn.execute(
            "SELECT page_start, SUM(LENGTH(content)) FROM chunks WHERE file_id = ? "
            "AND page_start = page_end GROUP BY page_start", (state[3],)):
        held[no] = n
    look = _Look([], [], not state[9])
    try:
        import fitz
        with fitz.open(_fs_path(full_path)) as pdf:
            # To the last page there is: the outline drawings of the CCTV system,
            # VP1-C-L3-I-BOM-00002, claim 31 and have 25.
            for no, page in enumerate(pdf, 1):
                # A page in a chunk with others is a page of a few words.
                if (held[no] < 2 * picture_pages.TEXT_MAX
                        and (look.first or page.rotation in (90, 270))):
                    look.pages.append(no)
                if _large(page) and page.get_images():
                    look.sheets.append(no)
    except Exception:
        return None                      # not marked: looked at again next time
    if not look.pages and not look.sheets:
        mark_pictures(conn, state[3], picture_pages.RULES, _pictured_before(conn, state[3]))
        return None
    return look


def _pictured_before(conn, file_id) -> set:
    """The pages of a file read by OCR as pictures of a page (picture_checks)."""
    row = conn.execute("SELECT pages FROM picture_checks WHERE file_id = ?",
                       (file_id,)).fetchone()
    return set(json.loads(row[0] or '[]')) if row else set()


def _inset_pages(conn, file_id) -> set:
    """The pages that hold what OCR read of a picture pasted on them: the picture was
    read, not the page."""
    return {no for no, in conn.execute(
        "SELECT DISTINCT page_start FROM chunks WHERE file_id = ? AND instr(content, ?) > 0",
        (file_id, picture_pages.MARK))}


def _old_scans(conn, full_path, state, reader):
    """What "Read old scans again" does with an indexed, unchanged file whose
    pages an older reader than this one read by OCR: True, to read its scanned
    pages again and put them in place (reread_scans); 'all', to read it whole --
    an image, or a file indexed before chunks kept their pages; False when none
    of it was read by OCR, or by this reader already."""
    if not state or not state[4] or state[8] >= reader:
        return False
    if (not full_path.lower().endswith('.pdf')
            or conn.execute("SELECT 1 FROM chunks WHERE file_id = ? AND page_start IS NULL "
                            "LIMIT 1", (state[3],)).fetchone()):
        return 'all'
    return True


def _is_unchanged(full_path, state):
    """True when the file on disk is still the one the index describes.

    Incremental used to compare the path alone, so a document revised in place
    -- a drawing re-issued at the next revision under the same file name, which
    is how this archive is kept -- was skipped for ever and the index went on
    answering from the superseded text. Size and modification time are what
    make a changed document index again. Anything unreadable or unparseable is
    treated as changed: re-indexing a file needlessly costs time, missing a
    revision costs a wrong answer.
    """
    if state is None:
        return False
    size_kb, indexed_date = state[:2]
    if not indexed_date:
        return False
    try:
        st = os.stat(_fs_path(full_path))
    except OSError:
        return False
    if size_kb != max(1, st.st_size // 1024):
        return False
    try:
        was = datetime.strptime(indexed_date, '%Y-%m-%d %H:%M')
    except (ValueError, TypeError):
        return False
    # indexed_date has minute resolution, so round the file's own time down to
    # the minute as well rather than re-indexing every document that happened
    # to be written in the same minute it was indexed.
    mtime = datetime.fromtimestamp(st.st_mtime).replace(second=0, microsecond=0)
    return mtime <= was

def insert_file(conn, name, rel_path, ext, content, meta, is_scanned, ocr, page_count,
                file_size_kb, drawing_dpi=0):
    """Insert the file, or refresh the row that already holds this path.

    Returns its row id. The previous INSERT OR IGNORE silently kept the old row
    on a re-index, so files.content could describe one extraction while chunks
    described another. Committing is left to the caller, which batches it.
    """
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO files
            (name, path, type, content, doc_number, lot, discipline, system_code,
             revision, is_scanned, ocr, page_count, file_size_kb, indexed_date, drawing_dpi)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(path) DO UPDATE SET
            name         = excluded.name,
            type         = excluded.type,
            content      = excluded.content,
            doc_number   = excluded.doc_number,
            lot          = excluded.lot,
            discipline   = excluded.discipline,
            system_code  = excluded.system_code,
            revision     = excluded.revision,
            is_scanned   = excluded.is_scanned,
            ocr          = excluded.ocr,
            page_count   = excluded.page_count,
            file_size_kb = excluded.file_size_kb,
            indexed_date = excluded.indexed_date,
            drawing_dpi  = excluded.drawing_dpi
    """, (
        name, rel_path, ext, content,
        meta['doc_number'], meta['lot'], meta['discipline'],
        meta['system_code'], meta['revision'],
        is_scanned, ocr, page_count, file_size_kb,
        datetime.now().strftime('%Y-%m-%d %H:%M'), drawing_dpi
    ))
    cur.execute("SELECT id FROM files WHERE path=?", (rel_path,))
    row = cur.fetchone()
    return row[0] if row else None

# ─────────────────────────────────────────────────────────────────────────────
#  CHUNKING
# ─────────────────────────────────────────────────────────────────────────────
CHUNK_MAX     = 1200   # ký tự tối đa mỗi chunk
CHUNK_MIN     = 80     # ký tự tối thiểu để chunk có nghĩa
CHUNK_OVERLAP = 120    # ký tự overlap giữa 2 chunk liên tiếp
COMMIT_EVERY  = 50     # files per commit; one commit per file cost two fsyncs each
# ...but never more than this much reading left uncommitted, and a file read by
# OCR or embedded is committed at once: fifty scanned files are hours of OCR, all
# lost to a crash or a power cut before the fiftieth.
COMMIT_SECONDS = 30


# ── Surviving a crash or a power cut ────────────────────────────────────────
# Beside the database while a build runs (progress_marker): where it is. A build
# that ends -- finished, stopped or failed -- deletes it, so finding it means the
# last one was cut off (the app closed or crashed, the power went), and says at
# which file. Written without fsync: it only has to outlive the app, not the
# machine.
def interrupted_build(db_file):
    """What the last build of db_file was doing when it was cut off, or None
    when it ended normally: {'started', 'file', 'phase', 'n', 'total'}."""
    try:
        with io.open(progress_marker(db_file), encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _where_cut_off(cut) -> str:
    """'started 2026-10-26 10:05, at file 123 of 259: name.pdf' for a marker."""
    text = f"started {cut.get('started', '?')}"
    if cut.get('file'):
        text += f", at file {cut.get('n', '?')} of {cut.get('total', '?')}: " \
                f"{os.path.basename(cut['file'])}"
    return text


def _mark(path, **state):
    try:
        with io.open(path, 'w', encoding='utf-8') as fh:
            json.dump(state, fh, ensure_ascii=False)
    except OSError:
        pass


# A file the app quit on twice while reading it is not read again until it
# changes: a PDF that crashes MuPDF or the OCR runtime would otherwise end every
# build at the same place. Once could be a closed window or a power cut, so the
# first time it is only read again, and noted.
CRASHES_TO_SKIP = 2
SCHEMA_INTERRUPTED = (
    """
CREATE TABLE IF NOT EXISTS interrupted_reads (
    path        TEXT PRIMARY KEY,
    crashes     INTEGER,
    size_kb     INTEGER,
    last_seen   TEXT
)
""",
)


def _forget(conn, rel_path):
    """Take one file out of the index entirely (its vectors go with its chunks)."""
    row = conn.execute("SELECT id FROM files WHERE path = ?", (rel_path,)).fetchone()
    if row:
        for table in ('kks_tags', 'tag_boxes', 'chunks', 'doc_revisions', 'sheet_checks',
                      'layer_checks', 'picture_checks', 'ocr_checks', 'reread_pages'):
            conn.execute(f"DELETE FROM {table} WHERE file_id = ?", row)
        conn.execute("DELETE FROM files WHERE id = ?", row)
    conn.execute("DELETE FROM interrupted_reads WHERE path = ?", (rel_path,))


# Files the index holds that are gone from the folder are taken out of it --
# deleted copies would otherwise go on turning up in DB Search, pointing at
# nothing -- unless more than this share of them seems gone: then the folder
# has more likely moved, or its drive is missing, and they are kept.
GONE_MAX_SHARE = 0.5


def _gone_files(conn, folder, walked, errors):
    """(gone, note): the paths of the files the index holds that are no longer
    in folder -- not walked and not on disk -- to take out of it, and a note on
    those kept: when a folder could not be read (errors), or when more than
    GONE_MAX_SHARE of the index seems gone."""
    seen = {os.path.normcase(os.path.relpath(p, folder)) for p in walked}
    held = [rel for (rel,) in conn.execute("SELECT path FROM files WHERE name != 'BASE_PATH'")]
    gone = [rel for rel in held if os.path.normcase(rel) not in seen
            and not os.path.exists(_fs_path(os.path.join(folder, rel)))]
    if not gone:
        return [], ''
    if errors:
        why = f"{len(errors)} folder(s) could not be read, the first: {errors[0]}"
    elif len(gone) > GONE_MAX_SHARE * len(held):
        why = "that many suggests the folder moved or its drive is missing"
    else:
        return gone, ''
    return [], (f"Not found in the folder, and kept in the index: {len(gone):,} file(s) -- "
                f"{why}.")


def _keep_awake(on):
    """Keep Windows from sleeping while the calling thread builds -- two gaps
    of 10 and 14 hours in one long build were the machine asleep. The screen
    may still turn off, and the request ends with the thread."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass

# Pattern phát hiện heading trong tài liệu kỹ thuật
_HEAD_RE = re.compile(
    r'^(?:'
    r'\d+(?:\.\d+){0,3}\.?\s{1,4}[A-Z]'   # "5.7.1  ALARM" hoặc "1. Introduction"
    r'|(?:SECTION|Section)\s+\d'           # "Section 6"
    r'|[A-Z][A-Z &/]{5,}$'                 # "MAINTENANCE SCHEDULE"
    r')',
    re.MULTILINE
)

# A line break however it is padded, and a run of one or more blank lines.
# PyMuPDF's get_text('text') writes " \n " between lines, so a blank line in a
# PDF arrives as " \n \n " and never as a bare "\n\n". Splitting on r'\n{2,}'
# therefore matched nothing at all on most documents: a 20 MB drawing became a
# handful of paragraphs of tens of thousands of characters each, no heading was
# ever shorter than the 120-character limit, and 58% of chunks ended up with an
# empty heading. These two patterns are what makes the split actually happen.
_WS_LINE = re.compile(r'[ \t\u00a0]*\n[ \t\u00a0]*')
_BLANKS  = re.compile(r'(?:\n[ \t\u00a0]*){2,}')

HEAD_MAX = 120   # a heading longer than this is just a line of text

# A drawing page with less text than this carries no title block worth a chunk.
DRAWING_PAGE_MIN = 20


def _is_head(unit):
    return len(unit) < HEAD_MAX and _HEAD_RE.match(unit) is not None


def _chunk_units(text):
    """Yield the smallest sensible pieces to assemble chunks from.

    Paragraphs where the document really has them, lines where it does not, and
    a hard slice as the last resort -- tables, BOMs and calculation sheets carry
    no sentence punctuation, so splitting them on '.!?' returned one "sentence"
    of tens of thousands of characters.
    """
    for para in _BLANKS.split(text.strip()):
        para = para.strip()
        if not para:
            continue
        if len(para) <= CHUNK_MAX:
            yield para
            continue
        lines = [ln.strip() for ln in _WS_LINE.split(para) if ln.strip()]
        if len(lines) > 1:
            for ln in lines:
                yield ln
            continue
        for sent in re.split(r'(?<=[.!?])\s+', para):
            while len(sent) > CHUNK_MAX:
                yield sent[:CHUNK_MAX]
                sent = sent[CHUNK_MAX:]
            if sent:
                yield sent


def _split_chunks(text, head=''):
    """Split text into a list of (heading, content) no longer than CHUNK_MAX.

    A heading only counts as one when something other than another heading
    follows it; a page of capitalised labels -- which is what a P&ID drawing
    extracts to -- is content, not three hundred nested sections. Text under
    CHUNK_MIN is carried into the next chunk instead of being dropped, so no
    part of the document is lost on the way into the index.

    head is the heading in force where text begins, for a page that continues
    a section started on an earlier one.
    """
    if not text or len(text.strip()) < CHUNK_MIN:
        return []

    chunks = []
    body, blen = [], 0               # the chunk under construction, and its exact length
    carry, carry_keep = '', False    # text that opens the next chunk
    head_open = False                # head was met in this text and no chunk carries it yet

    def close():
        """Finish the chunk under construction and decide what opens the next."""
        nonlocal body, blen, carry, carry_keep, head_open
        joined = ' '.join(body).strip()
        body, blen = [], 0
        if not joined:
            return
        if len(joined) >= CHUNK_MIN:
            chunks.append((head, joined))
            head_open = False
            carry = joined[-CHUNK_OVERLAP:] if len(joined) > CHUNK_OVERLAP else ''
            carry_keep = False       # overlap: a duplicate, safe to drop
        else:
            # Too short for a chunk: the text moves into the next one, under that
            # chunk's heading, so a heading of its own goes with it as text. It
            # used to be dropped -- the heading line was then in no chunk at all,
            # and a drawing label such as "DRAIN TANK" could not be found.
            if head_open:
                joined = f"{head} {joined}"
                head_open = False
            carry = (carry + ' ' + joined).strip() if carry_keep else joined
            carry_keep = True        # real text: must not be dropped
            if len(carry) > CHUNK_MAX:
                chunks.append((head, carry))
                carry, carry_keep = '', False

    def add(unit):
        nonlocal body, blen, carry, carry_keep
        if body and blen + 1 + len(unit) > CHUNK_MAX:
            close()
        if not body and carry:
            if carry_keep or len(carry) + 1 + len(unit) <= CHUNK_MAX:
                body, blen = [carry], len(carry)
            carry, carry_keep = '', False
        body.append(unit)
        blen += len(unit) + (1 if len(body) > 1 else 0)

    pending = None                   # a heading waiting to see what follows it
    for unit in _chunk_units(text):
        is_head = _is_head(unit)
        if pending is not None:
            if is_head:
                add(pending)         # nothing under it: it was content after all
            else:
                if body:
                    close()
                head, head_open = pending, True
            pending = None
        if is_head:
            pending = unit
            continue
        add(unit)
    if pending is not None:
        add(pending)

    if body:
        close()
    if carry and carry_keep:
        # The document ended on a fragment. Keep it rather than lose it.
        if chunks:
            h, b = chunks[-1]
            chunks[-1] = (h, (b + ' ' + carry).strip())
        else:
            chunks.append((head, carry))
    return chunks



def _head_of(units, inherited):
    """(first, last) heading on a page, each falling back to inherited.

    A heading counts by the same rule as in _split_chunks: something other
    than another heading follows it on the page.
    """
    found = [u for i, u in enumerate(units)
             if _is_head(u) and i + 1 < len(units) and not _is_head(units[i + 1])]
    if not found:
        return inherited, inherited
    return found[0], found[-1]


def _page_chunks(pages, is_drawing=False, head=''):
    """Chunk a document page by page.

    pages is [(page_no, text), ...]. Returns [(heading, content, page_start,
    page_end, breaks), ...], where breaks lists (offset in content, page_no)
    for each page the chunk takes in, so a position in it maps back to a page.

    A page that fits in CHUNK_MAX is one chunk, and a longer one is split by
    _split_chunks. A page shorter than CHUNK_MIN -- a cover, a page holding
    only "Page 3 of 40" -- joins the page after it, so a chunk can run over a
    page break ("pp. 45-46"); at the end of the document it joins the page
    before. Nothing is dropped. A drawing sheet is never merged: each sheet is
    its own chunk however short, and only a sheet with almost no text at all
    (under DRAWING_PAGE_MIN) is left out. head is the heading in force before the
    first of the pages, when they are not the document's first.

    A chunk and a heading run on over pages that follow each other, which those
    added to a file later (_add_read) need not do, and a page with a picture pasted
    on it shares no chunk: its own are what tells which page that is (_inset_pages).
    """
    out = []                         # head: in force where the next page begins
    pend = None                      # (heading, content, breaks) of short pages still waiting
    first_out = 0                    # in out, the first of the pages that may share a chunk
    before = None                    # the page before, and whether it stands alone

    def settle():
        """Give the short pages still waiting to the page before them, or to none."""
        nonlocal pend
        if pend is None:
            return
        ph, pc, pb = pend
        pend = None
        if len(out) > first_out:
            h, b, s, _e, br = out[-1]
            shift = len(b) + 1
            out[-1] = (h, b + ' ' + pc, s, pb[-1][1],
                       br + [(off + shift, no) for off, no in pb])
        else:
            out.append((ph, pc, pb[0][1], pb[-1][1], pb))

    for page_no, text in pages:
        alone = picture_pages.MARK in (text or '')
        if before is not None and (alone or before != (page_no - 1, False)):
            settle()
            first_out = len(out)
            if page_no != before[0] + 1:
                head = ''
        before = page_no, alone
        units = list(_chunk_units(text or ''))
        if not units:
            continue
        first, last = _head_of(units, head)
        joined = ' '.join(units)
        if len(joined) <= CHUNK_MAX:
            pieces = [(first, joined)]
        else:
            pieces = _split_chunks(text, head=head)
            # A page that says the heading before it again, slide after slide of one
            # title, keeps it in its text: a search takes the same heading on the next
            # chunk for inherited, and would not give the page (fts_search.match_pages).
            if first in units and first in (head, out[-1][0] if out else head):
                pieces[0] = (pieces[0][0], f'{first} {pieces[0][1]}')
        head = last

        if is_drawing:
            if len(joined) >= DRAWING_PAGE_MIN:
                out.extend((h, b, page_no, page_no, [(0, page_no)]) for h, b in pieces)
            continue

        if len(joined) < CHUNK_MIN:
            if pend is None:
                pend = (first, joined, [(0, page_no)])
            else:
                ph, pc, pb = pend
                pend = (ph or first, pc + ' ' + joined, pb + [(len(pc) + 1, page_no)])
            if len(pend[1]) >= CHUNK_MIN:
                ph, pc, pb = pend
                out.append((ph, pc, pb[0][1], pb[-1][1], pb))
                pend = None
            continue

        records = [(h, b, page_no, page_no, [(0, page_no)]) for h, b in pieces]
        if pend is not None:
            # Under CHUNK_MIN, so this chunk ends at most that much over CHUNK_MAX.
            ph, pc, pb = pend
            h0, b0, _s, e0, _b = records[0]
            records[0] = (ph or h0, pc + ' ' + b0, pb[0][1], e0,
                          pb + [(len(pc) + 1, page_no)])
            pend = None
        out.extend(records)
    settle()
    return out


def _page_at(breaks, pos):
    """The page a position in a chunk falls on, or None when pages are unknown."""
    page = None
    for off, no in breaks or ():
        if off > pos:
            break
        page = no
    return page


def insert_chunks(conn, file_id, content, pages=None, is_drawing=False, append=False,
                  slots=None, head=''):
    """Chia content thành chunks và lưu vào bảng chunks, with its KKS tags.

    With pages from extract_pages the document is chunked page by page and
    page_start / page_end say where each chunk sits (slide numbers for a
    PowerPoint file); without them, as for Word or Excel, it is chunked whole
    and both are NULL. append adds the chunks after the file's own instead of
    replacing them (add_sheets); slots, the (first, last) chunk_index of chunks
    just taken out, gives the new ones their place in the document instead
    (repair_layer) -- more of them than there were share the last -- and head the
    heading in force there.

    char_start / char_end are offsets into the concatenated chunk stream, not
    into files.content: the chunks carry overlap, so the two do not line up.
    Nothing reads them today. Committing is left to the caller, which batches it.
    """
    cur = conn.cursor()
    first_index = char_pos = 0
    if append:
        last = cur.execute("SELECT MAX(chunk_index), MAX(char_end) FROM chunks "
                           "WHERE file_id=?", (file_id,)).fetchone()
        first_index, char_pos = (last[0] + 1 if last[0] is not None else 0), last[1] or 0
    else:
        # Clear this file's earlier chunks first, every time. They used to be
        # cleared only once there was something to replace them with, so a
        # document re-indexed to almost no text kept answering with what it
        # used to say.
        cur.execute("DELETE FROM kks_tags WHERE file_id=?", (file_id,))
        cur.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))

    if not content:
        return 0
    if pages:
        # Pages added to a file or taking the place of others are kept however short.
        if not is_drawing and not append and len(content.strip()) < CHUNK_MIN:
            return 0
        records = _page_chunks(pages, is_drawing, head)
    else:
        if len(content.strip()) < CHUNK_MIN:
            return 0
        records = [(h, b, None, None, None) for h, b in _split_chunks(content)]
    if not records:
        return 0

    tags, prev_head = [], head or None
    for idx, (heading, body, page_start, page_end, breaks) in enumerate(records, first_index):
        if slots is not None:
            idx = min(slots[0] + idx - first_index, slots[1])
        char_end = char_pos + len(body)
        cur.execute(
            "INSERT INTO chunks (file_id, chunk_index, heading, content, "
            "char_start, char_end, page_start, page_end) VALUES (?,?,?,?,?,?,?,?)",
            (file_id, idx, heading, body, char_pos, char_end, page_start, page_end)
        )
        chunk_id = cur.lastrowid
        char_pos = char_end

        found = {}                   # tag_norm -> (tag, misreads put right; page)
        # Tags are read from the text with OCR-style misreads put right
        # ("10LAB33 BROO6" -> BR006): measured, a text layer is full of them,
        # many vendors' "text" PDFs being OCR'd themselves. The stored content
        # keeps what the document says; the fix is length-preserving, so a
        # match position still maps to its page.
        scan = kks.fix_ocr_text(body)
        if len(scan) != len(body):
            scan = body
        for m in kks.KKS_RE.finditer(scan):
            found.setdefault(kks.norm(m.group(0)),
                             (m.group(0), _page_at(breaks, m.start())))
        # A split chunk leaves its heading out of the body, and an inherited
        # one sits on an earlier page; read it where it first applies.
        if heading and heading != prev_head:
            for m in kks.KKS_RE.finditer(kks.fix_ocr_text(heading)):
                found.setdefault(kks.norm(m.group(0)), (m.group(0), page_start))
        prev_head = heading
        tags.extend((tag, norm, file_id, chunk_id, page)
                    for norm, (tag, page) in found.items())

    cur.executemany(
        "INSERT INTO kks_tags (tag, tag_norm, file_id, chunk_id, page) VALUES (?,?,?,?,?)",
        tags
    )
    return len(records)


# Raised when KKS_RE or kks.fix_ocr_text reads tags it used to miss: 1 = the
# parts of a tag two spaces or a no-break space apart; 2 = a tag written in one
# piece with an O read for a 0, "10HLB11ANO01"; 3 = the tags OCR placed on a
# page whose text it misread (add_placed_tags). The database keeps the number
# its tags were read under in PRAGMA user_version.
TAG_RULES = 3
# The last of them that changed what is read in the text: a database older
# than this has its stored chunks read again.
TEXT_TAG_RULES = 2


def add_missed_tags(conn, should_stop=lambda: False):
    """Give the files already indexed the tags that older TAG_RULES missed, read
    from their stored chunks and tag places: no document is opened and no page
    OCR'd again. How many tags were added: rules 2, 7,835 in 145 of the
    library's 8,000 documents, in 51 s; rules 3, from tag_boxes alone, 19,474
    in 868 documents, in 5 s. Runs once per database, in one transaction, so
    a stop leaves it to the next build.

    Only whole tags are added from the text. A chunk over several pages does
    not say which one a tag is on, but the system part was already read there,
    with its page."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= TAG_RULES:
        return 0
    new = []
    if version < TEXT_TAG_RULES:
        had, had_of = {}, None
        for chunk_id, file_id, body, first, last in conn.execute(
                "SELECT id, file_id, content, page_start, page_end FROM chunks ORDER BY file_id"):
            if should_stop():
                return 0
            scan = kks.fix_ocr_text(body)
            found = {}
            for m in kks.KKS_RE.finditer(scan):
                norm = kks.norm(m.group(0))
                if len(norm) >= 12:
                    found.setdefault(norm, m.group(0))
            if not found:
                continue
            if had_of != file_id:            # by file: kks_tags has no index by chunk
                had_of, had = file_id, {
                    (chunk, norm): page for chunk, norm, page in conn.execute(
                        "SELECT chunk_id, tag_norm, page FROM kks_tags WHERE file_id = ?",
                        (file_id,))}
            new += [(tag, norm, file_id, chunk_id,
                     first if first == last else had.get((chunk_id, norm[:7])))
                    for norm, tag in found.items() if (chunk_id, norm) not in had]
    conn.executemany(
        "INSERT INTO kks_tags (tag, tag_norm, file_id, chunk_id, page) VALUES (?,?,?,?,?)", new)
    placed = add_placed_tags(conn, should_stop=should_stop)    # after them: no tag twice
    if placed is None:                   # stopped: the whole of it is left to the next build
        conn.rollback()
        return 0
    conn.execute(f"PRAGMA user_version = {TAG_RULES}")
    conn.commit()
    return len(new) + placed


def insert_tag_boxes(conn, file_id, places):
    """Replace a file's tag_boxes rows with places, {page: [(tag_norm, x0, y0,
    x1, y1)]} from extract_pages -- cleared even when empty, so a file
    re-indexed without OCR keeps no stale spots. Committing is the caller's."""
    cur = conn.cursor()
    cur.execute("DELETE FROM tag_boxes WHERE file_id=?", (file_id,))
    cur.executemany(
        "INSERT INTO tag_boxes (file_id, page, tag_norm, x0, y0, x1, y1) VALUES (?,?,?,?,?,?,?)",
        [(file_id, page, *spot) for page, spots in (places or {}).items() for spot in spots])


def _placed_rows(conn, file_id=None, should_stop=lambda: False):
    """The kks_tags rows add_placed_tags adds; None when stopped. Reads only."""
    files = ([file_id] if file_id is not None else
             [f for (f,) in conn.execute("SELECT DISTINCT file_id FROM tag_boxes")])
    rows = []
    for f in files:
        if should_stop():
            return None
        placed = conn.execute(
            "SELECT DISTINCT page, tag_norm FROM tag_boxes WHERE file_id = ?", (f,)).fetchall()
        if not placed:
            continue
        have = {}                        # page -> the tags its text gave
        for page, norm in conn.execute(
                "SELECT page, tag_norm FROM kks_tags WHERE file_id = ?", (f,)):
            have.setdefault(page, []).append(norm)
        missing = sorted((page, norm) for page, norm in placed
                         if not any(h.startswith(norm) for h in have.get(page, ())))
        if not missing:
            continue
        chunk_of = {}                    # page -> the narrowest chunk that holds it
        for chunk_id, first, last in conn.execute(
                "SELECT id, page_start, page_end FROM chunks WHERE file_id = ? "
                "AND page_start IS NOT NULL AND page_end IS NOT NULL "
                "ORDER BY page_end - page_start, chunk_index", (f,)):
            for page in range(first, last + 1):
                chunk_of.setdefault(page, chunk_id)
        rows += [(norm, norm, f, chunk_of.get(page), page) for page, norm in missing]
    return rows


def add_placed_tags(conn, file_id=None, should_stop=lambda: False):
    """Give kks_tags the tags OCR placed on a page (tag_boxes) that the page's
    text has no row for. OCR can read a label right where it stands and wrong
    in the text it writes for the page -- the 10.5 kV switchgear diagram's text
    has "=1OHFE11ANO E11ANO01" where tag_boxes places 10HFE11AN001 -- and then
    everything that looks a tag up in kks_tags, Data Brain's SQL included,
    missed the page. Measured on the library before this was written: 19,474
    places in 868 documents with no row on their page (16,198 whole tags),
    and 1,177 whole tags with a place but no row on any page.

    A place counts as read when a row of its page starts with it: a system code
    beside the whole tags of its system, a tag beside its component's
    (10HAC10AA001 beside 10HAC10AA001XB01). An added row has tag = tag_norm,
    its page, and the narrowest chunk that holds the page. file_id None: every
    file, as add_missed_tags does once per database. Returns how many rows were
    added, or None when stopped, with nothing written. Committing is the
    caller's."""
    rows = _placed_rows(conn, file_id, should_stop)
    if rows:
        conn.executemany(
            "INSERT INTO kks_tags (tag, tag_norm, file_id, chunk_id, page) VALUES (?,?,?,?,?)",
            rows)
    return None if rows is None else len(rows)


def add_sheets(conn, file_id, full_path, nos, dpi, on_page=None):
    """Read the sheets nos of an indexed, unchanged PDF -- ones older
    SHEET_RULES passed over (_sheets_missed) -- and add them to what the index
    holds of it, leaving the pages it has as they are: their chunks after the
    file's own, their tags and tag places, their text at the end of
    files.content, their count in files.ocr. One that was read before
    (_misread_pages) only gets the tag places it lacks. Nothing is written until every
    sheet is read, so a stop leaves the file as it was. The file is marked as
    looked at unless a sheet failed. Returns how many pages gained text;
    committing is the caller's."""
    import fitz
    path = _fs_path(full_path)
    row = conn.execute("SELECT content FROM files WHERE id = ?", (file_id,)).fetchone()
    content = (row[0] or '') if row else ''
    drawing_name = _is_drawing_file(os.path.basename(full_path))
    before = {}                          # page -> the tags that have a place on it
    for no, tag in conn.execute(
            "SELECT page, tag_norm FROM tag_boxes WHERE file_id = ?", (file_id,)):
        before.setdefault(no, set()).add(tag)
    # Those OCR read, and not only a picture pasted on them.
    was_read = set(before) - _inset_pages(conn, file_id)
    sheets, layer = {}, {}
    with fitz.open(path) as pdf:
        for no in nos:
            page = pdf[no - 1]
            t = page.get_text('text')
            kind = _sheet_kind(pdf, page, t, drawing_name)
            if kind == 'vector' or (kind and no in was_read):
                sheets[no] = kind
            if _has_loose_labels(t):
                tags, spots = _layer_tags(page, t)
                tags = [tag for tag in tags if tag not in content]
                if tags:
                    layer[no] = (tags, spots)
    places = {}
    read = _ocr_sheets(path, sheets, dpi, on_page, places) if sheets else {}
    failed = {no for no, text in read.items() if text.startswith('[OCR failed')}
    pages = []
    for no in sorted(set(read) | set(layer)):
        parts = [read[no]] if no in read and no not in failed and no not in was_read else []
        if no in layer:
            parts.append('[KKS] ' + ' | '.join(layer[no][0]))
            ocrd = places.get(no, [])
            got = {s[0] for s in ocrd}
            places[no] = ocrd + [s for s in layer[no][1] if s[0] not in got]
        if parts:
            pages.append((no, '\n'.join(parts)))
    rows = [(file_id, no, *spot) for no, spots in places.items() for spot in spots
            if spot[0] not in before.get(no, ())]
    conn.executemany("INSERT INTO tag_boxes (file_id, page, tag_norm, x0, y0, x1, y1) "
                     "VALUES (?,?,?,?,?,?,?)", rows)
    if pages:
        text = '\n'.join(t for _, t in pages)
        insert_chunks(conn, file_id, text, pages, drawing_name, append=True)
        n_ocr = len(set(read) - failed - was_read)
        conn.execute(
            "UPDATE files SET content = COALESCE(content, '') || ?, ocr = COALESCE(ocr, 0) + ?, "
            "drawing_dpi = CASE WHEN COALESCE(drawing_dpi, 0) = 0 AND ? > 0 THEN ? "
            "ELSE drawing_dpi END WHERE id = ?",
            ('\n' + text, n_ocr, n_ocr, dpi, file_id))
    if rows:
        add_placed_tags(conn, file_id)
    if not failed:
        mark_sheets(conn, file_id, SHEET_RULES)
    return len({r[1] for r in rows} | {no for no, _ in pages})


def add_scanned_pages(conn, file_id, full_path, nos, on_page=None, sheets=(), dpi=0):
    """OCR the scanned pages nos of an indexed, unchanged PDF -- ones a lower OCR
    cap left unread (_ocr_left), or a picture beside a little text (add_pictures)
    -- and add them to what the index holds of it, as add_sheets adds sheets:
    their chunks after the file's own, their tags and tag places, their text at
    the end of files.content, their count in files.ocr. sheets, of nos, are read
    as drawing sheets at dpi. The few characters of text layer such a page had
    stay where they are. Nothing is written until every page is read, so a stop
    leaves the file as it was. Returns how many pages OCR read; committing is the
    caller's."""
    places, read = {}, []
    path, plain = _fs_path(full_path), set(nos) - set(sheets)
    if plain:
        read, error = _ocr_pages(path, max_pages=len(plain), only=plain,
                                 on_page=on_page, places=places)
        if error:
            raise RuntimeError(error)
    if sheets:
        read = sorted([*read, *_ocr_sheets(path, dict.fromkeys(sheets, 'scan'), dpi,
                                           on_page, places).items()])
        if all(text.startswith('[OCR failed') for _, text in read):
            raise RuntimeError(read[0][1])
    # A blank page counts as read, a page OCR failed on does not: as extract_pages
    # counts them. Every page failing raised above, so the next build tries again.
    n_ocr = sum(1 for _, text in read if not text.startswith('[OCR failed'))
    if any(no in sheets and not text.startswith('[OCR failed') for no, text in read):
        conn.execute("UPDATE files SET drawing_dpi = ? WHERE id = ? "
                     "AND COALESCE(drawing_dpi, 0) = 0", (dpi, file_id))
    _add_read(conn, file_id, full_path, read, places, n_ocr)
    return n_ocr


def _add_read(conn, file_id, full_path, read, places, n_ocr):
    """Add read, [(page number, text)], to what the index holds of a file, and leave
    all of that as it is: their chunks after the file's own, their tags and the tag
    places, their text at the end of files.content, n_ocr to files.ocr."""
    pages = [(no, text) for no, text in read if text.strip()]
    conn.executemany("INSERT INTO tag_boxes (file_id, page, tag_norm, x0, y0, x1, y1) "
                     "VALUES (?,?,?,?,?,?,?)",
                     [(file_id, no, *spot) for no, spots in places.items() for spot in spots])
    text = '\n'.join(t for _, t in pages)
    if pages:
        insert_chunks(conn, file_id, text, pages, _is_drawing_file(os.path.basename(full_path)),
                      append=True)
    if pages or n_ocr:
        conn.execute("UPDATE files SET content = COALESCE(content, '') || ?, "
                     "ocr = COALESCE(ocr, 0) + ? WHERE id = ?",
                     ('\n' + text if pages else '', n_ocr, file_id))
    add_placed_tags(conn, file_id)


def add_pictures(conn, file_id, full_path, look, dpi, on_page=None):
    """Look through an indexed, unchanged PDF where look (_maybe_pictures) says, for
    pictures that were never read (picture_pages): pictures of a page, and those
    pasted on a sheet. What OCR reads of them is added to what the index holds
    (add_scanned_pages, _add_insets). Also the scanned pages of a file its name takes
    for a drawing, which were passed over when most of it was text (extract_pages).
    A page OCR has read before is left alone. The file is marked as looked through.
    Returns how many pages OCR read, and on how many more the pictures alone;
    committing is the caller's."""
    import fitz
    drawing_name = _is_drawing_file(os.path.basename(full_path))
    chunks = collections.defaultdict(list)       # of one page: what is held of it alone
    for no, text in conn.execute(
            "SELECT page_start, content FROM chunks WHERE file_id = ? "
            "AND page_start = page_end ORDER BY chunk_index, id", (file_id,)):
        chunks[no].append(('', text))
    sheets_read = conn.execute("SELECT COALESCE(drawing_dpi, 0) FROM files WHERE id = ?",
                               (file_id,)).fetchone()[0]
    with fitz.open(_fs_path(full_path)) as pdf:
        thin, layers, sheets = [], {}, []
        for no in sorted({*look.pages, *look.sheets}):
            t = pdf[no - 1].get_text('text')
            if len(t.strip()) < PAGE_TEXT_MIN:
                if look.first and no in look.pages:
                    thin.append(no)
            elif _after_layer(chunks[no], t) == '':
                if len(t.strip()) < picture_pages.TEXT_MAX and no in look.pages:
                    layers[no] = t
                if no in look.sheets:
                    sheets.append(no)
        if (not drawing_name or sheets_read or mostly_scanned(len(thin), len(pdf))
                or any(len(_stored_text(chunks[no]).strip()) >= PAGE_TEXT_MIN for no in thin)):
            thin = []                            # read, or to a title block alone
        kinds = _pictured(pdf, layers, drawing_name, dpi, on_page)
        insets = _pasted(pdf, [no for no in sheets if no not in kinds], on_page)
    whole = set(kinds) | _pictured_before(conn, file_id)
    kinds.update(dict.fromkeys(thin, 'page'))
    n = add_scanned_pages(conn, file_id, full_path, sorted(kinds), on_page,
                          sorted(no for no, kind in kinds.items() if kind == 'scan'),
                          dpi) if kinds else 0
    n_insets = _add_insets(conn, file_id, full_path, insets, on_page) if insets else 0
    mark_pictures(conn, file_id, picture_pages.RULES, whole)
    return n, n_insets


def _add_insets(conn, file_id, full_path, insets, on_page=None):
    """OCR the pictures pasted on sheets of an indexed, unchanged PDF (insets, as
    picture_pages.insets gives them) and add what they say to what the index holds of
    it, as add_scanned_pages adds pages. Returns how many sheets gained text."""
    import fitz
    path, layer, places = _fs_path(full_path), None, {}
    with fitz.open(path) as pdf:
        damaged = [no for no in insets if text_layer.page_text(pdf[no - 1])[1]]
        if damaged:
            layer = text_layer.Layer(pdf, damaged, _layer_tick(on_page))
    placed = {no for no, in conn.execute(
        "SELECT DISTINCT page FROM tag_boxes WHERE file_id = ?", (file_id,))}
    read = _ocr_insets(path, insets, on_page, places, layer, placed)
    if read:
        _add_read(conn, file_id, full_path, sorted(read.items()), places, len(read))
    return len(read)


def _put_pages(conn, file_id, texts, is_drawing):
    """Put texts, {page number: text}, in place of what the index holds of those
    pages of a file: their chunks and the tags read in them. Every chunk that
    takes in one of the pages must lie wholly within them (_with_neighbours)."""
    runs = []
    for no in sorted(texts):
        if runs and no == runs[-1][-1] + 1:
            runs[-1].append(no)
        else:
            runs.append([no])
    for run in runs:
        old = conn.execute(
            "SELECT id, chunk_index, COALESCE(heading, '') FROM chunks "
            "WHERE file_id = ? AND page_start >= ? AND page_end <= ? ORDER BY chunk_index, id",
            (file_id, run[0], run[-1])).fetchall()
        conn.executemany("DELETE FROM kks_tags WHERE file_id = ? AND chunk_id = ?",
                         [(file_id, i) for i, *_ in old])
        conn.executemany("DELETE FROM chunks WHERE id = ?", [(i,) for i, *_ in old])
        pages = [(no, texts[no]) for no in run]
        at = [n for _, n, _ in old if n is not None]
        # The first stretch of them: a sheet added later (add_sheets) has its
        # chunks after the whole file's.
        last = next((a for a, b in zip(at, at[1:]) if b > a + 1), at[-1]) if at else None
        before = conn.execute(
            "SELECT heading FROM chunks WHERE file_id = ? AND page_end < ? AND chunk_index < ? "
            "ORDER BY chunk_index DESC, id DESC LIMIT 1",
            (file_id, run[0], at[0])).fetchone() if at else None
        insert_chunks(conn, file_id, '\n'.join(t for _, t in pages), pages, is_drawing,
                      append=True, slots=(at[0], last) if at else None,
                      head=before[0] or '' if before else '')
        if not at:
            continue
        # The pages after it that stand under its last heading get what it is now.
        was = next(h for _, n, h in old if n == last)
        now = conn.execute("SELECT COALESCE(heading, '') FROM chunks WHERE file_id = ? "
                           "AND page_end = ? ORDER BY chunk_index DESC, id DESC LIMIT 1",
                           (file_id, run[-1])).fetchone()
        for i, head in conn.execute(
                "SELECT id, COALESCE(heading, '') FROM chunks WHERE file_id = ? "
                "AND page_start > ? AND chunk_index > ? ORDER BY chunk_index, id",
                (file_id, run[-1], last)).fetchall() if now and now[0] != was else ():
            if head != was:
                break
            conn.execute("UPDATE chunks SET heading = ? WHERE id = ?", (now[0], i))


def _with_neighbours(spans, nos):
    """nos and the pages that share a chunk with one of them: a page of a few
    words is stored in one chunk with the page after it. spans: the (first, last)
    page of the chunks that hold several."""
    nos = set(nos)
    while True:
        more = {no for a, b in spans if not nos.isdisjoint(range(a, b + 1))
                for no in range(a, b + 1)} - nos
        if not more:
            return nos
        nos |= more


def _stored_chunks(conn, file_id):
    """(chunks, spans) of an indexed file: {page: [(heading, text)]} in order, the
    heading where a chunk begins one that its text leaves out, and the (first,
    last) page of the chunks that hold several."""
    chunks, spans, prev = collections.defaultdict(list), set(), ''
    for first, last, head, text in conn.execute(
            "SELECT page_start, page_end, COALESCE(heading, ''), content FROM chunks "
            "WHERE file_id = ? AND page_start IS NOT NULL ORDER BY chunk_index, id",
            (file_id,)):
        if last > first:
            spans.add((first, last))
        for no in range(first, last + 1):
            chunks[no].append((head if head != prev and head not in text else '', text))
        prev = head
    return chunks, spans


def _stored_text(chunks):
    """A page's text put together again from its chunks (_stored_chunks)."""
    text = lap = ''
    for head, chunk in chunks:                   # a long page's chunks overlap
        text += f"\n{head}\n" if head else ' '
        text += chunk[len(lap):] if lap and chunk.startswith(lap) else chunk
        lap = chunk[-CHUNK_OVERLAP:].lstrip()
    return text


def _after_layer(chunks, layer):
    """What a page's chunks hold after its text layer: what OCR read of a sheet
    besides, or of the pictures pasted on it, or '' when nothing. None when there is
    much more than the layer but where it ends cannot be told. chunks: a page's of
    _stored_chunks."""
    text = _stored_text(chunks)
    if picture_pages.MARK in text:
        return text[text.index(picture_pages.MARK):]
    at = [i for i, c in enumerate(text) if not c.isspace()]
    have, want = ''.join(text.split()), ''.join(layer.split())
    if len(have) <= max(len(want), 30):                   # less: headings are kept apart
        return ''
    for n in (30, 20, 12):                       # the last lines can hold a heading
        end = have.rfind(want[-n:], len(want) // 2, len(want) + 60)
        if end >= 0:
            break
    else:
        return None if len(have) > 1.3 * len(want) + PAGE_TEXT_MIN else ''
    rest = text[at[end + n]:] if end + n < len(at) else ''
    # The [KKS] line alone is the layer's own (_layer_tags).
    return '' if rest.startswith('[KKS]') or len(rest) < PAGE_TEXT_MIN else rest


def repair_layer(conn, file_id, full_path, use_ocr, dpi=0, on_page=None):
    """Read again the pages of an indexed, unchanged PDF whose text layer is
    damaged (text_layer) and put what they say in place of the glyph numbers an
    older build stored for them; every other page stays as it is. A page is
    decoded where that can be proved right, else read by OCR: as a drawing sheet
    at dpi when it is large and "OCR drawings" is on, otherwise as a page. A
    sheet OCR has read before keeps that text and has only its layer's replaced.

    Nothing is written until every page is read, so a stop leaves the file as it
    was. It is marked as checked unless pages are left: OCR off or failing on
    them, or more of them than its cap. Returns (pages decoded, pages read by
    OCR, [pages past the cap]); committing is the caller's."""
    import fitz
    path = _fs_path(full_path)
    is_drawing = _is_drawing_file(os.path.basename(full_path))
    chunks, spans = _stored_chunks(conn, file_id)
    look = {no for no, held in chunks.items() if any(text_layer.suspect(t) for _, t in held)}
    content, scanned = conn.execute("SELECT COALESCE(content, ''), COALESCE(ocr, 0) "
                                    "FROM files WHERE id = ?", (file_id,)).fetchone()
    was, new, spots = {}, {}, {}         # page -> its layer's text; its new text; tag places
    kept = {}                            # page -> what OCR read of it before
    with fitz.open(path) as pdf:
        damaged = []
        for no in sorted(look):
            t, unnamed = text_layer.page_text(pdf[no - 1])
            if len(t.strip()) < PAGE_TEXT_MIN or not (unnamed or text_layer.garbled(t)):
                continue
            if t.rstrip() not in content:
                continue                 # put right by an earlier build
            kept[no] = _after_layer(chunks[no], t)
            if kept[no] is not None:
                was[no] = t
                damaged.append(no)
        layer = text_layer.Layer(pdf, damaged, _layer_tick(on_page)) if damaged else None
        found = {**layer.fixed, **layer.lost} if layer else {}
        thin = {}                        # pages read beside them -> whether OCR's
        for no in list(found):
            for near in _with_neighbours(spans, [no]) - set(found) - set(thin):
                t = pdf[near - 1].get_text('text')
                thin[near] = len(t.strip()) < PAGE_TEXT_MIN
                kept[near] = '' if thin[near] else _after_layer(chunks[near], t)
        lost, held = {}, set()           # pages for OCR; those left to a build with it
        for no, t in found.items():
            group = _with_neighbours(spans, [no])
            if any(kept[near] is None for near in group):
                continue
            if not use_ocr and (scanned and any(thin.get(near) for near in group)
                                or any(near in layer.lost and not kept[near] for near in group)):
                held.add(no)
            elif no in layer.lost and not kept[no]:
                lost[no] = t
            else:
                tags, places = (_layer_tags(pdf[no - 1], t, layer.lines(pdf[no - 1]))
                                if _has_loose_labels(t) else ((), ()))
                new[no] = f"{t.rstrip()}\n[KKS] {' | '.join(tags)}" if tags else t
                spots[no] = places
        beside = _with_neighbours(spans, [*new, *lost]) - set(new) - set(lost)
        scans = set()                    # of those beside, the ones that are OCR's
        for no in beside:
            new[no] = pdf[no - 1].get_text('text')
            if thin[no] and use_ocr:
                scans.add(no)
        large = {no: 'lost' for no in lost if dpi and _large(pdf[no - 1])}
    if large and not _paddle_ready():
        large = {}

    places, read, left = {}, {}, []
    rest = (set(lost) | scans) - set(large)
    if rest:
        pages, _error = _ocr_pages(path, only=rest, on_page=on_page, places=places, left=left)
        read.update(pages)
    if large:
        read.update(_ocr_sheets(path, large, dpi, on_page, places))
    failed = {no for no, t in read.items() if t.startswith('[OCR failed')}
    n_ocr = 0
    for no in sorted(set(lost) | scans):
        if no in read and no not in failed:
            layer_text = lost[no] if no in lost else new[no].strip()
            new[no] = f"{layer_text}\n{read[no]}" if layer_text else read[no]
            spots[no] = places.get(no, [])
            n_ocr += no in lost
        elif no in lost:
            new.setdefault(no, was[no])  # as it was, for the next build to find again
    unread = [no for no in lost if no not in read or no in failed]
    changed = {no for no in new if no in was and new[no] != was[no]}
    if changed:
        # Not those a failure leaves alone, unless a page that changed needs them.
        keep = _with_neighbours(spans, changed)
        new = {no: t for no, t in new.items() if no in keep}
        _put_pages(conn, file_id, {no: f"{t}\n{kept[no]}" if kept.get(no) else t
                                   for no, t in new.items()}, is_drawing)
        conn.executemany("DELETE FROM tag_boxes WHERE file_id = ? AND page = ?",
                         [(file_id, no) for no in changed if not kept[no]])
        for no in changed:
            if kept[no] and spots.get(no):       # beside the places OCR gave
                have = {t for t, in conn.execute(
                    "SELECT tag_norm FROM tag_boxes WHERE file_id = ? AND page = ?",
                    (file_id, no))}
                spots[no] = [s for s in spots[no] if s[0] not in have]
        conn.executemany(
            "INSERT INTO tag_boxes (file_id, page, tag_norm, x0, y0, x1, y1) "
            "VALUES (?,?,?,?,?,?,?)",
            [(file_id, no, *spot) for no in changed for spot in spots.get(no, ())])
        conn.execute("UPDATE files SET content = ?, ocr = COALESCE(ocr, 0) + ? WHERE id = ?",
                     (_swap_pages(content, [(was[no], new[no]) for no in sorted(changed)]),
                      n_ocr, file_id))
        add_placed_tags(conn, file_id)
    if not unread and not held:
        mark_layer(conn, file_id, LAYER_RULES)
    return len(changed) - n_ocr, n_ocr, sorted(set(left) & set(lost))


# "Read old scans again" is worth its hours from this reader on: PP-OCRv6
# (ocr_engine.READER_V6).
REREAD_READER = 2
# Pages "Read old scans again" reads between commits: what a stop or a power cut
# can cost, half a minute of OCR.
REREAD_BATCH = 20


def reread_scans(conn, file_id, full_path, dpi, reader, on_page=None):
    """Read the scanned pages of an indexed, unchanged PDF by OCR again with
    reader, a better one than read them, and put what it reads in place of what
    the index holds of them: their chunks, tags, tag places and their part of
    files.content. Every other page stays as it is -- the drawing sheets too, a
    minute each and read as well by either reader -- so dpi is the file's own
    files.drawing_dpi, by which its sheets are told from its pages.

    The pages are kept in reread_pages as they are read, REREAD_BATCH to a
    commit, and take their places together once the last is read: a build stopped
    in a 1,200-page manual carries on where it was, and until then the manual is
    found by its old text. A page that fails keeps its old text. Returns (pages
    read again, [pages that failed]); committing the end of it is the caller's."""
    import fitz
    path = _fs_path(full_path)
    is_drawing = _is_drawing_file(os.path.basename(full_path))
    with fitz.open(path) as pdf:
        pages, layer = _layer_pages(pdf, on_page)
        # As extract_pages tells them apart, on the text the PDF has.
        sheets = {no for no, t in pages
                  if _sheet_kind(pdf, pdf[no - 1], t, is_drawing)} if dpi else set()
        todo = [no for no in scanned_pages(pages) if no not in sheets]
        if is_drawing and not sheets and mostly_scanned(len(todo), len(pages)):
            todo = []                    # only its title block was read, or each page as a sheet
        for no in _pictured_before(conn, file_id):
            if _picture_kind(pdf, no, is_drawing, dpi) == 'page':
                todo.append(no)          # a scan beside a little text (picture_pages)
            else:
                sheets.add(no)
        todo = sorted(set(todo) - sheets)[:build_files.ocr_cap(True)]
        sheets |= _inset_pages(conn, file_id)    # what was read of a picture on them stays
        pages, _spots = _with_layer_tags(pdf, pages, layer)

    done = {no: (text, places) for no, text, places in conn.execute(
        "SELECT page, text, places FROM reread_pages WHERE file_id = ? AND reader = ?",
        (file_id, reader))}
    wait = [no for no in todo if no not in done]
    error = ''
    for at in range(0, len(wait), REREAD_BATCH):
        batch, places = wait[at:at + REREAD_BATCH], {}

        def tick(n, _of, _base=len(todo) - len(wait) + at):
            if on_page is not None:
                on_page(_base + n, len(todo), 'old scan')

        read, why = _ocr_pages(path, only=set(batch), on_page=tick, places=places)
        error = error or why
        rows = [(file_id, no, reader, text, json.dumps(places.get(no, [])))
                for no, text in read if not text.startswith('[OCR failed')]
        conn.executemany("INSERT OR REPLACE INTO reread_pages "
                         "(file_id, page, reader, text, places) VALUES (?,?,?,?,?)", rows)
        conn.commit()
        done.update((no, (text, spots)) for _, no, _, text, spots in rows)
    done = {no: done[no] for no in todo if no in done}
    new = list(done)
    failed = [no for no in todo if no not in done]
    if failed and not new:
        raise RuntimeError(error or 'no page could be read')
    if new:
        chunks, spans = _stored_chunks(conn, file_id)
        lost = set(layer.lost) if layer is not None else set()
        full = {}                        # every page's text, as extract_pages gives it
        for no, t in pages:
            if no in done:
                full[no] = f"{t.strip()}\n{done[no][0]}" if t.strip() else done[no][0]
            elif no in sheets or no in lost or no in failed:
                # What OCR read of it is in its chunks alone: every word, though a
                # heading said again on page after page only the first time.
                rest = (_after_layer(chunks[no], t)
                        if no in sheets and len(t.strip()) >= PAGE_TEXT_MIN else None)
                if rest is None:
                    full[no] = (_stored_text(chunks[no]).strip().replace(' [KKS] ', '\n[KKS] ')
                                or t)
                else:
                    full[no] = f"{t.strip()}\n{rest.strip()}" if rest else t
            else:
                full[no] = t
        _put_pages(conn, file_id, {no: full[no] for no in _with_neighbours(spans, new)},
                   is_drawing)
        conn.executemany("DELETE FROM tag_boxes WHERE file_id = ? AND page = ?",
                         [(file_id, no) for no in new])
        conn.executemany(
            "INSERT INTO tag_boxes (file_id, page, tag_norm, x0, y0, x1, y1) "
            "VALUES (?,?,?,?,?,?,?)",
            [(file_id, no, *spot) for no in new for spot in json.loads(done[no][1])])
        conn.execute("UPDATE files SET content = ? WHERE id = ?",
                     ('\n'.join(full[no] for no, _ in pages), file_id))
        add_placed_tags(conn, file_id)
    mark_reader(conn, file_id, reader)
    return len(new), failed


def _swap_pages(content, swaps):
    """content with each (old text, new text) put in place, in page order. The
    [KKS] line an older build closed the old text with goes with it."""
    out, at, missed = [], 0, []
    for old, new in swaps:
        old = old.rstrip()
        i = content.find(old, at)
        if i < 0:
            missed.append((old, new))
            continue
        out += [content[at:i], new.rstrip()]
        at = i + len(old)
        if content.startswith('\n[KKS] ', at):
            end = content.find('\n', at + 1)
            at = end if end >= 0 else len(content)
    content = ''.join(out) + content[at:]
    for old, new in missed:              # out of order: not seen to happen
        content = content.replace(old, new.rstrip(), 1)
    return content


def search_db(conn, query, lot_filter='', disc_filter='', scanned_filter=''):
    """Rows of (name, path, type, lot, discipline, system_code, doc_number,
    revision, is_scanned, ocr, page_count, pages, loose) -- ocr is how many
    pages were read by OCR, pages where the query appears, e.g. '3–5, 9',
    empty when it matched only the name or no query was given.

    The query is looked for as DB Search looks for it (core/fts_search.py):
    as a phrase, in a name, or as a KKS tag however spaced and with or without
    its unit, which come first; then as every word apart, which come after
    with loose True."""
    cur = conn.cursor()
    params = {}
    where_clauses = ["name != 'BASE_PATH'"]   # the folder-root row, not a document
    loose = '0'
    globs = []
    has_ocr = 'ocr' in {r[1] for r in cur.execute("PRAGMA table_info(files)")}

    if query.strip():
        tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        globs = kks.search_globs(query) if 'kks_tags' in tables else []
        strict, loose, params = fts_search.conditions(query, globs, 'files',
                                                      boxes='tag_boxes' in tables)
        where_clauses.append(f"({strict} OR {loose})")
        loose = f"NOT {strict}"
    if lot_filter:
        where_clauses.append("lot = :lot")
        params['lot'] = lot_filter
    if disc_filter:
        where_clauses.append("discipline = :disc")
        params['disc'] = disc_filter
    # Matching doc_source.source_label(): 'text' = text layer only, 'ocr' = any page read
    # by OCR (OCR and Text+OCR), 'scanned' = mostly scans, none OCR'd. A
    # database from before files.ocr has no OCR rows to show.
    if scanned_filter == 'text':
        where_clauses.append("is_scanned = 0 AND ocr = 0" if has_ocr else "is_scanned = 0")
    elif scanned_filter == 'ocr':
        where_clauses.append("ocr > 0" if has_ocr else "0")
    elif scanned_filter == 'scanned':
        where_clauses.append("is_scanned = 1 AND ocr = 0" if has_ocr else "is_scanned = 1")

    sql = f"""
        SELECT id, name, path, type, lot, discipline, system_code, doc_number,
               revision, is_scanned, {'ocr' if has_ocr else 'NULL'}, page_count,
               {loose} AS loose
        FROM files
        WHERE {" AND ".join(where_clauses)}
        ORDER BY loose, lot, discipline, name LIMIT 500
    """
    rows = cur.execute(sql, params).fetchall()
    pages = fts_search.hit_pages(conn, [r[0] for r in rows if not r[-1]],
                                 [r[0] for r in rows if r[-1]], query, globs)
    return [(*r[1:-1], doc_source.page_text(pages.get(r[0])), bool(r[-1])) for r in rows]


# Result table layout; open_file reads the path back from COL_PATH.
# Doc Number is left out: it is already in the file name, and files.doc_number
# stays in the database for search, revisions and the Data Brain.
RESULT_COLUMNS = ["Name", "Lot", "Disc", "System", "Rev",
                  "Source", "Pages", "Type", "Path"]
COL_PATH = RESULT_COLUMNS.index("Path")
# A file that holds every word of the search, but not together, is listed
# after the phrase hits in grey italics; the Source colour stays.
LOOSE_INK = '#8A94A3'
LOOSE_TIP = "Has every word of the search, but not together as a phrase"


# ─────────────────────────────────────────────────────────────────────────────
#  WORKER THREAD
# ─────────────────────────────────────────────────────────────────────────────
class _LayerCount:
    """The pages a build read although their text layer was damaged, for its
    notes."""

    def __init__(self):
        self.files = self.decoded = self.ocr = 0

    def add(self, counts):
        self.files += any(counts)
        self.decoded += counts[0]
        self.ocr += counts[1]

    def __str__(self):
        return (f"Text layers that were a font's glyph numbers instead of text, read after "
                f"all in {self.files:,} document(s): {self.decoded:,} page(s) decoded, "
                f"{self.ocr:,} read by OCR.")


class IndexWorker(QThread):
    progress   = Signal(int, int, str)   # current, total, filename
    finished   = Signal(int, int)        # added, skipped
    error      = Signal(str)
    preview    = Signal(str, bytes, list, int)  # name, page png, first chunks, total chunks

    def __init__(self, folder_path, db_file, use_ocr, incremental,
                 ext_filter=None, path_filter=None, semantic=False, drawing_dpi=0,
                 reread=False):
        super().__init__()
        self.folder_path = folder_path
        self.db_file     = db_file
        self.use_ocr     = use_ocr
        self.incremental = incremental
        self.ext_filter  = ext_filter    # set of extensions, e.g. {'.pdf'}
        self.path_filter = path_filter   # set of absolute paths (cho Cần OCR)
        self.semantic    = semantic      # also embed every chunk (optional)
        self.drawing_dpi = drawing_dpi   # "OCR drawings": sheet resolution, 0 = off
        self.reread      = reread        # "Read old scans again", with Incremental and OCR
        self._stop       = False
        self._detail     = False     # render a page preview per file while on
        self.skip_log    = ''        # path of the report, once there is one
        self.semantic_note = ''      # how far the vectors go, once a build has ended
        self.build_notes = []        # about the build itself: one cut off before it, ...

    def stop(self):
        self._stop = True

    def set_detail(self, on):
        """Turn the live page preview on or off, safely mid-run. Off costs nothing."""
        self._detail = bool(on)

    def _emit_preview(self, full_path, ext, content, pages, is_scanned):
        """Render the file's first (or title-block) page and its chunks for the
        Detail panel. Only called while Detail is on, and throttled by the caller."""
        import io as _io
        name = os.path.basename(full_path)
        is_drawing = _is_drawing_file(name)
        if pages:
            recs = _page_chunks(pages, is_drawing)
            chunks = [(h, b) for h, b, _ps, _pe, _br in recs]
        else:
            chunks = _split_chunks(content)
        png = b''
        if ext == '.pdf':
            try:
                import fitz
                with fitz.open(full_path) as pdf:
                    if len(pdf):
                        pix = pdf[0].get_pixmap(dpi=110)
                        png = pix.tobytes("png")
            except Exception:
                png = b''
        self.preview.emit(name, png, chunks[:40], len(chunks))

    def run(self):
        _keep_awake(True)
        marker = progress_marker(self.db_file)
        conn = None
        try:
            conn = init_db(self.db_file, BUILD_WAIT)

            # Lưu BASE_PATH
            cur = conn.cursor()
            cur.execute("DELETE FROM files WHERE name='BASE_PATH'")
            cur.execute(
                "INSERT INTO files (name, path, type, content) VALUES (?,?,?,?)",
                ('BASE_PATH', self.folder_path, 'folder', '')
            )
            # Skip logs and markers -- this build's, or another database's
            # beside it -- indexed as documents by builds from before they
            # were left out of the walk.
            own = build_files.own_files(self.db_file)
            for (rel,) in cur.execute(
                    "SELECT path FROM files WHERE name LIKE '%\\_skipped.txt' ESCAPE '\\' "
                    "OR name LIKE '%\\_inprogress.json' ESCAPE '\\'").fetchall():
                full = os.path.join(self.folder_path, rel)
                if (os.path.normcase(os.path.abspath(full)) in own
                        or build_files.is_build_artefact(os.path.dirname(full),
                                                         os.path.basename(full))):
                    _forget(conn, rel)

            # The last build was cut off: say so, and count it against the file
            # it was reading. The count holds through any kind of build -- one
            # that reads every file again would otherwise crash on it for ever --
            # and goes when the file changes or is once read through.
            build_notes = []   # for the skip log and the Done dialog
            now = datetime.now().strftime('%Y-%m-%d %H:%M')
            prev = interrupted_build(self.db_file)
            if prev:
                where = prev.get('file')
                doing = {'read': 'reading', 'semantic': 'embedding'}.get(prev.get('phase'), '')
                build_notes.append("The previous build did not finish (the app closed or crashed, "
                             "or the power went)"
                             + (f", while {doing} {where}." if where and doing else "."))
                if where and prev.get('phase') == 'read':
                    try:
                        size = max(1, os.path.getsize(
                            _fs_path(os.path.join(self.folder_path, where))) // 1024)
                    except OSError:
                        size = None
                    row = cur.execute("SELECT crashes, size_kb FROM interrupted_reads "
                                      "WHERE path = ?", (where,)).fetchone()
                    crashes = row[0] + 1 if row and row[1] == size else 1
                    cur.execute("INSERT OR REPLACE INTO interrupted_reads VALUES (?,?,?,?)",
                                (where, crashes, size, now))
            suspects = {p: (n, kb) for p, n, kb in
                        cur.execute("SELECT path, crashes, size_kb FROM interrupted_reads")}
            conn.commit()
            started = now
            _mark(marker, started=started, file=None, phase='start')

            self.progress.emit(0, 0, 'Checking the equipment tags already indexed...')
            missed = add_missed_tags(conn, should_stop=lambda: self._stop)
            if missed:
                build_notes.append(f"{missed:,} equipment tags this version can read were "
                                   f"added to files already indexed.")

            # The files to read, and those passed over, as build_files.walk sees
            # them; the library report counts the same.
            all_files, passed_over, junk, walk_errors = build_files.walk(
                self.folder_path, self.db_file)
            unsupported = {ext: len(paths) for ext, paths in passed_over.items()}

            # What the index holds that is gone from the folder (_gone_files).
            gone, kept = _gone_files(conn, self.folder_path, all_files, walk_errors)
            for n, rel in enumerate(gone, 1):
                if self._stop:
                    gone = gone[:n - 1]
                    break
                self.progress.emit(n, len(gone), f'Taking out of the index, no longer '
                                                 f'in the folder: {os.path.basename(rel)}')
                _forget(conn, rel)
            if gone:
                conn.commit()
                build_notes.append(f"Taken out of the index, no longer in the folder: "
                                   f"{len(gone):,} file(s).")
            if kept:
                build_notes.append(kept)

            indexed_state = get_indexed_state(conn) if self.incremental else {}

            # Per-category build (ext_filter / path_filter): keep only the files in
            # scope, so the progress bar counts the real workload -- e.g. the 132
            # scanned PDFs behind the "Cần OCR" card, not every file walked. A full
            # build (no filter) leaves all_files untouched.
            if self.ext_filter or self.path_filter:
                all_files = [
                    p for p in all_files
                    if (not self.ext_filter
                        or os.path.splitext(p)[1].lower() in self.ext_filter)
                    and (not self.path_filter or p in self.path_filter)
                ]

            total    = len(all_files)
            added    = 0
            skipped  = 0
            failures = []      # (path, reason) -- written out at the end
            pdf_notes = []     # (path, [MuPDF messages]) -- PDFs read despite damage
            cut_off  = []      # (path, pages OCR read, [pages past the cap left unread])
            layers   = _LayerCount()   # pages with a damaged text layer, read after all
            reader   = 0       # "Read old scans again": the reader to do it with
            again    = [0, 0, 0, 0]   # files to look at, looked at, read again; pages
            pictures = [0, 0]  # scanned pages with a little text beside: files, pages
            insets   = [0, 0]  # sheets with a picture pasted on them: files, sheets
            office   = [0, 0]  # pictures in Word and PowerPoint: files, slides or pictures
            dirty    = 0       # documents written since the last commit
            import time
            last_preview = 0.0  # throttle the Detail preview so it never slows indexing
            _quiet_mupdf()

            # Semantic, file by file: a file's chunks are embedded as soon as they
            # are written, and committed with them. The vectors used to be made
            # only after the last file, so a build stopped anywhere before that --
            # a 36-hour one, stopped near its end -- kept not one of them. A file
            # an incremental build skips is topped up as it passes, so an older
            # database fills in file by file too, and a stop keeps what was done.
            semantic, live_semantic = None, False
            if self.semantic:
                try:
                    import core.semantic as semantic
                    live_semantic = semantic.available()
                    if not live_semantic:
                        failures.append((self.db_file,
                                         'semantic skipped: fastembed not installed'))
                except Exception as e:
                    failures.append((self.db_file, f'semantic unavailable: '
                                                   f'{type(e).__name__}: {e}'))

            def embed(file_id, n, name):
                """Embed one file's chunks that have no vector; how many were done.
                The first failure is reported and ends it for this build -- the
                file itself stays indexed, and a later build tops it up."""
                nonlocal live_semantic
                try:
                    return semantic.embed_file(
                        conn, file_id, should_stop=lambda: self._stop,
                        progress=lambda d, t: self.progress.emit(
                            n, total, f"Semantic {d}/{t} · {name}"))
                except Exception as e:
                    live_semantic = False
                    failures.append((self.db_file,
                                     f'semantic embedding failed at {name}: '
                                     f'{type(e).__name__}: {e} -- the files from here '
                                     f'on have no vectors until a later build'))
                    return 0

            if self.reread and self.incremental and self.use_ocr:
                self.progress.emit(0, 0, 'Loading the OCR models...')
                reader = _ocr_reader(load=True)
                if reader < REREAD_READER:
                    build_notes.append('"Read old scans again" was left out: the PP-OCRv6 '
                                       'reader could not be loaded.')
                    reader = 0
                else:
                    states = (indexed_state.get(os.path.relpath(p, self.folder_path))
                              for p in all_files)
                    again[0] = sum(1 for s in states if s and s[4] and s[8] < reader)

            last_commit = time.monotonic()

            def commit():
                nonlocal dirty, last_commit
                conn.commit()
                dirty, last_commit = 0, time.monotonic()

            for idx, full_path in enumerate(all_files):
                if self._stop:
                    break

                rel_path = os.path.relpath(full_path, self.folder_path)
                name = os.path.basename(full_path)
                self.progress.emit(idx + 1, total, name)
                _mupdf_notes()                    # drop what earlier work left

                def on_page(done, of, what="page", _n=idx + 1, _name=name):
                    """Page progress inside a long scan -- a 274-page report
                    used to sit on one progress step for four minutes -- and
                    the Stop button, honoured between pages (or drawing tiles),
                    not files."""
                    if self._stop:
                        raise IndexingStopped
                    self.progress.emit(_n, total, f"OCR {what} {done}/{of} · {_name}")

                # Incremental: skip only while the file on disk still matches
                # the row already in the index -- same size, not modified since
                # -- and its drawings were not read coarser than asked now.
                state = indexed_state.get(rel_path)
                missed = None        # sheets older SHEET_RULES passed over, to add
                left = None          # scanned pages an older OCR cap left unread, to add
                damaged = False      # pages stored as a font's glyph numbers, to read again
                scans = False        # scanned pages an older reader read, to read again
                look = None          # where a picture may say something never read
                whole = False        # an unchanged file, read again from beginning to end
                if self.incremental and _is_unchanged(full_path, state):
                    finer = _finer_drawings(full_path, state, self.drawing_dpi)
                    missed = (None if finer
                              else _sheets_missed(conn, full_path, state, self.drawing_dpi))
                    if not finer and missed != 'all':
                        left = _ocr_left(full_path, state, self.use_ocr)
                        damaged = _damaged_layer(conn, full_path, state)
                        scans = bool(reader) and _old_scans(conn, full_path, state, reader)
                        look = _maybe_pictures(conn, full_path, state, self.use_ocr,
                                               self.drawing_dpi)
                    if (not finer and missed is None and left is None and not damaged
                            and not scans and not look):
                        skipped += 1
                        if live_semantic:
                            _mark(marker, started=started, file=rel_path, phase='semantic',
                                  n=idx + 1, total=total)
                            if embed(state[3], idx + 1, name):
                                commit()         # a file's vectors, kept as they come
                        if (conn.in_transaction            # marks of what was looked at
                                and time.monotonic() - last_commit >= COMMIT_SECONDS):
                            commit()
                        continue
                    whole = finer or 'all' in (missed, scans, look)
                    if finer or missed == 'all':
                        what = [f"Drawings again at {self.drawing_dpi} dpi"]
                    elif whole:
                        what = ["Read again whole"]
                    else:
                        what = ([f"{len(missed)} sheets passed over before at "
                                 f"{self.drawing_dpi} dpi"] if missed else []) + (
                                [f"{len(left[0])} scanned pages an older OCR cap left out"]
                                if left else []) + (
                                ["Checking a damaged text layer"] if damaged else []) + (
                                [f"Old scans, file {again[1] + 1:,} of {again[0]:,}"]
                                if scans else []) + (
                                ["Looking for pictures never read"] if look else [])
                    self.progress.emit(idx + 1, total, f"{', '.join(what)} · {name}")

                # A file the app quit on CRASHES_TO_SKIP times is left out until
                # it changes.
                crash = suspects.get(rel_path)
                if crash and crash[0] >= CRASHES_TO_SKIP:
                    try:
                        size_now = max(1, os.path.getsize(_fs_path(full_path)) // 1024)
                    except OSError:
                        size_now = None
                    if size_now == crash[1]:
                        skipped += 1
                        failures.append((full_path, (
                            f"not read: the app quit {crash[0]} times while reading it "
                            f"(a damaged file can crash the PDF or OCR library). It is "
                            f"read again once the file changes -- open and save it again, "
                            f"or replace it.")))
                        continue
                _mark(marker, started=started, file=rel_path, phase='read',
                      n=idx + 1, total=total)

                if not whole and (isinstance(missed, list) or left or damaged or scans
                                  or look):
                    # Only those sheets and pages, added to the file or put in
                    # place of what it holds of them. What the
                    # batch holds is committed first, so a failure takes back this
                    # file alone.
                    commit()
                    try:
                        if isinstance(missed, list):
                            add_sheets(conn, state[3], full_path, missed, self.drawing_dpi,
                                       on_page)
                        if left:
                            to_read, still = left
                            to_read = [no for no in to_read if not missed or no not in missed]
                            if to_read:
                                add_scanned_pages(conn, state[3], full_path, to_read, on_page)
                            if still:
                                cut_off.append((full_path, state[4] + len(to_read), still))
                        n_dec = n_read = 0
                        if damaged:
                            n_dec, n_read, still = repair_layer(
                                conn, state[3], full_path, self.use_ocr, self.drawing_dpi,
                                on_page)
                            layers.add((n_dec, n_read))
                            if still:
                                cut_off.append((full_path, n_read, still))
                        n_again = 0
                        if scans:
                            commit()     # it keeps its pages as it goes, a stop included
                            n_again, unread = reread_scans(conn, state[3], full_path, state[2],
                                                           reader, on_page)
                            again[1] += 1
                            again[2] += n_again > 0
                            again[3] += n_again
                            if unread:
                                failures.append((full_path, (
                                    f"{len(unread)} scanned page(s) not read again, the first "
                                    f"page {unread[0]}: they keep their old text")))
                        n_pictures, n_insets = add_pictures(
                            conn, state[3], full_path, look, self.drawing_dpi,
                            on_page) if look else (0, 0)
                        pictures[0] += n_pictures > 0
                        pictures[1] += n_pictures
                        insets[0] += n_insets > 0
                        insets[1] += n_insets
                        if rel_path in suspects:     # read through this time
                            cur.execute("DELETE FROM interrupted_reads WHERE path = ?",
                                        (rel_path,))
                        if live_semantic:
                            _mark(marker, started=started, file=rel_path, phase='semantic',
                                  n=idx + 1, total=total)
                            embed(state[3], idx + 1, name)
                        if (isinstance(missed, list) or left or n_dec or n_read or n_again
                                or n_pictures or n_insets):
                            added += 1
                        else:
                            skipped += 1             # looked at, and nothing to repair
                        commit()
                    except IndexingStopped:
                        break
                    except Exception as e:
                        conn.rollback()
                        skipped += 1
                        failures.append((full_path, f'pages passed over before not added: '
                                                    f'{type(e).__name__}: {e}'))
                    continue

                _ext = os.path.splitext(full_path)[1].lower()

                try:
                    ext          = _ext
                    file_size_kb = max(1, os.path.getsize(_fs_path(full_path)) // 1024)
                    meta         = parse_metadata(os.path.basename(full_path))

                    places, info = {}, {}
                    content, is_scanned, ocr, page_count, pages = extract_pages(
                        full_path, self.use_ocr, on_page=on_page,
                        drawing_dpi=self.drawing_dpi, places=places, info=info)
                    notes = _mupdf_notes()
                    if notes:
                        pdf_notes.append((full_path, notes))
                    if info.get('ocr_left'):
                        cut_off.append((full_path, ocr, info['ocr_left']))

                    if content is None:
                        skipped += 1
                        failures.append((full_path, 'no extractor for this format'))
                        continue

                    # extract_content reports most trouble as an "[Error: ...]"
                    # string rather than raising, and that string was then
                    # indexed as if it were the document. Still index it -- the
                    # row has to exist -- but say so in the report.
                    if content.startswith('[Error:') or content.startswith('[OCR Error:'):
                        if whole:                # what the index holds of it is better
                            skipped += 1
                            failures.append((full_path, (
                                f"not read again, it keeps the text it had: "
                                f"{content[:200].strip()}")))
                            continue
                        failures.append((full_path, content[:200].strip()))

                    file_id = insert_file(
                        conn,
                        os.path.basename(full_path),
                        rel_path, ext, content,
                        meta, is_scanned, ocr, page_count, file_size_kb,
                        info.get('drawing_dpi', 0)
                    )
                    if rel_path in suspects:     # read through this time: not its fault
                        cur.execute("DELETE FROM interrupted_reads WHERE path = ?", (rel_path,))
                    embedded = 0
                    if file_id:
                        insert_chunks(conn, file_id, content, pages,
                                      _is_drawing_file(os.path.basename(full_path)))
                        insert_tag_boxes(conn, file_id, places)
                        add_placed_tags(conn, file_id)
                        mark_sheets(conn, file_id, info.get('sheet_rules', 0))
                        if info.get('pictures_error'):
                            failures.append((full_path, (
                                f"indexed, but not looked through for text in pictures; "
                                f"the next build with Incremental does: "
                                f"{info['pictures_error']}")))
                        if ext in office_text.EXTENSIONS:
                            mark_pictures(conn, file_id,
                                          info.get('office_rules', office_text.RULES),
                                          info.get('pictures', ()))
                            office[0] += ocr > 0
                            office[1] += ocr
                        elif ext == '.pdf':
                            mark_layer(conn, file_id, info.get('layer_rules', 0))
                            layers.add(info.get('layer', (0, 0)))
                            found = info.get('pictures')
                            mark_pictures(conn, file_id,
                                          0 if found is None or info.get('pictures_error')
                                          else picture_pages.RULES, found or ())
                            pictures[0] += bool(found)
                            pictures[1] += len(found or ())
                            insets[0] += bool(info.get('insets'))
                            insets[1] += len(info.get('insets') or ())
                        mark_reader(conn, file_id, _ocr_reader() if ocr else 0)
                        if scans == 'all':
                            again[1] += 1
                            again[2] += ocr > 0
                            again[3] += ocr
                        if live_semantic:
                            _mark(marker, started=started, file=rel_path, phase='semantic',
                                  n=idx + 1, total=total)
                            embedded = embed(file_id, idx + 1, name)
                    added += 1
                    if self._detail and (time.monotonic() - last_preview) > 0.4:
                        last_preview = time.monotonic()
                        try:
                            self._emit_preview(full_path, ext, content, pages, is_scanned)
                        except Exception:
                            pass
                    dirty += 1
                    # Committed at once when the file was read by OCR or
                    # embedded -- minutes of work a crash or a power cut would
                    # otherwise take with it, beside a commit's milliseconds --
                    # and never more than COMMIT_SECONDS after the last commit.
                    if (dirty >= COMMIT_EVERY or ocr or embedded
                            or time.monotonic() - last_commit >= COMMIT_SECONDS):
                        commit()
                except IndexingStopped:
                    # Stop pressed mid-document: leave it out entirely, so an
                    # incremental run reads it again instead of skipping a
                    # half-OCR'd file as done.
                    break
                except Exception as e:
                    # A locked file, a corrupt PDF, an OCR crash, a path the OS
                    # will not open. Only OSError used to be caught, so anything
                    # else ended the whole run; and nothing was ever recorded,
                    # which is why 30 missing documents took measuring to find.
                    skipped += 1
                    failures.append((full_path, f'{type(e).__name__}: {e}'))
                    continue

            conn.commit()
            # Over the whole database, not just this run's files: a new
            # revision changes which of the older files is still the latest.
            try:
                rebuild_doc_revisions(conn)
                conn.commit()
            except Exception as e:
                conn.rollback()
                failures.append((self.db_file, f'latest-revision table not rebuilt: '
                                               f'{type(e).__name__}: {e}'))
            # Merge the FTS b-trees once, at the end. An index built a document
            # at a time leaves hundreds of thousands of small segments behind.
            try:
                cur3 = conn.cursor()
                cur3.execute("INSERT INTO files_fts(files_fts) VALUES('optimize')")
                cur3.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
                conn.commit()
            except Exception:
                pass

            # Semantic, the rest: chunks no file of this build embedded -- files
            # outside its filter, or ones left without vectors that it did not
            # pass. Not after a stop: what is done is kept, and the next build
            # with Semantic ticked carries on. Either way the build says how far
            # the vectors go, so a database is never taken for searchable by
            # meaning when it is not.
            self.semantic_note = ''
            if semantic is not None:
                if live_semantic and not self._stop:
                    try:
                        self.progress.emit(0, 0, 'Embedding the remaining chunks (semantic)...')
                        semantic.build_embeddings(
                            conn,
                            progress=lambda d, t: self.progress.emit(
                                d, t, f'Embedding chunks {d}/{t}'),
                            should_stop=lambda: self._stop,
                        )
                    except Exception as e:
                        failures.append((self.db_file,
                                         f'semantic embedding failed: '
                                         f'{type(e).__name__}: {e}'))
                try:
                    have, of = semantic.coverage(conn)
                    if have:
                        semantic.write_meta(conn)
                    self.semantic_note = f"Semantic: {have:,} of {of:,} chunks have vectors."
                    if have < of:
                        self.semantic_note += (
                            " The rest are added by the next build with Semantic ticked;"
                            " with Incremental it only fills in what is missing.")
                except Exception:
                    pass

            if 'The rest' in self.semantic_note:
                build_notes.append(self.semantic_note)
            if layers.files:
                build_notes.append(str(layers))
            if pictures[0]:
                build_notes.append(
                    f"Scanned pages with a stamp, a title or a page number beside the picture, "
                    f"read by OCR: {pictures[1]:,} page(s) in {pictures[0]:,} document(s).")
            if insets[0]:
                build_notes.append(
                    f"Pictures pasted on drawings of A3 and larger, a table or a legend, read "
                    f"by OCR: on {insets[1]:,} sheet(s) in {insets[0]:,} document(s).")
            if office[0]:
                build_notes.append(
                    f"Pictures in Word and PowerPoint files read by OCR: {office[1]:,} slide(s) "
                    f"or picture(s) in {office[0]:,} document(s).")
            if again[0]:
                to_go = again[0] - again[1]
                build_notes.append(
                    f"Old scans read again: {again[3]:,} page(s) in {again[2]:,} document(s)."
                    + (f" {to_go:,} document(s) still to look at: a build with \"Read old "
                       f"scans again\" ticked carries on from here." if to_go
                       else " None are left."))
            if cut_off:
                build_notes.append(
                    f"More scanned pages than OCR reads in one document "
                    f"({build_files.ocr_cap(_paddle_ready()):,}): {len(cut_off)} document(s), "
                    f"whose pages past it are not searchable. The skip log names them.")
            self.build_notes = build_notes
            self._write_skip_log(failures, unsupported, junk, pdf_notes, build_notes,
                                 cut_off, gone)
            conn.close()
            self.finished.emit(added, skipped)

        except Exception as e:
            self.error.emit(str(e))
        finally:
            # Left open after an error, it would keep the database locked for
            # every other tab and program until the app is closed.
            if conn is not None:
                conn.close()
            # Ended, however it ended: no longer "cut off". A crash or a power
            # cut never gets here, and leaves the marker for the next build.
            try:
                os.remove(marker)
            except OSError:
                pass
            _keep_awake(False)

    def _write_skip_log(self, failures, unsupported, junk=0, pdf_notes=(), notes=(),
                        cut_off=(), gone=()):
        """Write what did not make it into the index, beside the database: the
        scanned pages past the OCR cap (cut_off), the files taken out of it
        because they are gone from the folder (gone), and the PDFs MuPDF had to
        work around (pdf_notes) -- still indexed -- after notes about the build
        itself: one cut off before it, vectors still missing."""
        self.skip_log = ''
        if not (failures or unsupported or junk or pdf_notes or notes or cut_off or gone):
            return
        path = build_files.skip_log(self.db_file)
        try:
            with io.open(path, 'w', encoding='utf-8', newline='\n') as fh:
                fh.write(f"Source folder : {self.folder_path}\n")
                fh.write(f"Written       : "
                         f"{datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n")
                for note in notes:
                    fh.write(f"{note}\n\n")
                if cut_off:
                    fh.write(f"Scanned pages OCR did not read, past the most it reads in one "
                             f"document ({len(cut_off)}):\n")
                    for p, read, left in cut_off:
                        fh.write(f"  {p}\n      {read:,} pages read by OCR; {len(left):,} "
                                 f"scanned pages not, from page {left[0]:,} to {left[-1]:,}\n")
                    fh.write("\n")
                if unsupported:
                    fh.write("Formats with no extractor (never indexed):\n")
                    for ext, n in sorted(unsupported.items(), key=lambda kv: -kv[1]):
                        fh.write(f"  {ext or '(no extension)':<16}{n:>7} file(s)\n")
                    fh.write("\n")
                if junk:
                    fh.write(f"System / Office junk skipped by name: {junk} "
                             f"file(s) matching {build_files.JUNK_NAMES}\n\n")
                if gone:
                    fh.write(f"Taken out of the index, no longer in the folder "
                             f"({len(gone)}):\n")
                    for p in gone:
                        fh.write(f"  {p}\n")
                    fh.write("\n")
                if failures:
                    fh.write(f"Files that failed ({len(failures)}):\n")
                    for p, why in failures:
                        fh.write(f"  {p}\n      {why}\n")
                if pdf_notes:
                    fh.write(f"\nPDFs indexed despite damage MuPDF worked around "
                             f"({len(pdf_notes)}). Most of it is harmless (3D "
                             f"annotations, colour profiles, layers); \"cannot find\" "
                             f"means a missing object, which may leave a page blank:\n")
                    for p, notes in pdf_notes:
                        fh.write(f"  {p}\n")
                        for line in notes[:3]:
                            fh.write(f"      {line[:160]}\n")
                        if len(notes) > 3:
                            fh.write(f"      … {len(notes) - 3} more\n")
            self.skip_log = path
        except Exception:
            self.skip_log = ''


# ─────────────────────────────────────────────────────────────────────────────
#  SCAN WORKER  (chỉ đếm file – không extract nội dung)
# ─────────────────────────────────────────────────────────────────────────────
class ScanWorker(QThread):
    progress = Signal(int, int)             # current, total
    finished = Signal(dict, int, list, list)  # counts, ocr_needed, scanned_paths, all_files

    def __init__(self, folder_path):
        super().__init__()
        self.folder_path = folder_path

    def run(self):
        import fitz as _fitz
        _quiet_mupdf()
        counts        = {}
        ocr_needed    = 0
        scanned_paths = []

        all_files = []
        for root, _, fnames in os.walk(self.folder_path):
            for fname in fnames:
                all_files.append(os.path.join(root, fname))

        total = len(all_files)
        for idx, fpath in enumerate(all_files):
            ext = os.path.splitext(fpath)[1].lower()
            counts[ext] = counts.get(ext, 0) + 1

            if ext == '.pdf':
                try:
                    # The same rule extract_pages uses for is_scanned (it used to
                    # be "page 1 under 100 characters", so the count and what
                    # indexing then did disagreed), on an even sample of pages.
                    with _fitz.open(fpath) as pdf:
                        n = pdf.page_count
                        if n <= SCAN_SAMPLE_PAGES:
                            idxs = range(n)
                        else:
                            idxs = sorted({round(k * (n - 1) / (SCAN_SAMPLE_PAGES - 1))
                                           for k in range(SCAN_SAMPLE_PAGES)})
                        sample = [(i + 1, pdf[i].get_text('text')) for i in idxs]
                    if mostly_scanned(len(scanned_pages(sample)), len(sample)):
                        ocr_needed += 1
                        scanned_paths.append(fpath)
                except Exception:
                    pass

            self.progress.emit(idx + 1, total)

        self.finished.emit(counts, ocr_needed, scanned_paths, all_files)


class ReportWorker(QThread):
    """The library report (core/library_report.py), written off the UI thread:
    reading through the files that look like copies takes a minute or two."""
    progress = Signal(int, int, str)   # done, of, what
    done     = Signal(str, list)       # the workbook's path, summary lines
    failed   = Signal(str)

    def __init__(self, db_file, folder, out_path):
        super().__init__()
        self.db_file, self.folder, self.out_path = db_file, folder, out_path
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            from core import library_report
        except ImportError:                  # run as a script from inside core/
            import library_report
        try:
            rep = library_report.gather(self.db_file, self.folder,
                                        progress=self.progress.emit,
                                        should_stop=lambda: self._stop)
            self.progress.emit(0, 0, 'Writing the workbook')
            library_report.write(rep, self.out_path)
            lines = [f"{name}: {files:,} file(s)"
                     + (f", {size}" if size else "")
                     + (f", {pages:,} pages" if pages else "")
                     for name, files, size, pages, _, _ in library_report.findings(rep)]
            self.done.emit(self.out_path, lines or ["Nothing to report."])
        except library_report.Stopped:
            self.failed.emit('Stopped.')
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


# ─────────────────────────────────────────────────────────────────────────────
#  MAIN WINDOW
# ─────────────────────────────────────────────────────────────────────────────
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("File Indexer v3  –  Van Phong")
        self.setGeometry(80, 80, 1280, 780)
        self.db_file        = None
        self.worker         = None
        self.scan_worker    = None
        self.report_worker  = None
        self._scanned_paths = []
        self._all_scanned   = []   # every file the last scan walked, for File list
        self._detail_dlg    = None  # the live preview dialog, created on first use
        self._build_ui()

    # ── UI ──────────────────────────────────────────────────────────────────
    def _build_ui(self):
        central = QWidget()
        central.setObjectName("centralWidget")
        root = QVBoxLayout(central)
        root.setSpacing(0)
        root.setContentsMargins(0, 0, 0, 0)

        # ── App header bar ───────────────────────────────────────────────────
        header = QWidget()
        header.setObjectName("appHeader")
        header.setFixedHeight(50)
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(16, 0, 16, 0)
        lbl_app = QLabel("FILE INDEXER")
        lbl_app.setStyleSheet(
            "color:#F1F5F9; font-size:16px; font-weight:700;"
            " letter-spacing:2px; background:transparent;")
        lbl_ver = QLabel("v3")
        lbl_ver.setStyleSheet(
            "color:#60A5FA; font-size:15px; font-weight:700;"
            " background:transparent; margin-left:6px;")
        sep = QLabel("|")
        sep.setStyleSheet("color:#334155; font-size:18px; background:transparent;"
                          " margin:0 10px;")
        lbl_sub = QLabel("Van Phong 1  ·  Document Index & Search")
        lbl_sub.setStyleSheet(
            "color:#64748B; font-size:11px; background:transparent;")
        for w in (lbl_app, lbl_ver, sep, lbl_sub):
            h_lay.addWidget(w)
        h_lay.addStretch()
        lbl_hint = QLabel("Double-click row to open file")
        lbl_hint.setStyleSheet(
            "color:#475569; font-size:10px; font-style:italic; background:transparent;")
        h_lay.addWidget(lbl_hint)

        # ── Content wrapper (light background) ──────────────────────────────
        content = QWidget()
        content.setObjectName("contentArea")
        content_lay = QVBoxLayout(content)
        content_lay.setSpacing(6)
        content_lay.setContentsMargins(10, 8, 10, 6)

        root.addWidget(header)
        root.addWidget(content, 1)

        # ── Row 1: DB + Index side-by-side ──────────────────────────────────
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        # Database group
        db_box = QGroupBox("Database")
        db_lay = QGridLayout(db_box)
        db_lay.setSpacing(6)
        db_lay.setContentsMargins(10, 14, 10, 8)
        self.db_input = QLineEdit()
        self.db_input.setReadOnly(True)
        self.db_input.setPlaceholderText("No database selected…")
        btn_new_db  = QPushButton("New DB")
        btn_open_db = QPushButton("Open DB")
        btn_new_db.clicked.connect(self.new_db)
        btn_open_db.clicked.connect(self.open_db)
        self.btn_report = QPushButton("Library report")
        self.btn_report.setToolTip(
            "An Excel workbook of what the folder holds twice, what the build passes over,\n"
            "what search cannot find and which files have no document number, each with\n"
            "what to do. It reads the database and the folder; nothing is changed.")
        self.btn_report.clicked.connect(lambda: self.library_report())
        db_lay.addWidget(QLabel("Path:"),   0, 0)
        db_lay.addWidget(self.db_input,     0, 1, 1, 2)
        db_lay.addWidget(btn_new_db,        1, 1)
        db_lay.addWidget(btn_open_db,       1, 2)
        db_lay.addWidget(self.btn_report,   2, 1, 1, 2)
        db_lay.setColumnStretch(1, 1)

        # Index group
        idx_box = QGroupBox("Index Folder")
        idx_lay = QGridLayout(idx_box)
        idx_lay.setSpacing(6)
        idx_lay.setContentsMargins(10, 14, 10, 8)
        self.folder_input = QLineEdit()
        self.folder_input.setReadOnly(True)
        self.folder_input.setPlaceholderText("Select folder to index…")
        btn_folder = QPushButton("Browse")
        btn_folder.clicked.connect(self.browse_folder)
        btn_scan = QPushButton("🔍  Scan")
        btn_scan.clicked.connect(self.scan_folder)
        self.chk_ocr  = QCheckBox("OCR for scanned PDFs")
        self.chk_ocr.setChecked(True)
        self.chk_ocr.setToolTip(
            "Read scanned pages by OCR, and on an NVIDIA graphics card also the text in\n"
            "pictures: a page that is a picture with a little text beside it, a table pasted\n"
            "on a drawing of A3 or larger, the pictures in Word and PowerPoint files.")
        self.chk_incr = QCheckBox("Incremental")
        self.chk_incr.setChecked(True)
        self.chk_semantic = QCheckBox("Semantic")
        self.chk_semantic.setChecked(False)
        self.chk_semantic.setToolTip(
            "Also embed every chunk for meaning-based search (multilingual-e5-large).\n"
            "Uses the GPU when available, else the CPU (slower to build; search stays fast).")
        self.btn_index = QPushButton("▶  Start Index")
        self.btn_index.setObjectName("btnStart")
        self.btn_index.clicked.connect(self.start_index)
        self.btn_stop  = QPushButton("■  Stop")
        self.btn_stop.setObjectName("btnStop")
        self.btn_stop.clicked.connect(self.stop_index)
        self.btn_stop.setEnabled(False)
        idx_lay.addWidget(QLabel("Folder:"),      0, 0)
        idx_lay.addWidget(self.folder_input,      0, 1, 1, 3)
        idx_lay.addWidget(btn_folder,             0, 4)
        idx_lay.addWidget(btn_scan,               0, 5)
        idx_lay.addWidget(self.chk_ocr,           1, 1)
        idx_lay.addWidget(self.chk_incr,          1, 2)
        idx_lay.addWidget(self.chk_semantic,      1, 3)
        idx_lay.addWidget(self.btn_index,         1, 4)
        idx_lay.addWidget(self.btn_stop,          1, 5)
        idx_lay.setColumnStretch(1, 1)
        idx_lay.setColumnStretch(3, 1)

        # Device / recommendation for the Semantic tick, filled just after the
        # window shows so the one-off onnxruntime import does not delay opening it.
        self.lbl_semantic_info = QLabel("")
        self.lbl_semantic_info.setWordWrap(True)
        self.lbl_semantic_info.setStyleSheet("font-size: 11px; color: #64748b;")
        idx_lay.addWidget(self.lbl_semantic_info, 2, 1, 1, 5)
        self.lbl_ocr_info = QLabel("")
        self.lbl_ocr_info.setWordWrap(True)
        self.lbl_ocr_info.setStyleSheet("font-size: 11px; color: #64748b;")
        idx_lay.addWidget(self.lbl_ocr_info, 3, 1, 1, 5)

        # Drawing sheets: a P&ID exported from AutoCAD draws its tags as SHX
        # strokes, so its text layer holds the title block and nothing else.
        self.chk_drawings = QCheckBox("OCR drawings")
        self.chk_drawings.setToolTip(
            "Read whole drawing sheets (P&ID, layouts) by OCR, including tags drawn as\n"
            "AutoCAD SHX strokes, and put two-line tags back together (10MAW85 / AA001).\n"
            "Slow: an A1 sheet with tags takes about 25 s at 600 dpi, 11 s at 300 dpi on an\n"
            "RTX 4060; one whose quick look finds no new tag, about 3 s.")
        self.cmb_drawing_dpi = QComboBox()
        self.cmb_drawing_dpi.addItem("600 dpi (most tags)", 600)
        self.cmb_drawing_dpi.addItem("300 dpi (faster)", 300)
        self.cmb_drawing_dpi.setToolTip(
            "600 dpi reads each sheet at 300 dpi as well and keeps the tags of both:\n"
            "on the 25007 P&ID 567 tags, against 485 at 600 alone and 525 at 300.\n"
            "With Incremental, drawings read at 300 dpi are read again when 600 is\n"
            "chosen later, and sheets older builds passed over are read once.")
        self.chk_ocr.toggled.connect(self.chk_drawings.setEnabled)
        self.chk_drawings.toggled.connect(self.cmb_drawing_dpi.setEnabled)
        self.cmb_drawing_dpi.setEnabled(False)
        idx_lay.addWidget(self.chk_drawings, 4, 1)
        idx_lay.addWidget(self.cmb_drawing_dpi, 4, 2)

        # Pages an earlier version read with a weaker reader: hours of work, so
        # only when asked for, and never lost to a stop.
        self.chk_reread = QCheckBox("Read old scans again")
        self.chk_reread.setToolTip(
            "With Incremental: scanned pages read by the older OCR model are read again\n"
            "with PP-OCRv6 and put in place. Drawings and text pages stay as they are.\n"
            "About 2,000 pages an hour on an RTX 4060. Press Stop whenever you like: the\n"
            "pages read are kept, and the next build with this ticked carries on.")
        self.chk_reread.setEnabled(False)        # until _update_semantic_info knows the reader
        self._can_reread = False
        self.chk_ocr.toggled.connect(lambda: self._enable_reread())
        self.chk_incr.toggled.connect(lambda: self._enable_reread())
        idx_lay.addWidget(self.chk_reread, 4, 3)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(200, self._update_semantic_info)

        top_row.addWidget(db_box,  1)
        top_row.addWidget(idx_box, 2)

        # ── File Summary (hiển thị sau khi Scan) ────────────────────────────
        sum_box = QGroupBox("File Summary")
        sum_lay = QHBoxLayout(sum_box)
        sum_lay.setSpacing(8)
        sum_lay.setContentsMargins(10, 10, 10, 8)

        _INIT_STYLE = ("background:#F1F5F9; border:1px solid #CBD5E1;"
                       " border-radius:6px; font-size:11px; font-weight:600;"
                       " color:#94A3B8; padding:4px 14px; min-width:72px;")
        _BTN_STYLE  = ("font-size:10px; padding:1px 6px; min-width:0;"
                       " background:#E2E8F0; color:#475569; border-radius:4px;")

        def _stat_slot(name):
            w    = QWidget()
            w.setStyleSheet("background:transparent;")
            vlay = QVBoxLayout(w)
            vlay.setSpacing(3)
            vlay.setContentsMargins(0, 0, 0, 0)
            lbl = QLabel(f"{name}\n–")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet(_INIT_STYLE)
            lbl.setFixedHeight(52)
            btn_list = QPushButton("File list")
            btn_list.setStyleSheet(_BTN_STYLE)
            btn_list.setFixedHeight(22)
            btn_list.setEnabled(False)
            btn = QPushButton("Tạo DB")
            btn.setStyleSheet(_BTN_STYLE)
            btn.setFixedHeight(22)
            btn.setEnabled(False)
            vlay.addWidget(lbl)
            vlay.addWidget(btn_list)
            vlay.addWidget(btn)
            return w, lbl, btn_list, btn

        w_total, self.lbl_stat_total, self.btn_list_total, self.btn_db_total = _stat_slot("Total")
        w_pdf,   self.lbl_stat_pdf,   self.btn_list_pdf,   self.btn_db_pdf   = _stat_slot("PDF")
        w_word,  self.lbl_stat_word,  self.btn_list_word,  self.btn_db_word  = _stat_slot("Word")
        w_excel, self.lbl_stat_excel, self.btn_list_excel, self.btn_db_excel = _stat_slot("Excel")
        w_ppt,   self.lbl_stat_ppt,   self.btn_list_ppt,   self.btn_db_ppt   = _stat_slot("PPT")
        w_img,   self.lbl_stat_img,   self.btn_list_img,   self.btn_db_img   = _stat_slot("Image")
        w_text,  self.lbl_stat_text,  self.btn_list_text,  self.btn_db_text  = _stat_slot("Text / Other")
        w_ocr,   self.lbl_stat_ocr,   self.btn_list_ocr,   self.btn_db_ocr   = _stat_slot("Cần OCR")

        for w in (w_total, w_pdf, w_word, w_excel, w_ppt, w_img, w_text, w_ocr):
            sum_lay.addWidget(w)

        # ── Row 2: Progress (compact) ────────────────────────────────────────
        prog_box = QGroupBox("Progress")
        prog_lay = QHBoxLayout(prog_box)
        prog_lay.setSpacing(10)
        prog_lay.setContentsMargins(10, 14, 10, 8)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.lbl_progress = QLabel("–")
        self.lbl_progress.setFixedWidth(90)
        self.lbl_current  = QLabel("")
        self.lbl_current.setStyleSheet("color: #64748B; font-style: italic;")
        self.btn_detail = QPushButton("Show Detail")
        self.btn_detail.setCheckable(True)
        self.btn_detail.setFixedHeight(24)
        self.btn_detail.setToolTip(
            "Live preview of each file's page and the chunks going into the DB.\n"
            "Turning it off costs nothing.")
        self.btn_detail.toggled.connect(self._toggle_detail)
        prog_lay.addWidget(self.progress_bar, 3)
        prog_lay.addWidget(self.lbl_progress)
        prog_lay.addWidget(self.lbl_current,  4)
        prog_lay.addWidget(self.btn_detail)

        # ── Row 3: Search ────────────────────────────────────────────────────
        srch_box = QGroupBox("Search")
        srch_lay = QHBoxLayout(srch_box)
        srch_lay.setSpacing(8)
        srch_lay.setContentsMargins(10, 14, 10, 8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Keyword, Doc Number, System code…")
        self.search_input.returnPressed.connect(self.search_files)
        self.cmb_lot  = QComboBox()
        self.cmb_lot.addItems(["All Lots", "L1", "L2", "L3", "L4"])
        self.cmb_disc = QComboBox()
        self.cmb_disc.addItems([
            "All Disciplines",
            "A – Architectural", "C – Civil", "E – Electrical",
            "F – Commissioning", "G – General",
            "I – Instrumentation", "M – Mechanical",
            "P – Piping", "Q – Quality", "R – Process"])
        self.cmb_scan = QComboBox()
        self.cmb_scan.addItems(["All Files", "Text only", "OCR only", "Scanned (no OCR)"])
        btn_search = QPushButton("🔍  Search")
        btn_search.clicked.connect(self.search_files)
        self.lbl_results = QLabel("Results: –")
        self.lbl_results.setStyleSheet("color: #1D4ED8; font-weight: 700; min-width: 80px;")
        for w in (QLabel("Keyword:"), self.search_input,
                  QLabel("Lot:"), self.cmb_lot,
                  QLabel("Disc:"), self.cmb_disc,
                  self.cmb_scan, btn_search, self.lbl_results):
            srch_lay.addWidget(w)

        # ── Row 4: Result table (stretch) ────────────────────────────────────
        self.table = QTableWidget()
        self.table.setColumnCount(len(RESULT_COLUMNS))
        self.table.setHorizontalHeaderLabels(RESULT_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(COL_PATH, QHeaderView.Stretch)
        self.table.horizontalHeaderItem(RESULT_COLUMNS.index("Source")).setToolTip(
            doc_source.SOURCE_HELP)
        self.table.horizontalHeaderItem(RESULT_COLUMNS.index("Pages")).setToolTip(
            "Pages where the search term appears")
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemDoubleClicked.connect(self.open_file)

        # ── Row 5: Change Base Path (compact) ────────────────────────────────
        path_box = QGroupBox("Change Base Path  —  dùng khi chuyển DB sang máy khác")
        path_lay = QHBoxLayout(path_box)
        path_lay.setSpacing(8)
        path_lay.setContentsMargins(10, 14, 10, 8)
        self.old_path_input = QLineEdit()
        self.old_path_input.setPlaceholderText("Old base path…")
        self.new_path_input = QLineEdit()
        self.new_path_input.setPlaceholderText("New base path…")
        btn_change = QPushButton("Update Paths")
        btn_change.clicked.connect(self.change_path)
        for w in (QLabel("Old:"), self.old_path_input,
                  QLabel("→  New:"), self.new_path_input,
                  btn_change):
            path_lay.addWidget(w)

        # ── Assemble into content area ───────────────────────────────────────
        content_lay.addLayout(top_row)
        content_lay.addWidget(sum_box)
        content_lay.addWidget(prog_box)
        content_lay.addWidget(srch_box)
        content_lay.addWidget(self.table, 1)
        content_lay.addWidget(path_box)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())

    # ── DB ACTIONS ──────────────────────────────────────────────────────────
    def new_db(self):
        path, _ = QFileDialog.getSaveFileName(self, "Create New Database", "", "Database (*.db)")
        if path:
            if not path.endswith('.db'):
                path += '.db'
            self.db_file = path
            self.db_input.setText(path)
            init_db(path).close()
            self.statusBar().showMessage(f"New DB created: {path}")

    def open_db(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open Database", "", "Database (*.db)")
        if path:
            self.db_file = path
            self.db_input.setText(path)
            try:
                conn = sqlite3.connect(path)
                cur  = conn.cursor()

                # Tự động điền folder từ BASE_PATH đã lưu trong DB
                cur.execute("SELECT path FROM files WHERE name='BASE_PATH'")
                row = cur.fetchone()
                if row:
                    base = row[0]
                    self.old_path_input.setText(base)
                    # Nếu folder vẫn tồn tại trên máy → điền luôn vào ô folder
                    if os.path.isdir(base):
                        self.folder_input.setText(base)

                # Thống kê nhanh
                cur.execute("SELECT COUNT(*) FROM files WHERE name != 'BASE_PATH'")
                total = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM files WHERE is_scanned=1")
                scanned = cur.fetchone()[0]
                cur.execute("""SELECT COUNT(*) FROM files
                               WHERE name != 'BASE_PATH'
                               AND (content IS NULL OR length(trim(content))=0)""")
                empty = cur.fetchone()[0]
                # How far the semantic vectors go: a database is searchable by
                # meaning only as far as this says.
                vectors = ''
                if cur.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                               "AND name = 'chunk_vectors'").fetchone():
                    import core.semantic as semantic
                    have, of = semantic.coverage(conn)
                    vectors = f"  |  semantic {have:,}/{of:,} chunks"
                conn.close()

                self.statusBar().showMessage(
                    f"Opened: {os.path.basename(path)}  |  "
                    f"{total} files indexed  |  "
                    f"{scanned} scanned/OCR  |  "
                    f"{empty} empty (not extracted)" + vectors
                )

                # Nếu folder tự động điền được → thông báo sẵn sàng bổ sung
                if row and os.path.isdir(row[0]):
                    self.lbl_current.setText(
                        "✅  Folder auto-loaded. Tick 'Incremental' rồi click Start Index để bổ sung file mới.")
                elif row:
                    self.lbl_current.setText(
                        "⚠  Folder cũ không tìm thấy trên máy này. Dùng 'Browse Folder' hoặc 'Change Base Path'.")

                # The last build was cut off: carry on from it by default.
                cut = interrupted_build(path)
                if cut:
                    self.chk_incr.setChecked(True)
                    self.lbl_current.setText(
                        f"⚠  The last build of this database did not finish "
                        f"({_where_cut_off(cut)}). Incremental is ticked: Start carries on "
                        f"from where it stopped.")

            except Exception as e:
                self.statusBar().showMessage(f"Opened (could not read stats): {e}")

    # ── INDEX ACTIONS ────────────────────────────────────────────────────────
    def browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder to Index")
        if folder:
            self.folder_input.setText(folder)

    # ── SCAN FOLDER ──────────────────────────────────────────────────────────
    def scan_folder(self):
        folder = self.folder_input.text()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "Error", "Please select a valid folder first.")
            return
        self.progress_bar.setValue(0)
        self.lbl_progress.setText("Scanning…")
        self.statusBar().showMessage("Scanning folder — đang mở từng PDF để kiểm tra text layer…")
        self.scan_worker = ScanWorker(folder)
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished.connect(self._on_scan_done)
        self.scan_worker.start()

    def _on_scan_progress(self, current, total):
        pct = int(current / total * 100) if total else 0
        self.progress_bar.setValue(pct)
        self.lbl_progress.setText(f"{current}/{total}")

    def _on_scan_done(self, counts, ocr_needed, scanned_paths, all_files=None):
        self._scanned_paths = scanned_paths
        self._all_scanned   = all_files or []

        total = sum(counts.values())
        pdf   = counts.get('.pdf', 0)
        word  = counts.get('.docx', 0) + counts.get('.doc', 0)
        excel = counts.get('.xlsx', 0) + counts.get('.xls', 0)
        ppt   = counts.get('.pptx', 0) + counts.get('.ppt', 0)
        img   = sum(counts.get(e, 0) for e in ('.jpg', '.jpeg', '.png', '.tif', '.tiff'))
        txt   = sum(counts.get(e, 0) for e in ('.txt', '.csv', '.json', '.html', '.htm', '.md'))
        other = total - pdf - word - excel - ppt - img - txt

        def _upd(lbl, name, n, bg, fg='#1E293B', bdr=None):
            lbl.setText(f"{name}\n{n:,}")
            lbl.setStyleSheet(
                f"background:{bg}; border:1px solid {bdr or bg}; border-radius:6px;"
                f" font-size:11px; font-weight:700; color:{fg};"
                f" padding:4px 14px; min-width:72px;")

        _upd(self.lbl_stat_total, "Total",       total,        "#CBD5E1", "#1E293B", "#94A3B8")
        _upd(self.lbl_stat_pdf,   "PDF",          pdf,         "#DBEAFE", "#1D4ED8")
        _upd(self.lbl_stat_word,  "Word",         word,        "#DCFCE7", "#15803D")
        _upd(self.lbl_stat_excel, "Excel",        excel,       "#D1FAE5", "#065F46")
        _upd(self.lbl_stat_ppt,   "PPT",          ppt,         "#FEE2E2", "#DC2626")
        _upd(self.lbl_stat_img,   "Image",        img,         "#EDE9FE", "#7C3AED")
        _upd(self.lbl_stat_text,  "Text / Other", txt + other, "#FEF3C7", "#92400E")
        _upd(self.lbl_stat_ocr,   "Cần OCR",      ocr_needed,  "#FEE2E2", "#DC2626", "#FCA5A5")

        # Kích hoạt nút Tạo DB cho từng phân loại
        _WORD_EXT  = {'.docx', '.doc'}
        _EXCEL_EXT = {'.xlsx', '.xls'}
        _PPT_EXT   = {'.pptx', '.ppt'}
        _IMG_EXT   = {'.jpg', '.jpeg', '.png', '.tif', '.tiff'}
        _TEXT_EXT  = {'.txt', '.csv', '.json', '.html', '.htm', '.md'}

        def _wire(btn, label, ext_filter=None, path_filter=None):
            try: btn.clicked.disconnect()
            except RuntimeError: pass
            btn.setEnabled(True)
            btn.clicked.connect(
                lambda: self._create_category_db(label, ext_filter, path_filter))

        _wire(self.btn_db_total, "All Files")
        _wire(self.btn_db_pdf,   "PDF",          ext_filter={'.pdf'})
        _wire(self.btn_db_word,  "Word",          ext_filter=_WORD_EXT)
        _wire(self.btn_db_excel, "Excel",         ext_filter=_EXCEL_EXT)
        _wire(self.btn_db_ppt,   "PPT",           ext_filter=_PPT_EXT)
        _wire(self.btn_db_img,   "Image",         ext_filter=_IMG_EXT)
        _wire(self.btn_db_text,  "Text/Other",    ext_filter=_TEXT_EXT)
        if scanned_paths:
            _wire(self.btn_db_ocr, "Cần OCR",
                  path_filter=set(scanned_paths))
        else:
            self.btn_db_ocr.setEnabled(False)

        # File list buttons: same categories, but list the files rather than index.
        def _wire_list(btn, label, ext_filter=None, path_filter=None):
            try: btn.clicked.disconnect()
            except RuntimeError: pass
            btn.setEnabled(True)
            btn.clicked.connect(
                lambda: self._show_file_list(label, ext_filter, path_filter))

        _wire_list(self.btn_list_total, "All Files")
        _wire_list(self.btn_list_pdf,   "PDF",         ext_filter={'.pdf'})
        _wire_list(self.btn_list_word,  "Word",        ext_filter=_WORD_EXT)
        _wire_list(self.btn_list_excel, "Excel",       ext_filter=_EXCEL_EXT)
        _wire_list(self.btn_list_ppt,   "PPT",         ext_filter=_PPT_EXT)
        _wire_list(self.btn_list_img,   "Image",       ext_filter=_IMG_EXT)
        _wire_list(self.btn_list_text,  "Text/Other",  ext_filter=_TEXT_EXT)
        if scanned_paths:
            _wire_list(self.btn_list_ocr, "Cần OCR", path_filter=set(scanned_paths))
        else:
            self.btn_list_ocr.setEnabled(False)

        self.progress_bar.setValue(100)
        self.lbl_progress.setText(f"{total:,} files")
        self.statusBar().showMessage(
            f"Scan complete  –  {total:,} files  |  "
            f"PDF: {pdf:,}  Word: {word:,}  Excel: {excel:,}  "
            f"PPT: {ppt:,}  Image: {img:,}  Other: {txt+other:,}  |  "
            f"Cần OCR: {ocr_needed:,}")

    def _show_file_list(self, label, ext_filter=None, path_filter=None):
        """List the scanned files of a category in a filterable dialog.

        Double-clicking a row opens the file. Paths are shown relative to the
        scanned folder, the way the index stores them.
        """
        folder = self.folder_input.text()
        files = self._all_scanned or []
        if path_filter is not None:
            files = [f for f in files if f in path_filter]
        elif ext_filter is not None:
            files = [f for f in files if os.path.splitext(f)[1].lower() in ext_filter]

        def _rel(p):
            if folder and os.path.isdir(folder):
                try:
                    return os.path.relpath(p, folder)
                except ValueError:
                    return p
            return p
        rels = sorted(_rel(f) for f in files)

        dlg = QDialog(self)
        dlg.setWindowTitle(f"File list — {label}  ({len(rels):,} files)")
        dlg.resize(760, 520)
        v = QVBoxLayout(dlg)
        filt = QLineEdit()
        filt.setPlaceholderText("Filter by name…")
        lst = QListWidget()
        lst.addItems(rels)

        def _apply():
            t = filt.text().strip().lower()
            lst.clear()
            lst.addItems([r for r in rels if t in r.lower()] if t else rels)
        filt.textChanged.connect(_apply)

        def _open(item):
            if not folder:
                return
            try:
                os.startfile(os.path.join(folder, item.text()))
            except Exception:
                pass
        lst.itemDoubleClicked.connect(_open)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        v.addWidget(filt)
        v.addWidget(lst, 1)
        v.addWidget(btn_close)
        dlg.exec()

    def _create_category_db(self, label, ext_filter=None, path_filter=None):
        folder = self.folder_input.text()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "Error", "Please select a valid folder first.")
            return
        # An existing database is added to, never replaced, so the dialog does
        # not ask to overwrite it; with Incremental ticked, picking the database
        # of a stopped build carries on where it stopped.
        path, _ = QFileDialog.getSaveFileName(
            self, f"Tạo DB — {label}", "", "Database (*.db)",
            options=QFileDialog.DontConfirmOverwrite)
        if not path:
            return
        if not path.endswith('.db'):
            path += '.db'
        if not self._carry_on_check(path):
            return
        self.db_file = path
        self.db_input.setText(path)
        self.btn_index.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.worker = IndexWorker(
            folder, path,
            use_ocr=self.chk_ocr.isChecked(),
            # It used to be forced off, so a category build stopped after hours
            # began again from its first file.
            incremental=self.chk_incr.isChecked(),
            ext_filter=ext_filter,
            path_filter=path_filter,
            semantic=self.chk_semantic.isChecked(),
            drawing_dpi=self._drawing_dpi(),
            reread=self._reread()
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_finished)
        self.worker.error.connect(self._on_error)
        self.worker.preview.connect(self._on_preview)
        self.worker.set_detail(self.btn_detail.isChecked())
        self.worker.start()

    # ── Live Detail preview ──────────────────────────────────────────────────
    def _toggle_detail(self, on):
        if on:
            self._open_detail_dialog()
        elif self._detail_dlg is not None:
            self._detail_dlg.hide()
        if self.worker is not None:
            self.worker.set_detail(on)

    def _open_detail_dialog(self):
        if self._detail_dlg is None:
            dlg = QDialog(self)
            dlg.setWindowTitle("Indexing Detail — page preview")
            dlg.resize(900, 620)
            lay = QVBoxLayout(dlg)
            self._detail_header = QLabel("Waiting for the next file…")
            self._detail_header.setStyleSheet("font-weight:600; color:#334155;")
            split = QSplitter(Qt.Horizontal)
            self._detail_img = QLabel("No page yet")
            self._detail_img.setAlignment(Qt.AlignCenter)
            self._detail_img.setStyleSheet(
                "background:#F8FAFC; border:1px solid #E2E8F0; color:#94A3B8;")
            self._detail_img.setMinimumWidth(340)
            self._detail_chunks = QListWidget()
            self._detail_chunks.setWordWrap(True)
            split.addWidget(self._detail_img)
            split.addWidget(self._detail_chunks)
            split.setSizes([470, 430])
            lay.addWidget(self._detail_header)
            lay.addWidget(split, 1)
            dlg.finished.connect(lambda _: self.btn_detail.setChecked(False))
            self._detail_dlg = dlg
        self._detail_dlg.show()
        self._detail_dlg.raise_()

    def _on_preview(self, name, png, chunks, total):
        if self._detail_dlg is None or not self._detail_dlg.isVisible():
            return
        self._detail_header.setText(f"{name}   —   {total} chunk(s) into the DB")
        if png:
            pm = QPixmap()
            pm.loadFromData(png)
            if not pm.isNull():
                self._detail_img.setPixmap(pm.scaled(
                    max(self._detail_img.width(), 100),
                    max(self._detail_img.height(), 100),
                    Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                self._detail_img.setText("(could not render page)")
        else:
            self._detail_img.setText("(no page image — not a PDF)")
        self._detail_chunks.clear()
        for i, (h, b) in enumerate(chunks, 1):
            head = f"{h} — " if h else ""
            snippet = (b or "")[:220].replace("\n", " ")
            self._detail_chunks.addItem(f"[{i}] {head}{snippet}")
        if total > len(chunks):
            self._detail_chunks.addItem(f"… (+{total - len(chunks)} more chunks)")

    def _update_semantic_info(self):
        """Fill the notice beside the Semantic tick: device and whether to use it."""
        try:
            import core.semantic as semantic
            status, msg = semantic.advice()
        except Exception as e:
            status, msg = "unavailable", f"Semantic unavailable: {e}"
        colour = {"GPU": "#15803d", "CPU": "#b45309"}.get(status, "#dc2626")
        icon = {"GPU": "⚡", "CPU": "🐢"}.get(status, "⚠")
        self.lbl_semantic_info.setStyleSheet(f"font-size: 11px; color: {colour};")
        self.lbl_semantic_info.setText(f"{icon}  Semantic will use {status}  —  {msg}")

        # OCR engine notice: PaddleOCR on GPU, Tesseract on CPU.
        try:
            import core.ocr_engine as ocr_engine
            engine, omsg = ocr_engine.advice()
        except Exception as e:
            engine, omsg = "Tesseract", f"OCR check failed: {e}"
        ocolour = "#15803d" if engine == "PaddleOCR" else "#b45309"
        oicon = "⚡" if engine == "PaddleOCR" else "🐢"
        self.lbl_ocr_info.setStyleSheet(f"font-size: 11px; color: {ocolour};")
        self.lbl_ocr_info.setText(f"{oicon}  OCR will use {engine}  —  {omsg}")
        try:
            self._can_reread = _ocr_reader() >= REREAD_READER
        except Exception:
            self._can_reread = False
        self._enable_reread()

    def _enable_reread(self):
        """"Read old scans again" needs the PP-OCRv6 reader, OCR and Incremental."""
        self.chk_reread.setEnabled(self._can_reread and self.chk_ocr.isChecked()
                                   and self.chk_incr.isChecked())

    def _reread(self) -> bool:
        return self.chk_reread.isEnabled() and self.chk_reread.isChecked()

    def _drawing_dpi(self):
        """Resolution for "OCR drawings", or 0 when it is off (it needs OCR on)."""
        if self.chk_ocr.isChecked() and self.chk_drawings.isChecked():
            return self.cmb_drawing_dpi.currentData()
        return 0

    def _carry_on_check(self, db_path) -> bool:
        """Before a build: when the last one of this database was cut off and
        Incremental is not ticked, ask whether to carry on from it or to read
        every file again. False when the build should not start."""
        cut = interrupted_build(db_path)
        if not cut or self.chk_incr.isChecked():
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("The last build did not finish")
        box.setText(
            f"The last build of {os.path.basename(db_path)} stopped unexpectedly "
            f"({_where_cut_off(cut)}).\n\n"
            "Carry on from where it stopped? The files already in the database are "
            "skipped (Incremental). Reading every file again takes as long as the "
            "first build did. Either way, a file the app has quit on twice is left "
            "out until it changes.")
        carry = box.addButton("Carry on", QMessageBox.AcceptRole)
        again = box.addButton("Read every file again", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(carry)
        box.exec()
        if box.clickedButton() is carry:
            self.chk_incr.setChecked(True)
            return True
        return box.clickedButton() is again

    def start_index(self):
        if not self.db_file:
            QMessageBox.warning(self, "Error", "Please create or open a database first.")
            return
        folder = self.folder_input.text()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "Error", "Please select a valid folder.")
            return
        if not self._carry_on_check(self.db_file):
            return

        self.btn_index.setEnabled(False)
        self.btn_stop.setEnabled(True)

        self.worker = IndexWorker(
            folder, self.db_file,
            use_ocr     = self.chk_ocr.isChecked(),
            incremental = self.chk_incr.isChecked(),
            semantic    = self.chk_semantic.isChecked(),
            drawing_dpi = self._drawing_dpi(),
            reread      = self._reread()
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_finished)
        self.worker.error.connect(self._on_error)
        self.worker.preview.connect(self._on_preview)
        self.worker.set_detail(self.btn_detail.isChecked())
        self.worker.start()

    def stop_index(self):
        if self.worker:
            self.worker.stop()
        if self.report_worker:
            self.report_worker.stop()

    # ── LIBRARY REPORT ───────────────────────────────────────────────────────
    def library_report(self):
        """Write the library report (core/library_report.py) of the open
        database, where the user chooses, and open it."""
        if not self.db_file or not os.path.isfile(self.db_file):
            QMessageBox.warning(self, "Library report", "Open a database first.")
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Library report",
                                    "Wait for the build to finish: the report reads the "
                                    "database, and a database is not read while it is built.")
            return
        try:
            conn = sqlite3.connect(f"file:{self.db_file}?mode=ro", uri=True)
            row = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
            conn.close()
        except sqlite3.Error as e:
            QMessageBox.critical(self, "Library report", f"Could not read the database: {e}")
            return
        folder = row[0] if row else ''
        if not os.path.isdir(folder):
            here = self.folder_input.text()
            if not os.path.isdir(here):
                QMessageBox.warning(self, "Library report",
                                    f"The folder this database was built from is not on this "
                                    f"machine:\n{folder or '(none)'}\n\nChoose it with Browse.")
                return
            folder = here
        out, _ = QFileDialog.getSaveFileName(self, "Save the library report",
                                             build_files.library_report(self.db_file),
                                             "Excel workbook (*.xlsx)")
        if not out:
            return
        if not out.lower().endswith('.xlsx'):
            out += '.xlsx'
        self.report_worker = ReportWorker(self.db_file, folder, out)
        self.report_worker.progress.connect(self._on_progress)
        self.report_worker.done.connect(self._on_report_done)
        self.report_worker.failed.connect(self._on_report_failed)
        self.btn_report.setEnabled(False)
        self.btn_index.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.report_worker.start()

    def _report_ended(self):
        self.btn_report.setEnabled(True)
        self.btn_index.setEnabled(True)
        self.btn_stop.setEnabled(False)

    def _on_report_done(self, path, lines):
        self._report_ended()
        self.progress_bar.setValue(100)
        self.lbl_current.setText(f"Library report written: {os.path.basename(path)}")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Library report")
        box.setText("\n".join(lines) + f"\n\nWritten to:\n{path}")
        open_btn = box.addButton("Open", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Close)
        box.setDefaultButton(open_btn)
        box.exec()
        if box.clickedButton() is open_btn:
            try:
                os.startfile(path)
            except OSError as e:
                QMessageBox.warning(self, "Library report", f"Could not open it: {e}")

    def _on_report_failed(self, msg):
        self._report_ended()
        self.lbl_current.setText(f"Library report: {msg}")
        if msg != 'Stopped.':
            QMessageBox.critical(self, "Library report", msg)

    def _on_progress(self, current, total, fname):
        pct = int(current / total * 100) if total else 0
        self.progress_bar.setValue(pct)
        self.lbl_progress.setText(f"{current}/{total}  ({pct}%)")
        self.lbl_current.setText(fname[:80])

    def _on_finished(self, added, skipped):
        self.btn_index.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.progress_bar.setValue(100)

        # Đọc số chunks đã tạo để hiển thị
        chunk_count = 0
        if self.db_file:
            try:
                conn = sqlite3.connect(self.db_file)
                cur  = conn.cursor()
                cur.execute("SELECT COUNT(*) FROM chunks")
                chunk_count = cur.fetchone()[0]
                conn.close()
            except Exception:
                pass

        semantic_note = getattr(self.worker, 'semantic_note', '') if self.worker else ''
        # The build's other notes -- one cut off before it -- the semantic one is shown apart.
        others = [n for n in (getattr(self.worker, 'build_notes', []) if self.worker else [])
                  if n != semantic_note]
        self.statusBar().showMessage(
            f"Indexing complete.  Added: {added}  |  Skipped: {skipped}  |  "
            f"Total chunks: {chunk_count:,}"
            + (f"  |  {semantic_note.split('.')[0]}" if semantic_note else ""))
        log = getattr(self.worker, 'skip_log', '') if self.worker else ''
        QMessageBox.information(self, "Done",
            f"Indexing complete.\n\n"
            f"  Files added   : {added}\n"
            f"  Files skipped : {skipped}\n"
            f"  Chunks created: {chunk_count:,}\n\n"
            f"Chunks giúp Cowork/Claude tìm kiếm chính xác hơn và tiết kiệm token."
            + (f"\n\n{semantic_note}" if semantic_note else "")
            + "".join(f"\n\n{n}" for n in others)
            + (f"\n\nWhat was left out is listed in:\n{log}" if log else ""))

    def _on_error(self, msg):
        self.btn_index.setEnabled(True)
        self.btn_stop.setEnabled(False)
        QMessageBox.critical(self, "Error", msg)

    # ── SEARCH ───────────────────────────────────────────────────────────────
    def search_files(self):
        if not self.db_file:
            QMessageBox.warning(self, "Error", "No database open.")
            return
        query = self.search_input.text().strip()

        lot_text  = self.cmb_lot.currentText()
        lot_filt  = '' if lot_text.startswith("All") else lot_text

        disc_text = self.cmb_disc.currentText()
        disc_filt = '' if disc_text.startswith("All") else disc_text.split(' ')[0]

        scan_filt = ('', 'text', 'ocr', 'scanned')[self.cmb_scan.currentIndex()]

        try:
            conn = sqlite3.connect(self.db_file)
            rows = search_db(conn, query, lot_filt, disc_filt, scan_filt)
            conn.close()
        except Exception as e:
            QMessageBox.critical(self, "Search Error", str(e))
            return

        apart = sum(1 for r in rows if r[-1])
        self.lbl_results.setText(f"Results: {len(rows)}" + (
            f"  ({len(rows) - apart} with the phrase, {apart} grey: every word, not together)"
            if apart else ""))
        self.table.setRowCount(len(rows))

        DISC_COLOR = {
            'E': '#E8F4FD', 'M': '#FFF3E0', 'I': '#F3E5F5',
            'P': '#E8F5E9', 'A': '#FFF9C4', 'C': '#FCE4EC',
            'F': '#E0F2F1', 'G': '#F5F5F5',
        }

        col_source = RESULT_COLUMNS.index("Source")
        col_pages = RESULT_COLUMNS.index("Pages")

        for r_idx, row in enumerate(rows):
            (name, path, ftype, lot, disc, sys_code, _doc_no, rev,
             is_scan, ocr, page_count, pages, loose) = row
            source = doc_source.source_label(is_scan, ocr)
            tip = doc_source.source_tip(is_scan, ocr, page_count)
            colour = QColor(doc_source.source_colour(source))   # rows are always light here
            bg = QColor(DISC_COLOR.get(disc, '#FFFFFF'))
            vals = [name, lot or '', disc or '', sys_code or '', rev or '',
                    source, pages, ftype, path]
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val or '')
                item.setBackground(bg)
                if c_idx == col_source or (c_idx == 0 and
                                           source in ('OCR', 'Scanned', 'Scanned/OCR')):
                    item.setForeground(colour)
                    item.setToolTip(tip)
                if c_idx == col_pages and pages:
                    item.setToolTip(f"Search term found on page(s): {pages}")
                if loose and c_idx != col_source:
                    item.setForeground(QColor(LOOSE_INK))
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
                    if c_idx == 0:
                        item.setToolTip(LOOSE_TIP)
                self.table.setItem(r_idx, c_idx, item)

    # ── OPEN FILE ────────────────────────────────────────────────────────────
    def open_file(self, item):
        row      = item.row()
        rel_path = self.table.item(row, COL_PATH).text()
        try:
            conn = sqlite3.connect(self.db_file)
            cur  = conn.cursor()
            cur.execute("SELECT path FROM files WHERE name='BASE_PATH'")
            bp_row = cur.fetchone()
            conn.close()
            if not bp_row:
                QMessageBox.warning(self, "Error", "Base path not found in DB.")
                return
            full = os.path.join(bp_row[0], rel_path)
            if os.path.exists(full):
                # Fix Windows MAX_PATH (260 ký tự) cho đường dẫn dài
                if len(full) > 259:
                    full = '\\\\?\\' + full.replace('/', '\\')
                os.startfile(full)
            else:
                QMessageBox.warning(self, "File Not Found",
                    f"File not found:\n{full}\n\nUse 'Change Base Path' if folder was moved.")
        except OSError as e:
            if getattr(e, 'winerror', None) == 3:
                self.statusBar().showMessage(f"Bỏ qua: đường dẫn quá dài hoặc không tìm thấy file.")
                return
            QMessageBox.critical(self, "Error", str(e))
        except Exception as e:
            QMessageBox.critical(self, "Error", str(e))

    # ── CHANGE BASE PATH ─────────────────────────────────────────────────────
    def change_path(self):
        if not self.db_file:
            QMessageBox.warning(self, "Error", "No database open.")
            return
        old = self.old_path_input.text().strip()
        new = self.new_path_input.text().strip()
        if not old or not new:
            QMessageBox.warning(self, "Error", "Enter both old and new paths.")
            return
        try:
            conn = sqlite3.connect(self.db_file)
            cur  = conn.cursor()
            cur.execute("SELECT id, path FROM files")
            rows = cur.fetchall()
            updated = 0
            for fid, path in rows:
                if path and path.startswith(old):
                    cur.execute("UPDATE files SET path=? WHERE id=?",
                                (path.replace(old, new, 1), fid))
                    updated += 1
            conn.commit()
            conn.close()
            QMessageBox.information(self, "Done", f"Updated {updated} paths.")
        except Exception as e:
            QMessageBox.critical(self, "Error", str(e))


# ─────────────────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setStyleSheet(APP_STYLE)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
