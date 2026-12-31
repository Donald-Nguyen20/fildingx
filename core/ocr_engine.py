"""core/ocr_engine.py -- OCR backend picker.

PaddleOCR's models (via RapidOCR on ONNX Runtime) when a CUDA GPU is present,
Tesseract on the CPU otherwise. Qt-free; both backends are imported lazily, so
importing this module costs nothing and a machine without RapidOCR just uses
Tesseract. RapidOCR reuses the onnxruntime-gpu already installed for the semantic
layer, so no PaddlePaddle framework is pulled in.

Text is *found* by PP-OCRv4's detector, the one RapidOCR ships: v6's, tried
beside it, lost tags on drawings. It is *read* by PP-OCRv6 medium with the
English PP-OCRv4 beside it (_TwoReaders), or by the English one alone when v6 is
not installed (paths.OCR_MODEL_FILES says where the files come from). RapidOCR's
bundled recogniser is the Chinese one, which drops the spaces between English
words -- "checklistwillbefilledout" -- so those words cannot be searched. Without
any model file OCR still runs, on that one, and the notice says so.

generation() numbers the reader in use, so a database can remember which one
read a file and Create DB can offer to read old scans again with a better one.
"""

import re
import unicodedata

READER_NONE, READER_V4, READER_V6 = 0, 1, 2   # what generation() returns

_rapid = None
_generation = READER_NONE      # of the engine in _rapid


def _model(which):
    """Path of a recognition model file, or None when it is not installed."""
    try:
        import paths
    except ImportError:          # run as a script from inside core/
        return None
    return paths.ocr_model(which)


def _missing() -> list:
    """The recognition model files that are not installed."""
    try:
        from paths import OCR_MODEL_FILES as files
    except ImportError:
        return []
    return ["models/ocr/" + files[k] for k in files if not _model(k)]


def generation(load=False) -> int:
    """Which reader OCR uses here: READER_V6, READER_V4, or READER_NONE for
    Tesseract and for the bundled Chinese model. Once the engine is loaded this
    is what really loaded, not what the files promise; load=True loads it."""
    if not use_paddle():
        return READER_NONE
    if load:
        _get_rapid()
    if _rapid is not None:
        return _generation
    if not _model("v4"):
        return READER_NONE
    return READER_V6 if _model("v6") and _model("v6_keys") else READER_V4


def _cuda_setup():
    try:
        from core import cuda_setup
    except ImportError:
        import cuda_setup
    return cuda_setup


def gpu_available() -> bool:
    """True only when a CUDA session can really be created (DLLs load), not merely
    when onnxruntime lists the provider."""
    return _cuda_setup().cuda_works()


def rapidocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def use_paddle() -> bool:
    """True when the PaddleOCR (RapidOCR/GPU) path should run."""
    return gpu_available() and rapidocr_available()


def engine_label() -> str:
    return "PaddleOCR" if use_paddle() else "Tesseract"


def advice() -> tuple:
    """(engine, message) for a UI notice about which OCR will run."""
    if use_paddle():
        reader = generation()
        if reader == READER_V6:
            return ("PaddleOCR",
                    "GPU detected - OCR uses PaddleOCR (PP-OCRv6 medium), far better on "
                    "scanned, rotated and title-block text.")
        if reader == READER_V4:
            return ("PaddleOCR",
                    "GPU detected - OCR uses PaddleOCR (PP-OCRv4 English). The better "
                    "PP-OCRv6 reader is missing: " + ", ".join(_missing()) + ".")
        return ("PaddleOCR",
                "GPU detected - OCR uses PaddleOCR, but its English models are missing ("
                + ", ".join(_missing()) + "): English words may run together and be "
                "hard to search.")
    if gpu_available() and not rapidocr_available():
        return ("Tesseract",
                "GPU present but RapidOCR is not installed - OCR uses Tesseract "
                "(pip install rapidocr-onnxruntime to enable PaddleOCR).")
    return ("Tesseract", "No GPU - OCR uses Tesseract on the CPU.")


def _float32_normalise():
    """Make RapidOCR's detector input normalisation stay in float32.

    It divides by mean/std arrays held as float64, so every pixel of every page
    went through float64 and back -- 16% of the time a drawing sheet took.
    The same arithmetic in float32 agrees to 1e-5 and measured: A3 2.30 ->
    2.00 s a page, an A1 drawing 36 -> 26 s, A4 within run-to-run noise
    (0.72 -> 0.70 s), with the same words and tags read. Patched on the class
    at runtime (the package itself is not edited); a mean or std that differs
    by channel keeps the original."""
    import numpy as np
    from rapidocr_onnxruntime.ch_ppocr_det.utils import DetPreProcess
    if getattr(DetPreProcess, "_float32", False):
        return
    original = DetPreProcess.__call__

    def call(self, img):
        if len(set(np.ravel(self.mean))) != 1 or len(set(np.ravel(self.std))) != 1:
            return original(self, img)
        resized = self.resize(img)
        if resized is None:
            return None
        x = resized.astype(np.float32)
        x *= np.float32(self.scale / np.ravel(self.std)[0])
        x -= np.float32(np.ravel(self.mean)[0] / np.ravel(self.std)[0])
        return np.ascontiguousarray(x.transpose(2, 0, 1))[None]

    DetPreProcess.__call__ = call
    DetPreProcess._float32 = True


# The letters by which a line gives itself away as Vietnamese: v6 writes the ones
# with one mark and leaves out those with two (it has no letter for them).
_ACCENTED = re.compile("[\u00c0-\u00d6\u00d9-\u00dd\u00e0-\u00f6\u00f9-\u00fd"
                       "\u0100-\u017f\u01a0\u01a1\u01af\u01b0]")
_CJK = re.compile("[\u3040-\u30ff\u3400-\u9fff]")
# Full-width forms and typographic signs, as the keyboard types them: v6 writes
# them where the page has them, v4 never could, and a search is typed.
_PLAIN = {c: chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)}
_PLAIN.update({ord(k): v for k, v in {
    "\u00d7": "x", "\u2212": "-", "\u2013": "-", "\u2014": "-", "\u2018": "'",
    "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2032": "'", "\u2033": '"',
    "\u2103": "\u00b0C", "\u2109": "\u00b0F", "\u3000": " "}.items()})


def _unaccented(text) -> str:
    text = unicodedata.normalize("NFD", text.replace("\u0110", "D").replace("\u0111", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


def _letters(text) -> int:
    return sum(c.isalnum() for c in text)


def _plain(text) -> str:
    """v6's reading of a line as it goes into the index. A line that is one
    Chinese character is a drawing's symbol or a table's rule, not text."""
    text = text.translate(_PLAIN)
    return "" if len(text.strip()) == 1 and _CJK.search(text) else text


class _TwoReaders:
    """PP-OCRv6 medium for every line, and PP-OCRv4 English for the lines v6
    finds Vietnamese in. Stands in for RapidOCR's text_rec.

    v6 has no letter with two marks (Ệ, Ố, Ự ...) and leaves it out: "HE THONG"
    came out "H THONG", which no search finds. v4 writes the same line without
    any marks, which is how the index holds Vietnamese anyway. Measured on 25
    pages with a Vietnamese text layer, words found again: v4 89.7%, v6 alone
    50.6%, the two together 88.8%, with English words and numbers read as well
    as by v6. Of a line read twice, the reading with more letters is kept; v6's,
    when kept, loses its marks too, so a stray one ("STÉP 5") does no harm.
    On English pages next to nothing is read twice (15 of 12,935 scanned lines).
    """

    def __init__(self, main, english):
        self.main, self.english = main, english

    @property
    def rec_batch_num(self):
        return self.main.rec_batch_num

    @rec_batch_num.setter
    def rec_batch_num(self, n):
        self.main.rec_batch_num = self.english.rec_batch_num = n

    def __call__(self, img_list, return_word_box=False):
        if not isinstance(img_list, list):
            img_list = [img_list]
        lines, seconds = self.main(img_list, return_word_box)
        lines = [(_plain(line[0]), *line[1:]) for line in lines]
        again = [i for i, line in enumerate(lines) if _ACCENTED.search(line[0])]
        if again:
            second, more = self.english([img_list[i] for i in again], return_word_box)
            seconds += more
            for i, other in zip(again, second):
                bare = _unaccented(lines[i][0])
                lines[i] = (tuple(other) if _letters(other[0]) > _letters(bare)
                            else (bare, *lines[i][1:]))
        return lines, seconds


def _v6_reader(use_cuda):
    """PP-OCRv6 medium's recogniser, ready to use."""
    import numpy as np
    import yaml
    from rapidocr_onnxruntime.ch_ppocr_rec import TextRecognizer
    from rapidocr_onnxruntime.ch_ppocr_rec.utils import CTCLabelDecode
    from rapidocr_onnxruntime.utils import OrtInferSession

    with open(_model("v6_keys"), encoding="utf-8") as f:
        config = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    reader = TextRecognizer.__new__(TextRecognizer)   # its __init__ wants the characters
    reader.session = OrtInferSession({"model_path": _model("v6"), "use_cuda": use_cuda})
    reader.postprocess_op = CTCLabelDecode(
        character=[str(c) for c in config["PostProcess"]["character_dict"]])
    reader.rec_batch_num, reader.rec_image_shape = 6, [3, 48, 320]
    # On the GPU a session whose first batch is a large one fails for good, with
    # a cuDNN error about a node that is not the culprit (onnxruntime 1.20.2,
    # and 1.22 and 1.23 too). One small blank line first, and 755 batches of
    # every size went through.
    reader.session.session.run(None, {"x": np.zeros((1, 3, 48, 320), np.float32)})
    return reader


def _get_rapid():
    global _rapid, _generation
    if _rapid is None:
        _cuda_setup().setup()   # CUDA wheel DLLs on PATH before the sessions build
        _float32_normalise()
        from rapidocr_onnxruntime import RapidOCR
        use_cuda = gpu_available()
        # Per-component flags are the knob that works in rapidocr-onnxruntime;
        # the global use_cuda= is ignored by this build. Verified: det/cls/rec
        # sessions get CUDAExecutionProvider only with these.
        kw = dict(det_use_cuda=use_cuda, cls_use_cuda=use_cuda, rec_use_cuda=use_cuda)
        english = _model("v4")
        if english:
            kw["rec_model_path"] = english   # its character list is embedded in the file
        try:
            engine = RapidOCR(**kw)
            reader = READER_V4 if english else READER_NONE
        except Exception:
            engine, reader = RapidOCR(), READER_NONE
        if reader == READER_V4 and use_cuda and _model("v6") and _model("v6_keys"):
            try:
                engine.text_rec = _TwoReaders(_v6_reader(use_cuda), engine.text_rec)
                reader = READER_V6
            except Exception as e:        # the English one reads on, and generation() says so
                print(f"[OCR] PP-OCRv6 not loaded, reading with PP-OCRv4: {e}")
        # RapidOCR shrinks any image whose long side passes 2,000 px before it
        # looks for text. Measured on text-layer pages rendered at 200 dpi:
        # A4 (2,339 px) read 92.4% of the words shrunk and 98.2% whole; A3 read
        # 71.9% shrunk, 67.2% whole (and VRAM rose to 7.8 GB) but 96.2% in
        # tiles; an A1 drawing read next to nothing whole. So a page up to
        # SINGLE_MAX is read whole and unshrunk, anything larger in tiles.
        engine.max_side_len = SINGLE_MAX
        # RapidOCR drops every line after the first 1,000 of an image. A dense A3
        # list has more in one tile: 2,548 of its 3,483 numbers were read, 3,482
        # with this.
        engine.text_det.postprocess_op.max_candidates = MAX_LINES
        _rapid, _generation = engine, reader
    return _rapid


MAX_LINES = 3000                  # text lines read from one image or tile


SINGLE_MAX = 2400                 # an A4 page at 200 dpi is 2,339 px
TILE, TILE_OVERLAP = 1800, 250    # tiles stay under SINGLE_MAX, so none is shrunk

# A drawing sheet read at 600 dpi carries text three times taller than a page
# at 200 dpi, so text can be *found* on a shrunk copy of each tile (the lines
# are still read from the full-size tile), and more lines go to the GPU at a
# time. Measured on the drawing set (A1 sheets at 600 dpi): 26 -> 18 s a sheet
# with every tag still found. At 300 dpi the same lost tags (74 against 79 on
# the MAW P&ID), and on document pages it lost words (89.9% of an A4 page's
# words against 98.2%), so it applies to sheets read at DRAWING_MIN_DPI or finer.
DRAWING_DET_SIDE = 1280
DRAWING_BATCH = 16
DRAWING_MIN_DPI = 600


class drawing_mode:
    """with drawing_mode(dpi): ... -- OCR settings for a drawing sheet read at
    dpi, restored after. Below DRAWING_MIN_DPI it changes nothing."""

    def __init__(self, dpi):
        self.on = dpi >= DRAWING_MIN_DPI

    def __enter__(self):
        if not self.on:
            return self
        from rapidocr_onnxruntime.ch_ppocr_det.utils import DetPreProcess
        eng = _get_rapid()
        det = eng.text_det
        self._batches = (eng.text_rec.rec_batch_num, eng.text_cls.cls_batch_num)
        det.get_preprocess = lambda max_wh: DetPreProcess(
            DRAWING_DET_SIDE, "max", det.mean, det.std)
        eng.text_rec.rec_batch_num = eng.text_cls.cls_batch_num = DRAWING_BATCH
        return self

    def __exit__(self, *exc):
        if not self.on:
            return False
        eng = _get_rapid()
        eng.text_det.__dict__.pop("get_preprocess", None)
        eng.text_rec.rec_batch_num, eng.text_cls.cls_batch_num = self._batches
        return False


def _read(img) -> list:
    """One OCR pass: [(x0, y0, x1, y1, text, score), ...]."""
    res, _ = _get_rapid()(img)
    out = []
    for box, text, score in res or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        out.append((min(xs), min(ys), max(xs), max(ys), text, float(score)))
    return out


def find_lines(img) -> list:
    """Where lines of text stand in an RGB array, [(x0, y0, x1, y1), ...], without
    reading them: 0.05 s for a page 1,200 px long."""
    boxes, _ = _get_rapid()(img, use_det=True, use_cls=False, use_rec=False)
    return [(min(p[0] for p in box), min(p[1] for p in box),
             max(p[0] for p in box), max(p[1] for p in box)) for box in boxes or []]


def read_regions(width, height, render, on_tile=None, overlap=TILE_OVERLAP) -> list:
    """OCR a width x height px area in overlapping tiles, drawing each with
    render(x0, y0, x1, y1) -> RGB array -- so a sheet rendered at 600 dpi (an
    A1 sheet is 19,867 x 14,034 px, about 800 MB as one image) never exists
    whole. Each tile keeps only the boxes whose centre lies in its own share of
    the overlaps: a line read twice is kept once, and a line cut by a tile
    edge is taken from the tile that holds it, which one no longer than overlap
    always finds. on_tile(done, of) follows along.
    Returns boxes (x0, y0, x1, y1, text, score) in the area's coordinates."""
    step = TILE - overlap
    ys = list(range(0, max(height - overlap, 1), step))
    xs = list(range(0, max(width - overlap, 1), step))
    half = overlap / 2
    out = []
    n = 0
    for yi, y0 in enumerate(ys):
        top = y0 + half if yi else 0
        bottom = y0 + step + half if yi < len(ys) - 1 else height
        for xi, x0 in enumerate(xs):
            left = x0 + half if xi else 0
            right = x0 + step + half if xi < len(xs) - 1 else width
            tile = render(x0, y0, min(x0 + TILE, width), min(y0 + TILE, height))
            for bx0, by0, bx1, by1, text, score in _read(tile):
                cx, cy = (bx0 + bx1) / 2 + x0, (by0 + by1) / 2 + y0
                if left <= cx < right and top <= cy < bottom:
                    out.append((bx0 + x0, by0 + y0, bx1 + x0, by1 + y0, text, score))
            n += 1
            if on_tile is not None:
                on_tile(n, len(xs) * len(ys))
    return out


def _read_tiled(img, overlap=TILE_OVERLAP) -> list:
    """OCR an image whole when it fits SINGLE_MAX, else in tiles."""
    H, W = img.shape[:2]
    if max(H, W) <= SINGLE_MAX:
        return _read(img)
    return read_regions(W, H, lambda x0, y0, x1, y1: img[y0:y1, x0:x1], overlap=overlap)


def _vertical_share(boxes) -> float:
    if not boxes:
        return 0.0
    return sum((b[3] - b[1]) > 1.5 * (b[2] - b[0]) for b in boxes) / len(boxes)


def _weight(boxes) -> float:
    """How much confidently read, horizontal text a reading produced."""
    return sum(len(b[4]) * b[5] for b in boxes if (b[3] - b[1]) <= 1.5 * (b[2] - b[0]))


def reading_order(boxes) -> list:
    """Top to bottom by line, left to right within a line."""
    if not boxes:
        return []
    heights = sorted(b[3] - b[1] for b in boxes)
    line = max(heights[len(heights) // 2] * 0.8, 1.0)
    return sorted(boxes, key=lambda b: (round(((b[1] + b[3]) / 2) / line), b[0]))


def _read_upright(img, overlap=TILE_OVERLAP):
    """(boxes in reading order, k): the image read as it stands, or turned by
    np.rot90(img, k) when most of it reads vertically and turning reads better;
    the boxes are then in the turned image's frame."""
    import numpy as np
    boxes, k = _read_tiled(img, overlap), 0
    if len(boxes) >= 8 and _vertical_share(boxes) >= 0.6:
        for turn in (1, 3):
            turned = _read_tiled(np.ascontiguousarray(np.rot90(img, turn)), overlap)
            if _weight(turned) > _weight(boxes):
                boxes, k = turned, turn
    return reading_order(boxes), k


def ocr_image_boxes(pil_img) -> list:
    """ocr_image_paddle's reading as boxes (x0, y0, x1, y1, text, score), in
    reading order -- for callers that need to know where each line sits."""
    import numpy as np
    return _read_upright(np.array(pil_img.convert("RGB")))[0]


def ocr_image_read(pil_img, overlap=TILE_OVERLAP) -> tuple:
    """(boxes, place): ocr_image_boxes's reading, and place(x0, y0, x1, y1),
    which gives a rectangle in the boxes' frame as fractions (0-1) of pil_img
    as it was handed in -- turned back, for a page that was read turned.
    overlap: what the tiles of an image past SINGLE_MAX share (read_regions)."""
    import numpy as np
    img = np.array(pil_img.convert("RGB"))
    H, W = img.shape[:2]
    boxes, k = _read_upright(img, overlap)

    def place(x0, y0, x1, y1):
        if k == 1:      # np.rot90 once: (x, y) on the page is (W - y', x')
            x0, y0, x1, y1 = W - y1, x0, W - y0, x1
        elif k == 3:    # three times: (x, y) is (y', H - x')
            x0, y0, x1, y1 = y0, H - x1, y1, H - x0
        return (x0 / W, y0 / H, x1 / W, y1 / H)

    return boxes, place


def ocr_image_paddle(pil_img) -> str:
    """OCR one PIL image with RapidOCR (PaddleOCR models); lines in reading order.

    Large images are read in tiles (see SINGLE_MAX). A page lying on its side --
    most of what was found reads vertically -- is turned both ways and read
    again, keeping whichever reads best: measured, such pages read 65-80% of
    their words as they stood against 98% upright. A drawing, with its vertical
    labels among horizontal text, does not trip it. RapidOCR runs its own
    detection, so no Tesseract-style preprocessing is applied.
    """
    return "\n".join(b[4] for b in ocr_image_boxes(pil_img))
