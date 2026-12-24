"""PDF text layers that are a font's glyph numbers instead of text.

A page can look right and still hold nothing a search can find: its font draws
glyph 39, "D", and the PDF never says that glyph 39 is a D. What a reader then
gets is the bare glyph number as if it were a character -- "GLVFKDUJH" for
"discharge" -- and PDF viewers copy the same. Such a page has text enough not to
be taken for a scan (build_files.PAGE_TEXT_MIN), so Create DB stored the numbers
as its text: 30,892 pages of the plant's library hold some of it, in 1,049 files,
about 13,300 of them little else. 15,478 pages are decoded here and 4,680 left to OCR.

MuPDF says which characters those are. Read without
TEXT_CID_FOR_UNKNOWN_UNICODE, each comes out as U+FFFD, and get_texttrace gives
its glyph number. So only they are touched: a page without one is returned
exactly as get_text gives it (6,410 of 6,410 pages compared), and on the others
every character the PDF does name stays. The rest have too few such characters to
matter, or none that can be read.

A font embedded whole keeps the glyph order of its family, and three orders
account for three quarters of the damaged characters. Whether a font of the
document follows one is proved, not assumed (_order_of): its text must read as
English words or KKS tags, or its glyphs be as wide as the letters they would
be. Looking for any constant shift that "reads" was tried and dropped: among 140
shifts one always seems to. The rest are subsets numbered in order of first use,
a cipher; a page that keeps too much of that (LOST_SHARE) is for OCR to read.

Qt-free.
"""
import re
import statistics
from collections import defaultdict
from contextlib import contextmanager

try:
    from core import kks
except ImportError:                  # run as a script from inside core/
    import kks

UNKNOWN = '\ufffd'

# ── Glyph orders ────────────────────────────────────────────────────────────
# Arial, Times New Roman, Courier New, Verdana, Tahoma, Georgia and Arial Narrow
# number their first 256 glyphs alike, read from the fonts themselves: ASCII is
# 29 below its code, then these. Many other fonts share the ASCII part and only
# that: glyph 122 is ò in Arial, the dash of "4-20 mA" in DTL Argo.
_WINDOWS_HIGH = (
    'ÄÅÇÉÑÖÜáàâäãåçéèêëíìîïñóòôöõúùûü†°¢£§•¶ß®©™´¨≠ÆØ∞±≤≥¥µ∂∑∏π∫ªºΩæø¿¡¬√ƒ≈∆«»…ÀÃÕŒœ–—“”‘’÷◊ÿŸ⁄'
    '€‹›ﬁﬂ‡∙‚„‰ÂÊÁËÈÍÎÏÌÓÔÒÚÛÙıˆ˜ˉ˘˙˚¸˝˛ˇŁłŠšŽž¦ÐðÝýÞþ−×¹²³½¼¾₣ĞğİŞşĆćČčđ')
_WINDOWS = {g: chr(g + 29) for g in range(3, 98)}
_CORE_FONTS = {**_WINDOWS, **{98 + i: c for i, c in enumerate(_WINDOWS_HIGH)}}


def _more(horned, first):
    """_CORE_FONTS with the rest that Arial and Times New Roman share: Vietnamese,
    whose horned letters and tone marks stand elsewhere in the italics, and the
    symbols of drawings."""
    order = dict(_CORE_FONTS)
    for at, chars in ((258, 'Ăă'), (264, 'Đ'), (428, 'Ĩĩ'), (457, 'Ũũ'), (483, 'Ỳỳ'),
                      (horned, 'ƠơƯư'), (first, [chr(c) for c in range(0x1EA0, 0x1EF2)]),
                      (first + 82, [chr(c) for c in range(0x1EF4, 0x1EFA)]),
                      (301, 'Φαδεστφ'), (312, '←↑→↓'), (507, 'Δ'), (525, 'Ω'),
                      (533, 'βγ'), (537, 'θ'), (540, 'λμ'), (545, 'ρ'), (652, 'π')):
        order.update((at + i, c) for i, c in enumerate(chars))
    return order


_ARIAL_TIMES = _more(1130, 1188)
_ARIAL_ITALIC = _more(766, 824)
_TIMES_ITALIC = _more(750, 808)
_IS_ARIAL_TIMES = re.compile(r'arial(?!unicode|narrow)|timesnewroman', re.I)
_IS_CORE_FONT = re.compile(r'arialnarrow|couriernew|verdana|tahoma|georgia', re.I)
# Names a PDF writer makes up ("F264") or MuPDF gives a font that has none:
# nearly always one of those two.
_NAMELESS = re.compile(r'(font[0-9a-f]{8,}|[A-Z]{1,2}\d+)$')


def _whole(order, font):
    """order as far as it goes for the font of this name."""
    if order is not _WINDOWS:
        return order
    name = re.sub(r'[\s\-,_]', '', font.split('+')[-1])
    if _IS_ARIAL_TIMES.search(name):
        if 'italic' not in name.lower():
            return _ARIAL_TIMES
        return _ARIAL_ITALIC if 'arial' in name.lower() else _TIMES_ITALIC
    if _IS_CORE_FONT.search(name):
        return _CORE_FONTS
    return _ARIAL_TIMES if _NAMELESS.match(name) else order

# Calibri, all four styles alike.
_CALIBRI = dict(zip(
    (3, 842, 919, 951, 936, 1081, 920, 918, 894, 895, 910, 1085, 853, 882, 856, 876,
     *range(1004, 1014), 855, 854, 1092, 1089, 1093, 845, 923,
     4, 17, 18, 24, 28, 38, 39, 44, 47, 58, 60, 62, 68, 69, 75, 87, 89, 90, 94, 100, 104, 115,
     116, 121, 122, 127, 896, 880, 897, 916, 890, 493,
     258, 271, 272, 282, 286, 296, 336, 346, 349, 361, 364, 367, 373, 374, 381, 393, 395, 396,
     400, 410, 437, 448, 449, 454, 455, 460, 898, 878, 899, 917,
     931, 1094, 1095, 1096, 884, 886, 858, 859, 862, 863, 891, 1106, 645, 1016, 1017, 1066,
     1068, 1074, 1087, 1088, 84, 390, 591, 564, 857, 928, 926, 929, 913),
    [chr(c) for c in range(32, 127)] + list('°±≤≥–—‘’“”•µμ²³½¼¾×÷ØøΩΔ…®©™§')))

# The proportional Latin of MS PGothic and MS PMincho.
_PGOTHIC = {0x3EAC + c: chr(c) for c in range(32, 127)}
_PGOTHIC_CODES = f'{chr(0x3EAC + 32)}-{chr(0x3EAC + 126)}'

_ORDERS = (_WINDOWS, _CALIBRI, _PGOTHIC)
_PLAIN = str.maketrans({'ﬁ': 'fi', 'ﬂ': 'fl', '\xa0': ' '})   # as a search is typed

# ── Proof that an order fits ────────────────────────────────────────────────
_COMMON = frozenset(
    'the and of to in for is on that with be by are as or this it at from an not if all '
    'when which will must should can each has have was were its into than then other used '
    'use also may only these any between under after before over shall no'.split())
# The words of drawings, lists and forms, which have few of the common ones.
_TECHNICAL = frozenset(
    'system valve pump water steam pressure temperature flow level control power unit type line '
    'list description project drawing document revision rev date page number name motor design '
    'operation operating maintenance manual data sheet size material pipe piping plant equipment '
    'item check test installation section general note notes remarks signal alarm set value range '
    'voltage current supply electrical instrument tank fan boiler turbine switch open close closed '
    'start stop part parts model service inlet outlet oil gas air fire main drain approved '
    'prepared checked quantity weight height diameter thermal company client contractor '
    'engineering max min rated normal position function specification procedure safety'.split())
_KNOWN = frozenset(w for w in _COMMON if len(w) > 2) | _TECHNICAL
_WORD3 = re.compile(r'[A-Za-z]{3,}')
READS_DISTINCT = 3           # so many different known words, or KKS tags...
READS_SHARE = 0.05           # ...and this share of all words
SAMPLE_CHARS = 40_000        # of a font's text, enough to judge it by
_BASE_FONTS = ('helv', 'hebo', 'heit', 'hebi', 'tiro', 'tibo', 'tiit', 'tibi')

# ── Pages past decoding ─────────────────────────────────────────────────────
# What makes a page one for OCR: so many characters still unknown, and so large
# a share of the page.
LOST_MIN = 50
LOST_SHARE = 0.2

# A layer whose PDF does name its characters, but wrongly: its text holds
# control codes (more than GARBLED_CTRL of it) and next to none of the
# commonest English words (fewer than GARBLED_COMMON). A layer that only writes
# its spaces as control codes ("Severity\x0bas\x0bit") keeps its words, and is
# passed.
GARBLED_CTRL = 0.02
GARBLED_COMMON = 0.03
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]')
_SUSPECT = re.compile(rf'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd{_PGOTHIC_CODES}]')
_SPACE = re.compile(r'\s')
_WORD2 = re.compile(r'[A-Za-z]{2,}')


def garbled(text) -> bool:
    """True for a text that is codes rather than words (see GARBLED_CTRL)."""
    chars = len(_SPACE.sub('', text))
    if not chars or len(CONTROL.findall(text)) <= GARBLED_CTRL * chars:
        return False
    words = [w.lower() for w in _WORD2.findall(CONTROL.sub(' ', text))]
    return len(words) < 5 or sum(w in _COMMON for w in words) < GARBLED_COMMON * len(words)


def suspect(text) -> bool:
    """True when a text stored by an older build holds a character a damaged
    layer leaves: a control code -- the space of nearly every such font is glyph
    3 -- or MS PGothic's glyph numbers, which land among the rare ideographs."""
    return bool(text and _SUSPECT.search(text))


def _flags():
    import fitz
    return fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_CID_FOR_UNKNOWN_UNICODE


def page_text(page):
    """(text, damaged): the page's text layer as page.get_text() gives it, and
    whether it holds a character the PDF does not name."""
    text = page.get_text('text', flags=_flags())
    if UNKNOWN not in text:
        return text, False
    return page.get_text('text'), True


def _reads(text) -> int:
    """How many known words the text holds when it reads as English, or KKS tags
    when it is a list of those; 0 when it is neither."""
    words = [w.lower() for w in _WORD3.findall(text)]
    known = [w for w in words if w in _KNOWN]
    if len(set(known)) >= READS_DISTINCT and len(known) >= READS_SHARE * len(words):
        return len(known)
    tags = {kks.norm(m.group(0)) for m in kks.KKS_RE.finditer(text)}
    return len(tags) if len(tags) >= READS_DISTINCT else 0


def _same_widths(widths) -> bool:
    """True when glyphs of these widths, {glyph: [width / font size]}, are as wide
    as the letters the Windows order makes them, in Helvetica or Times, whose
    widths Arial and Times New Roman share. It proves a font too short of words
    to read: a table of figures, a heading."""
    import fitz
    seen = {g: statistics.median(w) for g, w in widths.items() if 3 < g < 98}
    if len(seen) < 5:
        return False
    for name in _BASE_FONTS:
        font = fitz.Font(name)
        pairs = [(w, font.glyph_advance(ord(_WINDOWS[g]))) for g, w in seen.items()]
        if len({round(a, 2) for _, a in pairs}) < 3:
            continue                     # digits alone are all one width in any font
        scale = statistics.median(w / a for w, a in pairs)
        if sum(abs(w / a / scale - 1) <= 0.03 for w, a in pairs) >= 0.95 * len(pairs):
            return True
    return False


def _order_of(runs, widths):
    """The glyph order a font follows, or None. runs: its text, as lists of glyph
    numbers."""
    best, found = 0, None
    for order in _ORDERS:
        score = _reads('\n'.join(''.join(order.get(g, ' ') for g in run) for run in runs))
        if score > best:
            best, found = score, order
    if found is None and _same_widths(widths):
        return _WINDOWS
    return found


class Layer:
    """The damaged pages of an open PDF, read again.

    fixed: {page number: text} for those that gained characters.
    lost: {page number: text} for those still too damaged to stand for the page,
    with the little of them that can be read; for OCR.
    Pages in neither are best left as page_text gave them. tick(done, of) follows
    the reading and may raise."""

    def __init__(self, pdf, nos, tick=None):
        self.fixed, self.lost = {}, {}
        found, runs, widths, size = {}, defaultdict(list), {}, defaultdict(int)
        nos = sorted(nos)
        for k, no in enumerate(nos, 1):
            lines = _read(pdf[no - 1])
            for font, chars in _unknown_runs(lines):
                if size[font] < SAMPLE_CHARS:
                    size[font] += len(chars)
                    runs[font].append([g for g, _ in chars])
                    for g, w in chars:
                        seen = widths.setdefault(font, {}).setdefault(g, [])
                        if g and w > 0 and len(seen) < 5:
                            seen.append(w)
            found[no] = (''.join(''.join(c for c, *_ in chars) + '\n' for _, chars in lines),
                         [(font, g) for _, chars in lines for c, _, font, g, _ in chars
                          if c == UNKNOWN])
            if tick is not None:
                tick(k, len(nos))
        self.orders = {font: _whole(_order_of(r, {g: w for g, w in widths[font].items() if w}),
                                    font) for font, r in runs.items()}
        for no, (text, marks) in found.items():
            self._judge(no, text, marks)

    def _judge(self, no, text, marks):
        chars = [self._char(font, g) for font, g in marks]
        fill = iter(chars)
        out = ''.join((next(fill) or UNKNOWN) if c == UNKNOWN else c for c in text)
        out = out.translate(_PLAIN)
        left = out.count(UNKNOWN)
        readable = re.sub(f'{UNKNOWN}+', ' ', out)
        if (left >= LOST_MIN and left >= LOST_SHARE * len(_SPACE.sub('', out))) or garbled(out):
            self.lost[no] = '\n'.join(ln.rstrip() for ln in readable.splitlines() if ln.strip())
        elif any(chars):
            self.fixed[no] = re.sub(f'{UNKNOWN}+', UNKNOWN, out)

    def _char(self, font, glyph):
        order = self.orders.get(font)
        return order.get(glyph) if order else None

    def lines(self, page):
        """[(x0, y0, x1, y1, text)] of the page's lines, decoded, in the
        coordinates of the unrotated page."""
        return [(*box, ''.join(c for c, _ in chars).translate(_PLAIN))
                for box, chars in self._lines(page)]

    def words(self, page):
        """The page's words as page.get_text('words') lists them, decoded:
        [(x0, y0, x1, y1, word, block, line, n)]."""
        out = []
        for ln, (_, chars) in enumerate(self._lines(page)):
            word, box, n = '', None, 0
            for c, r in [*chars, (' ', None)]:
                if not c.isspace():
                    word += c
                    box = r if box is None else (min(box[0], r[0]), min(box[1], r[1]),
                                                 max(box[2], r[2]), max(box[3], r[3]))
                elif word:
                    out.append((*box, word.translate(_PLAIN), 0, ln, n))
                    word, box, n = '', None, n + 1
        return out

    def _lines(self, page):
        for box, chars in _read(page):
            yield box, [((self._char(font, g) or c) if c == UNKNOWN else c, r)
                        for c, r, font, g, _ in chars]


def words(page):
    """page.get_text('words'), with what a damaged layer leaves unnamed decoded
    where this page alone proves how."""
    if UNKNOWN not in page.get_text('text', flags=_flags()):
        return page.get_text('words')
    return Layer(page.parent, [page.number + 1]).words(page)


@contextmanager
def _subset_names():
    """MuPDF naming fonts with their subset prefix, "KKBNJC+Arial": a document
    bound from several vendors' files holds as many Arials, each its own order.
    A setting of the whole process, so put back; nothing else here reads names."""
    import fitz
    was = fitz.TOOLS.set_subset_fontnames()
    fitz.TOOLS.set_subset_fontnames(True)
    try:
        yield
    finally:
        fitz.TOOLS.set_subset_fontnames(was)


def _at(ch):
    return round(ch['origin'][0], 1), round(ch['origin'][1], 1)


def _glyphs(page):
    """{place on the page: (font, glyph number)} for the characters the PDF does
    not name."""
    with _subset_names():
        return {(round(o[0], 1), round(o[1], 1)): (span['font'], glyph)
                for span in page.get_texttrace()
                for code, glyph, o, _ in span['chars'] if code == 0xFFFD}


def _read(page):
    """[(box, [(character, box, font, glyph number, font size)])] of the page's
    lines, a character the PDF does not name being UNKNOWN. font and glyph are
    given for those alone, glyph None where the page's trace has none there.

    The lines and spaces are get_text's own: read with _flags(), MuPDF leaves out
    the space it otherwise puts in a gap between words when their characters are
    unnamed ("WaterPathofCalorimeter")."""
    import fitz
    lines = _raw_lines(page, fitz.TEXTFLAGS_TEXT)
    plain = _raw_lines(page, _flags())
    named = [ch['c'] for _, chars in plain for ch, _ in chars if not ch.get('synthetic')]
    if len(named) != sum(not ch.get('synthetic') for _, chars in lines for ch, _ in chars):
        lines = plain                    # not seen to happen; joined words beat wrong ones
    glyphs, named, out = _glyphs(page), iter(named), []
    for box, chars in lines:
        line = []
        for ch, span in chars:
            c = ch['c'] if ch.get('synthetic') else next(named)
            font, glyph = (glyphs.get(_at(ch), (span['font'], None)) if c == UNKNOWN
                           else (None, None))
            line.append((c, ch['bbox'], font, glyph, span['size']))
        out.append((box, line))
    return out


def _raw_lines(page, flags):
    return [(line['bbox'], [(ch, span) for span in line['spans'] for ch in span['chars']])
            for block in page.get_text('rawdict', flags=flags)['blocks']
            for line in block.get('lines', ())]


def _unknown_runs(lines):
    """(font, [(glyph number or None, width / font size)]) for each run of
    unnamed characters in lines (_read), in the order they stand there."""
    for _, chars in lines:
        run, last = [], None
        for c, box, font, glyph, size in chars:
            if run and font != last:
                yield last, run
                run = []
            if c == UNKNOWN:
                run.append((glyph, (box[2] - box[0]) / (size or 1)))
                last = font
        if run:
            yield last, run
