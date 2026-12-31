r"""
Finding9.py — Entry point.

Build:


  
pyinstaller --noconfirm --clean --onedir --windowed --name "Finding9.7.4" "Finding9.py" --icon "icon.ico" `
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
  --collect-submodules docx --collect-submodules pptx --hidden-import=fitz `
  --collect-submodules openpyxl --hidden-import=requests `
  --hidden-import=pytesseract --hidden-import=PIL `
  --add-data "DATABRAIN.md;." `
  --add-data "ui/dcs_logic/*.json;ui/dcs_logic" `
  --add-data "dcs_words;dcs_words"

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
db_query.py, logic_query.py, page_image.py, tag_card.py, work_script.py, file_pages.py,
logic_image.py and proposal_check.py need no copying either -- the exe runs them itself (--db-query and so on). Check any
packaged build with "<exe> --selftest" (imports and resolved paths, one JSON line).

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

models/ocr/ holds PaddleOCR's text recognisers, PP-OCRv6 medium (77 MB) and the
English PP-OCRv4, used in place of RapidOCR's Chinese one (which runs English
words together). They are gitignored, so a fresh clone must fetch them first --
see paths.OCR_MODEL_FILES. Without them OCR still works, on the Chinese
recogniser, and Create DB says so.


"""


import os
import sys

from paths import HELPERS

# ── Playwright browser path in a packaged build ──────────────────
# PyInstaller unpacks data under _MEIPASS; Nuitka puts it beside the exe, which
# __compiled__.process_exe names (containing_dir is one level too high -- see
# paths._nuitka_exe).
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
# logic_query.py through Bash and looks at a document page with page_image.py.
# tag_card.py is the app's own reading of a KKS tag; work_script.py runs a script
# the agent wrote, locked to its work folder, file_pages.py shows it the file and
# logic_image.py draws a signal's logic for it. proposal_check.py tries an
# operating proposal on the DCS logic.
# A packaged build has no python.exe beside it, so the agent calls this exe with
# --db-query, --page-image and so on instead (paths.HELPERS), and the arguments go
# straight to the matching script. The
# imports are spelt out rather than resolved through importlib because that is
# also what makes PyInstaller bundle the modules. Placed above the PySide6 import
# so a query never loads Qt (logic_image alone does), and sys.argv is rewritten rather than the scripts
# changed, so each still runs on its own from source.
if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] in HELPERS:
    _helper_name = HELPERS[sys.argv[1]]
    if sys.argv[1] == "--db-query":
        import db_query as _helper
    elif sys.argv[1] == "--page-image":
        import page_image as _helper
    elif sys.argv[1] == "--tag-card":
        import tag_card as _helper
    elif sys.argv[1] == "--work-script":
        import work_script as _helper
    elif sys.argv[1] == "--file-pages":
        import file_pages as _helper
    elif sys.argv[1] == "--logic-image":
        import logic_image as _helper
    elif sys.argv[1] == "--proposal-check":
        import proposal_check as _helper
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
               "pdfplumber", "pytesseract", "PIL", "docx", "docx.enum.section",
               "pptx", "pptx.chart.data", "win32com.client",      # work_script.py's too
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
        _ocr = [paths.ocr_model(_k) for _k in paths.OCR_MODEL_FILES]
        _words = [paths.dcs_words(_k) for _k in paths.DCS_WORDS]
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
                            ("ocr_models", ", ".join(_p or "missing" for _p in _ocr), all(_ocr)),
                            ("dcs_words", ", ".join(_p or "missing" for _p in _words), all(_words)),
                            ("ms-playwright", _web, os.path.isdir(_web)),
                            ("chromium", _chrome, os.path.isfile(_chrome))):
            _report[_k] = ("ok " + _p) if _ok else f"FAIL: not found ({_p or 'unset'})"
        _report["data_dir"] = "ok " + paths.DATA_DIR
    print(json.dumps(_report, ensure_ascii=True))
    sys.exit(0 if all(v.startswith("ok") for v in _report.values()) else 1)

# ── The app's own files ───────────────────────────────────────────────
# All in app_data, beside the program rather than inside it, so an update that
# replaces the program keeps them. What an older version or the user left loose
# beside the program is moved in here, before anything below reads it.
if __name__ == "__main__":
    from core import app_data
    _in_both = app_data.gather()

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

    app = QApplication(sys.argv)
    app.setStyleSheet(
        "QToolTip { background-color: #1e1a2e; color: #e0aaff; "
        "border: 1px solid #b967ff; padding: 6px; font-size: 12px; }"
    )
    if _in_both:
        from ui import loose_files
        loose_files.ask(_in_both)
    window = FileSearchApp()
    window.showMaximized()
    sys.exit(app.exec())
 