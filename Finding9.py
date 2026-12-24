r"""
Finding9.py — Entry point.

Build:


  
pyinstaller --noconfirm --clean --onedir --windowed --name "Finding9.6.2" "Finding9.py" --icon "icon.ico" `
  --add-data "$env:LOCALAPPDATA\ms-playwright\chromium-1208;ms-playwright\chromium-1208" `
  --add-data "$env:LOCALAPPDATA\ms-playwright\ffmpeg-1011;ms-playwright\ffmpeg-1011" `
  --add-data "$env:LOCALAPPDATA\ms-playwright\winldd-1007;ms-playwright\winldd-1007" `
  --collect-all notebooklm --collect-all playwright `
  --collect-all pdfplumber `
  --collect-all fastembed --collect-all onnxruntime --collect-all rapidocr_onnxruntime `
  --add-data "models/ocr;models/ocr" `
  --exclude-module matplotlib --exclude-module pandas --exclude-module tkinter `
  --exclude-module IPython --exclude-module jupyter --exclude-module notebook `
  --exclude-module pytest --exclude-module flask `
  --exclude-module django --exclude-module sqlalchemy --exclude-module tensorflow `
  --exclude-module keras --exclude-module cryptography --exclude-module paramiko `
  --exclude-module tornado --exclude-module lib2to3 --exclude-module xmlrpc `
  --exclude-module curses --exclude-module pydoc_data --exclude-module doctest `
  --exclude-module pygame --exclude-module pyarrow --exclude-module plotly `
  --exclude-module statsmodels --exclude-module lightgbm --exclude-module patsy `
  --exclude-module uvicorn --exclude-module opentelemetry --exclude-module datasets `
  --exclude-module mako --exclude-module narwhals --exclude-module torch `
  --exclude-module faiss --exclude-module sentence_transformers `
  --exclude-module scipy --exclude-module sklearn `
  --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml `
  --exclude-module PySide6.QtQuickWidgets --exclude-module PySide6.QtPositioning `
  --exclude-module PySide6.Qt3DCore --exclude-module PySide6.Qt3DRender `
  --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtMultimediaWidgets `
  --exclude-module PySide6.QtCharts --exclude-module PySide6.QtDataVisualization `
  --exclude-module PySide6.QtBluetooth --exclude-module PySide6.QtNfc `
  --exclude-module PySide6.QtSensors --exclude-module PySide6.QtLocation `
  --exclude-module PySide6.QtRemoteObjects --exclude-module PySide6.QtScxml `
  --collect-all markdown_it --collect-all pygments `
  --hidden-import=win32com.client --hidden-import=win32api `
  --hidden-import=rapidfuzz --hidden-import=bs4 `
  --hidden-import=docx --hidden-import=pptx --hidden-import=fitz `
  --hidden-import=openpyxl --hidden-import=requests `
  --hidden-import=pytesseract --hidden-import=PIL `
  --add-data "DATABRAIN.md;." `
  --add-data "ui/dcs_logic/*.json;ui/dcs_logic" `
  --add-data "ui/claude_assistant/deck_templates;ui/claude_assistant/deck_templates"

  # Nuitka: double-click build_nuitka.bat (asks CPU or GPU, then the name), or:
  # Nuitka, CPU -> build_nuitka\<release name>\   (asks for the name)
.\build_nuitka.ps1
.\build_nuitka.bat

# Nuitka, GPU -> build_nuitka\gpu\<release name>\   (+~2.4 GB nvidia cu12)
.\build_nuitka.ps1 -Gpu

PyInstaller only: after the build, copy DATABRAIN.md beside the .exe as well:
the --add-data copy above is only a fallback inside the bundle, and the one
outside can be edited without rebuilding. A Nuitka build needs no copying:

DATABRAIN.md ships inside _internal\, which is the folder holding its .exe.
db_query.py, logic_query.py, page_image.py and tag_card.py need no copying
either -- the exe runs them itself (--db-query and so on). Check any packaged build with
"<exe> --selftest" (imports and resolved paths, one JSON line).

Create DB (the Tools panel) runs core/create_index_v3.py, which OCRs
scanned PDFs through pytesseract. pytesseract is only a wrapper: it calls
tesseract.exe, which cannot be bundled and has to be installed on the
machine and be on PATH. Without it the indexer still works, but every
scanned document comes out as "[OCR Error: ...]".

Semantic search and PaddleOCR (GPU): the three --collect-all above bundle
fastembed-gpu, onnxruntime-gpu and rapidocr-onnxruntime (its ONNX models).
With only those, both features run on the CPU in the frozen build. For GPU
acceleration the nvidia-*-cu12 CUDA runtime DLLs (cublas, cudnn, cuda_runtime,
cufft, curand, cuda_nvrtc, nvjitlink -- ~2 GB) must also be collected, e.g.
--collect-binaries nvidia; core/cuda_setup.py already adds a frozen build's
nvidia/*/bin dirs (under _MEIPASS) to PATH at startup, so once those DLLs are
present the GPU is used with no further wiring. Shipping them is optional:
leave them out for a smaller CPU-only build.

models/ocr/en_PP-OCRv4_rec_mobile.onnx is PaddleOCR's English recogniser, used
in place of RapidOCR's Chinese one (which runs English words together). It is
gitignored, so a fresh clone must fetch it first -- see paths.ocr_rec_model.
Without it OCR still works, on the Chinese recogniser, and Create DB says so.


"""


import os
import sys

# ── Playwright browser path in a packaged build ──────────────────
# PyInstaller unpacks data under _MEIPASS; Nuitka puts it beside the exe, which
# __compiled__.process_exe names (containing_dir is one level too high -- see
# paths._nuitka_exe). Inline rather than importing paths, so the CLI helper
# branch below stays light.
if getattr(sys, "frozen", False) or "__compiled__" in globals():
    _internal = getattr(sys, "_MEIPASS", None)
    if _internal is None:                       # Nuitka
        _comp = globals().get("__compiled__")
        _internal = os.path.dirname(os.path.abspath(
            getattr(_comp, "process_exe", None) or sys.argv[0]))
    _browsers = os.path.join(_internal, "ms-playwright")
    if os.path.isdir(_browsers):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _browsers

# ── Helper CLI mode: the exe is its own interpreter ───────────────
# The Data Brain agent reads the databases by running db_query.py and
# logic_query.py through Bash, looks at a document page with page_image.py and
# has the app's own reading of a KKS tag from tag_card.py.
# A packaged build has no python.exe beside it, so the agent calls this exe with
# --db-query / --logic-query / --page-image / --tag-card instead and the
# arguments go straight to the matching script. The imports are spelt out rather than
# resolved through importlib because that is also what makes PyInstaller bundle
# the modules. Placed above the PySide6 import so a query never loads Qt, and
# sys.argv is rewritten rather than the scripts changed, so each still runs on
# its own from source.
_HELPER_FLAGS = {"--db-query": "db_query.py", "--logic-query": "logic_query.py",
                 "--page-image": "page_image.py", "--tag-card": "tag_card.py"}

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] in _HELPER_FLAGS:
    _helper_name = _HELPER_FLAGS[sys.argv[1]]
    if sys.argv[1] == "--db-query":
        import db_query as _helper
    elif sys.argv[1] == "--page-image":
        import page_image as _helper
    elif sys.argv[1] == "--tag-card":
        import tag_card as _helper
    else:
        import logic_query as _helper
    sys.argv = [_helper_name, *sys.argv[2:]]   # each helper reads sys.argv directly
    _helper.main()
    sys.exit(0)

# ── Frozen-build self-test (--selftest) ───────────────────────────────
# Imports the heavy optional dependencies the way the app would and prints one
# JSON object {module: "ok <ver>" | "FAIL: ..."}, then exits non-zero if any
# failed. Lets a packaged build be checked without driving the GUI -- above all
# that PyMuPDF (fitz), which is shipped beside the exe instead of compiled in,
# imports at runtime. Runs before Qt, like the helper flags above.
if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--selftest":
    import json, importlib
    _report = {}
    for _m in ("fitz", "pymupdf", "fastembed", "onnxruntime", "rapidocr_onnxruntime",
               "pdfplumber", "pytesseract", "PIL", "docx", "pptx", "win32com.client",
               "bs4", "rapidfuzz", "markdown_it", "pygments", "playwright",
               "notebooklm", "requests", "openpyxl"):
        try:
            _obj = importlib.import_module(_m)
            _report[_m] = ("ok " + str(getattr(_obj, "__version__", ""))).strip()
        except Exception as _e:
            _report[_m] = f"FAIL: {type(_e).__name__}: {_e}"
    # The paths a packaged build resolves. Nuitka once put these one folder too
    # high and every import above still passed, so check the files themselves.
    import paths
    if paths.is_frozen():
        _brain = os.path.join(paths.bundle_dir() or paths.APP_DIR, "DATABRAIN.md")
        _ocr = paths.ocr_rec_model()
        _decks = os.path.join(paths.bundle_dir() or paths.APP_DIR,
                              "ui", "claude_assistant", "deck_templates")
        _web = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
        # The chrome.exe Playwright will launch, as Playwright itself names it:
        # a build once shipped the Chromium folder with no .exe or .dll in it.
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as _pw:
                _chrome = _pw.chromium.executable_path
        except Exception as _e:
            _chrome = f"<{type(_e).__name__}: {_e}>"
        for _k, _p, _ok in (("program_exe", paths.program_exe(), os.path.isfile(paths.program_exe())),
                            ("DATABRAIN.md", _brain, os.path.isfile(_brain)),
                            ("ocr_model", _ocr or "", bool(_ocr)),
                            ("deck_templates", _decks, os.path.isdir(_decks) and
                             any(f.endswith(".pptx") for f in os.listdir(_decks))),
                            ("ms-playwright", _web, os.path.isdir(_web)),
                            ("chromium", _chrome, os.path.isfile(_chrome))):
            _report[_k] = ("ok " + _p) if _ok else f"FAIL: not found ({_p or 'unset'})"
        _report["data_dir"] = "ok " + paths.DATA_DIR
    print(json.dumps(_report, ensure_ascii=True))
    sys.exit(0 if all(v.startswith("ok") for v in _report.values()) else 1)

# ── CUDA DLL path for onnxruntime-gpu (semantic search + PaddleOCR) ───
# onnxruntime's CUDA provider loads cublas/cudnn/cudart at session time through
# the native loader, which only finds them on PATH -- os.add_dll_directory is not
# enough for those transitive deps. Done here, before anything imports onnxruntime,
# so the first session (OCR or embedding) can reach the GPU. No-op on a machine
# without the CUDA wheels; the CLI helpers above exit first and never pay for it.
from core import cuda_setup
cuda_setup.setup()

from PySide6.QtWidgets import QApplication
from ui.main_window import FileSearchApp

if __name__ == "__main__":
    # Ctrl+C in the terminal that started the app -- pressed to copy, with
    # nothing selected -- landed as a KeyboardInterrupt in whichever Qt slot ran
    # next (the Data Brain orb, 60 times a second), and under the debugger that
    # paused the whole app, a build of several hours included. Close the window
    # to quit; the debugger's Stop does not go through SIGINT.
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    # Config lives in DATA_DIR, beside the program rather than inside it, so an
    # update that replaces the program keeps it; config dropped inside a Nuitka
    # dist (beside the .exe) is lifted out to DATA_DIR once.
    import paths
    paths.migrate_user_data()

    app = QApplication(sys.argv)
    app.setStyleSheet(
        "QToolTip { background-color: #1e1a2e; color: #e0aaff; "
        "border: 1px solid #b967ff; padding: 6px; font-size: 12px; }"
    )
    window = FileSearchApp()
    window.showMaximized()
    sys.exit(app.exec())
 