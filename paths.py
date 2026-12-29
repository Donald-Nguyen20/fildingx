"""
paths.py — App-wide path constants.
Tất cả module khác import từ đây, không hardcode đường dẫn.
"""
import os
import sys
import tempfile


def _nuitka_exe() -> str:
    """Path of the compiled .exe under Nuitka, else ''.

    Nuitka does not set sys.frozen; it injects a __compiled__ object into every
    module. Two obvious ways to find the program are wrong in a standalone
    build, both checked against Nuitka's own source:
      - sys.executable is <dist>\\python.exe, named after the interpreter that
        ran the build. No such file is shipped.
      - __compiled__.containing_dir is the folder that holds the dist, one
        level above the exe: Nuitka strips a directory for standalone.
    __compiled__.process_exe is the real binary; a Nuitka without that field
    falls back to sys.argv[0]."""
    comp = globals().get("__compiled__")
    if comp is None:
        return ""
    return os.path.abspath(getattr(comp, "process_exe", None) or sys.argv[0])


def is_frozen() -> bool:
    """True in a packaged build -- PyInstaller (sys.frozen) or Nuitka (__compiled__)."""
    return bool(getattr(sys, "frozen", False)) or ("__compiled__" in globals())


def get_app_dir() -> str:
    """Folder holding the program: the repo root from source, the folder of the
    .exe when packaged. Shipped read-only files (DATABRAIN.md, the OCR model)
    are looked up here and under bundle_dir(); the user's config is in DATA_DIR."""
    if getattr(sys, "frozen", False):          # PyInstaller
        return os.path.dirname(sys.executable)
    exe = _nuitka_exe()                         # Nuitka standalone
    if exe:
        return os.path.dirname(exe)
    return os.path.dirname(os.path.abspath(__file__))


def bundle_dir() -> str:
    """Nơi một build đóng gói giữ các data file được gom vào, hoặc '' khi chạy từ
    source. PyInstaller giải nén chúng dưới _MEIPASS (thư mục _internal/); Nuitka
    đặt cạnh binary, tức trùng với APP_DIR."""
    mei = getattr(sys, "_MEIPASS", "")          # PyInstaller
    if mei:
        return mei
    if "__compiled__" in globals():             # Nuitka
        return get_app_dir()
    return ""


APP_DIR        = get_app_dir()


def _user_data_dir() -> str:
    """Writable folder for the user's config and generated files.

    The top of the release folder, beside the program rather than inside it, so
    an update that replaces the program keeps the config, and copying the
    folder carries both:
      - from source: the repo root (APP_DIR), so development is unchanged;
      - PyInstaller: beside the .exe (APP_DIR), which already sits above
        _internal\\;
      - Nuitka standalone: the .exe cannot leave the dist, so the dist is the
        release folder's _internal\\ and the config sits one level up -- the
        folder Nuitka itself calls __compiled__.containing_dir."""
    if "__compiled__" in globals() and not getattr(sys, "frozen", False):
        return os.path.dirname(APP_DIR) or APP_DIR
    return APP_DIR


DATA_DIR = _user_data_dir()
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    DATA_DIR = APP_DIR                          # never crash on an odd path

# User config and generated output -- writable, kept in DATA_DIR so a packaged
# build's update (swapping the dist) does not wipe it. DATABRAIN.md and the OCR
# model stay under APP_DIR/bundle_dir(): they are read-only and shipped.
DATA_FILE      = os.path.join(DATA_DIR, "containers_data.json")
EXE_ADDON_FILE = os.path.join(DATA_DIR, "exe_addons.json")
SYNONYMS_FILE  = os.path.join(DATA_DIR, "synonyms.json")
IMAGE_DIR      = os.path.join(DATA_DIR, "images")
NOTES_FILE     = os.path.join(DATA_DIR, "Notes.xlsm")
STATS_FILE     = os.path.join(DATA_DIR, "file_stats.json")
SUMMARIES_FILE = os.path.join(DATA_DIR, "summaries.json")
NLM_SOURCE_MAP = os.path.join(DATA_DIR, "nlm_source_map.json")
CLAUDE_DB_FILE = os.path.join(DATA_DIR, "claude_db.json")
# Which Obsidian vault NotebookLM answers are saved to (core/obsidian_note.py).
OBSIDIAN_CONFIG = os.path.join(DATA_DIR, "obsidian_config.json")
MINDMAP_DIR    = os.path.join(DATA_DIR, "mindmaps")
PARENTS_FILE   = os.path.join(DATA_DIR, "container_parents.json")
UI_STATE_FILE  = os.path.join(DATA_DIR, "ui_state.json")
SYNC_CONFIG_FILE      = os.path.join(DATA_DIR, "sync_config.json")
GSHEET_CONFIG_FILE    = os.path.join(DATA_DIR, "gsheet_config.json")
DB_LIST_FILE   = os.path.join(DATA_DIR, "db_list.json")
# Every Data Brain question and its answer (ui/claude_assistant/history.py).
DATABRAIN_HISTORY = os.path.join(DATA_DIR, "databrain_history.db")
# Data Brain's throwaway files: attachments turned into text the agent can
# read, and document pages rendered for it to look at (page_image.py). In the
# system temp folder, not DATA_DIR: they are copies, remade on demand, nothing
# the user keeps -- and the one folder the agent's Read gate opens to it
# (ui/claude_assistant/agent.py).
DATABRAIN_SCRATCH = os.path.join(tempfile.gettempdir(), "fildingx_databrain")

# The one folder a script the agent writes can write to (work_script.py), and
# where it writes the script itself.
DATABRAIN_WORK = os.path.join(DATABRAIN_SCRATCH, "work")

# The forms Data Brain's Create File fills: the user's own Word, Excel and PDF
# templates, with templates.json holding the description each is found by.
# Plant forms, so gitignored like reports/.
FORM_TEMPLATES_DIR = os.path.join(DATA_DIR, "form_templates")


# ── Carry a user's existing config into DATA_DIR on first launch ──
# Config lives in DATA_DIR (beside the dist) so an update that only swaps the
# dist does not wipe it. On startup the app calls migrate_user_data(): each
# known file or folder found inside the dist beside the .exe (APP_DIR) but not
# yet in DATA_DIR is lifted out to DATA_DIR once -- never overwritten, so live
# config always wins. A no-op from source (DATA_DIR == APP_DIR), so a user who
# drops config inside the dist folder by habit has it carried out on first run.
_USER_DATA_NAMES = (
    "containers_data.json", "container_parents.json", "exe_addons.json",
    "synonyms.json", "file_stats.json", "summaries.json", "nlm_source_map.json",
    "claude_db.json", "db_list.json", "llm_config.json", "ui_state.json",
    "sync_config.json", "gsheet_config.json", "diagnosis_history.json", "obsidian_config.json",
    "databrain_history.db", "Notes.xlsm", "images", "mindmaps", "reports", "claude_data",
    "form_templates",
)


def migrate_user_data() -> None:
    """Copy config left beside the .exe into DATA_DIR once (see note above)."""
    if DATA_DIR == APP_DIR:
        return
    import shutil
    for name in _USER_DATA_NAMES:
        src = os.path.join(APP_DIR, name)
        dst = os.path.join(DATA_DIR, name)
        if not os.path.exists(src) or os.path.exists(dst):
            continue
        try:
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        except OSError:
            pass

# ── OCR recognition models ────────────────────────────────────────
# Three files in models/ocr/ beside the app (from source: the repo root), or
# inside a packaged build via --add-data. They are binaries, so not in git.
#
# PP-OCRv6 medium (77 MB) reads the pages: on lines of real scans that it and
# en_PP-OCRv4 read differently, judged blind, it was right on 38 of 50 and v4
# on 16. Its two files are PaddlePaddle's own, renamed only: inference.onnx and
# inference.yml (which holds its character list) of
# huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec_onnx.
#
# en_PP-OCRv4 (7.6 MB) reads the lines holding Vietnamese again, because v6 has
# no letters with two marks and drops them (core/ocr_engine.py), and reads
# everything when v6 is not installed. RapidOCR itself ships only
# PaddleOCR's Chinese recogniser, which runs English words together
# ("checklistwillbefilledout"): 81% of the words of a test set to v4's 96%.
# Source: modelscope.cn/models/RapidAI/RapidOCR,
# onnx/PP-OCRv4/rec/en_PP-OCRv4_rec_mobile.onnx.
OCR_MODEL_FILES = {
    "v6": "PP-OCRv6_medium_rec.onnx",
    "v6_keys": "PP-OCRv6_medium_rec.yml",
    "v4": "en_PP-OCRv4_rec_mobile.onnx",
}


def _shipped(*parts):
    """Path of a read-only file the build ships, beside the program or inside the
    bundle, or None when it is not there."""
    places = [APP_DIR]
    bundled = bundle_dir()
    if bundled and bundled not in places:
        places.append(bundled)
    for base in places:
        path = os.path.join(base, *parts)
        if os.path.isfile(path):
            return path
    return None


def ocr_model(which):
    """Path of an OCR recognition model file (a key of OCR_MODEL_FILES), or None
    when it is not installed."""
    return _shipped("models", "ocr", OCR_MODEL_FILES[which])


# ── Words of the DCS signal names ─────────────────────────────────
# What the DCS names' abbreviations stand for in English and Vietnamese
# (core/signal_names.py). spellings.txt is written by hand. plant_abbreviations.txt
# is the plant's own list; without it names are found a little less well.
DCS_WORDS = {"spellings": "spellings.txt",
             "plant_abbreviations": "plant_abbreviations.txt"}


def dcs_words(which):
    """Path of a word list (a key of DCS_WORDS), or None when it is not there."""
    return _shipped("dcs_words", DCS_WORDS[which])


# ── Helper CLI commands for the Data Brain agent ──────────────────
# The agent queries the databases by running db_query.py / logic_query.py
# through Bash. A packaged build has no python.exe beside it, so "python
# db_query.py" cannot work there; the exe dispatches both scripts itself (see
# Finding9.py). Prompts must take the command from here instead of spelling it
# out, so the source and packaged forms cannot drift apart.

# How the packaged exe is told to run each helper, and the script it is from
# source. Data Brain's shell runs these and nothing else (shell_gate.py).
HELPERS = {"--db-query": "db_query.py", "--logic-query": "logic_query.py",
           "--page-image": "page_image.py", "--tag-card": "tag_card.py",
           "--work-script": "work_script.py", "--file-pages": "file_pages.py",
           "--logic-image": "logic_image.py", "--proposal-check": "proposal_check.py"}


def program_exe() -> str:
    """The running program: the packaged .exe when frozen, else the python
    interpreter. Not sys.executable alone, which Nuitka points at a
    <dist>\\python.exe that does not exist (see _nuitka_exe)."""
    return _nuitka_exe() or sys.executable


def db_query_cmd() -> str:
    """Command prefix that runs db_query.py -- frozen or from source."""
    if is_frozen():
        return f'"{program_exe()}" --db-query'
    return "python db_query.py"


def logic_query_cmd() -> str:
    """Command prefix that runs logic_query.py -- frozen or from source."""
    if is_frozen():
        return f'"{program_exe()}" --logic-query'
    return "python logic_query.py"


def logic_query_args(*args) -> list:
    """The same command for the app to run by itself, as the list subprocess takes. From
    source it names the interpreter running the app."""
    if is_frozen():
        return [program_exe(), "--logic-query", *args]
    return [sys.executable, os.path.join(APP_DIR, "logic_query.py"), *args]


def page_image_cmd() -> str:
    """Command prefix that runs page_image.py -- frozen or from source.

    From source it names the interpreter running the app rather than a bare
    "python": the other two helpers need nothing past the standard library,
    but this one renders with PyMuPDF and Pillow, which whatever "python" the
    agent's shell finds first need not have."""
    if is_frozen():
        return f'"{program_exe()}" --page-image'
    return f'"{sys.executable}" page_image.py'


def tag_card_cmd() -> str:
    """Command prefix that runs tag_card.py -- frozen or from source. It reads
    the plant's lists with PyMuPDF, so it too names the interpreter."""
    if is_frozen():
        return f'"{program_exe()}" --tag-card'
    return f'"{sys.executable}" tag_card.py'


def work_script_cmd() -> str:
    """Command prefix that runs a script the agent wrote (work_script.py), which
    needs what the app itself has: python-docx, python-pptx, PyMuPDF."""
    if is_frozen():
        return f'"{program_exe()}" --work-script'
    return f'"{sys.executable}" work_script.py'


def file_pages_cmd() -> str:
    """Command prefix that shows the agent a file it made, as pictures
    (file_pages.py). It needs PyMuPDF, Pillow and win32com."""
    if is_frozen():
        return f'"{program_exe()}" --file-pages'
    return f'"{sys.executable}" file_pages.py'


def logic_image_cmd() -> str:
    """Command prefix that draws the logic of a DCS signal for a file
    (logic_image.py). It draws with PySide6."""
    if is_frozen():
        return f'"{program_exe()}" --logic-image'
    return f'"{sys.executable}" logic_image.py'


def proposal_check_cmd() -> str:
    """Command prefix that tries an operating proposal on the DCS logic
    (proposal_check.py)."""
    if is_frozen():
        return f'"{program_exe()}" --proposal-check'
    return f'"{sys.executable}" proposal_check.py'
