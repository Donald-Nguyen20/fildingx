"""ui/claude_assistant/deck.py -- 📽 Create PPT: a slide deck researched in the document DB.

The user says what the deck is about and picks a template. The agent researches
the DB and answers with a JSON list of slides -- text, tables, crops of document
pages, DCS signals -- and the app builds the .pptx here with python-pptx. As in
Create File the agent never writes the file itself.

A template is an ordinary .pptx with PowerPoint's own layouts: Title Slide, Title
and Content, Title Only, Section Header. Everything about its look -- fonts,
colours, bullets, header and footer, the table style -- is in the file, so it is
edited in PowerPoint and a company's own template works the same way. This module
only decides what goes where, and does it as a person would: a wide drawing goes
over its text and a tall one beside it, a long table runs on to the next slide,
text keeps the template's size until it does not fit.

What a slide says has to stay editable: text sits in the template's own
placeholders, tables are tables, and the numbers on a drawing are shapes.

Qt-free. Logic drawings, which need Qt, come in ready made (build's `logic`).
"""
from __future__ import annotations

import copy
import datetime
import io
import os
import re
import shutil
import struct
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Optional

import paths
from ui.claude_assistant import form_fill

EXT = ".pptx"
# A deck is a dozen subjects, each looked up and most with a drawing found, cut
# and looked at again: more calls than a form (form_fill.MAX_TURNS).
MAX_TURNS = 250

SIZES = {"Short": 8, "Standard": 14, "Detailed": 22}      # slides, about


# ── The templates ────────────────────────────────────────────────────────────

@dataclass
class Template:
    path: str
    name: str
    note: str = ""
    preview: str = ""        # a picture of it, "" when there is none
    own: bool = False        # the user's, so it can be removed


# The ones the app ships, in the order shown: file stem -> (name, where it suits).
_SHIPPED = {
    "1_drawing_sheet": ("Drawing sheet", "Framed like an A3 sheet, with its title block"),
    "2_meeting": ("Meeting", "The plain blue-band slides of an EPC contractor"),
    "3_handbook": ("Handbook", "A printed course book: serif text, ruled tables"),
    "4_control_room": ("Control room", "The grey of a DCS display, for the operators' room"),
    "5_site_sign": ("Site sign", "Black on yellow, with the tag on every slide"),
}


def shipped_dir() -> str:
    """Where the app's own templates are: beside this module, or in the bundle."""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deck_templates")
    if os.path.isdir(here):
        return here
    return os.path.join(paths.bundle_dir() or paths.APP_DIR,
                        "ui", "claude_assistant", "deck_templates")


def own_dir() -> str:
    os.makedirs(paths.DECK_TEMPLATES_DIR, exist_ok=True)
    return paths.DECK_TEMPLATES_DIR


def list_templates() -> list[Template]:
    """The user's own first, then the shipped ones."""
    out = []
    folder = own_dir()
    for name in sorted(os.listdir(folder), key=str.lower):
        path = os.path.join(folder, name)
        if name.lower().endswith(EXT) and not name.startswith("~$"):
            out.append(Template(path, os.path.splitext(name)[0], "Your template",
                                _thumbnail(path), own=True))
    base = shipped_dir()
    for stem, (name, note) in _SHIPPED.items():
        path = os.path.join(base, stem + EXT)
        if os.path.isfile(path):
            picture = os.path.join(base, stem + ".png")
            out.append(Template(path, name, note,
                                picture if os.path.isfile(picture) else ""))
    return out


def _thumbnail(path: str) -> str:
    """The preview PowerPoint keeps inside a file saved with one, taken out to the
    scratch folder; "" for the many that have none."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            name = next((n for n in z.namelist()
                         if n.lower().startswith("docprops/thumbnail.")), "")
            if not name.lower().endswith((".jpeg", ".jpg", ".png")):
                return ""
            os.makedirs(paths.DATABRAIN_SCRATCH, exist_ok=True)
            stamp = int(os.path.getmtime(path))
            out = os.path.join(paths.DATABRAIN_SCRATCH,
                               f"deck_{os.path.splitext(os.path.basename(path))[0]}_{stamp}"
                               + os.path.splitext(name)[1])
            if not os.path.isfile(out):
                with open(out, "wb") as f:
                    f.write(z.read(name))
            from PIL import Image
            with Image.open(out) as img:         # an empty first slide shows nothing
                low, high = img.convert("L").getextrema()
            return out if high - low > 20 else ""
    except (OSError, zipfile.BadZipFile):
        return ""


def add_template(src: str) -> str:
    """Copy a .pptx into the user's templates, once it is known to open and to have
    the layouts a deck needs. Returns the copy's path; ValueError says why not."""
    from pptx import Presentation
    try:
        prs = Presentation(src)
    except Exception as exc:                            # noqa: BLE001 -- a bad file
        raise ValueError(f"PowerPoint file could not be read: {exc}") from exc
    _Layouts(prs)
    base, ext = os.path.splitext(os.path.basename(src))
    dest, n = os.path.join(own_dir(), base + ext), 2
    while os.path.exists(dest):
        dest, n = os.path.join(own_dir(), f"{base} ({n}){ext}"), n + 1
    shutil.copy2(src, dest)
    return dest


# ── What the agent is asked for ──────────────────────────────────────────────

_SCHEMA = """\
ANSWER FORMAT -- one ```json block:
{
  "filename": "TBFP_training",              // letters, digits, _ and -
  "lang": "vi",                             // the deck's language: "vi" or "en"
  "title": "Bơm cấp nước lò hơi truyền động tuabin",
  "subtitle": "Đào tạo vận hành, tổ máy 1 và 2",
  "label": "10LAC10AP010",                  // up to 14 characters: tag or short name, shown on every slide
  "cover": {"doc": 3365, "page": 3, "crop": [0.12, 0.08, 0.92, 0.62]},
  "slides": [
    {
      "title": "Mặt cắt bơm chính",
      "text": ["short line", ["line with points under it", ["point", "point"]]],
      "steps": ["first action", "second action"],
      "picture": {"doc": 3365, "page": 3, "crop": [0.12, 0.08, 0.92, 0.62],
                  "caption": "Bơm chính CHTD 6/6",
                  "marks": [{"at": [0.36, 0.2], "label": "Ống đẩy DN400"}]},
      "table": {"columns": ["Thông số", "BMCR", "TMCR"],
                "rows": [["Tốc độ, rpm", "6000", "5622"]]},
      "logic": "signal name or ref from logic_query",
      "say": "What the instructor tells the class, 2 to 4 sentences.",
      "sources": ["VP1-C-L2-M-LAC-00019 p. 3"]
    },
    {"section": "Vận hành", "text": "one line, or nothing"}
  ],
  "notes": ["what must be checked before the deck is used"]
}

A slide has a title and at most TWO of: text (or steps), one visual (picture or
logic), one table. Leave out the keys it does not need.
- "doc" is files.id. A picture the user attached is {"file": "<its path>", "page": 1}.
- "crop" is left, top, right, bottom as fractions of the page. "marks" are points
  of the part shown, as fractions of it: the app draws a numbered leader to each and
  lists the labels beside the drawing. With marks, leave "text" out.
- "turn": 90 or 270 in a picture turns the part clockwise after the cut, for a drawing
  whose print lies on its side. Marks are then points of the turned picture.
- **bold** inside a text or a table cell is the only markup.
- The app sets sizes and positions, and moves what does not fit to the next slide.
  About 6 lines of text, or 10 table rows by 5 columns, fill one."""

_WRITING = """\
HOW IT MUST READ
The deck is shown by a shift engineer to operators who know the plant. It has to
read as that engineer wrote it, not as a brochure and not as a machine:
- Titles name the thing, as on a drawing: "Hệ thống dầu bôi trơn", "Điều kiện khởi
  động", "Trị số bảo vệ". Under 45 characters. No slogans, no questions, no "X: Y".
- No filler slides or lines: no "Mục tiêu bài học" that only lists the titles, no
  "Tầm quan trọng của", no "Kết luận", no "Cảm ơn".
- Lines are short working notes with a number, a tag or a position in them, with no
  full stop at the end. Leave out praise and emphasis ("quan trọng", "then chốt",
  "tối ưu", "toàn diện"), and sentences built as "không chỉ... mà còn".
- No emoji, no arrows, no long dashes, no semicolons. Do not even things out: one
  slide may hold two lines and the next a full table, if that is what there is.
- "say" is written, not spelt out for reading aloud: "0.681 MPa", "140 °C", "100%",
  never "140 độ C" or "100 phần trăm". It adds
  what the slide does not show, the reason or what the operator sees, and does not
  read the slide again. A reason may come from general engineering knowledge; a
  statement about this machine needs a document.
- Logic is told in words, "FD fan A đang chạy", never as an expression with AND, OR or
  NOT. A value stands on one slide: a later one does not list it again.
- Units as in print: °C, m³/h, mm/s. A column of limits holds values. A tag is not a
  value, and a point with no value found is left out.
- Terms the plant uses in English stay in English after the first time: "ổ chặn
  (thrust bearing)", then "thrust bearing".
- Drawings and tables carry an equipment course. At most a third of the slides are
  text alone."""

_TRAINING = """\
WHAT AN EQUIPMENT COURSE COVERS
Pick from these what the documents support, in the order that suits the machine,
and spend the slides where the machine is difficult. Do not make a slide for a point
you found nothing about.
- Where it stands: the part of the P&ID with the machine and its main valves.
- Its main data, from the data sheet: a few rows operators use, with the units.
- How it is built: the section or outline drawing with five to eight main parts as
  "marks", not a list of text beside a drawing without them. The part list on the
  drawing, or its item numbers, say which part is which.
- What it needs to run: lube oil, seal, cooling, warm-up, power or steam supply.
- What is measured on it, with alarm and trip values from the set point lists.
- What trips it and what keeps it from starting, every condition of it, from the
  control logic when it is loaded. Draw the signal with most to teach, a trip or a
  start inhibit; one that only passes a command on is not worth a slide.
- Starting, watching and stopping it: the steps, with the value to wait for at each.
- Operating limits: minimum flow, critical speed, vibration, temperature rates.
- Faults seen or described in the documents, with what the operator sees first.
- Five or six questions to end with, as "steps", answers in "say"."""


def build_system_prompt(db_path: str, domain_md: str = "", dcs_folder: str = "") -> str:
    instr = f"""You prepare an EQUIPMENT TRAINING DECK for the operators of Van Phong 1 power
plant, from what you find in the plant's document DB.

Document DB: "{db_path}"
Query it ONLY with this command (read-only, SELECT only):
  {paths.db_query_cmd()} "{db_path}" "SQL"

THE MACHINE'S VALUES
Once you know the machine's KKS tag, run this first, for each main machine of the
course (allowed beside the DB query, read-only, about 5 seconds):
  {paths.tag_card_cmd()} "{db_path}" <tag>{f' "{dcs_folder}"' if dcs_folder else ""}
It prints what the app itself reads for the tag: rated values and what feeds it, the
trip, interlock and alarm points of the instruments on it, its data sheets with their
pages{", and the DCS conditions that stop it, keep it from starting or start it" if dcs_folder else ""}. Each value carries its source.
Take set points from here, not from a commissioning procedure: what a procedure
accepts in a test is not an alarm point.{""" Compare the trips of the two: a point
the lists call a trip and the DCS trip logic does not hold is shown as the list has it,
never as "every HH trips", and goes in "notes".""" if dcs_folder else ""}{""" A "ref" of dcs_logic goes in a slide's
"logic", and logic_query tree opens it.""" if dcs_folder else ""}

{_TRAINING}

{_WRITING}

PICTURES
The cover shows the machine itself, an outline, an elevation or a section, wider than
tall. Not a P&ID, and not the picture of a slide after it.
Every picture is a page of a document in the DB, or part of one. Choose it with the
page picture command (ORIGINAL PAGES below), which also takes the part to show and
the points to mark:
  {paths.page_image_cmd()} "{db_path}" <file id> <page> "x0,y0,x1,y1" "x,y;x,y"
1. Look at the whole page. 2. Cut to the part that matters: leave out the frame, the
title block, the part list and the revision table. 3. Run the command with your crop, and your marks
if any, and LOOK at the result: the crop must not cut a part off, and each number
must sit on the part its label names. Correct it and look again. A mark you are not
sure of is left out: a wrong label teaches a wrong thing. Three looks at a picture are
enough: after that keep the marks that are right and go on.
A slide is wide, so cut a part at least as wide as tall: a tall one comes out small.
When the print lies on its
side, add @90 or @270 to the crop ("0.1,0.1,0.5,0.6@90") and give that as "turn".
The limit of a few pictures under ORIGINAL PAGES is for answering a question: a deck
needs a drawing for most of its slides, so look at as many as that takes.
Take vendor drawings that show the machine: outline, section, P&ID, curve. Not a page
of text, and not a table, which you give as a table.

FACTS
Every number, tag and step comes from a document or from the control logic; when two
documents disagree, take the latest revision and say so in "notes". Never invent a
value, a step, a date or a presenter's name. "notes" name what to check, each with
its document or tag; no general advice. A set point that could not be found stays
out. Tell units 1 and 2 apart when their values differ.

Send commands that do not wait on each other together, in one turn: several queries,
several pictures.

Do not write scripts and do not create files: the app builds the deck from your JSON.

ANSWER
First two or three sentences in the language of the request: what the deck covers and
what you could not find. Then exactly ONE ```json block as the request describes."""
    return (domain_md.strip() + "\n\n" + instr) if domain_md else instr


def build_prompt(request: str, slides: int) -> str:
    return (f'Prepare the training deck for: "{request.strip()}"\n'
            f"About {slides} slides after the cover, in the language of the request.\n\n"
            f"{_SCHEMA}")


def build_retry_prompt(previous: str) -> str:
    """Ask, once, for the JSON an answer left out -- from that answer alone."""
    return ("The answer below did not end with a JSON block the app could read. "
            "Return ONLY that block now, built from what the answer found. Do no "
            f"new research.\n\n{_SCHEMA}\n\nTHE ANSWER:\n{previous[-60_000:]}")


def extract_spec(text: str) -> Optional[dict]:
    spec = form_fill.extract_spec(text, keys=("slides",))
    return spec if spec and isinstance(spec.get("slides"), list) else None


def logic_signals(spec: dict) -> list[str]:
    """The DCS signals the deck draws, for the caller to render."""
    out = []
    for s in spec.get("slides") or []:
        name = s.get("logic") if isinstance(s, dict) else None
        if isinstance(name, str) and name.strip() and name not in out:
            out.append(name)
    return out


# ── Measuring text ───────────────────────────────────────────────────────────
# PowerPoint fits text to its box only while someone types in it: a file written
# by a program shows whatever runs over the edge. So the text is measured here,
# with the fonts themselves.

@lru_cache(maxsize=1)
def _font_files() -> dict:
    """{font name in lower case: file} of the fonts Windows has."""
    out = {}
    try:
        import winreg
        folder = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                key = winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
            except OSError:
                continue
            with key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    name, file, _ = winreg.EnumValue(key, i)
                    file = file if os.path.isabs(str(file)) else os.path.join(folder, str(file))
                    for one in re.sub(r"\s*\(.*\)$", "", name).split(" & "):
                        out.setdefault(one.strip().lower(), file)
    except ImportError:
        pass
    return out


def _line_height(path: str) -> float:
    """The line spacing of a font file, in ems, as Windows lays text out: with the
    gap the font asks for between lines, which Pillow leaves out and which is a
    fifth of the line in Calibri."""
    with open(path, "rb") as f:
        head = f.read(16)
        if head[:4] == b"ttcf":                      # a collection: its first font
            start = struct.unpack(">I", head[12:16])[0]
            f.seek(start)
            head = f.read(12)
        else:
            f.seek(12)
        tables = {}
        for _ in range(struct.unpack(">H", head[4:6])[0]):
            tag, _sum, at, _len = struct.unpack(">4sIII", f.read(16))
            tables[tag] = at

        def read(tag: bytes, at: int, form: str) -> tuple:
            f.seek(tables[tag] + at)
            return struct.unpack(form, f.read(struct.calcsize(form)))

        em = read(b"head", 18, ">H")[0]
        up, down, gap = read(b"hhea", 4, ">hhh")
        return max(up - down + gap, sum(read(b"OS/2", 74, ">HH"))) / em


class _Face:
    """A font's widths, in points per point of size."""

    def __init__(self, name: str, bold: bool = False):
        from PIL import ImageFont
        files = _font_files()
        low = name.lower()
        path = (files.get(low + " bold") if bold else None) or files.get(low) \
            or files.get("arial")
        self._wide = 1.06 if bold and not files.get(low + " bold") else 1.0
        self._font = (ImageFont.truetype(path, 200) if path
                      else ImageFont.load_default(size=200))
        try:
            self.line = _line_height(path)
        except (OSError, TypeError, KeyError, struct.error):
            self.line = 1.22
        self._seen: dict[str, float] = {}

    def width(self, text: str) -> float:
        w = self._seen.get(text)
        if w is None:
            w = self._seen[text] = self._font.getlength(text) / 200 * self._wide
        return w

    def lines(self, text: str, size: float, room: float) -> int:
        """How many lines text takes at this size in `room` points."""
        count = 0
        for part in str(text).replace("\v", "\n").split("\n"):
            x, count = 0.0, count + 1
            for word in part.split(" "):
                w = self.width(word) * size
                if x and x + w > room:
                    count, x = count + 1, 0.0
                while w > room:          # longer than the line: broken inside
                    count, w = count + 1, w - room
                x += w + self.width(" ") * size
        return count


@lru_cache(maxsize=16)
def _face(name: str, bold: bool = False) -> _Face:
    return _Face(name, bold)


_BOLD = re.compile(r"\*\*(.+?)\*\*")


_UNITS = ((re.compile(r"\s?(?<![A-Za-z])deg\.?\s?C\b"), " \u00b0C"), (re.compile(r"\bm3\b"), "m\u00b3"),
          (re.compile(r"\bm2\b"), "m\u00b2"), (re.compile(r"(?<=\d)\s*\u00b0\s*C\b"), " \u00b0C"),
          # A value and its unit stay on one line.
          (re.compile(r"(?<=\d) (?=(?:\u00b0C|%|mm/s|mm|m\u00b3/h|m\u00b3|m|kW|MW|kV|V|A|Hz|rpm|s|min|h"
                      r"|MPa[ag]?|kPa[ag]?|bar|kg|t/h|t|dB)(?![\w/]))"), "\u00a0"),
          # A dash between two phrases is a comma in working notes; "5 - 10" stays.
          (re.compile(r"(?<=[^\W\d])\s+[\u2014\u2013]\s+(?=[^\W\d])"), ", "))


def _clean(value):
    """The answer's text as print has it: 37 \u00b0C and m\u00b3/h for "37 degC" and "m3/h"."""
    if isinstance(value, str):
        for pattern, as_print in _UNITS:
            value = pattern.sub(as_print, value)
        return value
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):         # a signal, a path or a crop is not text
        return {k: v if k in ("logic", "file", "doc", "crop", "at") else _clean(v)
                for k, v in value.items()}
    return value


def _plain(text) -> str:
    return _BOLD.sub(r"\1", "" if text is None else str(text)).strip()


def _runs(text) -> list[tuple[str, bool]]:
    """[(piece, is bold)] of a line with **bold** in it."""
    out, at = [], 0
    text = ("" if text is None else str(text)).strip()
    for m in _BOLD.finditer(text):
        out += [(text[at:m.start()], False), (m.group(1), True)]
        at = m.end()
    return [(t, b) for t, b in [*out, (text[at:], False)] if t] or [("", False)]


# ── The template's layouts ───────────────────────────────────────────────────

_EMU = 914400
_NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
       "p": "http://schemas.openxmlformats.org/presentationml/2006/main"}


@dataclass
class _Box:
    x: float
    y: float
    w: float
    h: float

    @classmethod
    def of(cls, shape) -> "_Box":
        return cls(*(v / _EMU for v in (shape.left, shape.top, shape.width, shape.height)))

    def put(self, shape) -> None:
        shape.left, shape.top, shape.width, shape.height = (
            int(round(v * _EMU)) for v in (self.x, self.y, self.w, self.h))


@dataclass
class _Level:
    size: float              # pt
    left: float              # pt from the box to the text
    before: float            # pt over the paragraph


class _Layouts:
    """The layouts of a template a deck uses, by what they are for, and the sizes
    its text is set in."""

    def __init__(self, prs):
        self.master = prs.slide_master
        by_type = {}
        for lay in (lay for m in prs.slide_masters for lay in m.slide_layouts):
            by_type.setdefault(lay._element.get("type") or "", lay)

        def first(test):
            return next((lay for m in prs.slide_masters for lay in m.slide_layouts
                         if test({p.placeholder_format.type for p in lay.placeholders})), None)

        from pptx.enum.shapes import PP_PLACEHOLDER as P
        titles, bodies = {P.TITLE, P.CENTER_TITLE}, {P.BODY, P.OBJECT}
        self.text = by_type.get("obj") or first(lambda t: t & titles and t & bodies)
        if self.text is None:
            raise ValueError("The template has no layout with a title and text "
                             "(Title and Content).")
        self.bare = (by_type.get("titleOnly")
                     or first(lambda t: t & titles and not t & bodies) or self.text)
        self.cover = by_type.get("title") or self.text
        self.section = by_type.get("secHead") or self.cover
        body = next(p for p in self.text.placeholders if p.placeholder_format.type in bodies)
        title = next(p for p in self.text.placeholders if p.placeholder_format.type in titles)
        self.room, self.title_box = _Box.of(body), _Box.of(title)
        self.room_pad, self.title_pad = self._insets(body), self._insets(title)
        fonts = self._theme_fonts()
        self.head_font, self.body_font = fonts
        self.levels = [self._level(body, k) for k in (1, 2, 3)]
        self.title_size, self.title_bold = self._title_style(title)
        self.table_style, self.table_look = self._table_style(prs)

    def _theme_fonts(self) -> tuple[str, str]:
        """(heading font, body font) of the theme. Also sets `free_font`, for text
        outside the placeholders: the theme's body font by its role, or by its name
        where the theme keeps another one for Vietnamese (Office's own do: Arial),
        which PowerPoint would take there and not in the placeholders."""
        names = ["Calibri", "Calibri"]
        self.free_font = "+mn-lt"
        for rel in self.master.part.rels.values():
            if rel.reltype.endswith("/theme"):
                from lxml import etree
                root = etree.fromstring(rel.target_part.blob)
                for i, kind in enumerate(("majorFont", "minorFont")):
                    el = root.find(f".//a:{kind}/a:latin", _NS)
                    if el is not None and el.get("typeface"):
                        names[i] = el.get("typeface")
                if root.find(".//a:minorFont/a:font[@script='Viet']", _NS) is not None:
                    self.free_font = names[1]
        return names[0], names[1]

    def _parent(self, placeholder, body: bool):
        """The master's placeholder this one takes its settings from."""
        kind = placeholder.placeholder_format.type
        return next((p for p in self.master.placeholders if p.placeholder_format.type == kind
                     or (body and "BODY" in str(p.placeholder_format.type))), None)

    def _insets(self, placeholder) -> tuple[float, float]:
        """Inches of margin inside its box: left and right, over and under."""
        out = {}
        for ph in (placeholder, self._parent(placeholder, "TITLE" not in
                                             str(placeholder.placeholder_format.type))):
            props = ph._element.find("p:txBody/a:bodyPr", _NS) if ph is not None else None
            for name in ("lIns", "rIns", "tIns", "bIns") if props is not None else ():
                if props.get(name) and name not in out:
                    out[name] = int(props.get(name)) / _EMU
        return (out.get("lIns", 0.1) + out.get("rIns", 0.1),
                out.get("tIns", 0.05) + out.get("bIns", 0.05))

    def _styles(self, placeholder, kind: str, level: int) -> list:
        """The lvlNpPr elements that style this level, the nearest first."""
        tag = f"a:lvl{level}pPr"
        found = [placeholder._element.find(f".//a:lstStyle/{tag}", _NS)]
        same = self._parent(placeholder, kind == "bodyStyle")
        if same is not None:
            found.append(same._element.find(f".//a:lstStyle/{tag}", _NS))
        found.append(self.master._element.find(f"p:txStyles/p:{kind}/{tag}", _NS))
        return [el for el in found if el is not None]

    def _level(self, body, k: int) -> _Level:
        size, left, before = None, None, None
        for el in self._styles(body, "bodyStyle", k):
            run = el.find("a:defRPr", _NS)
            if size is None and run is not None and run.get("sz"):
                size = int(run.get("sz")) / 100
            if left is None and el.get("marL"):
                left = int(el.get("marL")) / 12700
            if before is None:
                pts, pct = (el.find(f"a:spcBef/a:{t}", _NS) for t in ("spcPts", "spcPct"))
                if pts is not None:
                    before = int(pts.get("val")) / 100
                elif pct is not None:
                    before = int(pct.get("val").rstrip("%")) / 100_000 * (size or 18)
        return _Level(size or 18.0, left or 0.0, before if before is not None else 4.0)

    def _title_style(self, title) -> tuple[float, bool]:
        size, bold = None, None
        for el in self._styles(title, "titleStyle", 1):
            run = el.find("a:defRPr", _NS)
            if run is not None:
                size = size or (int(run.get("sz")) / 100 if run.get("sz") else None)
                bold = run.get("b") in ("1", "true") if bold is None and run.get("b") else bold
        return size or 28.0, bool(bold)

    @staticmethod
    def _table_style(prs) -> tuple:
        """(id, definition) of the table style the template sets as its default. The
        definition is None for PowerPoint's built-in ones, which it knows by id."""
        from lxml import etree
        for rel in prs.part.rels.values():
            if rel.reltype.endswith("/tableStyles"):
                root = etree.fromstring(rel.target_part.blob)
                gid = root.get("def") or ""
                for el in root.findall("a:tblStyle", _NS):
                    if el.get("styleId") == gid and not gid.upper().startswith("{5C22544A"):
                        return gid, el
                return gid, None
        return "", None


# ── Pictures ─────────────────────────────────────────────────────────────────

_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp")
_PRINT_DPI = 220             # of a picture as it stands on the slide
_MAX_DPI = 600               # of the page it is cut from
_MAX_PX = 4200
LOGIC_DPR = 3.0              # the scale the caller renders logic drawings at


class _Picture:
    """A part of a document page, or a picture file, that a slide shows."""

    def __init__(self, path: str, page: int = 1, crop=None, name: str = "",
                 widest: float = 0.0, turn=0):
        self.path, self.page, self.name = path, page, name
        self.widest = widest             # inches; 0 = as wide as there is room
        self.turn = form_fill._int(turn, 0) % 360       # clockwise, after the crop
        if self.turn not in (90, 180, 270):
            self.turn = 0
        self.box = self._crop(crop)
        self._trim()

    @staticmethod
    def _crop(crop) -> tuple:
        try:
            x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in crop)
        except (TypeError, ValueError):
            return 0.0, 0.0, 1.0, 1.0
        return (x0, y0, x1, y1) if x1 - x0 > 0.02 and y1 - y0 > 0.02 else (0.0, 0.0, 1.0, 1.0)

    def _render(self, box, px: int):
        """The part of the page in box, its long side px pixels at most."""
        from PIL import Image
        x0, y0, x1, y1 = box
        if self.path.lower().endswith(".pdf"):
            import fitz
            from core.hit_preview import FITZ_LOCK
            with FITZ_LOCK, fitz.open(self.path) as pdf:
                if not 1 <= self.page <= len(pdf):
                    raise ValueError(f"page {self.page} is outside the document "
                                     f"(1-{len(pdf)})")
                pg = pdf[self.page - 1]
                R = pg.rect                  # a clip is in the rotated, visible frame
                clip = fitz.Rect(R.x0 + x0 * R.width, R.y0 + y0 * R.height,
                                 R.x0 + x1 * R.width, R.y0 + y1 * R.height)
                zoom = min(px / max(clip.width, clip.height, 1), _MAX_DPI / 72)
                pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
                return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        with Image.open(self.path) as src:
            if getattr(src, "n_frames", 1) >= self.page > 1:
                src.seek(self.page - 1)
            from PIL import ImageOps
            img = ImageOps.exif_transpose(src)
            if "A" in img.getbands() or "transparency" in img.info:
                sheet = Image.new("RGBA", img.size, "white")
                img = Image.alpha_composite(sheet, img.convert("RGBA"))
            img = img.convert("RGB")
        w, h = img.size
        img = img.crop((int(x0 * w), int(y0 * h), max(int(x1 * w), int(x0 * w) + 1),
                        max(int(y1 * h), int(y0 * h) + 1)))
        if max(img.size) > px:
            img.thumbnail((px, px), Image.Resampling.LANCZOS)
        return img

    def _trim(self) -> None:
        """Take the white margin off, and learn the shape that leaves."""
        from PIL import Image, ImageChops
        self.asked = self.box
        img = self._render(self.box, 1000)
        w, h = img.size
        ink = ImageChops.difference(img, Image.new("RGB", img.size, "white")).convert("L")
        spot = ink.point(lambda v: 255 if v > 24 else 0).getbbox()
        if spot:
            pad = max(w, h) * 0.012
            l, t = max(0, spot[0] - pad), max(0, spot[1] - pad)
            r, b = min(w, spot[2] + pad), min(h, spot[3] + pad)
            x0, y0, x1, y1 = self.box
            self.box = (x0 + (x1 - x0) * l / w, y0 + (y1 - y0) * t / h,
                        x0 + (x1 - x0) * r / w, y0 + (y1 - y0) * b / h)
            w, h = r - l, b - t
        self.aspect = w / max(h, 1) if self.turn % 180 == 0 else h / max(w, 1)

    def at(self, x: float, y: float) -> tuple[float, float]:
        """A point given on the part asked for, on the part left after trimming.
        Both are of the picture as it is seen, turned."""
        turned = {90: lambda u, v: (1 - v, u), 180: lambda u, v: (1 - u, 1 - v),
                  270: lambda u, v: (v, 1 - u)}
        if self.turn:                       # back to how the page lies
            x, y = turned[360 - self.turn](x, y)
        out = []
        for v, a0, a1, b0, b1 in ((x, self.asked[0], self.asked[2], self.box[0], self.box[2]),
                                  (y, self.asked[1], self.asked[3], self.box[1], self.box[3])):
            out.append(min(1.0, max(0.0, (a0 + v * (a1 - a0) - b0) / (b1 - b0))))
        return turned[self.turn](*out) if self.turn else (out[0], out[1])

    def data(self, inches: float) -> io.BytesIO:
        """The picture for a place this long on the slide."""
        img = self._render(self.box, int(min(_MAX_PX, max(600, inches * _PRINT_DPI))))
        if self.turn:
            img = img.rotate(-self.turn, expand=True)
        # A drawing is black on white: kept as grey PNG it is sharp and small. An A1
        # sheet's hairlines come out pale at a slide's size, so they are inked over.
        from PIL import Image, ImageChops
        small = img.resize((64, 64))
        r, g, b = small.split()
        grey = max(ImageChops.difference(r, g).getextrema()[1],
                   ImageChops.difference(g, b).getextrema()[1]) < 12
        if grey:
            img = img.convert("L")
            if sum(img.histogram()[250:]) > 0.6 * img.width * img.height:
                img = img.point([int(255 * (v / 255) ** 2.2) for v in range(256)])
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
        if out.tell() > 2_500_000:           # a scan or a photo
            out = io.BytesIO()
            img.convert("RGB").save(out, "JPEG", quality=88)
        out.seek(0)
        return out


# ── Laying the slides out ────────────────────────────────────────────────────

_MIN_TEXT = 15.0             # pt: a line smaller than this is not read from the back
_CELL_SIZES = (18.0, 17.0, 16.0, 15.0, 14.0, 13.0, 12.0, 11.0)
_CELL_PAD = (0.09, 0.045)    # inches either side of a cell's text, and over it
_GAP = 0.35                  # inches between two things on a slide
_CAPTION = 12.0              # pt
_BALLOON = 0.33              # inches across
_LANG = {"vi": "vi-VN", "en": "en-US"}
_WORDS = {"vi": {"more": "tiếp", "page": "tr.", "source": "Nguồn"},
          "en": {"more": "cont.", "page": "p.", "source": "Sources"}}


@dataclass
class _Line:
    text: str
    level: int = 0
    number: int = 0          # its place in a numbered list, 0 for a bullet


def _lines(value, number: int = 0, level: int = 0) -> list[_Line]:
    """The lines of a slide's text: strings, and lists of them under a line."""
    if isinstance(value, dict):
        value = [value.get("text", ""), value.get("points") or value.get("sub") or []]
        value = [value]
    if isinstance(value, str):
        value = [v for v in value.split("\n") if v.strip()]
    out: list[_Line] = []
    for item in value or []:
        if isinstance(item, (list, tuple)):
            if len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], (list, tuple)):
                out.append(_Line(item[0], min(level, 2), number))
                out += _lines(item[1], 0, level + 1)
            else:
                out += _lines(item, number, level + 1)
        elif isinstance(item, dict):
            out += _lines(item, number, level)
        elif item is not None and str(item).strip():
            text = re.sub(r"^\s*[-•–]\s+", "", str(item)).strip()
            out.append(_Line(_note(text), min(level, 2), number))
    return out


def _note(text: str) -> str:
    """A line of one sentence without its full stop, as working notes are written."""
    return text[:-1] if re.fullmatch(r"[^.]*(?:\.\S[^.]*)*[^.]\.", text) else text


_TYPED_NO = re.compile(r"^\s*\d{1,2}[.)]\s+")


def _numbered(lines: list[_Line]) -> list[_Line]:
    """Lines typed with their numbers ("1. ...") as the numbered list they are."""
    top = [line for line in lines if line.level == 0]
    if len(top) > 1 and all(_TYPED_NO.match(line.text) for line in top):
        for line in top:
            line.text, line.number = _note(_TYPED_NO.sub("", line.text)), 1
    return lines


class _Deck:
    """One deck being built."""

    def __init__(self, spec: dict, template: str, db_path: str, logic: dict,
                 files: list, warn: Callable[[str], None]):
        from pptx import Presentation
        self.prs = Presentation(template)
        self._drop_slides()
        self.lay = _Layouts(self.prs)
        self.spec, self.db, self.logic, self.warn = spec, db_path, logic, warn
        self.files = {os.path.normcase(os.path.abspath(f)) for f in files}
        lang = str(spec.get("lang") or "vi").lower()[:2]
        self.lang = _LANG.get(lang, "en-US")
        self.words = _WORDS.get(lang, _WORDS["en"])
        self.title = _plain(spec.get("title")) or "Training"
        self.label = _plain(spec.get("label")) or self.title

    def _drop_slides(self) -> None:
        """A company template often comes with sample slides."""
        ids = self.prs.slides._sldIdLst
        for sld in list(ids):
            self.prs.part.drop_rel(sld.rId)
            ids.remove(sld)

    # ── parts of a slide ──

    def text_height(self, lines: list[_Line], room: float, scale: float) -> float:
        """Inches the lines take in a box `room` inches wide at this scale."""
        face = _face(self.lay.body_font)
        wide, high = self.lay.room_pad
        pt = 0.0
        for i, line in enumerate(lines):
            lv = self.lay.levels[line.level]
            size = lv.size * scale
            left = self._hang(lines, scale) * 72 if line.number else lv.left
            n = face.lines(_plain(line.text), size, (room - wide - 0.03) * 72 - left)
            pt += n * size * face.line + (lv.before if i else 0)
        return pt / 72 * 1.01 + high + 0.03

    def text_width(self, lines: list[_Line], scale: float) -> float:
        """Inches of the box in which no line has to wrap."""
        most = 0.0
        for line in lines:
            lv, face = self.lay.levels[line.level], _face(self.lay.body_font, "**" in line.text)
            left = self._hang(lines, scale) * 72 if line.number else lv.left
            most = max(most, left + face.width(_plain(line.text)) * lv.size * scale)
        return most / 72 * 1.03 + self.lay.room_pad[0] + 0.05

    def _hang(self, lines: list[_Line], scale: float) -> float:
        """Inches a number needs before its line: a bullet's indent runs "10." into it."""
        ems = 1.2 if max(line.number for line in lines) < 10 else 1.7
        return ems * self.lay.levels[0].size * scale / 72

    def text_scale(self, lines: list[_Line], box: _Box) -> float:
        """The largest scale the lines fit the box at; 0 when none is readable."""
        least = _MIN_TEXT / self.lay.levels[0].size
        scale = 1.0
        while scale >= min(least, 1.0) - 1e-6:
            if self.text_height(lines, box.w, scale) <= box.h:
                return scale
            scale -= 0.05
        return 0.0

    def split_text(self, lines: list[_Line], box: _Box) -> list[list[_Line]]:
        """The lines over as many slides as they need, a line never apart from the
        points under it when that can be helped."""
        if self.text_scale(lines, box):
            return [lines]
        groups: list[list[_Line]] = []
        for line in lines:
            if line.level and groups:
                groups[-1].append(line)
            else:
                groups.append([line])
        scale = max(_MIN_TEXT / self.lay.levels[0].size, 0.85)
        out: list[list[_Line]] = [[]]
        for g in groups:
            if out[-1] and self.text_height(out[-1] + g, box.w, scale) > box.h:
                out.append([])
            out[-1] = out[-1] + g
        if len(out) > 1 and len(out[-1]) == 1 and len(out[-2]) > 2:
            out[-1].insert(0, out[-2].pop())         # not one line alone on a slide
        return out

    def picture(self, spec) -> Optional[_Picture]:
        if not isinstance(spec, dict):
            return None
        page = form_fill._int(spec.get("page"), 1)
        try:
            if spec.get("file"):
                path = os.path.abspath(str(spec["file"]))
                if os.path.normcase(path) not in self.files:
                    raise ValueError("it is not one of the files attached")
                return _Picture(path, page, spec.get("crop"), os.path.basename(path),
                                turn=spec.get("turn"))
            from page_image import Failure, _resolve
            from core.build_files import fs_path
            try:
                _fid, name, path = _resolve(self.db, str(spec.get("doc") or ""))
            except Failure as exc:
                raise ValueError(str(exc)) from exc
            if not path.lower().endswith((".pdf", *_IMAGE_EXT)):
                raise ValueError("it is not a PDF or a picture")
            return _Picture(fs_path(path), page, spec.get("crop"), name, turn=spec.get("turn"))
        except Exception as exc:                        # noqa: BLE001 -- one picture less
            what = spec.get("caption") or spec.get("doc") or spec.get("file")
            self.warn(f"Picture left out ({what}, page {page}): {exc}")
            return None

    # ── tables ──

    def table_plan(self, columns: list, rows: list, room: float, size: float,
                   natural: bool = False):
        """(column widths, row heights, whether some word is broken) at this text size,
        in inches, the header's height first."""
        body, bold = _face(self.lay.body_font), _face(self.lay.body_font, True)
        n, pad = len(columns), 2 * _CELL_PAD[0] + 0.03
        least, want = [0.0] * n, [0.0] * n
        for r, row in enumerate([columns, *rows]):
            for c in range(n):
                text = _plain(row[c]) if c < len(row) else ""
                f = bold if r == 0 or "**" in str(row[c] if c < len(row) else "") else body
                words = [v for v in re.split(r"[ \t\n]+", text) if v] or [""]
                least[c] = max(least[c], max(f.width(w) for w in words) * size / 72 + pad)
                want[c] = max(want[c], max(f.width(p) for p in text.split("\n")) * size / 72 + pad)
        least = [min(v, room * 0.45) for v in least]
        broken = sum(least) > room
        if sum(want) <= room:
            # Room to spare: some of it, so the table neither huddles nor sprawls.
            spare = 0.0 if natural else min(room - sum(want), sum(want) * 0.35)
            widths = [v + spare * v / sum(want) for v in want]
        else:
            over = max(room - sum(least), 0.0)
            more = [w - m for w, m in zip(want, least)]
            # By the root of what each lacks: one long column does not take it all.
            root = [max(m, 0.0) ** 0.6 for m in more]
            widths = [m + over * r / (sum(root) or 1) for m, r in zip(least, root)]
            if sum(widths) > room:
                widths = [w * room / sum(widths) for w in widths]
        heights = []
        for r, row in enumerate([columns, *rows]):
            tall = 1
            for c in range(n):
                cell = row[c] if c < len(row) else ""
                f = bold if r == 0 or "**" in str(cell) else body
                tall = max(tall, f.lines(_plain(cell), size, (widths[c] - pad) * 72))
            heights.append(tall * size * body.line / 72 + 2 * _CELL_PAD[1] + 0.02)
        return widths, heights, broken

    @staticmethod
    def airy(heights: list, room: float) -> list:
        """The rows of a short table a little taller, when the slide has the room."""
        more = min(1.35, room * 0.65 / sum(heights))
        return [h * more for h in heights] if more > 1 else heights

    def table_parts(self, columns, rows, box: _Box, natural: bool = False):
        """[(rows, widths, heights, size)] -- the table at the largest size it fits
        the box in, or over several slides at a middling one."""
        size, widths, heights = 13.0, [], []
        for size in _CELL_SIZES:
            widths, heights, broken = self.table_plan(columns, rows, box.w, size, natural)
            if broken and size > _CELL_SIZES[-1]:
                continue
            if sum(heights) <= box.h:
                return [(rows, widths, self.airy(heights, box.h), size)]
            if size <= 13.0 and sum(heights) > box.h * 1.25:
                break
        slides = max(2, -int(-(sum(heights[1:])) // max(box.h - heights[0], 0.5)))
        share = sum(heights[1:]) / slides           # even parts, not a full one and a stub
        parts, at, high = [], 0, 0.0
        for i, h in enumerate(heights[1:]):
            full = heights[0] + high + h > box.h
            if i > at and (full or (high >= share - h / 2 and len(parts) < slides - 1)):
                parts.append((rows[at:i], widths, [heights[0], *heights[1 + at:1 + i]], size))
                at, high = i, 0.0
            high += h
        parts.append((rows[at:], widths, [heights[0], *heights[1 + at:]], size))
        return parts

    # ── writing shapes ──

    def _write(self, p, text, size: Optional[float] = None, bold: Optional[bool] = None) -> None:
        from pptx.util import Pt
        for piece, strong in _runs(text):
            run = p.add_run()
            run.text = piece
            if size:                        # text outside the template's placeholders
                run.font.size, run.font.name = Pt(size), self.lay.free_font
            if strong or bold:
                run.font.bold = True

    def put_text(self, slide, lines: list[_Line], box: _Box, scale: float) -> None:
        shape = next(p for p in slide.placeholders if p.placeholder_format.idx ==
                     self._body_idx(slide))
        if box != self.lay.room:
            box.put(shape)
        frame = shape.text_frame
        first = next((line.number for line in lines if line.number), 1)
        for i, line in enumerate(lines):
            p = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            p.level = line.level
            self._write(p, line.text)
            if line.number:
                ppr = p._p.get_or_add_pPr()
                num = ppr.makeelement(f"{{{_NS['a']}}}buAutoNum", {"type": "arabicPeriod"})
                if first > 1:            # steps carried over from the slide before
                    num.set("startAt", str(first))
                font = ppr.makeelement(f"{{{_NS['a']}}}buFont", {"typeface": "+mj-lt"})
                size = ppr.makeelement(f"{{{_NS['a']}}}buSzPct", {"val": "100000"})
                hang = int(self._hang(lines, scale) * _EMU)
                ppr.set("marL", str(hang))
                ppr.set("indent", str(-hang))
                for el in (size, font, num):
                    ppr.append(el)
        if scale < 0.999:
            body = frame._txBody.find("a:bodyPr", _NS)
            for el in list(body):
                body.remove(el)
            # The way PowerPoint shrinks text itself, so it goes on doing so when
            # someone edits the slide.
            body.append(body.makeelement(f"{{{_NS['a']}}}normAutofit",
                                         {"fontScale": str(int(scale * 100_000))}))

    @staticmethod
    def _body_idx(slide) -> int:
        from pptx.enum.shapes import PP_PLACEHOLDER as P
        return next(p.placeholder_format.idx for p in slide.placeholders
                    if p.placeholder_format.type in (P.BODY, P.OBJECT, P.SUBTITLE))

    def put_table(self, slide, columns, part, box: _Box) -> _Box:
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
        from pptx.util import Inches, Pt
        rows, widths, heights, size = part
        frame = slide.shapes.add_table(len(rows) + 1, len(columns), Inches(box.x), Inches(box.y),
                                       Inches(sum(widths)), Inches(sum(heights)))
        table = frame.table
        pr = table._tbl.tblPr
        for k in list(pr.attrib):
            del pr.attrib[k]
        pr.set("firstRow", "1")
        style = pr.find("a:tableStyleId", _NS)
        if style is not None and self.lay.table_style:
            style.text = self.lay.table_style
        for c, w in enumerate(widths):
            table.columns[c].width = Inches(w)
        # A column of values is centred under its heading; words start at the left.
        short = [all(len(_plain(r[c]) if c < len(r) else "") <= 16 for r in rows)
                 and any(re.search(r"\d", _plain(r[c]) if c < len(r) else "") for r in rows)
                 for c in range(len(columns))]
        for r, row in enumerate([columns, *rows]):
            table.rows[r].height = Inches(heights[r])
            for c in range(len(columns)):
                cell = table.cell(r, c)
                cell.margin_left = cell.margin_right = Inches(_CELL_PAD[0])
                cell.margin_top = cell.margin_bottom = Inches(_CELL_PAD[1])
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                for i, text in enumerate(str(row[c] if c < len(row) and row[c] is not None
                                             else "").split("\n")):
                    p = cell.text_frame.paragraphs[0] if i == 0 \
                        else cell.text_frame.add_paragraph()
                    self._write(p, text, size)
                    if short[c] and c:
                        p.alignment = PP_ALIGN.CENTER
                    if not text:
                        p.font.size = Pt(size)
                self._dress(cell, r, c, len(rows) + 1, len(columns))
        return _Box(box.x, box.y, sum(widths), sum(heights))

    def _dress(self, cell, r: int, c: int, rows: int, columns: int) -> None:
        """Write the template's table style into the cell itself. PowerPoint reads a
        style of the file's own by name and then draws a plain grid, and other
        programs do not read one at all."""
        look = self.lay.table_look
        if look is None:
            return
        whole, head = look.find("a:wholeTbl", _NS), look.find("a:firstRow", _NS)

        def line(name: str, of=whole):
            return of.find(f"a:tcStyle/a:tcBdr/a:{name}/a:ln", _NS) if of is not None else None

        under = line("bottom", head)
        sides = {"lnL": line("left" if c == 0 else "insideV"),
                 "lnR": line("right" if c == columns - 1 else "insideV"),
                 "lnT": line("top") if r == 0 else
                 under if r == 1 and under is not None else line("insideH"),
                 "lnB": under if r == 0 and under is not None else
                 line("bottom" if r == rows - 1 else "insideH")}
        props = cell._tc.get_or_add_tcPr()
        for tag, ln in sides.items():
            el = props.makeelement(f"{{{_NS['a']}}}{tag}", dict(ln.attrib) if ln is not None else {})
            for child in ln if ln is not None else ():
                el.append(copy.deepcopy(child))
            props.append(el)
        fill = head.find("a:tcStyle/a:fill", _NS) if r == 0 and head is not None else None
        if fill is None and whole is not None:
            fill = whole.find("a:tcStyle/a:fill", _NS)
        for child in fill if fill is not None else ():
            props.append(copy.deepcopy(child))
        text = head.find("a:tcTxStyle", _NS) if r == 0 and head is not None else None
        if text is None:
            return
        colour = next((e for e in text if e.tag.endswith(("schemeClr", "srgbClr"))), None)
        for p in cell.text_frame.paragraphs:
            for run in p.runs:
                run.font.bold = True if text.get("b") == "on" else run.font.bold
                if colour is not None:
                    solid = run._r.get_or_add_rPr().makeelement(f"{{{_NS['a']}}}solidFill", {})
                    solid.append(copy.deepcopy(colour))
                    run._r.rPr.insert(0, solid)

    def put_picture(self, slide, pic: _Picture, box: _Box, caption: str = "",
                    marks: Optional[list] = None) -> _Box:
        """The picture as large as the box lets it be, its caption under it."""
        from pptx.util import Inches
        foot = 0.32 if caption else 0.0
        edge = _BALLOON + 0.12 if marks else 0.0     # over and under it, for the numbers
        w = self._shown_width(pic, box, foot, edge)
        h = w / pic.aspect
        x = box.x + (box.w - w) / 2
        y = box.y + edge + max(0.0, min(0.35, (box.h - foot - 2 * edge - h) / 2))
        shape = slide.shapes.add_picture(pic.data(max(w, h)), Inches(x), Inches(y),
                                         Inches(w), Inches(h))
        shape._element.nvPicPr.cNvPr.set("descr", caption or pic.name)
        if marks:
            self._balloons(slide, _Box(x, y, w, h), marks)
        if caption:
            width = min(box.w, max(w, 5.0))
            self.put_caption(slide, caption, _Box(max(box.x, x + (w - width) / 2),
                                                  y + h + edge + 0.05, width, foot))
        return _Box(x, y - edge, w, h + 2 * edge + foot)

    @staticmethod
    def _shown_width(pic: _Picture, box: _Box, foot: float, edge: float) -> float:
        return min(box.w, (box.h - foot - 2 * edge) * pic.aspect, pic.widest or box.w)

    def put_caption(self, slide, text: str, box: _Box) -> None:
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Inches, Pt
        shape = slide.shapes.add_textbox(Inches(box.x), Inches(box.y), Inches(box.w),
                                         Inches(box.h))
        frame = shape.text_frame
        frame.word_wrap = True
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        size = _CAPTION
        while size > 9 and _face(self.lay.body_font).lines(text, size, box.w * 72) > 1:
            size -= 0.5
        p = frame.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        self._write(p, text, size)
        p.font.size = Pt(size)

    def _balloons(self, slide, at: _Box, marks: list) -> None:
        """A numbered leader to each marked point, from over the picture or from
        under it -- whichever the point is nearer -- and spread so that the
        numbers stand clear of each other, as part numbers do on a drawing."""
        from pptx.enum.dml import MSO_THEME_COLOR
        from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
        from pptx.util import Inches, Pt
        d = _BALLOON
        for top in (True, False):
            row = sorted((m for m in marks if (m[2] < 0.5) == top), key=lambda m: m[1])
            step, xs = d * 1.25, []
            for _n, fx, _fy in row:
                x = at.x + fx * at.w
                xs.append(max(x, xs[-1] + step) if xs else x)
            over = (xs[-1] - (at.x + at.w)) if xs else 0
            for i in range(len(xs) - 1, -1, -1):     # pushed past the edge: back again
                limit = xs[i + 1] - step if i + 1 < len(xs) else at.x + at.w
                if over > 0:
                    xs[i] = min(xs[i], limit)
            y = at.y - 0.06 - d / 2 if top else at.y + at.h + 0.06 + d / 2
            for (n, fx, fy), x in zip(row, xs):
                px, py = at.x + fx * at.w, at.y + fy * at.h
                line = slide.shapes.add_connector(
                    MSO_CONNECTOR.STRAIGHT, Inches(x), Inches(y + (d / 2 if top else -d / 2)),
                    Inches(px), Inches(py))
                line.line.color.theme_color = MSO_THEME_COLOR.ACCENT_1
                line.line.width = Pt(1.25)
                end = line.line._get_or_add_ln()
                end.append(end.makeelement(f"{{{_NS['a']}}}tailEnd",
                                           {"type": "oval", "w": "sm", "len": "sm"}))
                ball = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x - d / 2),
                                              Inches(y - d / 2), Inches(d), Inches(d))
                style = ball._element.find("p:style", _NS)
                if style is not None:                # its shadow and its blue
                    ball._element.remove(style)
                ball.fill.solid()
                ball.fill.fore_color.theme_color = MSO_THEME_COLOR.BACKGROUND_1
                ball.line.color.theme_color = MSO_THEME_COLOR.ACCENT_1
                ball.line.width = Pt(1.25)
                frame = ball.text_frame
                frame.margin_left = frame.margin_right = 0
                frame.margin_top = frame.margin_bottom = 0
                frame.word_wrap = False
                frame.vertical_anchor = MSO_ANCHOR.MIDDLE
                p = frame.paragraphs[0]
                p.alignment = PP_ALIGN.CENTER
                run = p.add_run()
                run.text = str(n)
                run.font.size, run.font.bold = Pt(12), True
                run.font.color.theme_color = MSO_THEME_COLOR.ACCENT_1

    # ── whole slides ──

    def new_slide(self, layout, title: str):
        slide = self.prs.slides.add_slide(layout)
        if slide.shapes.title is not None:
            slide.shapes.title.text_frame.text = title
            self._fit_title(slide.shapes.title, title)
        self._footers(slide, layout)
        return slide

    def _fit_title(self, shape, title: str) -> None:
        from pptx.util import Pt
        box, size = _Box.of(shape), self.lay.title_size
        face = _face(self.lay.head_font, self.lay.title_bold)
        start = size
        wide, high = self.lay.title_pad
        while size > 18 and (face.lines(title, size, (box.w - wide - 0.03) * 72) * size
                             * face.line * 0.95 / 72 > box.h - high):
            size -= 1
        if size < start:
            for run in shape.text_frame.paragraphs[0].runs:
                run.font.size = Pt(size)

    def _footers(self, slide, layout) -> None:
        """The slide number, footer and date: python-pptx leaves them on the layout,
        where they are only a promise of one."""
        from pptx.enum.shapes import PP_PLACEHOLDER as P
        for ph in layout.placeholders:
            kind = ph.placeholder_format.type
            if kind not in (P.SLIDE_NUMBER, P.FOOTER, P.DATE):
                continue
            el = copy.deepcopy(ph._element)
            props = el.find("p:spPr", _NS)
            for child in list(props):                # its place is the layout's
                props.remove(child)
            styles = el.find("p:txBody/a:lstStyle", _NS)
            for child in list(styles) if styles is not None else ():
                styles.remove(child)
            slide.shapes._spTree.append(el)
            shape = slide.shapes[-1]
            el.nvSpPr.cNvPr.set("id", str(max(s.shape_id for s in slide.shapes) + 1))
            if kind == P.SLIDE_NUMBER:
                for t in el.findall(".//a:fld/a:t", _NS):
                    t.text = str(len(self.prs.slides))
            elif kind == P.FOOTER:
                shape.text_frame.text = self.label
                self._fit_label(shape, layout)
            else:
                shape.text_frame.text = datetime.date.today().strftime("%d.%m.%Y")

    def _fit_label(self, shape, layout) -> None:
        """A short place for the footer -- the tag on a sign -- takes smaller print
        rather than two lines."""
        from pptx.enum.shapes import PP_PLACEHOLDER as P
        from pptx.util import Pt
        box = _Box.of(shape)
        size = 12.0
        for ph in (*layout.placeholders, *self.lay.master.placeholders):
            if ph.placeholder_format.type == P.FOOTER:
                run = ph._element.find(".//a:lstStyle/a:lvl1pPr/a:defRPr", _NS)
                if run is not None and run.get("sz"):
                    size = int(run.get("sz")) / 100
                    break
        face, start = _face(self.lay.body_font, True), size
        while size > 8 and face.width(self.label) * size / 72 > box.w - 0.1:
            size -= 0.5
        if size < start:
            for run in shape.text_frame.paragraphs[0].runs:
                run.font.size = Pt(size)

    def cover(self) -> None:
        from pptx.enum.shapes import PP_PLACEHOLDER as P
        slide = self.prs.slides.add_slide(self.lay.cover)
        pic = self.picture(self.spec.get("cover")) if self.spec.get("cover") else None
        for shape in list(slide.placeholders):
            kind = shape.placeholder_format.type
            if kind in (P.TITLE, P.CENTER_TITLE):
                shape.text_frame.text = self.title
                self._fit_cover_title(shape)
            elif kind == P.SUBTITLE:
                shape.text_frame.text = _plain(self.spec.get("subtitle"))
            elif kind == P.PICTURE:
                if pic is None:
                    shape._element.getparent().remove(shape._element)
                    continue
                box = _Box.of(shape)
                w = min(box.w, box.h * pic.aspect)
                h = w / pic.aspect
                done = shape.insert_picture(pic.data(max(w, h)))
                done.crop_left = done.crop_right = done.crop_top = done.crop_bottom = 0
                _Box(box.x + (box.w - w) / 2, box.y + (box.h - h) / 2, w, h).put(done)
                props = done._element.spPr
                if props.find("a:prstGeom", _NS) is None:    # without one it is not drawn
                    shape_of = props.makeelement(f"{{{_NS['a']}}}prstGeom", {"prst": "rect"})
                    shape_of.append(shape_of.makeelement(f"{{{_NS['a']}}}avLst", {}))
                    props.find("a:xfrm", _NS).addnext(shape_of)
                done._element.nvPicPr.cNvPr.set("descr", pic.name)
        # The presenter and the date are left as the prompts they are: PowerPoint
        # shows them while editing and not in the show.

    def _fit_cover_title(self, shape) -> None:
        from pptx.util import Pt
        size = self.lay.title_size
        for ph in shape.part.slide_layout.placeholders:
            if ph.placeholder_format.idx == shape.placeholder_format.idx:
                el = ph._element.find(".//a:lstStyle/a:lvl1pPr/a:defRPr", _NS)
                if el is not None and el.get("sz"):
                    size = int(el.get("sz")) / 100
        box, face, start = _Box.of(shape), _face(self.lay.head_font, True), size

        def lines(at: float) -> int:
            return face.lines(self.title, at, (box.w - 0.1) * 72)

        while size > 22 and lines(size) * size * face.line / 72 > box.h:
            size -= 1
        # A last word alone on a line: a little smaller takes it back.
        less = next((v for v in range(int(size), int(size * 0.84), -1)
                     if lines(v) < lines(size)), None)
        size = less or size
        if size < start:
            for r in shape.text_frame.paragraphs[0].runs:
                r.font.size = Pt(size)

    def section(self, item: dict) -> None:
        slide = self.new_slide(self.lay.section, _plain(item.get("section")))
        text = _plain(item.get("text") if isinstance(item.get("text"), str) else "")
        try:
            idx = self._body_idx(slide)
        except StopIteration:
            return
        shape = next(p for p in slide.placeholders if p.placeholder_format.idx == idx)
        if text:
            shape.text_frame.text = text
        else:
            shape._element.getparent().remove(shape._element)

    def content(self, item: dict) -> None:
        """One slide of the answer, or the few it takes."""
        first = len(self.prs.slides)
        title = _plain(item.get("title")) or self.title
        lines = _numbered(_lines(item.get("steps"), number=1) or _lines(item.get("text")))
        if item.get("steps") and item.get("text"):
            lines += _lines(item.get("text"))
        visual, caption, marks = self._visual(item)
        if marks:
            lines = [_Line(label, 0, 1) for *_xy, label in marks] + lines
        count = 0
        for line in lines:
            if line.number:
                count += 1
                line.number = count
        table = self._table(item.get("table"))
        spots = [(n, *visual.at(x, y)) for n, (x, y, _l) in enumerate(marks, 1)] if marks else []

        if table and visual:
            self._table_and_visual(title, table, visual, caption, spots, lines)
        elif table:
            self._table_slides(title, table, lines)
        elif visual:
            self._visual_slide(title, visual, caption, spots, lines)
        elif lines:
            self._text_slides(title, lines)
        else:
            self.warn(f'Slide "{title}" had nothing on it and was left out')
            return
        self._notes(item, first)

    def _visual(self, item: dict):
        """(picture, caption, [(x, y, label)]) of a slide, or (None, "", [])."""
        name = item.get("logic")
        if isinstance(name, str) and name.strip():
            path = self.logic.get(name)
            if path:
                pic = _Picture(path, 1, None, name)
                pic.widest = self.logic_width(path)
                return pic, "", []
            self.warn(f'Logic drawing left out: "{name}" could not be drawn')
        spec = item.get("picture")
        pic = self.picture(spec)
        if pic is None:
            return None, "", []
        caption = _plain(spec.get("caption"))
        ref = self._reference(pic)
        if ref:                 # the answer's own short form of it: "(HFE-30008 p.7)"
            tail = "-".join(ref.split(",")[0].split("-")[-2:])
            caption = re.sub(r"\s*\([^()]*%s[^()]*\)" % re.escape(tail), "", caption).strip()
        if ref and ref.split(",")[0] not in caption:
            caption = f"{caption} ({ref})" if caption else ref
        marks = []
        for m in spec.get("marks") or []:
            try:
                x, y = (float(v) for v in m["at"])
                label = _plain(m["label"])
            except (KeyError, TypeError, ValueError):
                continue
            if label and 0 <= x <= 1 and 0 <= y <= 1:
                marks.append((x, y, label))
        return pic, caption, marks

    @staticmethod
    def logic_width(path: str) -> float:
        """How wide a logic drawing may be: its signal names no larger than the
        slide's own text, however few of them there are."""
        from PIL import Image
        with Image.open(path) as img:
            return img.width / LOGIC_DPR / 96 * 1.35

    def _reference(self, pic: _Picture) -> str:
        """The drawing number and page a picture is of, as engineers cite them."""
        from core import doc_naming
        found = doc_naming.parse(pic.name)
        return f"{found.doc_id}, {self.words['page']} {pic.page}" if found else ""

    def _table(self, spec):
        if not isinstance(spec, dict):
            return None
        rows = [r if isinstance(r, list) else [r] for r in spec.get("rows") or []]
        columns = list(spec.get("columns") or [])
        width = max([len(columns), *(len(r) for r in rows)], default=0)
        if not rows or not width:
            return None
        return (columns + [""] * (width - len(columns)),
                [r + [""] * (width - len(r)) for r in rows])

    # The four kinds of slide. Each puts what does not fit on slides of its own.

    def _text_slides(self, title: str, lines: list[_Line]) -> None:
        parts = self.split_text(lines, self.lay.room)
        for i, part in enumerate(parts):
            slide = self.new_slide(self.lay.text, self._more(title, i))
            self.put_text(slide, part, self.lay.room,
                          self.text_scale(part, self.lay.room) or 0.75)

    def _more(self, title: str, i: int) -> str:
        return title if not i else f"{title} ({self.words['more']})"

    def _visual_slide(self, title, pic, caption, spots, lines) -> None:
        room = self.lay.room
        if not lines:
            slide = self.new_slide(self.lay.bare, title)
            self.put_picture(slide, pic, room, caption, spots)
            return
        best = None
        foot = 0.32 if caption else 0.0
        edge = _BALLOON + 0.12 if spots else 0.0

        def area(box: _Box) -> float:
            w = self._shown_width(pic, box, foot, edge)
            return w * w / pic.aspect

        for share in (0.70, 0.66, 0.62, 0.58, 0.54, 0.50, 0.46, 0.42, 0.38):   # beside
            pw = (room.w - _GAP) * share
            text = _Box(room.x, room.y, room.w - _GAP - pw, room.h)
            scale = self.text_scale(lines, text)
            shown = _Box(room.x + room.w - pw, room.y, pw, room.h)
            if scale:
                score = area(shown) * scale ** 1.5
                if best is None or score > best[0]:
                    best = (score, shown, text, scale)
        if pic.aspect > 1.9:                                                    # over
            for scale in (1.0, 0.95, 0.9, 0.85, 0.8):
                if scale * self.lay.levels[0].size < _MIN_TEXT:
                    break
                th = self.text_height(lines, room.w, scale)
                ph = room.h - th - 0.2
                if ph < 1.8:
                    continue
                # A picture that ends sooner has its text right under it.
                need = (self._shown_width(pic, _Box(0, 0, room.w, ph), foot, edge)
                        / pic.aspect + foot + 2 * edge + 0.1)
                ph = min(ph, need)
                shown = _Box(room.x, room.y, room.w, ph)
                text = _Box(room.x, room.y + ph + 0.2, room.w, th)
                score = area(shown) * scale ** 1.5
                if best is None or score > best[0]:
                    best = (score, shown, text, scale)
        if best is None:                             # too much text for one slide
            slide = self.new_slide(self.lay.bare, title)
            self.put_picture(slide, pic, room, caption, spots)
            parts = self.split_text(lines, room)
            for part in parts:
                slide = self.new_slide(self.lay.text, self._more(title, 1))
                self.put_text(slide, part, room, self.text_scale(part, room) or 0.75)
            return
        _score, shown, text, scale = best
        slide = self.new_slide(self.lay.text, title)
        # A picture that turns out narrower than its half gives the rest to the text.
        if text.y == shown.y:
            w = self._shown_width(pic, shown, foot, edge)
            if shown.w - w > 0.4:
                text = _Box(text.x, text.y, room.w - _GAP - w, text.h)
                shown = _Box(room.x + room.w - w, shown.y, w, shown.h)
                scale = self.text_scale(lines, text) or scale
            # Short lines, a list of part names: the picture has all the rest, and
            # stands in the middle of it rather than at the far edge.
            need = self.text_width(lines, scale)
            if need < text.w:
                x = room.x + need + _GAP
                text = _Box(text.x, text.y, need, text.h)
                shown = _Box(x, shown.y, room.x + room.w - x, shown.h)
        self.put_text(slide, lines, text, scale)
        self.put_picture(slide, pic, shown, caption, spots)

    def _table_slides(self, title, table, lines) -> None:
        columns, rows = table
        room = self.lay.room
        if lines:
            # A remark goes under the table, a list beside it when there is room.
            ways = [(self._text_beside, 0.52), (self._text_under, 1.0),
                    (self._text_beside, 0.66), (self._text_under, 0.8)]
            if self.text_height(lines, room.w, 1.0) < 0.95:
                ways = ways[1:]
            if any(way(title, columns, rows, lines, how) for way, how in ways):
                return
        parts = self.table_parts(columns, rows, room)
        for i, part in enumerate(parts):
            slide = self.new_slide(self.lay.bare, self._more(title, i))
            self.put_table(slide, columns, part, room)
        if lines:
            self._text_slides(self._more(title, 1), lines)

    def _text_beside(self, title, columns, rows, lines, share: float) -> bool:
        """The text right of a table no wider than this share of the slide."""
        room, found = self.lay.room, None
        for size in _CELL_SIZES:                    # its columns as wide as their words
            widths, heights, _broken = self.table_plan(columns, rows, room.w, size,
                                                       natural=True)
            if sum(widths) <= room.w * share and sum(heights) <= room.h:
                found = (rows, widths, self.airy(heights, room.h), size)
                break
        if share > 0.6 and (found is None or found[3] < 14.0):   # or words over two lines
            part = self.table_parts(columns, rows, _Box(room.x, room.y, room.w * 0.56, room.h))
            if len(part) == 1 and (found is None or part[0][3] > found[3]):
                found = part[0]
        if found is None:
            return False
        w = sum(found[1])
        text = _Box(room.x + w + _GAP, room.y, room.w - w - _GAP, room.h)
        scale = self.text_scale(lines, text)
        if not scale:
            return False
        slide = self.new_slide(self.lay.text, title)
        self.put_text(slide, lines, text, scale)
        self.put_table(slide, columns, found, room)
        return True

    def _text_under(self, title, columns, rows, lines, least: float) -> bool:
        """The text under the table, no smaller than this scale."""
        room = self.lay.room
        for scale in (1.0, 0.9, 0.8):
            if scale < least or scale * self.lay.levels[0].size < _MIN_TEXT:
                break
            th = self.text_height(lines, room.w, scale)
            if th > room.h * 0.6:
                continue
            parts = self.table_parts(columns, rows,
                                     _Box(room.x, room.y, room.w, room.h - th - 0.3))
            if len(parts) == 1:
                slide = self.new_slide(self.lay.text, title)
                at = room.y + sum(parts[0][2]) + 0.3
                self.put_text(slide, lines, _Box(room.x, at, room.w, th), scale)
                self.put_table(slide, columns, parts[0], room)
                return True
        return False

    def _table_and_visual(self, title, table, pic, caption, spots, lines) -> None:
        columns, rows = table
        room = self.lay.room
        best = None
        for share in (0.34, 0.40, 0.46, 0.52, 0.58) if not lines else ():
            left = _Box(room.x, room.y, room.w * share, room.h)
            parts = self.table_parts(columns, rows, left)
            if len(parts) > 1 or parts[0][3] < 12.0:
                continue
            w = room.w - sum(parts[0][1]) - _GAP
            score = min(w, room.h * pic.aspect) * parts[0][3]
            if best is None or score > best[0]:
                best = (score, parts[0], w)
        if best is None:
            self._visual_slide(title, pic, caption, spots, lines)
            self._table_slides(self._more(title, 1), table, [])
            return
        _score, part, w = best
        slide = self.new_slide(self.lay.bare, title)
        self.put_table(slide, columns, part, room)
        self.put_picture(slide, pic, _Box(room.x + room.w - w, room.y, w, room.h),
                         caption, spots)

    def _notes(self, item: dict, first: int) -> None:
        """What to say, and where the slide came from, under the first of its slides."""
        say = str(item.get("say") or "").strip()
        src = item.get("sources") or []
        src = [src] if isinstance(src, str) else [str(s) for s in src if str(s).strip()]
        text = "\n\n".join(t for t in (say, f"{self.words['source']}: " + "; ".join(src)
                                       if src else "") if t)
        if text and len(self.prs.slides) > first:
            self.prs.slides[first].notes_slide.notes_text_frame.text = text

    def finish(self, out: str) -> None:
        """Set the proofing language, clear what the template says of its maker, save."""
        for slide in self.prs.slides:
            roots = [slide._element]
            if slide.has_notes_slide:
                roots.append(slide.notes_slide._element)
            for root in roots:
                for tag in ("rPr", "endParaRPr"):
                    for el in root.iter(f"{{{_NS['a']}}}{tag}"):
                        el.set("lang", self.lang)
        props = self.prs.core_properties
        props.title = self.title
        props.author = props.last_modified_by = props.comments = ""
        props.subject = props.keywords = props.category = ""
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        props.created = props.modified = now
        props.revision = 1
        self.prs.save(out)


def output_path(spec: dict) -> str:
    from report_helper import REPORTS_DIR
    base = re.sub(r"[^0-9A-Za-z_\-.]+", "_", str(spec.get("filename") or "Training"))
    base = base.strip("._")[:80] or "Training"
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    path, n = os.path.join(str(REPORTS_DIR), f"{base}_{stamp}{EXT}"), 2
    while os.path.exists(path):
        path, n = os.path.join(str(REPORTS_DIR), f"{base}_{stamp}-{n}{EXT}"), n + 1
    return path


def build(spec: dict, template: str, db_path: str, logic: Optional[dict] = None,
          files: Optional[list] = None, out: str = "",
          progress: Optional[Callable[[int, int], None]] = None) -> tuple[str, list[str]]:
    """Write the deck. logic: {signal: PNG path}; files: the pictures the user
    attached, the only ones from outside the DB. Returns its path and what was left
    out of it."""
    warnings: list[str] = []
    spec = _clean(spec)
    deck = _Deck(spec, template, db_path, logic or {}, files or [], warnings.append)
    items = [s for s in spec.get("slides") or [] if isinstance(s, dict)]
    deck.cover()
    for i, item in enumerate(items, 1):
        if item.get("section"):
            deck.section(item)
        else:
            deck.content(item)
        if progress:
            progress(i, len(items))
    out = out or output_path(spec)
    deck.finish(out)
    return out, warnings
