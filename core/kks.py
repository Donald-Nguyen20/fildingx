"""
core/kks.py — the KKS equipment-tag pattern, shared by Create DB and DB Search.

Create DB (core/create_index_v3.py) stores every tag it finds in the kks_tags
table; DB Search looks a typed tag up there. Both have to read a tag the same
way, and this module is Qt-free so the search tab can use it without importing
the indexer window.
"""
import re

# A KKS tag with its unit prefix -- 00 (common plant), 10 (unit 1) or 20
# (unit 2): "10HAC10", "10HAC10 AA001", "20LAB30-CP001", "10HAC10AA001 XB01".
# KKS has no I or O, so they are left out of the letter class, and only upper
# case counts, which keeps ordinary words out. A tag written without the unit
# prefix ("HBK11CP002") is not picked up.
#
# Measured over the 8,082 documents in Databasev3, a looser one-or-two digit
# prefix finds 873,410 tags, 97.4% of them on 00/10/20. Nearly all the rest is
# "_0LAC30AP010" / "*0LAB11", the vendors' shorthand for "the same tag on
# either unit" -- not tag 00, so not read as one -- and the remainder is panel
# names, curve numbers and dates ("2DCP10", "1STP42", "17JUL15").
#
# Between the system and the equipment part stand up to two spaces or dashes, a
# no-break space counting as one: valve and instrument lists are set with
# "10PGB43  AA001" or a no-break space, and with one plain space allowed 121
# documents gave the system part only, some valve lists not one whole tag (408
# tags were nowhere else either). A full stop is left out on purpose:
# "10BMC04.GA150" is a place in a switchboard, not equipment.
_L = '[A-HJ-NP-Z]'
_GAP = r'[ \-\xa0]'
KKS_RE = re.compile(
    rf'(?<![A-Z0-9])(?:00|10|20){_L}{{3}}\d{{2}}'
    rf'(?:{_GAP}{{0,2}}{_L}{{2}}\d{{3}})?'
    rf'(?:[ \-]?{_L}{{2}}\d{{2}})?'
    r'(?![A-Z0-9])'
)
_SEP = re.compile(_GAP)

# The plant's own codes break the no-I-no-O rule in a few places: nine
# switchboards of the Electrical Load List ("10BFI01" LV-ESP-11A, "00BKO01")
# and the transformers named after them ("10BFI01GT001"). KKS_RE, and so the
# index, passes them over. This reads them, for the rows of a list where such
# a code is expected (core/board_loads.py); the index keeps to KKS_RE.
LOOSE_RE = re.compile(
    rf'(?<![A-Z0-9])(?:00|10|20)[A-Z]{{3}}\d{{2}}'
    rf'(?:{_GAP}{{0,2}}{_L}{{2}}\d{{3}})?'
    rf'(?:[ \-]?{_L}{{2}}\d{{2}})?'
    r'(?![A-Z0-9])'
)


def norm(tag: str) -> str:
    """The form kks_tags.tag_norm holds: upper case, spaces and dashes out."""
    return _SEP.sub('', tag).upper()


# What a reader types for a tag on whichever unit: "MAW85 AA001", "MAW85".
_UNITLESS_RE = re.compile(
    rf'{_L}{{3}}\d{{2}}(?:{_GAP}{{0,2}}{_L}{{2}}\d{{3}})?(?:[ \-]?{_L}{{2}}\d{{2}})?')
UNITS = ('00', '10', '20')


def search_globs(text: str) -> list:
    """GLOB patterns on kks_tags.tag_norm that a typed tag stands for; [] when
    the whole of text is not one tag.

    "10hac10 aa001" and "10HAC10-AA001" both give ["10HAC10AA001*"], so a tag
    is found however each document happens to space it, and so is every longer
    tag it begins ("10HAC10" finds "10HAC10AA001"). Typed without its unit
    prefix ("MAW85 AA001") it stands for the tag on every unit: one pattern per
    prefix rather than a "[012]0" class, so each lookup still uses the
    tag_norm index.
    """
    text = (text or '').strip().upper()
    if KKS_RE.fullmatch(text):
        return [norm(text) + '*']
    if _UNITLESS_RE.fullmatch(text):
        return [unit + norm(text) + '*' for unit in UNITS]
    return []


def base_globs(text: str) -> list:
    """GLOB patterns for the equipment tag inside a typed signal tag.

    A drawing sheet stores a tag's box under its equipment part
    ("10LCJ11AA501"); the signal part ("10LCJ11AA501XQ01") is only in the page
    text. So when a signal tag finds no box of its own, its equipment tag's box
    is the place to mark. Mirrors search_globs' unit handling. [] when text is
    not a tag that carries a signal part to drop.
    """
    base = re.fullmatch(
        rf'((?:00|10|20)?{_L}{{3}}\d{{2}}{_L}{{2}}\d{{3}}){_L}{{2}}\d{{2}}',
        norm(text))
    if not base:
        return []
    core = base.group(1)
    if core[:2] in UNITS:
        return [core + '*']
    return [unit + core + '*' for unit in UNITS]


# ── OCR misreads of a tag ────────────────────────────────────────────────────
# OCR swaps digits and look-alike letters: "1OHLV51" for 10HLV51, "LOPGE87 CT501"
# for 10PGE87 CT501, "CT5O1" for CT501. KKS has no I or O and a unit prefix is
# 00, 10 or 20, so a candidate is rewritten only when swapping back gives a tag
# KKS_RE accepts. Measured on 207,000 pages of clean text layer, a looser first
# version also turned numbers into tags ("2065630" -> "20GSG30") and joined
# separate words ("0 DSTL14"), hence the guards:
#   - the unit prefix is two adjacent characters, read as digits only from O, I,
#     l, L and | (D is a real KKS letter, so it is never read as 0);
#   - the closing two digits are real digits, and the three letters between
#     hold at least two real letters;
#   - with no real digit in the unit prefix ("LOCAL10") it must be followed by
#     an equipment part ("LOPGE87 CT501") to be taken for a tag at all.
# A vertical label split by OCR ("I OMAW85") is left to the drawing pass, which
# sees where the pieces sit.
_TO_DIGIT = str.maketrans({'O': '0', 'Q': '0', 'D': '0', 'I': '1', 'L': '1', 'l': '1',
                           '|': '1', 'S': '5', 'B': '8', 'Z': '2', 'G': '6'})
_TO_LETTER = str.maketrans({'5': 'S', '8': 'B', '2': 'Z', '6': 'G'})
_FUZZY_TAG = re.compile(
    r'(?<![A-Za-z0-9])([0-9OIlL|]{2})([A-Z0-9]{3})(\d{2})'
    rf'(?:({_GAP}{{1,2}})([A-Z0-9]{{2}})([0-9OQDIlLSBZG]{{3}}))?(?![A-Za-z0-9])')
# The electrical drawings write a tag in one piece, with the motor after it:
# "=10HLB11AN001", "=20HFC10AJ001-M01", which OCR gives as "=10HLB11ANO01" and
# "=20HFC1OAJO01MO1". So long a run of the right shape allows an O for a 0 in
# the system's number too, but no other swap: over the library's text, 95% of
# the tags an O gave are named by another document, against 1 in 8 of those a
# B, S, Q or G gave ("10CJJ20THB10" is a signal, not TH810).
_FUZZY_JOINED = re.compile(
    rf'(?<![A-Za-z0-9])([0-9OIlL|]{{2}})({_L}{{3}})([0-9O]{{2}})'
    rf'({_L}{{2}})([0-9O]{{3}})(?:[ \-]?M([0O]\d))?(?![A-Za-z0-9])')


def fix_ocr_text(text: str) -> str:
    """OCR text with misread tags put right, everything else untouched."""
    def fix(m):
        unit, letters = m.group(1), m.group(2)
        if sum(c.isalpha() for c in letters) < 2:
            return m.group(0)
        system = unit.translate(_TO_DIGIT) + letters.translate(_TO_LETTER) + m.group(3)
        if not KKS_RE.fullmatch(system):
            return m.group(0)
        comp_ok = False
        rest = m.group(0)[m.end(3) - m.start():]
        if m.group(5):
            comp = m.group(5).translate(_TO_LETTER) + m.group(6).translate(_TO_DIGIT)
            if KKS_RE.fullmatch(system + m.group(4) + comp):
                comp_ok, rest = True, m.group(4) + comp
        if not any(c.isdigit() for c in unit) and not comp_ok:
            return m.group(0)
        return system + rest

    def fix_joined(m):
        unit, letters, number, comp, part, motor = m.groups()
        if not all(any(c.isdigit() for c in s) for s in (unit, number, part)):
            return m.group(0)
        tag = (unit.translate(_TO_DIGIT) + letters + number.translate(_TO_DIGIT)
               + comp + part.translate(_TO_DIGIT))
        if not KKS_RE.fullmatch(tag):
            return m.group(0)
        return tag + (f"-M{motor.translate(_TO_DIGIT)}" if motor else "")
    return _FUZZY_JOINED.sub(fix_joined, _FUZZY_TAG.sub(fix, text or ''))


# ── Tags on a drawing, from OCR boxes ────────────────────────────────────────
# A P&ID writes a tag as two labels: the system part over the equipment part,
# or, standing vertically, the system part left of it ("10MAW85" | "AA001").
# OCR reads each label as its own box, so the tag is put back together from
# where the boxes sit. A box is a single label here, so it is read as a tag
# part even with no real digit in its unit prefix ("I OMAW85", a vertical
# label) -- the context fix_ocr_text has to do without.
# A pipe size label ("DN100") has an equipment part's shape and sits beside the
# tags on a P&ID; on the A1 test sheet it made "10MAW85 DN100".
_PIPE_SIZE = 'DN'
_SYS_PART = re.compile(rf'(?:00|10|20){_L}{{3}}\d{{2}}')
_COMP_PART = re.compile(rf'{_L}{{2}}\d{{3}}')
_STRIP = re.compile(r'[\s\-]')
_MOTOR = re.compile(r'(?<=^.{12})M[0O]\d$')     # "=20HFC10AJ001-M01"


def fix_ocr_part(text: str):
    """A drawing label as a tag part -- '10MAW85', 'AA001' or '10MAW85 AA001' --
    with misreads put right, or None when it is not one. The "=" and the motor
    ("-M01") an electrical drawing writes around it are left out."""
    t = _MOTOR.sub('', _STRIP.sub('', text or '').upper().lstrip('='))

    def system(s):
        c = s[:2].translate(_TO_DIGIT) + s[2:5].translate(_TO_LETTER) + s[5:].translate(_TO_DIGIT)
        return c if _SYS_PART.fullmatch(c) else None

    def comp(s):
        c = s[:2].translate(_TO_LETTER) + s[2:].translate(_TO_DIGIT)
        return c if _COMP_PART.fullmatch(c) else None

    if len(t) == 7:
        return system(t)
    if len(t) == 5:
        return comp(t)
    if len(t) == 12 and system(t[:7]) and comp(t[7:]):
        return f"{system(t[:7])} {comp(t[7:])}"
    return None


def _overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0)) / max(1, min(a1 - a0, b1 - b0))


def _vertical(b) -> bool:
    return (b[3] - b[1]) > 1.5 * (b[2] - b[0])


def _span(b, start, end, length):
    """The share [start, end) of a box's text, as a rectangle: measured along a
    horizontal line by its characters, half a character wider each side since
    their widths differ; a vertical box is given whole."""
    if _vertical(b) or not length:
        return tuple(b[:4])
    x0, w = b[0], b[2] - b[0]
    return (x0 + w * max(start - 0.5, 0) / length, b[1],
            x0 + w * min(end + 0.5, length) / length, b[3])


def split_labels(boxes) -> list:
    """OCR boxes with a line that holds two or more labels of one kind side by
    side -- '10LBB52 10LBB52' over 'AA304 AA303' -- as one box each, so each
    equipment part finds the system part over it. OCR joins labels that close
    on a crowded P&ID; measured on VP1-C-L1-P-L-25007 sheet 3, this adds 9
    tags at 600 dpi (8 named by another document, 1 misread) and 8 on rev.2 at
    300 (all 8 named elsewhere), and loses none. Each piece gets the share of
    the box its characters take; a vertical box is left whole."""
    out = []
    for b in boxes:
        text = b[4] or ''
        words = text.split()
        if len(words) > 1 and not _vertical(b):
            parts = [p for p in map(fix_ocr_part, words) if p]
            if (len(parts) == len(words) and len({len(p) for p in parts}) == 1
                    and len(parts[0]) in (5, 7)):
                pos, n, w = 0, len(text), b[2] - b[0]
                for word in words:
                    i = text.index(word, pos)
                    pos = i + len(word)
                    out.append((b[0] + w * i / n, b[1], b[0] + w * pos / n, b[3], word,
                                *b[5:]))
                continue
        out.append(tuple(b))
    return out


def located_tags(boxes) -> list:
    """Every tag read off OCR boxes, with where it is: [(tag, (x0, y0, x1, y1))]
    in the boxes' frame, one entry per place, so a tag drawn twice is there
    twice.

    boxes are OCR boxes (x0, y0, x1, y1, text, score) in one coordinate frame.
    A full tag is 'SYSTEM EQUIPMENT': a whole one inside a line of text, one
    label holding both parts, or two labels put together -- an equipment part
    takes the nearest system part beside it, to its left for vertical labels,
    above it for horizontal ones, within 2.5 times its own width (or height),
    and is placed over both labels. A system part alone ('10MAW85') is listed
    as well, for every system label and for a line naming no equipment."""
    out, systems, comps = [], [], []
    for b in boxes:
        part = fix_ocr_part(b[4])
        if part is None:
            # a whole tag inside a longer line ("VALVE 10HAC10 AA001 OPEN")
            text = fix_ocr_text(b[4])
            for m in KKS_RE.finditer(text):
                n = norm(m.group(0))
                place = _span(b, m.start(), m.end(), len(text))
                if len(n) >= 12 and n[7:9] != _PIPE_SIZE:
                    out.append((f"{n[:7]} {n[7:12]}", place))
                else:
                    out.append((n[:7], place))
        elif len(part) != 7 and part[-5:-3] == _PIPE_SIZE:
            continue
        elif len(part) == 7:
            systems.append((part, b))
        elif len(part) == 5:
            comps.append((part, b))
        else:
            out.append((part, tuple(b[:4])))
    for part, c in comps:
        best = None
        for spart, s in systems:
            if _vertical(c) and _vertical(s):
                w = c[2] - c[0]
                gap = c[0] - s[2]
                ok = -w < gap < 2.5 * w and _overlap(s[1], s[3], c[1], c[3]) > 0.4
            elif not _vertical(c) and not _vertical(s):
                h = c[3] - c[1]
                gap = c[1] - s[3]
                ok = -h < gap < 2.5 * h and _overlap(s[0], s[2], c[0], c[2]) > 0.4
            else:
                ok = False
            if ok and (best is None or gap < best[0]):
                best = (gap, spart, s)
        if best:
            s = best[2]
            out.append((f"{best[1]} {part}", (min(s[0], c[0]), min(s[1], c[1]),
                                              max(s[2], c[2]), max(s[3], c[3]))))
    out += [(part, tuple(s[:4])) for part, s in systems]
    return out


def pair_tags(boxes) -> list:
    """Full tags read off a drawing: sorted unique 'SYSTEM EQUIPMENT' strings
    (see located_tags). Measured on an A1 P&ID: 70 of 86 tags at 300 dpi, 85
    at 600, against 58 without the misread fix."""
    return sorted({tag for tag, _ in located_tags(boxes) if ' ' in tag})
