# ui/pdf_preview.py
import hashlib
import itertools
import json
import os
from html import escape
from typing import NamedTuple

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QFormLayout, QLineEdit, QMessageBox, QSplitter,
    QStackedWidget, QComboBox, QFileDialog, QMenu, QCompleter,
)
from PySide6.QtCore import Qt, QThread, Signal, QUrl
from PySide6.QtGui import QTextCharFormat, QFont, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

import paths
from core import long_paths
from core.llm_client import create_llm_client, list_models, PROVIDERS
from core.llm_config import (
    load_llm_config, save_llm_config, get_config_path,
    DEFAULT_OLLAMA_MODEL, DEFAULT_OPENROUTER_MODEL,
    DEFAULT_GROQ_MODEL, DEFAULT_GEMINI_MODEL,
)
from ui import icons, kit, mind_map, themes
from ui.notebook_list import signed_in
from ui.notebooklm_window import MindMapWorker, MindMapWorkerOnline, NLMAutoSummarizeWorker, _lookup_source_path, run
from ui.notes_window import RichTextEdit


class MindMapPage(QWebEnginePage):
    """Custom page that intercepts console.log('mm:...') messages from the mind map HTML."""
    action = Signal(str)

    def javaScriptConsoleMessage(self, level, message, lineNumber, sourceID):  # noqa: N803
        if message.startswith("mm:"):
            self.action.emit(message)
        # suppress all other console noise silently


# A fetch that outlives the dialog it was started from. Closing the dialog
# while one is in flight would otherwise collect the QThread mid-request --
# "QThread: Destroyed while thread is still running", and sometimes a crash.
# The dialog disconnects its slots on close and leaves the request to finish
# into nothing; this set is what keeps it alive until it does.
_live_model_workers = set()

# OpenRouter publishes its catalogue to anyone, so Load works there before a
# key has been pasted -- which is exactly when somebody is shopping for a
# model. Groq and Gemini answer the listing only for an authenticated caller.
_KEY_REQUIRED = ("groq", "gemini")


class ModelListWorker(QThread):
    """Fetches one provider's model list off the UI thread.

    The dialog is modal, so a blocking request here would freeze the whole
    window for as long as the provider takes to answer -- and OpenRouter
    answers with 466 models.
    """

    done  = Signal(str, list)   # provider key, [{"id", "tip"}]
    error = Signal(str, str)    # provider key, message

    def __init__(self, provider: str, api_key: str, host: str, parent=None):
        super().__init__(parent)
        self.provider = provider
        self.api_key  = api_key
        self.host     = host

    def run(self):
        try:
            self.done.emit(
                self.provider,
                list_models(self.provider, self.api_key, self.host),
            )
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            # requests copies the request into the exceptions it raises. None
            # of these endpoints carries the key in its URL, but a redirect or
            # a future endpoint could -- and this message goes on screen.
            if self.api_key:
                msg = msg.replace(self.api_key, "<api key>")
            self.error.emit(self.provider, msg)


class LLMSettingsDialog(kit.Window):
    def __init__(self, parent=None):
        super().__init__("LLM Settings", parent, large=False)
        self.setMinimumWidth(560)

        cfg = load_llm_config()
        layout = self.col
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)

        self.ed_openrouter = self._add_key_row(form, "OpenRouter API key", cfg.get("openrouter_api_key", ""),
                                               "https://openrouter.ai/keys")
        self.ed_groq = self._add_key_row(form, "Groq API key", cfg.get("groq_api_key", ""),
                                         "https://console.groq.com/keys")
        self.ed_gemini = self._add_key_row(form, "Gemini API key", cfg.get("gemini_api_key", ""),
                                           "https://aistudio.google.com/app/apikey")

        self.ed_ollama_host = QLineEdit(cfg.get("ollama_host", "http://localhost:11434"))
        form.addRow("Ollama host", self.ed_ollama_host)

        # Each model field is an editable combo with a Load button beside it:
        # click Load and the provider is asked what it serves right now. Typing
        # a name by hand still works -- Ollama's models are local and a private
        # deployment may not be in any list -- so the list is an offer, never a
        # restriction.
        self._model_boxes   = {}
        self._load_buttons  = {}
        self._model_workers = {}

        self.ed_ollama_model = self._add_model_row(
            form, "Ollama model", "ollama",
            cfg.get("ollama_model", DEFAULT_OLLAMA_MODEL))
        self.ed_openrouter_model = self._add_model_row(
            form, "OpenRouter model", "openrouter",
            cfg.get("openrouter_model", DEFAULT_OPENROUTER_MODEL))
        self.ed_groq_model = self._add_model_row(
            form, "Groq model", "groq",
            cfg.get("groq_model", DEFAULT_GROQ_MODEL))
        self.ed_gemini_model = self._add_model_row(
            form, "Gemini model", "gemini",
            cfg.get("gemini_model", DEFAULT_GEMINI_MODEL))

        self.cbo_translate = QComboBox()
        for key, label in PROVIDERS:
            self.cbo_translate.addItem(label, key)
        saved = cfg.get("translate_provider", "gemini")
        idx = self.cbo_translate.findData(saved)
        if idx >= 0:
            self.cbo_translate.setCurrentIndex(idx)
        form.addRow("Translate with", self.cbo_translate)

        layout.addLayout(form)

        # Says what the last Load found; empty until one is pressed.
        self._lbl_models = kit.label("", "3", wrap=True)
        layout.addWidget(self._lbl_models)
        layout.addLayout(kit.line(None, kit.button("Cancel", slot=self.reject),
                                  kit.button("Save", slot=self.on_save, kind="primary")))

    @staticmethod
    def _add_key_row(form, label: str, key: str, page: str) -> QLineEdit:
        """A field for a key, unseen, and the page of the provider that hands them out."""
        field = QLineEdit(key, echoMode=QLineEdit.Password)
        form.addRow(label, kit.line((field, 1), kit.button("Get key", "link-2", tip=page, slot=lambda: (
            QDesktopServices.openUrl(QUrl(page))))))
        return field

    # ── Model lists ───────────────────────────────────
    def _add_model_row(self, form, label: str, provider: str, current: str):
        """One editable model combo plus the Load button that fills it."""
        combo = QComboBox()
        combo.setEditable(True)
        # Nothing is added to the list by typing: the text is free-form and is
        # read straight off the edit, so an accidental Enter must not grow the
        # list with half-typed names.
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.setMinimumWidth(240)
        combo.setCurrentText(current)
        comp = combo.completer()
        if comp is not None:
            # OpenRouter alone lists 466 models; scrolling that is hopeless,
            # but typing "oss" should still reach openai/gpt-oss-120b.
            comp.setCompletionMode(QCompleter.PopupCompletion)
            comp.setFilterMode(Qt.MatchContains)
            comp.setCaseSensitivity(Qt.CaseInsensitive)

        btn = kit.button("Load", "arrow-down", lambda: self._load_models(provider),
                         f"Ask {provider} which models it serves right now")
        form.addRow(label, kit.line((combo, 1), btn))

        self._model_boxes[provider]  = combo
        self._load_buttons[provider] = btn
        return combo

    def _provider_key_edit(self, provider: str):
        """The key box whose contents a provider is sent, if it has one."""
        return {
            "openrouter": self.ed_openrouter,
            "groq":       self.ed_groq,
            "gemini":     self.ed_gemini,
        }.get(provider)

    def _load_models(self, provider: str):
        worker = self._model_workers.get(provider)
        if worker is not None and worker.isRunning():
            return

        # The key as currently typed, not the saved one: somebody who has just
        # pasted a fresh key expects Load to use it without saving first.
        edit = self._provider_key_edit(provider)
        api_key = edit.text().strip() if edit is not None else ""
        if provider in _KEY_REQUIRED and not api_key:
            QMessageBox.warning(
                self, "No API key",
                f"Paste the {provider} API key first — the list of models "
                "comes from the provider, and it needs the key to answer.\n\n"
                "Use Get key on that row if you do not have one yet.",
            )
            return

        btn = self._load_buttons[provider]
        btn.setEnabled(False)
        self._lbl_models.setText(f"Asking {provider} for its model list…")

        worker = ModelListWorker(
            provider, api_key, self.ed_ollama_host.text().strip()
        )
        worker.done.connect(self._on_models)
        worker.error.connect(self._on_models_error)
        worker.finished.connect(lambda: _live_model_workers.discard(worker))
        self._model_workers[provider] = worker
        _live_model_workers.add(worker)
        worker.start()

    def _reset_load_btn(self, provider: str):
        btn = self._load_buttons.get(provider)
        if btn is not None:
            btn.setEnabled(True)

    def _on_models(self, provider: str, models: list):
        self._reset_load_btn(provider)
        combo = self._model_boxes.get(provider)
        if combo is None:
            return
        if not models:
            self._lbl_models.setText(
                f"{provider} returned no usable text model."
            )
            return

        # Whatever is configured stays configured. The saved name may be a
        # private deployment the listing does not mention, and replacing it
        # silently would change which model the app uses without being asked.
        keep = combo.currentText().strip()
        combo.blockSignals(True)
        combo.clear()
        for m in models:
            combo.addItem(m["id"])
            if m.get("tip"):
                combo.setItemData(combo.count() - 1, m["tip"], Qt.ToolTipRole)
        idx = combo.findText(keep, Qt.MatchFixedString)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.setCurrentText(keep)
        combo.blockSignals(False)

        here = " (still set, not in the list)" if idx < 0 and keep else ""
        self._lbl_models.setText(
            f"{provider}: {len(models)} models — current is "
            f"{keep or '(empty)'}{here}. Hover an entry for its context size."
        )
        combo.showPopup()

    def _on_models_error(self, provider: str, message: str):
        self._reset_load_btn(provider)
        self._lbl_models.setText(f"{provider}: could not load the model list.")
        hint = ""
        if provider == "ollama":
            hint = ("\n\nOllama answers on the host above, and only while it is "
                    "running. Start it, or check the host.")
        elif "401" in message or "403" in message:
            hint = "\n\nThe provider refused the key. Check it, or get a new one."
        QMessageBox.warning(
            self, f"Could not load {provider} models", f"{message}{hint}"
        )

    def done(self, result):
        """Let a fetch in flight finish into nothing instead of being killed."""
        for worker in self._model_workers.values():
            try:
                worker.done.disconnect()
                worker.error.disconnect()
            except (RuntimeError, TypeError):
                pass          # never connected, or already gone
        self._model_workers.clear()
        super().done(result)

    def on_save(self):
        cfg = load_llm_config()
        cfg["openrouter_api_key"]  = self.ed_openrouter.text().strip()
        cfg["groq_api_key"]        = self.ed_groq.text().strip()
        cfg["gemini_api_key"]      = self.ed_gemini.text().strip()
        cfg["ollama_host"]         = self.ed_ollama_host.text().strip() or "http://localhost:11434"
        cfg["ollama_model"]        = self.ed_ollama_model.currentText().strip() or DEFAULT_OLLAMA_MODEL
        cfg["openrouter_model"]    = self.ed_openrouter_model.currentText().strip() or DEFAULT_OPENROUTER_MODEL
        cfg["groq_model"]          = self.ed_groq_model.currentText().strip() or DEFAULT_GROQ_MODEL
        cfg["gemini_model"]        = self.ed_gemini_model.currentText().strip() or DEFAULT_GEMINI_MODEL
        cfg["translate_provider"]  = self.cbo_translate.currentData()
        try:
            save_llm_config(cfg)
            QMessageBox.information(self, "Saved", f"Saved to:\n{get_config_path()}")
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Save failed", f"{type(e).__name__}: {e}")


# ── Worker: dịch sang tiếng Việt ─────────────────────────────────
class TranslateWorker(QThread):
    done  = Signal(str)
    error = Signal(str)

    def __init__(self, text: str, provider: str):
        super().__init__()
        self.text     = text
        self.provider = provider

    def run(self):
        try:
            client = create_llm_client(self.provider)
            prompt = (
                "Translate the following technical document analysis into Vietnamese.\n"
                "RULES:\n"
                "- Keep ALL technical English terms as-is "
                "(e.g., trip, interlock, bearing, rotor, valve, RPM, bar, °C, ISO, IEC, etc.)\n"
                "- Only translate the explanatory text, descriptions, and analysis\n"
                "- Preserve all formatting: headings, bullet points, section numbers, ⚠️ symbols\n"
                "- Do NOT add or remove any content\n\n"
                f"{self.text}"
            )
            self.done.emit(client.generate(prompt))
        except Exception as e:
            self.error.emit(str(e))


# ── Helpers lưu/load summary ─────────────────────────────────────
def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))

def _load_summaries() -> dict:
    if not os.path.exists(paths.SUMMARIES_FILE):
        return {}
    try:
        with open(paths.SUMMARIES_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _save_summary(file_path: str, html: str):
    data = _load_summaries()
    data[_norm(file_path)] = html
    tmp = paths.SUMMARIES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, paths.SUMMARIES_FILE)


class _Map(NamedTuple):
    """The mind map that is shown."""
    page: str                       # its HTML
    title: str                      # what it is of
    path: str = ""                  # the file it was made of
    notebook: str = ""              # or the id of the notebook it was made in


_NO_FILE = "Click a PDF in the list to read it here."


def _told(text: str, ink: str = "ink3") -> str:
    """A page that says one thing, where a file or a mind map will stand."""
    c = themes.now()
    return (f"<body style='background:{c.card}; color:{getattr(c, ink)}; font:14px Segoe UI,sans-serif; padding:10px'>"
            f"{escape(text)}</body>")


# ── Widget chính ─────────────────────────────────────────────────
class PdfPreviewWidget(QWidget):
    ask_notebook = Signal(str, str, str)        # about this node of a mind map: the _Map's path, its notebook

    def __init__(self, parent=None):
        super().__init__(parent)
        self._path             = None
        self._translate_worker = None
        self._original_text    = None
        self._translated_text  = None
        self._is_translated    = False
        self._map: _Map | None = None
        self._goes             = itertools.count()      # to a page of the file
        self.setMinimumWidth(300)
        self.setFocusPolicy(Qt.WheelFocus)
        self._setup_ui()

    def _setup_ui(self):
        """The pages of the file, or the notes on it, under one line of buttons."""
        self.parts = kit.Segments([("page", "Page", "The pages of the file"),
                                   ("notes", "Notes", "Your notes on the file, its summary and its mind map")])
        self.parts.picked.connect(self._show_part)
        self.btn_find = kit.button("Find", "search", self._toggle_pdf_search, "Find text in the file (Ctrl+F)",
                                   "quiet", checkable=True)
        self.btn_save = kit.button("Save notes", slot=self._save_note, kind="quiet",
                                   tip="They are saved by themselves when another file is opened")
        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_page())
        self._stack.addWidget(self._build_notes())

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        col.addLayout(kit.line(self.parts, None, self.btn_find, self.btn_save, margins=(0, 2, 0, 0)))
        col.addWidget(self._stack, 1)
        self._show_part("page")
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._on_find_shortcut)

    def _build_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        self._pdf_search_edit = QLineEdit(placeholderText="Find in the file…")
        self._pdf_search_edit.returnPressed.connect(self._pdf_find_next)
        self._pdf_search_edit.textChanged.connect(lambda t: self.pdf_view.page().findText(t))
        self._pdf_match_label = kit.label("", "3")
        self._pdf_search_bar = QWidget()
        self._pdf_search_bar.setLayout(kit.line(
            (self._pdf_search_edit, 1), self._pdf_match_label,
            kit.button("", "arrow-up", self._pdf_find_prev, "Previous (Shift+Enter)", "quiet"),
            kit.button("", "arrow-down", self._pdf_find_next, "Next (Enter)", "quiet"),
            kit.button("", "x", self._toggle_pdf_search, "Close (Esc)", "quiet"), gap=4))
        for keys, slot in (("Shift+Return", self._pdf_find_prev), ("Esc", self._toggle_pdf_search)):
            QShortcut(QKeySequence(keys), self._pdf_search_edit, activated=slot, context=Qt.WidgetShortcut)
        self._pdf_search_bar.setVisible(False)
        col.addWidget(self._pdf_search_bar)

        self.pdf_view = QWebEngineView()
        self.pdf_view.settings().setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, True)
        self.pdf_view.settings().setAttribute(QWebEngineSettings.WebAttribute.PdfViewerEnabled, True)
        self.pdf_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.pdf_view.customContextMenuRequested.connect(self._show_pdf_context_menu)
        self.pdf_view.setHtml(_told(_NO_FILE))
        col.addWidget(self.pdf_view, 1)
        return page

    def _build_notes(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        self.cbo_font_size = QComboBox(toolTip="Size of the letters")
        self.cbo_font_size.addItems([str(s) for s in range(8, 32)])
        self.cbo_font_size.setCurrentText("15")
        self.cbo_font_size.currentTextChanged.connect(self._change_font_size)
        self.btn_bold = kit.button("B", slot=self._toggle_bold, tip="Bold", kind="quiet", checkable=True)
        self.btn_italic = kit.button("I", slot=self._toggle_italic, tip="Italic", kind="quiet", checkable=True)
        for btn, change in ((self.btn_bold, QFont.setBold), (self.btn_italic, QFont.setItalic)):
            font = btn.font()
            change(font, True)
            btn.setFont(font)
        self.btn_translate = kit.button("Vietnamese", "globe", self._toggle_translate,
                                        "The summary in Vietnamese, or in English again", "quiet")
        self.btn_nlm_summary = kit.button("Summary", "notebook-pen", self._nlm_summarize,
                                          "Let NotebookLM summarize the file; the notebook made for it is deleted again", "quiet")
        self.btn_mind_map = kit.button("Mind map", "network", self._toggle_map,
                                       "Let NotebookLM draw a mind map of the file, or hide it", "quiet")
        self.btn_regen_map = kit.button("", "refresh-cw", lambda: self.map_file(anew=True), "Draw the mind map again", "quiet")
        self.btn_fullscreen_map = kit.button("", "expand", self._open_map,
                                             "The mind map in a window of its own", "quiet")
        tools = kit.Flow(2, 2)
        for tool in (self.cbo_font_size, self.btn_bold, self.btn_italic,
                     kit.button("", "image", self._insert_image, "Insert a picture", "quiet"),
                     self.btn_translate, self.btn_nlm_summary, self.btn_mind_map,
                     self.btn_regen_map, self.btn_fullscreen_map):
            tools.addWidget(tool)
        col.addLayout(tools)

        # The notes, over the mind map once there is one
        self._notes_splitter = QSplitter(Qt.Vertical)
        self._notes_splitter.setHandleWidth(8)
        self.txt_summary = RichTextEdit()
        self.txt_summary.setPlaceholderText(
            "No notes yet. Write your own here, or let NotebookLM summarize the file with Summary.")
        font = self.txt_summary.font()
        font.setPointSize(11)
        self.txt_summary.setFont(font)
        self._notes_splitter.addWidget(self.txt_summary)
        self._web_view = QWebEngineView()
        self._mm_page = MindMapPage(self._web_view)
        self._mm_page.action.connect(self._on_map_action)
        self._web_view.setPage(self._mm_page)
        self._web_view.setContextMenuPolicy(Qt.NoContextMenu)
        self._notes_splitter.addWidget(self._web_view)
        self._notes_splitter.setStretchFactor(0, 2)
        self._notes_splitter.setStretchFactor(1, 3)
        col.addWidget(self._notes_splitter, 1)
        self._show_map_tools(False)
        self._forget_summary()
        return page

    def _show_part(self, part: str):
        self._stack.setCurrentIndex(0 if part == "page" else 1)
        self.btn_find.setVisible(part == "page")
        self.btn_save.setVisible(part == "notes")

    def _show_map_tools(self, on: bool):
        """The mind map and the buttons that work on it. Only one of a file is made again."""
        self._web_view.setVisible(on)
        self.btn_regen_map.setVisible(on and self._map is not None and bool(self._map.path))
        self.btn_fullscreen_map.setVisible(on and self._map is not None)

    def _forget_summary(self):
        """There is none to translate."""
        self._original_text = self._translated_text = None
        self._is_translated = False
        self.btn_translate.setText("Vietnamese")
        self.btn_translate.setEnabled(False)

    def _on_find_shortcut(self):
        if self.parts.key() == "page":
            self._toggle_pdf_search()

    def _toggle_pdf_search(self):
        on = self._pdf_search_bar.isHidden()
        self._pdf_search_bar.setVisible(on)
        self.btn_find.setChecked(on)
        if on:
            self._pdf_search_edit.setFocus()
            self._pdf_search_edit.selectAll()
        else:
            self.pdf_view.page().findText("")
            self._pdf_match_label.setText("")

    def _pdf_find_next(self):
        text = self._pdf_search_edit.text()
        self.pdf_view.page().findText(
            text, QWebEnginePage.FindFlags(), self._on_find_result
        )

    def _pdf_find_prev(self):
        text = self._pdf_search_edit.text()
        self.pdf_view.page().findText(
            text,
            QWebEnginePage.FindFlag.FindBackward,
            self._on_find_result,
        )

    def _on_find_result(self, result) -> None:
        n = result.numberOfMatches()
        if n == 0:
            self._pdf_match_label.setText("No match" if self._pdf_search_edit.text() else "")
        else:
            self._pdf_match_label.setText(f"{result.activeMatch()}/{n}")

    def _show_pdf_context_menu(self, pos):
        """Hiển thị menu ngữ cảnh tối giản cho PDF viewer."""
        menu = QMenu(self)
        copy_action = menu.addAction(icons.icon("copy"), "Copy")
        copy_action.triggered.connect(lambda: self.pdf_view.page().triggerAction(QWebEnginePage.Copy))
        copy_action.setEnabled(self.pdf_view.page().hasSelection())
        menu.addSeparator()
        find_action = menu.addAction(icons.icon("search"), "Find…\tCtrl+F")
        find_action.triggered.connect(self._toggle_pdf_search)
        menu.exec(self.pdf_view.mapToGlobal(pos))

    # ── Load file ────────────────────────────────────────────────
    def load(self, path: str):
        if not path or not path.lower().endswith(".pdf"):
            self.clear()
            return
        if not long_paths.exists(path):
            self.clear()
            return
        if path == self._path:
            return                          # clicked again: the page and the notes stay as they are
        # Auto-save ghi chú file cũ trước khi chuyển
        if self._path:
            self._save_note(silent=True)
        try:
            self._forget_summary()
            self._path = path
            url = QUrl.fromLocalFile(long_paths.openable(path))
            self.pdf_view.setUrl(url)
            self._load_existing_summary(path)
        except Exception:
            self.clear()

    def clear(self):
        if self._path:
            self._save_note(silent=True)
        self._path     = None
        self._forget_summary()
        self.pdf_view.setHtml(_told(_NO_FILE))
        self.txt_summary.clear()

    def goto_page(self, page_num: int):
        if self._path:
            url = QUrl.fromLocalFile(self._path)
            url.setQuery(str(next(self._goes)))         # a viewer that has the file open would not move
            url.setFragment(f"page={page_num + 1}")
            self.pdf_view.setUrl(url)

    # ── Font & format ────────────────────────────────────────────
    def _change_font_size(self, size: str):
        fmt = QTextCharFormat()
        fmt.setFontPointSize(float(size))
        self.txt_summary.mergeCurrentCharFormat(fmt)
        self.txt_summary.setFocus()

    def _toggle_bold(self):
        fmt = QTextCharFormat()
        fmt.setFontWeight(QFont.Bold if self.btn_bold.isChecked() else QFont.Normal)
        self.txt_summary.mergeCurrentCharFormat(fmt)
        self.txt_summary.setFocus()

    def _toggle_italic(self):
        fmt = QTextCharFormat()
        fmt.setFontItalic(self.btn_italic.isChecked())
        self.txt_summary.mergeCurrentCharFormat(fmt)
        self.txt_summary.setFocus()

    def _insert_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select image", "", "Images (*.png *.jpg *.jpeg *.bmp)"
        )
        if path:
            import base64
            ext = os.path.splitext(path)[1].lower().lstrip(".")
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            cursor = self.txt_summary.textCursor()
            cursor.insertHtml(f'<img src="data:image/{ext};base64,{b64}">')

    # ── Save / Load ──────────────────────────────────────────────
    def _load_existing_summary(self, path: str):
        data = _load_summaries()
        html = data.get(_norm(path), "")
        if html:
            self.txt_summary.setHtml(html)
        else:
            self.txt_summary.clear()

    def _save_note(self, silent: bool = False):
        if not self._path:
            return
        html = self.txt_summary.toHtml()
        _save_summary(self._path, html)
        if not silent:
            kit.say(self, "Notes saved", 2000)

    def _toggle_translate(self):
        if not self._original_text:
            return
        if self._is_translated:
            self.txt_summary.setPlainText(self._original_text)
            self._is_translated = False
            self.btn_translate.setText("Vietnamese")
        else:
            if self._translated_text:
                # Dùng cache, không gọi API
                self.txt_summary.setPlainText(self._translated_text)
                self._is_translated = True
                self.btn_translate.setText("English")
            else:
                self.btn_translate.setEnabled(False)
                self.btn_translate.setText("Translating…")
                provider = load_llm_config().get("translate_provider", "gemini")
                self._translate_worker = TranslateWorker(self._original_text, provider)
                self._translate_worker.done.connect(self._on_translate_done)
                self._translate_worker.error.connect(self._on_translate_error)
                self._translate_worker.start()

    def _on_translate_done(self, result: str):
        self._translated_text = result
        self.txt_summary.setPlainText(result)
        self._is_translated = True
        self.btn_translate.setEnabled(True)
        self.btn_translate.setText("English")

    def _on_translate_error(self, msg: str):
        self.txt_summary.setPlainText(f"Translation error: {msg}")
        self.btn_translate.setEnabled(True)
        self.btn_translate.setText("Vietnamese")

    def _nlm_summarize(self):
        if not self._path or not signed_in(self):
            return
        self.btn_nlm_summary.setEnabled(False)
        self.btn_nlm_summary.setText("Summarizing…")
        self.txt_summary.setPlainText("Uploading to NotebookLM and generating summary…")
        run(NLMAutoSummarizeWorker(self._path), done=self._on_nlm_done, error=self._on_nlm_error)

    def _on_nlm_done(self, text: str):
        self._forget_summary()
        self._original_text = text
        self.btn_translate.setEnabled(True)
        self.txt_summary.setPlainText(text)
        self.btn_nlm_summary.setEnabled(True)
        self.btn_nlm_summary.setText("Summary")

    def _on_nlm_error(self, msg: str):
        self.txt_summary.setPlainText(f"NotebookLM error: {msg}")
        self.btn_nlm_summary.setEnabled(True)
        self.btn_nlm_summary.setText("Summary")

    # ── Mind map ─────────────────────────────────────────────────
    @staticmethod
    def _map_file(path: str) -> str:
        """Where the mind map of a file is kept once it was made."""
        os.makedirs(paths.MINDMAP_DIR, exist_ok=True)
        return os.path.join(paths.MINDMAP_DIR, hashlib.md5(path.encode()).hexdigest()[:12] + ".html")

    def _toggle_map(self):
        if self._web_view.isVisible() and self._map is not None and self._map.path == self._path:
            self._show_map_tools(False)
        else:
            self.map_file()

    def map_file(self, anew: bool = False):
        """Show the mind map of the file that is open; NotebookLM makes it the first time, and again
        when it is asked for `anew`."""
        path = self._path
        if not path:
            return kit.say(self, "Open a PDF first.")
        kept, title = self._map_file(path), os.path.basename(path)
        if os.path.isfile(kept) and not anew:
            with open(kept, encoding="utf-8") as f:
                return self._show_map(_Map(f.read(), title, path))

        def done(page: str):
            with open(kept, "w", encoding="utf-8") as f:
                f.write(page)
            self._show_map(_Map(page, title, path))
        if signed_in(self):
            self._make_map(MindMapWorker(path, self._language()), done)

    def map_source(self, notebook: str, source: str, title: str):
        """Let NotebookLM make the mind map of a source of one of its notebooks, and show it."""
        if signed_in(self):
            self._make_map(MindMapWorkerOnline(notebook, title, source, self._language()),
                           lambda page: self.show_map(page, title, notebook))

    def show_map(self, page: str, title: str, notebook: str):
        """Show one that was made in a notebook."""
        self._show_map(_Map(page, title, notebook=notebook))

    def _language(self) -> str:
        notebooks = getattr(self.window(), "notebooklm_widget", None)
        return notebooks.language if notebooks is not None else "en"

    def _make_map(self, job, done):
        self._map = None
        self.btn_mind_map.setEnabled(False)
        self.btn_mind_map.setText("Drawing…")
        self._web_view.setHtml(_told("Drawing the mind map…"))
        self._reveal_map()
        run(job, done=done, error=lambda why: self._web_view.setHtml(_told(f"The mind map could not be made: {why}", "red")),
            finished=lambda: (self.btn_mind_map.setEnabled(True), self.btn_mind_map.setText("Mind map")))

    def _show_map(self, map_: _Map):
        self._map = map_
        self._web_view.setHtml(mind_map.redrawn(map_.page))
        self._reveal_map()

    def restyle(self):
        """The colours have changed: a web page has its own."""
        if self._path is None:
            self.pdf_view.setHtml(_told(_NO_FILE))
        if self._map is not None:
            self._web_view.setHtml(mind_map.redrawn(self._map.page))

    def _reveal_map(self):
        self._show_map_tools(True)
        total = self._notes_splitter.height()
        self._notes_splitter.setSizes([max(100, total // 2), max(200, total // 2)])
        self.parts.choose("notes")

    def _on_map_action(self, action: str):
        """What was asked for in the mind map: "mm:ask:<node>" or "mm:page:<number, from 1>"."""
        _mm, what, more = action.split(":", 2)
        if what == "ask":
            self.ask_notebook.emit(more, self._map.path, self._map.notebook)
        elif what == "page":
            path = self._map.path or _lookup_source_path(self._map.title) or self._path
            if path and long_paths.exists(path):
                if path != self._path:
                    self.load(path)
                self.goto_page(int(more) - 1)

    def _open_map(self):
        """The mind map in a window as large as the screen."""
        window = kit.Window("Mind map: " + self._map.title, self)
        window.col.setContentsMargins(0, 0, 0, 0)
        view = QWebEngineView()
        shown = MindMapPage(view)
        shown.action.connect(lambda action: (window.accept(), self._on_map_action(action)))
        view.setPage(shown)
        view.setContextMenuPolicy(Qt.NoContextMenu)
        view.setHtml(mind_map.redrawn(self._map.page))
        window.col.addWidget(view)
        window.showMaximized()
        window.exec()
        window.deleteLater()

    def closeEvent(self, event):
        if self._path:
            self._save_note(silent=True)
        super().closeEvent(event)
