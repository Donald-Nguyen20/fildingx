"""The library report: what the folder a Create DB database indexes holds twice,
what the build passes over, what search cannot find in it, and which files have
no document number -- each with what to do about it, as an Excel workbook.

Run from the Create DB window (Library report). It reads the database
read-only and walks the folder as a build does (build_files.walk), reading
through the files that look like copies to be sure they are; it deletes, moves
and changes nothing. Qt-free.

Measured on the plant's library on 2026-12-24, 7,883 files, in 112 s:
- 428 identical copies, 4.46 GB and 8.6% of the pages, 6,137 of them OCR'd
  again by every build. Most are whole folders kept twice: LOT VP holds 177 of
  its 184 files in 1. Comissioning as well, LOT SL'COMPUTER 39 of its 53 in
  11_Training. A copy has the name, size and page count of another file, as DB
  Search folds them (index_search_window._fold_copies), and the same bytes:
  three of the 431 that look alike differ.
- 73 files the build has no extractor for. Only the 27 .rar (1.3 GB of
  training material) and the 5 .zip (40 PDFs) hide documents.
- 3 PDFs whose OCR stopped at the cap of 1,000 pages then: 380 scanned pages.
- 688 files with pages whose text layer is a font's glyph codes, not text --
  "\\x03GLVFKDUJH\\x03DORQJ" for " discharge along" -- about 13,300 pages that
  the build then took for text. Builds since then read them (text_layer); the
  report lists those a database still holds.
- 742 files with no VP1 number.
"""
import hashlib
import os
import re
import sqlite3
import zipfile
from collections import Counter, defaultdict
from datetime import datetime

try:
    from core import build_files, text_layer
except ImportError:                  # run as a script from inside core/
    import build_files
    import text_layer


class Stopped(Exception):
    """The report was stopped before it was done."""


# Copies are counted by folder at this depth: "LOT VP\LOT 2", "12_O&M\03". The
# library's mirrors sit there -- LOT VP\LOT 1-4 beside 1. Comissioning\LOT 1-4,
# LOT SL'COMPUTER\LOT 1-2 beside 11_Training\L1-2 -- while a deeper level splits
# them into EDMS transmittal folders and a shallower one hides them.
FOLDER_DEPTH = 2
# A folder this much of whose files have an identical copy elsewhere is mostly
# copies: the files it holds that do not are listed, to keep before deleting it.
MIRROR_SHARE = 0.5

_ARCHIVES = {'.zip', '.rar', '.7z'}
_OLD_OFFICE = {'.doc': '.docx', '.docm': '.docx', '.dot': '.docx', '.dotx': '.docx',
               '.rtf': '.docx', '.xls': '.xlsx', '.xlsm': '.xlsx', '.xlsb': '.xlsx',
               '.xltm': '.xlsx', '.xltx': '.xlsx', '.ppt': '.pptx', '.pptm': '.pptx',
               '.pps': '.pptx', '.ppsx': '.pptx'}
_VIDEO = {'.mp4', '.avi', '.mov', '.wmv', '.mkv', '.mpg', '.mpeg', '.m4v'}
_DATABASES = {'.db', '.sqlite', '.sqlite3', '.mdb', '.accdb'}
_CAD = {'.dwg', '.dxf', '.dgn'}
_IMAGES = {'.svg', '.bmp', '.gif', '.emf', '.wmf', '.webp'}


def _rel(path, folder):
    return os.path.relpath(path, folder)


def _folder_key(rel):
    parts = re.split(r'[\\/]', rel)[:-1]
    return '\\'.join(parts[:FOLDER_DEPTH]) or '(top folder)'


def _page_ranges(pages, most=8) -> str:
    """'5-9, 12, 30-41' for the page numbers, the first `most` runs of them."""
    runs = []
    for no in sorted(set(pages)):
        if runs and no == runs[-1][1] + 1:
            runs[-1][1] = no
        else:
            runs.append([no, no])
    text = ', '.join(f'{a}' if a == b else f'{a}-{b}' for a, b in runs[:most])
    return text + (f', ... ({len(runs) - most} more)' if len(runs) > most else '')


def _digest(path, on_bytes, stop):
    h = hashlib.blake2b(digest_size=20)
    with open(build_files.fs_path(path), 'rb') as fh:
        while True:
            if stop():
                raise Stopped
            block = fh.read(4 << 20)
            if not block:
                return h.digest()
            h.update(block)
            on_bytes(len(block))


def _identical(rows, folder, say, stop):
    """The sets of files with the same bytes, among those with the same name,
    size and page count: [[row, ...], ...]. Each row gains 'bytes'."""
    groups = defaultdict(list)
    for r in rows:
        if r['size_kb']:
            groups[(r['name'].lower(), r['size_kb'], r['pages'])].append(r)
    to_hash = []
    for group in groups.values():
        if len(group) < 2:
            continue
        by_size = defaultdict(list)
        for r in group:
            try:
                r['bytes'] = os.stat(build_files.fs_path(os.path.join(folder, r['rel']))).st_size
            except OSError:
                continue
            by_size[r['bytes']].append(r)
        to_hash += [same for same in by_size.values() if len(same) > 1]
    total = max(1, sum(r['bytes'] for same in to_hash for r in same) >> 20)
    done = [0]

    def counted(n):
        done[0] += n
        say(min(done[0] >> 20, total), total, 'Comparing the files that look like copies')
    sets = []
    for same in to_hash:
        by_hash = defaultdict(list)
        for r in same:
            try:
                by_hash[_digest(os.path.join(folder, r['rel']), counted, stop)].append(r)
            except OSError:
                continue
        sets += [s for s in by_hash.values() if len(s) > 1]
    return sets


def _copies(rows, sets):
    """Which file of each set of identical files to keep, and what that leaves
    each folder: (groups, folders, mirrors). groups is [[keep, copy, ...], ...].
    A set keeps the file in the folder with the smallest share of files that
    have a copy in another folder, then the first such folder by name, then the
    last path in it -- the latest transmittal of an EDMS folder. So of two
    folders kept twice, 1. Comissioning\\LOT 3 keeps and LOT VP\\LOT 3 holds the
    copies. folders is one dict a folder holding files marked Copy; mirrors are
    those at least MIRROR_SHARE of whose files are, the folders one might
    delete whole. Copies of a folder's own files count too (one attachment in
    several courses of 11_Training\\L4: 19 of its 68 files); a folder that keeps
    what it shares with another holds none."""
    key = {r['id']: _folder_key(r['rel']) for r in rows}
    files_in = Counter(key.values())
    elsewhere = Counter()                  # folder -> its files with a copy in another
    for s in sets:
        for r in s:
            if any(key[o['id']] != key[r['id']] for o in s):
                elsewhere[key[r['id']]] += 1
    share = {k: elsewhere[k] / files_in[k] for k in files_in}
    groups, marked, marked_bytes = [], Counter(), Counter()
    kept_in = defaultdict(Counter)         # folder -> where its copies are kept
    for s in sets:
        best = min((share[key[r['id']]], key[r['id']]) for r in s)
        keep = max((r for r in s if (share[key[r['id']]], key[r['id']]) == best),
                   key=lambda r: r['rel'].lower())
        others = sorted((r for r in s if r is not keep), key=lambda r: r['rel'].lower())
        groups.append([keep] + others)
        for r in others:
            k = key[r['id']]
            marked[k] += 1
            marked_bytes[k] += r['bytes']
            kept_in[k]['itself' if key[keep['id']] == k else key[keep['id']]] += 1
    groups.sort(key=lambda g: (key[g[0]['id']], g[0]['rel'].lower()))
    folders = [{'folder': k, 'files': files_in[k], 'copies': marked[k],
                'share': marked[k] / files_in[k], 'bytes': marked_bytes[k],
                'kept_in': ', '.join(f"{o} ({n})" for o, n in kept_in[k].most_common(3))}
               for k in sorted(marked, key=lambda k: (-marked[k] / files_in[k], -marked[k], k))]
    mirrors = [f['folder'] for f in folders if f['share'] >= MIRROR_SHARE and f['files'] >= 5]
    return groups, folders, mirrors


def _check_before_deleting(rows, mirrors, groups):
    """The files of the folders that are mostly copies (mirrors) not marked
    Copy -- what deleting such a folder whole would lose: [dict]."""
    keeps = {g[0]['id'] for g in groups}
    copies = {r['id'] for g in groups for r in g[1:]}
    by_name = defaultdict(list)
    for r in rows:
        by_name[r['name'].lower()].append(r)
    out = []
    for r in sorted(rows, key=lambda r: r['rel'].lower()):
        k = _folder_key(r['rel'])
        if k not in mirrors or r['id'] in copies:
            continue
        others = [o for o in by_name[r['name'].lower()] if o is not r]
        other = min(others, key=lambda o: (_folder_key(o['rel']) in mirrors,
                                           o['rel'].lower())) if others else None
        if r['id'] in keeps:
            why = "Kept here, and its copies elsewhere are marked Copy: keep one of them."
        elif other:
            why = ("A file of the same name elsewhere differs from it: open both and keep "
                   "the right one.")
        else:
            why = "Only here: move it elsewhere before deleting the folder."
        out.append({'folder': k, 'row': r, 'why': why,
                    'other': other['rel'] if other else ''})
    return out


def _zip_contents(path):
    try:
        with zipfile.ZipFile(build_files.fs_path(path)) as z:
            names = [n for n in z.namelist() if not n.endswith('/')]
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        return None
    return len(names), sum(n.lower().endswith('.pdf') for n in names)


def _passed_over(path, ext, twins, elsewhere=None):
    """(what it is, what to do) for a file the build has no extractor for.
    twins: the extensions of indexed files of the same name in its folder;
    elsewhere: the path of one in another folder, when none is in its own."""
    if ext in _ARCHIVES:
        inside = _zip_contents(path) if ext == '.zip' else None
        what = (f"Archive: {inside[1]} PDF(s) among {inside[0]} file(s)" if inside
                else f"Archive ({ext})")
        return what, "Extract it into its folder, then run an Incremental build."
    if ext in _OLD_OFFICE:
        what = f"Older Office format ({ext})"
        if twins:
            return what, f"Already indexed as {', '.join(sorted(twins))}: nothing to do."
        if elsewhere:
            return what, (f"A file of the same name is indexed in another folder "
                          f"({elsewhere}): likely nothing to do.")
        return what, (f"Open it in Office and save it as {_OLD_OFFICE[ext]}, then run an "
                      f"Incremental build.")
    if ext in _VIDEO:
        return "Video", "Not searchable; keep it if it is useful."
    if ext in _DATABASES:
        return "Database", ("Not a document: move it out of the documents folder unless "
                            "something uses it there.")
    if ext in _CAD:
        return "CAD drawing", "A PDF of it would be searchable."
    if ext in _IMAGES:
        return f"Picture ({ext})", "Export it as PNG or PDF if it should be searchable."
    return f"No extractor ({ext or 'no extension'})", "Not searchable."


def _garbled_pages(conn, file_ids, say, stop):
    """{file id: [pages]} -- the pages of those files whose stored text is a
    font's glyph codes (text_layer.garbled). Only files whose text holds one of the
    commonest of those codes are read chunk by chunk: 927 of 7,883, 26 s."""
    out = {}
    for n, fid in enumerate(file_ids, 1):
        if stop():
            raise Stopped
        if n % 20 == 0:
            say(n, len(file_ids), 'Looking for text layers that are not text')
        pages = set()
        for first, last, blob in conn.execute(
                "SELECT page_start, page_end, CAST(content AS BLOB) FROM chunks "
                "WHERE file_id = ?", (fid,)):
            if first and text_layer.garbled((blob or b'').decode('utf-8', 'replace')):
                pages.update(range(first, (last or first) + 1))
        if pages:
            out[fid] = sorted(pages)
    return out


def gather(db_path, folder=None, progress=None, should_stop=None) -> dict:
    """Everything the report holds, for write(). folder defaults to the one the
    database was built from (BASE_PATH). progress(done, of, what) follows it;
    should_stop() ends it with Stopped."""
    say = progress or (lambda done, of, what: None)
    stop = should_stop or (lambda: False)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        if folder is None:
            row = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
            folder = row[0] if row else None
        if not folder or not os.path.isdir(folder):
            raise FileNotFoundError(f"The folder the database was built from is not here: "
                                    f"{folder}")
        say(0, 0, 'Reading the index')
        rows = [{'id': i, 'name': name, 'rel': path, 'ext': (ext or '').lower(),
                 'number': number or '', 'scanned': scanned, 'ocr': ocr or 0,
                 'pages': pages or 0, 'size_kb': size_kb or 0, 'bytes': (size_kb or 0) << 10}
                for i, name, path, ext, number, scanned, ocr, pages, size_kb in conn.execute(
                    "SELECT id, name, path, type, doc_number, is_scanned, ocr, page_count, "
                    "file_size_kb FROM files WHERE name != 'BASE_PATH'")]
        by_id = {r['id']: r for r in rows}

        say(0, 0, 'Walking the folder as a build does')
        read, passed_over, junk, errors = build_files.walk(folder, db_path)
        held = {os.path.normcase(r['rel']) for r in rows}
        new = sorted(_rel(p, folder) for p in read
                     if os.path.normcase(_rel(p, folder)) not in held)
        on_disk = {os.path.normcase(_rel(p, folder)) for p in read}
        gone = sorted(r['rel'] for r in rows if os.path.normcase(r['rel']) not in on_disk
                      and not os.path.exists(build_files.fs_path(
                          os.path.join(folder, r['rel']))))
        gone_set = {os.path.normcase(g) for g in gone}
        present = [r for r in rows if os.path.normcase(r['rel']) not in gone_set]

        sets = _identical(present, folder, say, stop)
        groups, folders, mirrors = _copies(present, sets)
        check = _check_before_deleting(present, mirrors, groups)

        twins = defaultdict(set)                 # path without extension -> extensions
        named = {}                               # bare name without extension -> a path
        for r in rows:
            stem, ext = os.path.splitext(r['rel'])
            twins[os.path.normcase(stem)].add(ext.lower())
            named.setdefault(os.path.normcase(os.path.basename(stem)), r['rel'])
        not_indexed = []
        for ext, paths in passed_over.items():
            for p in paths:
                rel = _rel(p, folder)
                stem = os.path.splitext(rel)[0]
                what, todo = _passed_over(
                    p, ext, twins.get(os.path.normcase(stem), set()),
                    named.get(os.path.normcase(os.path.basename(stem))))
                try:
                    size = os.path.getsize(build_files.fs_path(p))
                except OSError:
                    size = 0
                not_indexed.append({'rel': rel, 'ext': ext, 'bytes': size, 'what': what,
                                    'todo': todo})
        not_indexed.sort(key=lambda d: d['rel'].lower())

        unsearchable = []
        say(0, 0, 'Looking for scanned pages OCR did not read')
        caps = set(build_files.OCR_CAPS_BEFORE) | {build_files.OCR_MAX_PAGES_GPU}
        for r in present:
            if stop():
                raise Stopped
            if r['ext'] != '.pdf' or r['ocr'] not in caps or r['pages'] <= r['ocr']:
                continue
            try:
                left = build_files.pages_cut_off(
                    build_files.fs_path(os.path.join(folder, r['rel'])), r['ocr'])
            except Exception:
                continue
            if left:
                older = r['ocr'] < build_files.OCR_MAX_PAGES_GPU
                unsearchable.append({
                    'row': r, 'pages': left,
                    'problem': f"OCR stopped at its cap of {r['ocr']:,} pages",
                    'todo': ("An Incremental build with OCR on the GPU reads them now." if older
                             else f"Past the most OCR reads in one document "
                                  f"({build_files.OCR_MAX_PAGES_GPU:,}): split the PDF "
                                  f"to have them read.")})
        candidates = [i for (i,) in conn.execute(
            "SELECT id FROM files WHERE name != 'BASE_PATH' AND ("
            "instr(CAST(content AS BLOB), X'01') > 0 OR instr(CAST(content AS BLOB), X'03') > 0 "
            "OR instr(CAST(content AS BLOB), X'05') > 0)")]
        candidates = [i for i in candidates
                      if os.path.normcase(by_id[i]['rel']) not in gone_set]
        looked_at = ({i for (i,) in conn.execute("SELECT file_id FROM layer_checks")}
                     if conn.execute("SELECT 1 FROM sqlite_master "
                                     "WHERE name = 'layer_checks'").fetchone() else set())
        for fid, pages in _garbled_pages(conn, candidates, say, stop).items():
            unsearchable.append({
                'row': by_id[fid], 'pages': pages,
                'problem': "Text layer is a font's glyph codes, not text",
                'todo': ("A build has read what it could of these pages: open them to see "
                         "the rest." if fid in looked_at else
                         "An Incremental build with OCR on reads them now.")})
        listed = {d['row']['id'] for d in unsearchable}
        for fid, start in conn.execute(
                "SELECT id, substr(content, 1, 120) FROM files WHERE name != 'BASE_PATH' "
                "AND (content IS NULL OR trim(content) = '' OR content LIKE '[Error:%' "
                "OR content LIKE '[OCR Error:%')"):
            if fid in listed or os.path.normcase(by_id[fid]['rel']) in gone_set:
                continue
            failed = (start or '').startswith('[')
            unsearchable.append({
                'row': by_id[fid], 'pages': [],
                'problem': (f"Could not be read: {start.strip()}" if failed
                            else "No text in the index"),
                'todo': ("Open it: a damaged file can be saved again, or replaced." if failed
                         else "Open it: pictures alone give no text to search.")})
        unsearchable.sort(key=lambda d: (-len(d['pages']), d['row']['rel'].lower()))

        no_number = sorted((r for r in present if not r['number']),
                           key=lambda r: r['rel'].lower())
    finally:
        conn.close()
    return {'db': db_path, 'folder': folder, 'when': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'files': len(rows), 'pages': sum(r['pages'] for r in rows),
            'groups': groups, 'folders': folders, 'mirrors': mirrors, 'check': check,
            'not_indexed': not_indexed, 'junk': junk, 'errors': [str(e) for e in errors],
            'new': new, 'gone': gone, 'unsearchable': unsearchable, 'no_number': no_number}


# ── Numbers for the summary ──────────────────────────────────────────────────
def _gb(n) -> str:
    if n >= 1 << 30:
        return f"{n / (1 << 30):.2f} GB"
    return f"{n / (1 << 20):.0f} MB" if n >= 10 << 20 else f"{n / (1 << 20):.1f} MB"


def findings(rep) -> list:
    """[(finding, files, size, pages, what it means, what to do)] for the
    summary sheet and the Create DB window's dialog, the empty ones left out."""
    copies = [r for g in rep['groups'] for r in g[1:]]
    out = []
    if copies:
        out.append((
            "Identical copies", len(copies), _gb(sum(r['bytes'] for r in copies)),
            sum(r['pages'] for r in copies),
            "The same file kept in two folders or more: same name, size, pages and bytes. DB "
            "Search shows them as one row; File Search lists each, and every build reads "
            "each again.",
            "Delete the files marked Copy (sheet Copies), or a folder whose Share in sheet "
            "Folders is 50% or more once the files listed in 'Check before deleting' are "
            "kept elsewhere. The next build takes deleted files out of the index."))
    if rep['not_indexed']:
        hidden = [d for d in rep['not_indexed'] if d['ext'] in _ARCHIVES]
        out.append((
            "Not indexed", len(rep['not_indexed']),
            _gb(sum(d['bytes'] for d in rep['not_indexed'])), None,
            "Files the build has no extractor for, so nothing in them is searchable"
            + (f"; the {len(hidden)} archive(s) hold documents." if hidden else "."),
            "Extract the archives in their folders, save older Office files in the newer "
            "formats, move out what is not a document (sheet Not indexed)."))
    if rep['unsearchable']:
        out.append((
            "Not searchable, in part or whole", len(rep['unsearchable']), None,
            sum(len(d['pages']) for d in rep['unsearchable']),
            "Pages search cannot find: past OCR's cap, or a text layer that is a font's "
            "glyph codes rather than text.",
            "Sheet Not searchable says what each needs."))
    if rep['no_number']:
        out.append((
            "No document number", len(rep['no_number']), None, None,
            "No VP1 number in the file name: 'Latest revision only' cannot hide its older "
            "issues, and no document is linked to it by number.",
            "Nothing to do file by file; sheet No document number shows where they are."))
    if rep['new']:
        out.append(("Not in the index yet", len(rep['new']), None, None,
                    "Files of a format the build reads, added since the last build or left "
                    "out by it (its skip log says why).",
                    "Run an Incremental build."))
    if rep['gone']:
        out.append(("In the index, gone from the folder", len(rep['gone']), None, None,
                    "Deleted, moved or renamed since the last build: DB Search still finds "
                    "them.",
                    "Run a build: it takes them out of the index."))
    if rep['errors']:
        out.append(("Folders that could not be read", len(rep['errors']), None, None,
                    "; ".join(rep['errors'][:3]), "Check the folder's permissions."))
    return out


# ── The workbook ─────────────────────────────────────────────────────────────
def write(rep, out_path):
    """Write the report as an Excel workbook at out_path."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    font = Font(name='Arial', size=10)
    bold = Font(name='Arial', size=10, bold=True)
    link = Font(name='Arial', size=10, color='0563C1', underline='single')
    head_fill = PatternFill('solid', start_color='DCE6F0')
    band_fill = PatternFill('solid', start_color='F3F6FA')
    wrap = Alignment(wrap_text=True, vertical='top')
    top = Alignment(vertical='top')
    folder = rep['folder']

    def full(rel):
        return os.path.normpath(os.path.join(folder, rel))

    def sheet(wb, title, columns, rows, band=None):
        """columns: [(header, width, kind)] -- kind 'text', 'wrap', 'int', 'mb',
        'pct', or 'file' / 'dir' for a cell that links to its path."""
        ws = wb.create_sheet(title)
        for c, (header, width, _) in enumerate(columns, 1):
            cell = ws.cell(row=1, column=c, value=header)
            cell.font, cell.fill, cell.alignment = bold, head_fill, top
            ws.column_dimensions[get_column_letter(c)].width = width
        for n, values in enumerate(rows, 2):
            fill = band_fill if band and band(n - 2) else None
            for c, ((_, _, kind), value) in enumerate(zip(columns, values), 1):
                target = None
                if kind in ('file', 'dir') and isinstance(value, tuple):
                    value, target = value
                cell = ws.cell(row=n, column=c, value=value)
                cell.font = font
                cell.alignment = wrap if kind == 'wrap' else top
                if kind == 'mb':
                    cell.number_format = '#,##0.0'
                elif kind == 'int':
                    cell.number_format = '#,##0'
                elif kind == 'pct':
                    cell.number_format = '0%'
                if target:
                    cell.hyperlink = target
                    cell.font = link
                if fill:
                    cell.fill = fill
        ws.freeze_panes = 'A2'
        if rows:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
        return ws

    def mb(n):
        return round(n / (1 << 20), 1)

    def name_cell(rel):
        return (os.path.basename(rel), full(rel))

    def dir_cell(rel):
        d = os.path.dirname(rel)
        return (d or '(top folder)', full(d) if d else folder)

    wb = Workbook()
    ws = wb.worksheets[0]
    ws.title = 'Summary'
    ws['A1'] = 'Library report'
    ws['A1'].font = Font(name='Arial', size=14, bold=True)
    facts = [('Database', rep['db']), ('Folder', folder), ('Written', rep['when']),
             ('Files in the index', f"{rep['files']:,} ({rep['pages']:,} pages)"),
             ('', 'This report reads the database and the folder; it changes nothing.')]
    for n, (k, v) in enumerate(facts, 3):
        ws.cell(row=n, column=1, value=k).font = bold
        ws.cell(row=n, column=2, value=v).font = font
    start = len(facts) + 4
    heads = [('Finding', 30), ('Files', 9), ('Size', 11), ('Pages', 10),
             ('What it means', 60), ('What to do', 60)]
    for c, (h, w) in enumerate(heads, 1):
        cell = ws.cell(row=start, column=c, value=h)
        cell.font, cell.fill, cell.alignment = bold, head_fill, top
        ws.column_dimensions[get_column_letter(c)].width = w
    for n, values in enumerate(findings(rep), start + 1):
        for c, v in enumerate(values, 1):
            cell = ws.cell(row=n, column=c, value=v)
            cell.font, cell.alignment = font, wrap
            if c in (2, 4):
                cell.number_format = '#,##0'

    groups = rep['groups']
    rows, group_of = [], []
    for g_no, g in enumerate(groups, 1):
        for i, r in enumerate(g):
            rows.append((g_no, 'Keep' if i == 0 else 'Copy', name_cell(r['rel']),
                         dir_cell(r['rel']), mb(r['bytes']), r['pages']))
            group_of.append(g_no)
    sheet(wb, 'Copies', [('Group', 8, 'int'), ('Suggestion', 11, 'text'),
                         ('File name', 60, 'file'), ('Folder', 70, 'dir'),
                         ('Size (MB)', 11, 'mb'), ('Pages', 9, 'int')],
          rows, band=lambda i: group_of[i] % 2 == 0)

    sheet(wb, 'Folders', [('Folder', 40, 'dir'), ('Files', 9, 'int'),
                          ('Marked Copy', 12, 'int'), ('Share', 8, 'pct'),
                          ('Their size (MB)', 13, 'mb'), ('Kept in', 70, 'wrap')],
          [((f['folder'], full('' if f['folder'] == '(top folder)' else f['folder'])),
            f['files'], f['copies'],
            f['share'], mb(f['bytes']), f['kept_in'])
           for f in rep['folders']])

    sheet(wb, 'Check before deleting',
          [('Folder (mostly copies)', 30, 'text'), ('File name', 60, 'file'),
           ('Why', 50, 'wrap'), ('File of the same name', 70, 'file')],
          [(d['folder'], name_cell(d['row']['rel']), d['why'],
            (d['other'], full(d['other'])) if d['other'] else '')
           for d in rep['check']])

    sheet(wb, 'Not indexed', [('File name', 55, 'file'), ('Folder', 60, 'dir'),
                              ('Size (MB)', 11, 'mb'), ('What it is', 30, 'wrap'),
                              ('What to do', 55, 'wrap')],
          [(name_cell(d['rel']), dir_cell(d['rel']), mb(d['bytes']), d['what'], d['todo'])
           for d in rep['not_indexed']]
          + [(name_cell(rel), dir_cell(rel), None, 'Not in the index yet',
              'Run an Incremental build.') for rel in rep['new']]
          + [((os.path.basename(rel), None), dir_cell(rel), None,
              'In the index, gone from the folder', 'The next build takes it out.')
             for rel in rep['gone']])

    sheet(wb, 'Not searchable', [('File name', 55, 'file'), ('Folder', 55, 'dir'),
                                 ('Pages', 9, 'int'), ('Problem', 34, 'wrap'),
                                 ('Pages affected', 11, 'int'), ('Which', 34, 'wrap'),
                                 ('What to do', 50, 'wrap')],
          [(name_cell(d['row']['rel']), dir_cell(d['row']['rel']), d['row']['pages'],
            d['problem'], len(d['pages']) or None, _page_ranges(d['pages']), d['todo'])
           for d in rep['unsearchable']])

    sheet(wb, 'No document number', [('File name', 60, 'file'), ('Folder', 70, 'dir'),
                                     ('Type', 8, 'text'), ('Pages', 9, 'int'),
                                     ('Scanned', 9, 'text')],
          [(name_cell(r['rel']), dir_cell(r['rel']), r['ext'], r['pages'] or None,
            'Yes' if r['scanned'] else '') for r in rep['no_number']])

    wb.save(out_path)
