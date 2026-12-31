"""core/office_text.py -- what a Word or a PowerPoint file says, for Create DB.

python-docx gives the paragraphs and tables of the body, python-pptx the text of a
slide's own shapes, and both say nothing of the rest: on a slide the tables, the text of
grouped shapes, SmartArt and the notes; in Word the text boxes, the tables within tables,
headers, footers and footnotes; in both the pictures, which in a training deck are its
diagrams, nameplates and setting screens. So the XML itself is walked here, in the order
it stands, and the two libraries only open the file and find its parts.

A picture's text stands where the picture does, between two lines of its own, MARK and
END. What reads it is the caller's (see: an image in, its text out), so OCR is not
imported here. A picture smaller than SIDES as it is shown is an icon or a logo; one that
stands on every slide is read once. Measured on the library's 50 files (2026-12-31): of
365 different pictures of that size a third hold 20 lines of text or more.

Not read: comments, the text of a slide's layout and master, what a tracked change took
out, a picture linked and not kept in the file.

Qt-free.
"""
import hashlib
import io
import re
from typing import NamedTuple

try:
    from core.picture_pages import MARK
except ImportError:                  # run as a script from inside core/
    from picture_pages import MARK

EXTENSIONS = ('.docx', '.pptx')

# Raised when more is read, so that an incremental build reads the files read under
# older rules again (picture_checks in the database).
RULES = 1

END = '[/IMG]'          # closes what MARK opens: in Word the text goes on after it
SIDES = (40, 25)        # mm: a picture shown smaller than that is not looked at
DPI, PX = 200, 2400     # what one is looked at in, as it is shown, and its long side at most

_A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
_R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
_BREAKS = {'tab': '\t', 'ptab': '\t', 'br': '\n', 'cr': '\n', 'noBreakHyphen': '-'}
_OBJECTS = frozenset({'drawing', 'pict', 'object'})
_SKIP = frozenset({'pPr', 'rPr', 'endParaRPr', 'tblPr', 'trPr', 'tcPr', 'sectPr',     # how it looks
                   'del', 'moveFrom', 'delText', 'instrText'})     # taken out, or a field's code
_THROUGH = frozenset({'sdt', 'sdtContent', 'customXml', 'ins', 'moveTo'})    # round rows, cells


class Reading(NamedTuple):
    """What read gives."""
    content: str
    pages: list             # [(slide number, text)], or None for Word, which has no pages
    n_slides: int           # 0 for Word
    pictured: list          # the slides with a picture that says something
    n_pictures: int         # how many do
    left: bool              # whether its pictures were not looked at ...
    error: str              # ... and why, when OCR failed on them


class _Picture(NamedTuple):
    blob: bytes
    size: tuple             # mm, as it is shown; (0, 0) where the file does not say
    crop: tuple             # shares cut off it: left, top, right, bottom


def _kind(el) -> str:
    """An element's name, without its namespace: a paragraph, a run, a table, a row and a
    cell are called alike in Word and on a slide."""
    return el.tag.rpartition('}')[2] if isinstance(el.tag, str) else ''


def _child(el, kind):
    return next((c for c in el if _kind(c) == kind), None)


def _within(el, kind):
    """The rows of a table or the cells of a row, those in a content control as well."""
    for c in el:
        if _kind(c) == kind:
            yield c
        elif _kind(c) in _THROUGH:
            yield from _within(c, kind)


def _value(el, name) -> str:
    """An attribute, whatever its namespace: w:val in Word, val on a slide."""
    return next((v for k, v in el.attrib.items() if k.rpartition('}')[2] == name), '')


class _Part:
    """The text of one part of a file and its pictures, in the order they stand."""

    def __init__(self, part):
        self.part = part

    def _related(self, rid):
        """The part a relationship leads to; None for one outside the file."""
        rel = self.part.rels.get(rid) if rid else None
        return None if rel is None or rel.is_external else rel.target_part

    def blocks(self, el, scale=(1, 1)) -> list:
        """The paragraphs and the rows of tables in an element, as text, and its
        pictures. scale: of the groups it stands in."""
        out = []
        for c in el:
            kind = _kind(c)
            if kind == 'p':
                out += self._paragraph(c, scale)
            elif kind == 'tbl':
                out += self._table(c, scale)
            elif kind == 'pic':
                out += self._picture(c, scale)
            elif kind == 'imagedata':
                out += self._old_picture(c)
            elif kind == 'AlternateContent':    # one thing said twice, the newer way first
                out += next(filter(None, (self.blocks(way, scale) for way in c)), [])
            elif kind in ('grpSp', 'wgp'):
                out += self.blocks(c, self._scaled(c, scale))
            elif kind == 'relIds' or kind == 'chart' and _value(c, 'id'):
                out += self._diagram(c, kind)
            elif kind and kind not in _SKIP:
                out += self.blocks(c, scale)
        return out

    def _paragraph(self, p, scale) -> list:
        """Its text, then what is anchored in it: text boxes and pictures."""
        text, objects = [], []

        def run(el):
            for c in el:
                kind = _kind(c)
                if kind == 't':
                    text.append(c.text or '')
                elif kind in _BREAKS:
                    text.append(_BREAKS[kind])
                elif kind in _OBJECTS:
                    objects.extend(self.blocks(c, scale))
                elif kind == 'AlternateContent':
                    for way in c:
                        had = len(text), len(objects)
                        run(way)
                        if (len(text), len(objects)) != had:
                            break
                elif kind and kind not in _SKIP:
                    run(c)
        run(p)
        return [''.join(text), *objects]

    def _table(self, tbl, scale) -> list:
        """Its rows, "cell | cell", each closed by the pictures in it. A cell merged with
        the one above repeats what that says, so that a row can be read by itself."""
        out, above = [], {}
        for tr in _within(tbl, 'tr'):
            row, cells, pictures, at = {}, [], [], 0
            for tc in _within(tr, 'tc'):
                looks = _child(tc, 'tcPr')
                merge = _child(looks, 'vMerge') if looks is not None else None
                wide = _child(looks, 'gridSpan') if looks is not None else None
                if _value(tc, 'hMerge') in ('1', 'true'):       # covered by the one before it
                    at += 1
                    continue
                if (_value(tc, 'vMerge') in ('1', 'true')
                        or merge is not None and _value(merge, 'val') != 'restart'):
                    text = above.get(at, '')
                else:
                    held = self.blocks(tc, scale)
                    text = '\n'.join(b for b in held if isinstance(b, str)).strip()
                    pictures += [b for b in held if not isinstance(b, str)]
                row[at] = text
                cells.append(text)
                at += int(_value(wide, 'val') or 1) if wide is not None else 1
            above = row
            out += [' | '.join(filter(None, cells)), *pictures]
        return out

    def _scaled(self, group, scale) -> tuple:
        """scale for what stands in a group: a group drawn smaller keeps its members'
        sizes and says itself by how much."""
        looks = _child(group, 'grpSpPr')
        frame = _child(looks, 'xfrm') if looks is not None else None
        shown, held = (_child(frame, k) if frame is not None else None for k in ('ext', 'chExt'))
        if shown is None or held is None:
            return scale
        return tuple(s * int(shown.get(k) or 0) / (int(held.get(k) or 0) or 1)
                     for s, k in zip(scale, ('cx', 'cy')))

    def _picture(self, pic, scale) -> list:
        blip = next(pic.iter(_A + 'blip'), None)
        held = self._related(blip.get(_R + 'embed')) if blip is not None else None
        if held is None:
            return []
        looks = _child(pic, 'spPr')
        frame = _child(looks, 'xfrm') if looks is not None else None
        ext = _child(frame, 'ext') if frame is not None else None
        size = (0, 0) if ext is None else tuple(
            int(ext.get(k) or 0) / 36000 * s for k, s in zip(('cx', 'cy'), scale))
        cut = next(pic.iter(_A + 'srcRect'), None)
        crop = (0, 0, 0, 0) if cut is None else tuple(
            max(0, int(cut.get(k) or 0) / 100000) for k in 'ltrb')
        return [_Picture(held.blob, size, crop)]

    def _old_picture(self, data) -> list:
        """A picture as Word wrote it before 2010, and that of an embedded object."""
        held = self._related(_value(data, 'id'))
        if held is None:
            return []
        style = _value(data.getparent(), 'style')
        size = [re.search(rf'(?:^|;)\s*{k}:\s*([\d.]+)pt', style) for k in ('width', 'height')]
        return [_Picture(held.blob, tuple(float(m.group(1)) * 25.4 / 72 if m else 0
                                          for m in size), (0, 0, 0, 0))]

    def _diagram(self, el, kind) -> list:
        """The text of a SmartArt drawing or a chart, which is in a part of its own."""
        from lxml import etree
        held = self._related(_value(el, 'dm' if kind == 'relIds' else 'id'))
        if held is None:
            return []
        root = etree.fromstring(held.blob, etree.XMLParser(resolve_entities=False))
        out = _Part(held).blocks(root)
        names = dict.fromkeys(v.text for cache in root.iter() if _kind(cache) == 'strCache'
                              for v in cache.iter() if _kind(v) == 'v' and v.text)
        return out + ([' | '.join(names)] if names else [])


def _large(picture) -> bool:
    """Whether a picture is large enough to look at, as far as the file says."""
    return not all(picture.size) or (min(picture.size) >= min(SIDES)
                                     and max(picture.size) >= max(SIDES))


def _drawn(picture):
    """A picture as it is shown, on white, at DPI and PX at most, as an RGB image."""
    from PIL import Image
    w, h = picture.size
    image = Image.open(io.BytesIO(picture.blob))
    left, top, right, bottom = picture.crop
    wide, high = image.width * (1 - left - right), image.height * (1 - top - bottom)
    zoom = PX / max(wide, high)
    if w and h:
        zoom = min(zoom, DPI / 25.4 * w / wide)
    elif image.format != 'WMF':
        zoom = min(zoom, 1)
    if image.format == 'WMF':                   # a metafile is drawn at any size
        dpi = image.info['dpi']
        image.load(tuple(d * zoom for d in dpi) if isinstance(dpi, tuple) else dpi * zoom)
        zoom = 1
    if image.mode in ('RGBA', 'LA', 'PA') or 'transparency' in image.info:
        image = image.convert('RGBA')
        image = Image.alpha_composite(Image.new('RGBA', image.size, 'white'), image)
    elif image.mode.startswith('I'):            # 16 bits of grey
        image = image.convert('I').point(lambda v: v / 256).convert('L')
    image = image.convert('RGB')
    box = (int(left * image.width), int(top * image.height),
           round((1 - right) * image.width), round((1 - bottom) * image.height))
    if box != (0, 0, *image.size):
        image = image.crop(box)
    if zoom != 1:
        image = image.resize((max(1, round(image.width * zoom)),
                              max(1, round(image.height * zoom))), Image.LANCZOS)
    return image


class _Pictures:
    """What a file's pictures say, each one read and given once."""

    def __init__(self, blocks, see, on_picture):
        self.see, self.on_picture = see, on_picture
        self.todo = {self._key(b) for b in blocks if isinstance(b, _Picture) and _large(b)}
        self.total, self.looked = len(self.todo), 0
        self.n_said, self.error = 0, None

    @staticmethod
    def _key(picture):
        return hashlib.md5(picture.blob).digest(), picture.crop

    def text(self, picture) -> str:
        """What a picture says, between MARK and END; '' for one that says nothing, was
        given before, or is too small. One that cannot be opened or read is passed over."""
        key = self._key(picture)
        if self.see is None or key not in self.todo or not _large(picture):
            return ''
        self.todo.remove(key)
        if self.on_picture is not None:
            self.on_picture(self.total - len(self.todo), self.total)
        try:
            image = _drawn(picture)
        except Exception:                       # a format nothing here opens
            return ''
        try:
            said = self.see(image).strip()
            self.looked += 1
        except Exception as e:
            self.error = self.error or e
            return ''
        self.n_said += bool(said)
        return f"{MARK}\n{said}\n{END}" if said else ''

    def left(self) -> bool:
        """Whether there is a picture and none could be looked at."""
        return bool(self.total) and (self.see is None
                                     or self.error is not None and not self.looked)


def _word(path) -> list:
    """[(None, blocks)] of a Word file: the body, then every header and footer that says
    something else than those before it, then the footnotes."""
    from docx import Document
    from lxml import etree
    doc = Document(path)
    out = _Part(doc.part).blocks(doc.element.body)
    said = set()
    for rel in doc.part.rels.values():
        what = rel.reltype.rpartition('/')[2]
        if rel.is_external or what not in ('header', 'footer', 'footnotes', 'endnotes'):
            continue
        root = etree.fromstring(rel.target_part.blob, etree.XMLParser(resolve_entities=False))
        blocks = _Part(rel.target_part).blocks(root)
        words = ' '.join(' '.join(b for b in blocks if isinstance(b, str)).split())
        if words not in said:
            said.add(words)
            out += blocks
    return [(None, out)]


def _slides(path) -> list:
    """[(slide number, blocks)] of a PowerPoint file: a slide's shapes from the back to
    the front, then its notes, then the pictures."""
    from pptx import Presentation
    out = []
    for no, slide in enumerate(Presentation(path).slides, 1):
        blocks = _Part(slide.part).blocks(slide.shapes._spTree)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            blocks += [notes.text.replace('\v', '\n')] if notes is not None else []
        out.append((no, sorted(blocks, key=lambda b: not isinstance(b, str))))
    return out


def read(path, see=None, on_picture=None) -> Reading:
    """Everything a .docx or .pptx says. see(image) gives the text of a PIL image, '' for
    one without any; None leaves the pictures out. on_picture(done, of) follows along and
    may raise to stop. Raises when the file cannot be opened."""
    is_word = path.lower().endswith('.docx')
    parts = _word(path) if is_word else _slides(path)
    pictures = _Pictures([b for _, blocks in parts for b in blocks], see, on_picture)
    pages, pictured = [], []
    for no, blocks in parts:
        had = pictures.n_said
        texts = [b if isinstance(b, str) else pictures.text(b) for b in blocks]
        texts = [t for t in texts if t.strip()]
        if texts:
            pages.append((no, '\n'.join(texts)))
        if pictures.n_said > had:
            pictured.append(no)
    left = pictures.left()
    return Reading('\n'.join(t for _, t in pages), None if is_word else pages,
                   0 if is_word else len(parts), [] if is_word else pictured, pictures.n_said, left,
                   f'{type(pictures.error).__name__}: {pictures.error}'
                   if left and pictures.error else '')
