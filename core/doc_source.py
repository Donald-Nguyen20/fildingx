"""core/doc_source.py -- how a search result from a Create DB database is shown:
where the file's indexed text came from, and the pages the search term is on.

Shared by the Create DB window (ui/create_db_window.py) and the DB Search tab
(ui/index_search_window.py), so both present a file the same way. Qt-free.

files.is_scanned is 1 when at least half of a PDF's pages are scans; files.ocr
counts the pages read by OCR, whole or only a picture pasted on them, and in a Word
file, which has no pages, the pictures. A database built before files.ocr existed has no
such column, and its OCR'd scans cannot be told from un-OCR'd ones -- those get
their own label rather than a confident wrong one.
"""

SOURCE_HELP = ("OCR = scan read by OCR  |  Text+OCR = text layer, its scanned pages and "
               "pictures OCR'd  |  Text = text layer  |  Scanned = scanned, not OCR'd")


def ocr_column(conn, alias=''):
    """SQL selecting files.ocr, or NULL from a database built before it."""
    has = 'ocr' in {r[1] for r in conn.execute("PRAGMA table_info(files)")}
    return f"{alias}ocr" if has else "NULL"


def source_label(is_scanned, ocr):
    """'OCR' (a scan, read by OCR), 'Text+OCR' (text layer, some scanned pages or
    pictures OCR'd), 'Scanned' (scans, not OCR'd), 'Text', or 'Scanned/OCR' for a scan
    in a database that did not record OCR (ocr is None)."""
    if ocr is None:
        return 'Scanned/OCR' if is_scanned else 'Text'
    if ocr:
        return 'OCR' if is_scanned else 'Text+OCR'
    return 'Scanned' if is_scanned else 'Text'


def source_tip(is_scanned, ocr, page_count):
    """Tooltip spelling out the label, with page counts where they are known."""
    return {
        'OCR':         f"{ocr} of {page_count} page(s) read by OCR - may be imperfect",
        'Text+OCR':    (f"Text layer, plus OCR on {ocr} of {page_count} page(s): scanned "
                        f"pages, or pictures on them") if page_count else
                       f"Text, plus {ocr} picture(s) read by OCR",
        'Scanned':     "Scanned, not OCR'd - only the file name is searchable",
        'Scanned/OCR': "Scanned. This database was built before OCR was recorded - "
                       "rebuild it to tell OCR'd files from the rest",
        'Text':        "Text layer - exact",
    }[source_label(is_scanned, ocr)]


def about(path, is_scanned, ocr, page_count, pages='', loose=False):
    """What the tooltip of a result says, a paragraph each: where it is and where its text
    came from, the pages it was found on, and that only its words were."""
    said = [f"{path}\nSource: {source_label(is_scanned, ocr)} - {source_tip(is_scanned, ocr, page_count)}"]
    if pages:
        said.append(f"Found on page {pages}")
    if loose:
        said.append("It has every word of the search, but not together as a phrase")
    return said


def page_text(pages):
    """{1, 2, 3, 7, 12} -> "1–3, 7, 12". Every page is listed: a cut-off list
    ("…, (25 pages)") hid exactly the pages someone was looking for."""
    runs = []
    for p in sorted(pages or ()):
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)


def page_set(text):
    """The inverse of page_text: "1–3, 7" -> {1, 2, 3, 7}."""
    pages = set()
    for part in (text or "").replace("-", "–").split(","):
        a, _, b = part.strip().partition("–")
        if a.isdigit():
            pages.update(range(int(a), int(b if b.isdigit() else a) + 1))
    return pages
