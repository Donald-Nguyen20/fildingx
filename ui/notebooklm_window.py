"""
ui/notebooklm_window.py — what the NotebookLM tab asks of Google: one job, a QThread, for each thing.

The tab itself is ui/notebooklm_tab.py; the file preview and File Search start jobs of their
own. Which file on this PC a source was made from is kept here too (nlm_source_map.json).
"""
import asyncio
import logging
import os
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ui import mind_map

# The files that can be added to a notebook. (A whole folder may hold more kinds, BatchAddSourceWorker.)
SOURCES = (".pdf", ".txt", ".doc", ".docx", ".pptx", ".md")


def _load_source_map() -> dict:
    """Load nlm_source_map.json. Returns {} nếu chưa có hoặc lỗi.
    Hỗ trợ cả format cũ {"name": "path"} và mới {"name": {"path":..., "notebooks":[...]}}.
    """
    import json
    try:
        from paths import NLM_SOURCE_MAP
        with open(NLM_SOURCE_MAP, "r", encoding="utf-8") as f:
            raw = json.load(f)
        # Migrate format cũ
        migrated = {}
        for k, v in raw.items():
            if isinstance(v, str):
                migrated[k] = {"path": v, "notebooks": []}
            else:
                migrated[k] = v
        return migrated
    except Exception:
        return {}


def _save_source_map(src_map: dict):
    """Ghi nlm_source_map.json, bỏ các entry file không còn tồn tại."""
    import json
    try:
        from paths import NLM_SOURCE_MAP
        # Loại entry path không hợp lệ
        clean = {k: v for k, v in src_map.items()
                 if isinstance(v, dict) and os.path.isfile(v.get("path", ""))}
        with open(NLM_SOURCE_MAP, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _upsert_source_map(source_title: str, file_path: str, notebook_id: str = ""):
    """Thêm hoặc cập nhật entry trong source map."""
    src_map = _load_source_map()
    entry = src_map.get(source_title, {"path": file_path, "notebooks": []})
    entry["path"] = file_path
    if notebook_id and notebook_id not in entry.get("notebooks", []):
        entry.setdefault("notebooks", []).append(notebook_id)
    src_map[source_title] = entry
    _save_source_map(src_map)


def _forget_notebooks(gone: set):
    """Drop deleted notebooks from the upload records in nlm_source_map.json.

    The folder upload skips a file whose name is recorded against a notebook,
    so a record still naming a deleted notebook made a later upload of the
    same files skip them all, and numbered its notebooks from the wrong Part."""
    if not gone:
        return
    src_map = _load_source_map()
    changed = False
    for entry in src_map.values():
        nbs = entry.get("notebooks") or []
        keep = [n for n in nbs if n not in gone]
        if len(keep) != len(nbs):
            entry["notebooks"] = keep
            changed = True
    if changed:
        _save_source_map(src_map)


def _lookup_source_path(source_title: str) -> str | None:
    """Tìm đường dẫn local từ tên source. Trả None nếu không có."""
    src_map = _load_source_map()
    t = source_title.lower().strip()

    def _try(key: str) -> dict | None:
        return src_map.get(key)

    # 1. Exact match
    entry = _try(source_title)
    # 2. Case-insensitive
    if not entry:
        entry = next((v for k, v in src_map.items() if k.lower() == t), None)
    # 3. NbLM bỏ extension → thêm lại .pdf rồi thử
    if not entry:
        entry = _try(source_title + ".pdf") or next(
            (v for k, v in src_map.items() if k.lower() == t + ".pdf"), None
        )
    # 4. Key có extension nhưng title không có → bỏ extension của key
    if not entry:
        entry = next(
            (v for k, v in src_map.items()
             if os.path.splitext(k)[0].lower() == t), None
        )
    # 5. Partial match — title là phần đầu của key (NbLM cắt ngắn)
    if not entry:
        entry = next(
            (v for k, v in src_map.items()
             if k.lower().startswith(t) or t.startswith(k.lower().rstrip(".pdf").rstrip())), None
        )
    if not entry:
        return None
    path = entry.get("path", "")
    return path if os.path.isfile(path) else None


def is_nlm_logged_in() -> bool:
    """Kiểm tra file storage_state.json đã tồn tại chưa (tức là đã login)."""
    try:
        from notebooklm.paths import get_storage_path
        return get_storage_path().exists()
    except Exception:
        return False


def is_auth_error(why: str) -> bool:
    """Whether a job failed because the sign-in has expired or was lost."""
    why = why.lower()
    return any(word in why for word in (
        "401", "403", "unauthorized", "authentication", "login", "session", "expired", "cookie", "credential", "auth",
        "not logged", "signed out", "access denied", "forbidden", "unauthenticated", "token", "permission"))


def _run_async(coro):
    """Chạy coroutine trong thread hiện tại."""
    return asyncio.run(coro)


# chat.ask gives up when NotebookLM sends no byte for this long. The library's
# own window is 180 s; a question on a large notebook stalled past it, and the
# same question asked again answered in 70 s. A stalled stream rarely recovers,
# so the window is wider but finite and a stalled question is asked once more:
# about ten minutes at most in all, since the tab has no Stop for a question.
_CHAT_READ_WINDOW = 300
_CHAT_TRIES = 2
# Check all asks this many notebooks at a time rather than every ticked one at
# once, which piles them all onto NotebookLM together.
_CHAT_PARALLEL = 4


def _nlm_chat_client():
    """NotebookLMClient.from_storage() with the wider chat window."""
    from notebooklm import NotebookLMClient
    return NotebookLMClient.from_storage(chat_timeout=_CHAT_READ_WINDOW)


def _is_chat_stall(exc: Exception) -> bool:
    """True when chat.ask gave up on an answer stream that sent nothing."""
    import httpx
    return isinstance(getattr(exc, "original_error", None), httpx.ReadTimeout)


async def _nlm_ask(client, notebook_id: str, question: str, **kwargs):
    """client.chat.ask, asked once more if the answer stream stalls.

    The library never retries a chat read timeout itself, because the question
    may already have reached the notebook; asking again only adds a turn to the
    notebook's conversation."""
    for attempt in range(_CHAT_TRIES):
        try:
            return await client.chat.ask(notebook_id, question, **kwargs)
        except Exception as e:
            if not _is_chat_stall(e):
                raise
            if attempt + 1 >= _CHAT_TRIES:
                # The library's own text advises CLI flags this app has none of.
                raise RuntimeError(
                    f"NotebookLM sent nothing for {_CHAT_READ_WINDOW} s, {_CHAT_TRIES} times "
                    "running: its server is stalling on this notebook. Ask again in a "
                    "minute, or open the notebook on notebooklm.google.com.") from e


# The marks of the sources in an answer: " [3]", " [1, 2]", " [4-6]".
_CITES_RE = re.compile(r" ?\[(\d{1,4}(?:\s*[-–]\s*\d{1,4})?(?:\s*,\s*\d{1,4}(?:\s*[-–]\s*\d{1,4})?)*)\]")


def each_citation(text: str, count: int, say) -> str:
    """The text with say(numbers) in place of every mark of its sources, which are 1 to `count`.
    A bracket that holds any other number, "[0-100]", is words of a document and stays."""
    def one(m: re.Match) -> str:
        numbers = []
        for part in m[1].split(","):
            first, _dash, last = part.replace("–", "-").partition("-")
            numbers += range(int(first), int(last or first) + 1)
        return say(numbers) if numbers and min(numbers) > 0 and max(numbers) <= count else m[0]
    return _CITES_RE.sub(one, text)


def _cited(answer: str, references: list, titles: dict) -> tuple:
    """(the answer, its sources as [{"text": the passage, "source": the document}]). NotebookLM gives a
    passage a new number each time it cites it, and some numbers have nothing behind them; here
    each passage comes once and the answer is numbered anew: its [3] is the third source."""
    sources, places, new = [], {}, {}
    for number, ref in enumerate(references or [], 1):
        passage = (ref.cited_text or "").strip(), titles.get(ref.source_id, "")
        if not any(passage):
            continue
        if passage not in places:
            sources.append({"text": passage[0], "source": passage[1]})
            places[passage] = len(sources)
        new[ref.citation_number or number] = places[passage]

    def renumber(numbers: list) -> str:
        kept = dict.fromkeys(new[n] for n in numbers if n in new)
        return f" [{', '.join(map(str, kept))}]" if kept else ""
    return each_citation(answer, max(new, default=0), renumber), sources


async def _nlm_answer(client, notebook_id: str, question: str) -> tuple:
    """What a notebook answers, as _cited gives it."""
    result = await _nlm_ask(client, notebook_id, question)
    try:
        titles = {s.id: s.title or "" for s in await client.sources.list(notebook_id)}
    except Exception:
        titles = {}             # the answer counts; its sources go without names
    return _cited(result.answer, result.references, titles)


def _patch_notebooklm_infographic():
    """Add a fallback to how notebooklm-py finds an infographic's image URL.

    The library reads the URL from fixed positions in the artifact row, which
    may not match the current API response: wait_for_completion then times out
    and download_infographic fails, even when the server marks the artifact as
    COMPLETED. ArtifactRow.infographic_url is the one property the waiting, the
    list and the download all read it through, so a recursive search added
    there covers the three.

    The class is private to the library and has moved before (0.8.6 no longer
    had it where 0.8.0 did, and the patch stopped applying without a word), so
    a failure is logged: check this import whenever the library is upgraded.
    """
    try:
        from notebooklm._web.rows.artifacts import ArtifactRow

        _orig_url = ArtifactRow.infographic_url
        if not isinstance(_orig_url, property):
            raise TypeError("ArtifactRow.infographic_url is no longer a property")

        def _deep_find_url(obj, depth=0):
            """Recursively search for an image-like http URL."""
            if depth > 14:
                return None
            if isinstance(obj, str) and obj.startswith(("http://", "https://")):
                low = obj.lower()
                if any(x in low for x in ('.png', '.jpg', '.jpeg', '.webp',
                                           'image/', 'ais.google', 'lh3.google',
                                           'storage.googleapis')):
                    return obj
            if isinstance(obj, list):
                for item in reversed(obj):
                    r = _deep_find_url(item, depth + 1)
                    if r:
                        return r
            return None

        def _infographic_url_with_fallback(self):
            try:
                url = _orig_url.fget(self)
            except Exception:
                # The row's shape drifted, which is what the search is for;
                # if it finds nothing either, the library's own error stands.
                url = _deep_find_url(self._raw)
                if url:
                    return url
                raise
            return url or _deep_find_url(self._raw)

        ArtifactRow.infographic_url = property(_infographic_url_with_fallback)

    except Exception as e:  # never break the app over it
        logging.getLogger(__name__).warning(
            "Infographic URL fallback not applied to notebooklm-py: %s", e)


_patch_notebooklm_infographic()


# ── Workers ──────────────────────────────────────────────────────

_running = set()


def run(job: QThread, **hears) -> QThread:
    """Start a job and keep it until it has ended. `hears` says by a signal's name what is called
    when it comes: run(ListNotebooksWorker(), done=self._show, error=self._failed)."""
    for signal, call in hears.items():
        getattr(job, signal).connect(call)
    _running.add(job)
    job.finished.connect(lambda: _running.discard(job))
    job.finished.connect(job.deleteLater)
    job.start()
    return job


# NotebookLM's pages now live on notebook.google.com: the old host answers them
# with a 301 there (its API still answers in place), so a login may end on either.
_NOTEBOOKLM_URL = "https://notebooklm.google.com/"
_NOTEBOOKLM_HOSTS = ("notebook.google.com", "notebooklm.google.com")
_GOOGLE_ACCOUNTS_URL = "https://accounts.google.com/"


def _goto(page, url: str):
    """page.goto that lets Google move the page on by script.

    Google sends a page on from script -- to a verification such as a selfie
    check, a consent screen, the account chooser -- and Playwright reports a
    navigation cut short that way as an error ("is interrupted by another
    navigation"), though the browser is only following the redirect. Wait for
    wherever it went instead; the caller looks at page.url to see where that is.
    """
    from playwright.sync_api import Error as PlaywrightError
    try:
        page.goto(url, wait_until="load", timeout=60_000)
    except PlaywrightError as e:
        if "interrupted by another navigation" not in str(e) and "ERR_ABORTED" not in str(e):
            raise
        page.wait_for_load_state("load", timeout=60_000)


def _on_notebooklm(url: str) -> bool:
    from urllib.parse import urlsplit
    return (urlsplit(url).hostname or "").lower() in _NOTEBOOKLM_HOSTS


class LoginWorker(QThread):
    done  = Signal()
    error = Signal(str)
    # Save Login was pressed but Google stopped on a page of its own (a
    # sign-in step, a verification) instead of NotebookLM; carries its URL.
    # The browser stays open and Save Login may be pressed again.
    needs_action = Signal(str)

    def __init__(self):
        super().__init__()
        self._event = threading.Event()

    def run(self):
        try:
            # Restore DefaultEventLoopPolicy for Playwright on Windows
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())

            from playwright.sync_api import sync_playwright
            from notebooklm.paths import get_storage_path, get_browser_profile_dir

            storage_path   = get_storage_path()
            browser_profile = get_browser_profile_dir()
            storage_path.parent.mkdir(parents=True, exist_ok=True)
            browser_profile.mkdir(parents=True, exist_ok=True)

            with sync_playwright() as p:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(browser_profile),
                    headless=False,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--password-store=basic",
                    ],
                    ignore_default_args=["--enable-automation"],
                )
                page = context.pages[0] if context.pages else context.new_page()
                _goto(page, _NOTEBOOKLM_URL)

                while True:
                    # Wait for Save Login. Waiting inside Playwright rather than
                    # on the event alone keeps its events flowing, so closing
                    # the browser ends the login here instead of leaving the
                    # Login button disabled for good.
                    while not self._event.is_set():
                        page.wait_for_timeout(300)
                    self._event.clear()

                    # Visit accounts.google.com so the cookies are .google.com
                    # ones even where Google signed in on a regional domain.
                    _goto(page, _GOOGLE_ACCOUNTS_URL)
                    _goto(page, _NOTEBOOKLM_URL)
                    if _on_notebooklm(page.url):
                        break
                    self.needs_action.emit(page.url)

                context.storage_state(path=str(storage_path))
                try:
                    storage_path.chmod(0o600)
                except Exception:
                    pass
                context.close()

            self.done.emit()
        except Exception as e:
            msg = str(e)
            if "has been closed" in msg:
                msg = "The browser window was closed before the login was saved, so nothing was changed."
            self.error.emit(msg)
        finally:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    def confirm(self):
        """Save Login was pressed: save the cookies once Google is done."""
        self._event.set()


class ListNotebooksWorker(QThread):
    done  = Signal(list)
    error = Signal(str)

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _fetch():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.notebooks.list()
            notebooks = _run_async(_fetch())
            self.done.emit(notebooks)
        except Exception as e:
            self.error.emit(str(e))


class CreateNotebookWorker(QThread):
    done  = Signal(object)
    error = Signal(str)

    def __init__(self, title: str):
        super().__init__()
        self.title = title

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _create():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.notebooks.create(title=self.title)
            nb = _run_async(_create())
            self.done.emit(nb)
        except Exception as e:
            self.error.emit(str(e))


class DeleteNotebookWorker(QThread):
    done  = Signal()
    error = Signal(str)

    def __init__(self, notebook_id: str):
        super().__init__()
        self.notebook_id = notebook_id

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _delete():
                async with await NotebookLMClient.from_storage() as client:
                    await client.notebooks.delete(self.notebook_id)
            _run_async(_delete())
            _forget_notebooks({self.notebook_id})
            self.done.emit()
        except Exception as e:
            self.error.emit(str(e))


class RenameNotebookWorker(QThread):
    done  = Signal(str)   # new title
    error = Signal(str)

    def __init__(self, notebook_id: str, new_title: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.new_title   = new_title

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _rename():
                async with await NotebookLMClient.from_storage() as client:
                    nb = await client.notebooks.rename(self.notebook_id, self.new_title)
                    return getattr(nb, "title", self.new_title)
            title = _run_async(_rename())
            self.done.emit(title)
        except Exception as e:
            self.error.emit(str(e))


class ListSourcesWorker(QThread):
    done  = Signal(list)
    error = Signal(str)

    def __init__(self, notebook_id: str):
        super().__init__()
        self.notebook_id = notebook_id

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _fetch():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.sources.list(self.notebook_id)
            sources = _run_async(_fetch())
            self.done.emit(sources)
        except Exception as e:
            self.error.emit(str(e))


class DeleteSourceWorker(QThread):
    done  = Signal()
    error = Signal(str)

    def __init__(self, notebook_id: str, source_id: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.source_id   = source_id

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _delete():
                async with await NotebookLMClient.from_storage() as client:
                    await client.sources.delete(self.notebook_id, self.source_id)
            _run_async(_delete())
            self.done.emit()
        except Exception as e:
            self.error.emit(str(e))


class AddSourceWorker(QThread):
    done  = Signal()
    error = Signal(str)

    def __init__(self, notebook_id: str, file_path: str, use_vision: bool = False):
        super().__init__()
        self.notebook_id = notebook_id
        self.file_path   = file_path
        self.use_vision  = use_vision

    @staticmethod
    def _doc_to_docx(doc_path: str) -> str:
        """Convert .doc → .docx bằng Word COM, trả về path file tạm."""
        import tempfile, win32com.client as win32
        word = win32.Dispatch("Word.Application")
        word.Visible = False
        tmp = tempfile.mktemp(suffix=".docx")
        try:
            doc = word.Documents.Open(os.path.abspath(doc_path))
            doc.SaveAs(tmp, FileFormat=16)  # 16 = wdFormatXMLDocument (.docx)
            doc.Close(False)
        finally:
            word.Quit()
        return tmp

    # ── Vision helpers (Groq / Gemini / OpenRouter) ──────────────

    _VISION_PROMPT = """You are an expert engineering document analyst specializing in technical diagrams.
Analyze this page from an engineering document and provide a COMPLETE, STRUCTURED description.

IDENTIFY THE DIAGRAM TYPE FIRST:
- Function Block Diagram (FBD) / PLC Logic
- P&ID (Piping & Instrumentation Diagram)
- Electrical / Wiring Diagram
- Control Loop Diagram
- Process Flow Diagram (PFD)
- Schematic / Circuit Diagram
- Or plain text/table page

For EACH element found, extract:

=== INSTRUMENTS & TAGS ===
List every tag/instrument found. Format: TAG | TYPE | DESCRIPTION
Example: 10HFE30CP001 | Flow Transmitter | Measures hot primary air pressure

=== FUNCTION BLOCKS ===
List every function block/logic element. Format: BLOCK | FUNCTION | INPUTS | OUTPUT
Example: F(t) | Time-domain function | Signal from 10HFE30CP001 | Processed signal to Sigma block

=== SIGNAL FLOW & CONNECTIONS ===
Describe the data/signal path step by step, following arrows:
Step 1: [Source tag/block] → [Next block] — purpose/description
Step 2: [Block] → [Block] — ...
(Continue for all connections)

=== CONTROL LOGIC ===
- Control type (PID, cascade, feedforward, on-off, ...)
- Setpoints, process variables, manipulated variables
- Feedback loops: describe each loop
- Interlocks, permissives, or safety logic

=== PARAMETERS & SETPOINTS ===
List ALL numeric values: gains (K), time constants (T), setpoints, limits, delays
Format: PARAMETER | VALUE | UNIT | TAG/BLOCK

=== ALARMS & TRIPS ===
List any alarm/trip conditions visible

=== NOTES ===
Any additional labels, annotations, or notes on the page

IMPORTANT RULES:
- Use the EXACT tag names/numbers as shown (e.g. 10HFE30CP001X001, not "flow tag")
- If text is unclear, mark as [UNCLEAR: best guess]
- Do NOT skip any element, even if partially visible
- Write N/A for sections with no content"""

    @staticmethod
    def _call_openai_compat_vision(
        base_url: str, api_key: str, model: str,
        prompt: str, img_b64: str, timeout: int = 90,
    ) -> str:
        """G\u1ecdi b\u1ea5t k\u1ef3 endpoint OpenAI-compatible v\u1edbi Vision (base64 PNG)."""
        import requests
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
                ],
            }],
            "temperature": 0.1,
            "max_tokens": 2048,
        }
        r = requests.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers=headers, json=payload, timeout=timeout,
        )
        r.raise_for_status()
        data = r.json()
        return (data["choices"][0]["message"]["content"] or "").strip()

    @staticmethod
    def _call_gemini_vision(
        api_key: str, model: str, prompt: str, img_b64: str, timeout: int = 90,
    ) -> str:
        """G\u1ecdi Gemini REST API v\u1edbi Vision (base64 PNG)."""
        import requests
        payload = {
            "contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/png", "data": img_b64}},
            ]}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 2048},
        }
        # Key in a header, never as "?key=" in the URL: requests copies the full
        # URL into every HTTPError it raises, and those messages end up on screen
        # and in logs -- which printed the whole API key on any 404.
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        r = requests.post(url, headers=headers, json=payload, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()

    def _extract_vision(self, pdf_path: str) -> str:
        """
        Phan tich tai lieu ky thuat bang Vision AI.
        - Vision AI xu ly TAT CA trang (khong loc theo word count)
        - fitz text chi la fallback neu Vision fail
        Thu tu fallback: Gemini -> OpenRouter.

        Groq khong con trong danh sach: khong mot model nao Groq dang phuc vu
        nhan input anh -- tat ca deu tra loi "messages[0].content must be a
        string" -- nen goi Groq o day chi ton mot vong that bai truoc khi sang
        provider ke tiep.
        """
        from core.llm_config import (
            load_llm_config,
            DEFAULT_VISION_GEMINI_MODEL, DEFAULT_VISION_OPENROUTER_MODEL,
        )
        cfg = load_llm_config()

        gemini_key     = (cfg.get("gemini_api_key")    or "").strip()
        openrouter_key = (cfg.get("openrouter_api_key") or "").strip()

        providers = []

        if gemini_key:
            gemini_model = (cfg.get("gemini_model") or DEFAULT_VISION_GEMINI_MODEL).strip()
            providers.append((
                f"Gemini ({gemini_model})",
                lambda b64, m=gemini_model: self._call_gemini_vision(
                    api_key=gemini_key,
                    model=m,
                    prompt=self._VISION_PROMPT,
                    img_b64=b64,
                ),
            ))

        if openrouter_key:
            providers.append((
                f"OpenRouter ({DEFAULT_VISION_OPENROUTER_MODEL})",
                lambda b64: self._call_openai_compat_vision(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=openrouter_key,
                    model=DEFAULT_VISION_OPENROUTER_MODEL,
                    prompt=self._VISION_PROMPT,
                    img_b64=b64,
                ),
            ))

        if not providers:
            raise ValueError(
                "No API key configured.\n"
                "Open Config LLM in the left sidebar to enter a Gemini or OpenRouter key.\n"
                "(Groq is not usable here: none of its models accept images.)"
            )

        import fitz as _fitz, base64 as _b64

        # Render TAT CA trang thanh anh PNG, luu fitz text lam fallback
        doc = _fitz.open(pdf_path)
        pages_b64  = []
        pages_fitz = []
        for page in doc:
            pages_fitz.append(page.get_text("text").strip())
            pix = page.get_pixmap(dpi=200)
            if pix.colorspace and pix.colorspace.n != 3:
                pix = _fitz.Pixmap(_fitz.csRGB, pix)
            pages_b64.append(_b64.b64encode(pix.tobytes("png")).decode())
        doc.close()

        results = []
        used_provider = ""
        last_err = ""

        # Vision AI xu ly TAT CA trang — fitz chi la fallback neu Vision fail
        for i, (img_b64, fitz_text) in enumerate(zip(pages_b64, pages_fitz)):
            page_text = ""
            for label, try_fn in providers:
                try:
                    page_text = try_fn(img_b64)
                    if not used_provider:
                        used_provider = label
                    break
                except Exception as e:
                    last_err = f"{label}: {e}"
                    continue

            if page_text:
                results.append(f"--- Page {i+1} ---\n{page_text}")
            elif fitz_text:
                results.append(f"--- Page {i+1} [Text fallback] ---\n{fitz_text}")

        if not results and last_err:
            raise RuntimeError(
                f"Vision failed across all providers.\nLast error: {last_err}"
            )

        header = f"[Vision AI via {used_provider} -- {len(results)} pages]\n\n" if used_provider else ""
        return header + "\n\n".join(results)
    def run(self):
        tmp_file     = None
        vis_tmp_file = None
        try:
            from notebooklm import NotebookLMClient
            from pathlib import Path
            import tempfile

            upload_path = self.file_path
            if self.file_path.lower().endswith(".doc"):
                tmp_file = self._doc_to_docx(self.file_path)
                upload_path = tmp_file

            is_pdf = self.file_path.lower().endswith(".pdf")
            original_name = os.path.basename(self.file_path)

            # ── Vision AI (Groq / Gemini / OpenRouter auto-fallback) ──
            if self.use_vision and is_pdf:
                vision_str = self._extract_vision(self.file_path)
                if vision_str.strip():
                    vis_tmp_file = tempfile.mktemp(
                        prefix=f"[Vision] {original_name}_", suffix=".txt"
                    )
                    with open(vis_tmp_file, "w", encoding="utf-8") as f:
                        f.write(
                            f"Vision AI Analysis for: {original_name}\n\n"
                            f"{vision_str}"
                        )

            async def _add():
                async with await NotebookLMClient.from_storage() as client:
                    await client.sources.add_file(
                        self.notebook_id, Path(upload_path), wait=True
                    )
                    if vis_tmp_file:
                        await client.sources.add_file(
                            self.notebook_id, Path(vis_tmp_file), wait=True
                        )

            _run_async(_add())

            if not self.file_path.lower().endswith(".doc"):
                _upsert_source_map(
                    original_name,
                    self.file_path,
                    self.notebook_id,
                )
            self.done.emit()
        except Exception as e:
            self.error.emit(str(e))
        finally:
            for f in (tmp_file, vis_tmp_file):
                if f and os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass


class MergeNotebooksWorker(QThread):
    """Gộp nội dung nhiều notebook thành 1 notebook mới.

    Quy trình:
    1. Đọc nlm_source_map.json → tìm tất cả file thuộc các notebook đã check
    2. Extract text từ file local (PDF/DOCX/TXT) — không cần DB, không cần API
    3. Gộp thành file(s) .txt (~400k words/phần, dưới giới hạn NotebookLM)
    4. Tạo notebook mới và upload
    """
    progress         = Signal(str)      # status message
    notebook_created = Signal(str, str) # nb_id, nb_title
    done             = Signal(int, int) # n_files, n_parts
    error            = Signal(str)

    WORDS_PER_PART = 400_000

    def __init__(self, nb_map: dict, new_title: str):
        super().__init__()
        self.nb_map    = nb_map      # {nb_id: nb_title}
        self.new_title = new_title

    def _read_file(self, path: str) -> str:
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext in (".txt", ".md", ".csv"):
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    return f.read()
            if ext == ".pdf":
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    return "\n".join(p.extract_text() or "" for p in pdf.pages)
            if ext in (".docx",):
                from docx import Document
                return "\n".join(p.text for p in Document(path).paragraphs)
        except Exception:
            pass
        return ""

    def run(self):
        import tempfile
        from pathlib import Path as _Path
        from notebooklm import NotebookLMClient

        try:
            # ── Bước 1: Tìm file thuộc các notebook đã check qua source map ──
            self.progress.emit("Looking for the files of these notebooks…")
            src_map = _load_source_map()
            nb_ids  = set(self.nb_map.keys())

            # Lọc file có notebook_id khớp với danh sách đã check
            files_to_merge = []  # [(fname, path), ...]
            for fname, entry in src_map.items():
                if not isinstance(entry, dict):
                    continue
                nb_list = entry.get("notebooks", [])
                if any(nid in nb_ids for nid in nb_list):
                    path = entry.get("path", "")
                    if path and os.path.isfile(path):
                        files_to_merge.append((fname, path))

            if not files_to_merge:
                self.error.emit(
                    "None of the files of these notebooks was found on this PC.\n"
                    "Only files that this app has uploaded, and that are still where they were, can be merged."
                )
                return

            total = len(files_to_merge)
            self.progress.emit(f"Reading {total} files…")

            # ── Bước 2: Đọc nội dung từng file ───────────────────────────
            parts_data = []
            for i, (fname, path) in enumerate(files_to_merge, 1):
                if i % 50 == 0 or i == total:
                    self.progress.emit(f"Reading file {i} of {total}…")
                content = self._read_file(path)
                if content.strip():
                    parts_data.append((fname, content))

            if not parts_data:
                self.error.emit("None of the files has text that can be read.")
                return

            self.progress.emit(f"Joining {len(parts_data)} files…")

            # ── Bước 3: Gộp và chia theo WORDS_PER_PART ──────────────────
            full_text = ""
            for fname, content in parts_data:
                full_text += f"\n\n{'='*60}\n📄 {fname}\n{'='*60}\n\n{content}"

            words   = full_text.split()
            n_parts = max(1, (len(words) + self.WORDS_PER_PART - 1) // self.WORDS_PER_PART)
            chunks  = [
                " ".join(words[i * self.WORDS_PER_PART:(i + 1) * self.WORDS_PER_PART])
                for i in range(n_parts)
            ]

            self.progress.emit(
                f"Making “{self.new_title}”…"
            )

            # ── Bước 4: Tạo notebook và upload ───────────────────────────
            async def _create_and_upload():
                tmp_files = []
                try:
                    async with await NotebookLMClient.from_storage() as client:
                        nb    = await client.notebooks.create(title=self.new_title)
                        nb_id = getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
                        for i, chunk in enumerate(chunks, 1):
                            tmp = tempfile.NamedTemporaryFile(
                                mode="w", suffix=".txt", encoding="utf-8",
                                delete=False, prefix="nlm_merge_"
                            )
                            tmp.write(chunk)
                            tmp.close()
                            tmp_files.append(tmp.name)
                            self.progress.emit(f"Uploading part {i} of {n_parts}…")
                            await client.sources.add_file(nb_id, _Path(tmp.name), wait=True)
                        return nb_id
                finally:
                    for f in tmp_files:
                        try:
                            os.remove(f)
                        except Exception:
                            pass

            nb_id = _run_async(_create_and_upload())
            self.notebook_created.emit(nb_id, self.new_title)
            self.done.emit(len(parts_data), n_parts)

        except Exception as e:
            self.error.emit(str(e))


class BatchAddSourceWorker(QThread):
    """Upload toàn bộ file trong folder lên NotebookLM.

    Cứ 100 file tạo một notebook mới tên '<folder> (Part N)'.
    Tự động làm mới session giữa các batch và retry khi gặp lỗi auth.
    """
    BATCH_SIZE   = 100
    SUPPORTED    = {'.pdf', '.docx', '.doc', '.txt', '.xlsx', '.pptx', '.csv', '.md'}

    progress          = Signal(int, int, str, str)  # idx, total, filename, nb_title
    notebook_created  = Signal(str, str)             # nb_id, nb_title
    file_error        = Signal(str, str)             # filename, error_msg
    relogin_status    = Signal(str)                  # status message khi tự relogin
    done              = Signal(int, int, int)        # success, fail, skipped

    def __init__(self, folder_name: str, file_paths: list):
        super().__init__()
        self.folder_name = folder_name
        self.file_paths  = file_paths

    @staticmethod
    def _auto_relogin() -> bool:
        """Làm mới session NotebookLM tự động bằng persistent browser context.

        Dùng user_data_dir đã lưu — Google cookies vẫn còn hiệu lực nên
        không cần tương tác người dùng. Trả True nếu thành công.
        """
        import time
        try:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())

            from playwright.sync_api import sync_playwright
            from notebooklm.paths import get_storage_path, get_browser_profile_dir

            storage_path    = get_storage_path()
            browser_profile = get_browser_profile_dir()
            storage_path.parent.mkdir(parents=True, exist_ok=True)
            browser_profile.mkdir(parents=True, exist_ok=True)

            with sync_playwright() as p:
                # channel="chromium": headless in the full Chromium the build
                # ships. Without it Playwright wants its separate headless shell
                # (259 MB), which no build carries, and the launch failed.
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(browser_profile),
                    headless=True,
                    channel="chromium",
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--password-store=basic",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                    ],
                    ignore_default_args=["--enable-automation"],
                )
                page = context.pages[0] if context.pages else context.new_page()
                try:
                    page.goto(
                        "https://notebooklm.google.com/",
                        wait_until="networkidle",
                        timeout=30_000,
                    )
                except Exception:
                    page.goto("https://notebooklm.google.com/")
                time.sleep(2)

                # Nếu trang yêu cầu đăng nhập lại (headless không thể làm), dùng visible browser
                if "accounts.google.com" in page.url or "signin" in page.url.lower():
                    context.close()
                    # Fallback: visible browser, tự động vì profile đã có session
                    context2 = p.chromium.launch_persistent_context(
                        user_data_dir=str(browser_profile),
                        headless=False,
                        args=[
                            "--disable-blink-features=AutomationControlled",
                            "--password-store=basic",
                        ],
                        ignore_default_args=["--enable-automation"],
                    )
                    page2 = context2.pages[0] if context2.pages else context2.new_page()
                    page2.goto("https://notebooklm.google.com/", wait_until="load", timeout=60_000)
                    time.sleep(3)
                    context2.storage_state(path=str(storage_path))
                    try:
                        storage_path.chmod(0o600)
                    except Exception:
                        pass
                    context2.close()
                else:
                    context.storage_state(path=str(storage_path))
                    try:
                        storage_path.chmod(0o600)
                    except Exception:
                        pass
                    context.close()

            return True
        except Exception:
            return False
        finally:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    def run(self):
        from notebooklm import NotebookLMClient
        from pathlib import Path as _Path

        # A record counts only while its notebook still exists: one deleted on
        # the website leaves the record behind just as the app used to.
        async def _live_ids():
            async with await NotebookLMClient.from_storage() as client:
                return {getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
                        for nb in await client.notebooks.list()}
        try:
            live = _run_async(_live_ids())
        except Exception:
            live = None             # cannot tell: trust the records, as before
        if live:
            recorded = {n for e in _load_source_map().values() for n in e.get("notebooks") or []}
            _forget_notebooks(recorded - live)

        # Lọc file đã upload — đồng thời đếm notebook hiện có để đánh số đúng
        src_map          = _load_source_map()
        new_files        = []
        skipped          = 0
        existing_nb_ids  = set()  # notebook đã chứa file của folder này

        for fp in self.file_paths:
            fname = os.path.basename(fp)
            entry = src_map.get(fname, {})
            if isinstance(entry, dict) and entry.get("notebooks"):
                skipped += 1
                for nb_id in entry.get("notebooks", []):
                    existing_nb_ids.add(nb_id)
            else:
                new_files.append(fp)

        # Số notebook đã tạo trước → offset cho phần đánh số
        part_offset = len(existing_nb_ids)

        success = fail = 0
        total   = len(new_files)

        if not new_files:
            self.done.emit(0, 0, skipped)
            return

        batches = [new_files[i:i + self.BATCH_SIZE]
                   for i in range(0, total, self.BATCH_SIZE)]

        def _nb_title_for(batch_idx: int) -> str:
            part_num = part_offset + batch_idx
            if part_num == 0:
                return self.folder_name
            return f"{self.folder_name} (Part {part_num + 1})"

        def _create_notebook(title: str) -> str:
            async def _c(t=title):
                async with await NotebookLMClient.from_storage() as client:
                    nb = await client.notebooks.create(title=t)
                    return getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
            return _run_async(_c())

        def _upload_file(path: str, nid: str):
            async def _a(p=path, n=nid):
                async with await NotebookLMClient.from_storage() as client:
                    await client.sources.add_file(n, _Path(p), wait=True)
            _run_async(_a())

        for batch_idx, batch in enumerate(batches):
            # ── Làm mới session trước khi bắt đầu batch (trừ batch đầu tiên) ──
            if batch_idx > 0:
                self.relogin_status.emit("Renewing the sign-in to Google…")
                ok = self._auto_relogin()
                self.relogin_status.emit(
                    "Sign-in renewed, going on…" if ok
                    else "The sign-in could not be renewed; going on with the old one…"
                )

            nb_title = _nb_title_for(batch_idx)

            # ── Tạo notebook (retry 1 lần nếu lỗi auth) ──
            nb_id = None
            try:
                nb_id = _create_notebook(nb_title)
                self.notebook_created.emit(nb_id, nb_title)
            except Exception as e:
                if is_auth_error(str(e)):
                    self.relogin_status.emit("The sign-in has expired; signing in again…")
                    if self._auto_relogin():
                        try:
                            nb_id = _create_notebook(nb_title)
                            self.notebook_created.emit(nb_id, nb_title)
                        except Exception as e2:
                            self.file_error.emit(f"the notebook “{nb_title}”", str(e2))
                            fail += len(batch)
                            continue
                    else:
                        self.file_error.emit(f"the notebook “{nb_title}”", str(e))
                        fail += len(batch)
                        continue
                else:
                    self.file_error.emit(f"the notebook “{nb_title}”", str(e))
                    fail += len(batch)
                    continue

            # ── Pre-process: convert .doc → .docx (sync, trước khi upload) ──
            upload_items = []   # list of (fp, fname, upload_path, tmp_file)
            for fp in batch:
                fname = os.path.basename(fp)
                tmp_file, upload_path = None, fp
                if fp.lower().endswith(".doc"):
                    try:
                        tmp_file    = AddSourceWorker._doc_to_docx(fp)
                        upload_path = tmp_file
                    except Exception:
                        pass
                upload_items.append((fp, fname, upload_path, tmp_file))

            # ── Upload tuần tự trên 1 client (an toàn với mọi loại library) ──
            _b_idx   = batch_idx   # capture cho closure
            _nb_ttl  = nb_title
            _total   = total

            async def _upload_sequential(items, nid):
                from notebooklm import NotebookLMClient as _NLC
                results = []
                async with await _NLC.from_storage() as client:
                    for i, (fp, fname, upload_path, _) in enumerate(items):
                        try:
                            await client.sources.add_file(nid, _Path(upload_path), wait=True)
                            results.append((fp, fname, None))
                        except Exception as e:
                            results.append((fp, fname, e))
                        # Emit progress ngay sau mỗi file (không chờ cả batch xong)
                        g_idx = (_b_idx * self.BATCH_SIZE) + i + 1
                        self.progress.emit(g_idx, _total, fname, _nb_ttl)
                return results

            raw_results = _run_async(_upload_sequential(upload_items, nb_id))

            # raw_results: [(fp, fname, error_or_None), ...]
            tmp_map = {fp: tmp_file for fp, fname, upload_path, tmp_file in upload_items}
            up_map  = {fp: upload_path for fp, fname, upload_path, tmp_file in upload_items}

            for res_fp, res_fname, err in raw_results:

                if err is not None:
                    err_msg = str(err)
                    if is_auth_error(err_msg):
                        self.relogin_status.emit("The sign-in has expired; signing in again…")
                        if self._auto_relogin():
                            try:
                                _upload_file(up_map[res_fp], nb_id)
                                _upsert_source_map(res_fname, res_fp, nb_id)
                                success += 1
                            except Exception as e2:
                                self.file_error.emit(res_fname, str(e2))
                                fail += 1
                        else:
                            self.file_error.emit(res_fname, err_msg)
                            fail += 1
                    else:
                        self.file_error.emit(res_fname, err_msg)
                        fail += 1
                else:
                    _upsert_source_map(res_fname, res_fp, nb_id)
                    success += 1

                tmp_file = tmp_map.get(res_fp)
                if tmp_file and os.path.exists(tmp_file):
                    try:
                        os.remove(tmp_file)
                    except Exception:
                        pass

        self.done.emit(success, fail, skipped)


_MINDMAP_PROMPT = """You are a technical document analyst. Read the ENTIRE document thoroughly and produce a COMPREHENSIVE mind map in strict JSON format.

RULES:
1. Return ONLY a single JSON object — no explanation, no markdown, no code fences.
2. Every node has: "name" (string), "children" (array, can be empty).
3. Leaf nodes (no children) MUST also have:
   - "description": exact quote or close paraphrase from the document (max 2 sentences)
   - "page": page number as integer (0 if unknown)
4. Group nodes (have children) should NOT have "description".
5. Max depth: 4 levels. Root = document title.
6. Keep "name" short (≤ 10 words). Put details in "description".

COMPLETENESS RULES (CRITICAL):
- Extract EVERY distinct topic, system, subsystem, and component mentioned.
- Extract ALL numerical values: temperatures, pressures, flows, speeds, voltages, timings, tolerances, clearances.
- Extract ALL alarm/trip setpoints, normal/allowable/emergency limits.
- Extract ALL procedures and their steps (each step = one leaf node).
- Extract ALL warnings, cautions, and notes.
- Extract ALL maintenance intervals, inspection criteria, acceptance criteria.
- Do NOT skip any section. Do NOT merge different items into one node.
- If a section has 10 items, create 10 leaf nodes — not a summary.

Example format:
{
  "name": "Document Title",
  "children": [
    {
      "name": "System A",
      "children": [
        {
          "name": "Operating Temp: 27-35°C",
          "description": "Feed oil temperature shall be maintained between 27°C and 35°C during normal start-up.",
          "page": 12,
          "children": []
        }
      ]
    }
  ]
}

Now produce the COMPLETE mind map JSON for this document:"""

_MINDMAP_LANG_SUFFIX = {
    "vi": '\n7. Write ALL "name" and "description" text in Vietnamese.',
    "ko": '\n7. Write ALL "name" and "description" text in Korean.',
    "ja": '\n7. Write ALL "name" and "description" text in Japanese.',
}

def _build_mindmap_prompt(lang: str = "en") -> str:
    return _MINDMAP_PROMPT + _MINDMAP_LANG_SUFFIX.get(lang, "")

_SUMMARIZE_PROMPT = (
    "Please provide a comprehensive summary of this document following its original structure and headings. "
    "Include: main topics, key findings or procedures, important technical data, "
    "warnings or critical notices, and key takeaways. "
    "Use plain text only — no markdown, no ### or ** symbols, no bullet asterisks. "
    "Use the document's own section titles as headings."
)

_TRANSLATE_VI_PROMPT = (
    "Now provide a comprehensive summary of the same document in Vietnamese. "
    "Follow the same structure and section headings as the document. "
    "Include all main topics, key findings, procedures, technical data, warnings, and key takeaways — same level of detail as the English summary. "
    "Write in proper Vietnamese with full diacritical marks and tone marks (ă, â, đ, ê, ô, ơ, ư and all tone accents). "
    "Do NOT use ASCII transliteration (write 'không' not 'khong', 'được' not 'duoc', etc.). "
    "Use plain text only — no markdown, no ### or ** symbols, no bullet asterisks."
)


class TempChatWorker(QThread):
    """Tạo notebook tạm, upload file → emit (notebook_id, title) để mở chat."""
    done  = Signal(str, str)  # notebook_id, notebook_title
    error = Signal(str)

    def __init__(self, file_path: str):
        super().__init__()
        self.file_path = file_path

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            fname = os.path.basename(self.file_path)
            title = f"[Chat] {fname}"
            async def _work():
                async with await NotebookLMClient.from_storage() as client:
                    nb = await client.notebooks.create(title=title)
                    nb_id = getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
                    await client.sources.add_file(nb_id, Path(self.file_path), wait=True)
                    return nb_id, title
            nb_id, nb_title = _run_async(_work())
            self.done.emit(nb_id, nb_title)
        except Exception as e:
            self.error.emit(str(e))


class NLMAutoSummarizeWorker(QThread):
    """Auto-pick first notebook (or create one) → upload → summarize → delete source."""
    done  = Signal(str)
    error = Signal(str)

    def __init__(self, file_path: str):
        super().__init__()
        self.file_path = file_path

    def run(self):
        try:
            async def _work():
                async with await _nlm_chat_client() as client:
                    notebooks = await client.notebooks.list()
                    if notebooks:
                        nb = notebooks[0]
                        nb_id = getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
                    else:
                        nb = await client.notebooks.create(title="Auto Summary")
                        nb_id = getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
                    source = await client.sources.add_file(nb_id, Path(self.file_path), wait=True)
                    sid = getattr(source, "source_id", None) or getattr(source, "id", None)
                    result_orig = await _nlm_ask(client, nb_id, _SUMMARIZE_PROMPT, source_ids=[sid])
                    summary_orig = (getattr(result_orig, "answer", None) or str(result_orig)).strip()
                    result_vi = await _nlm_ask(client, nb_id, _TRANSLATE_VI_PROMPT, source_ids=[sid])
                    summary_vi = (getattr(result_vi, "answer", None) or str(result_vi)).strip()
                    await client.sources.delete(nb_id, sid)
                    separator = "\n\n" + "─" * 48 + "\n🇻🇳  BẢN TIẾNG VIỆT\n" + "─" * 48 + "\n\n"
                    return summary_orig + separator + summary_vi
            text = _run_async(_work())
            self.done.emit(text)
        except Exception as e:
            self.error.emit(str(e))


class MindMapWorker(QThread):
    """Upload file → generate_mind_map() → render HTML → delete source."""
    done  = Signal(str)   # HTML content
    error = Signal(str)

    def __init__(self, file_path: str, lang: str = "en"):
        super().__init__()
        self.file_path = file_path
        self.lang = lang

    def run(self):
        try:
            import os
            async def _work():
                async with await _nlm_chat_client() as client:
                    # Use a dedicated temp notebook so only this file is in scope
                    title = os.path.basename(self.file_path)
                    nb = await client.notebooks.create(title=f"[MindMap] {title}")
                    nb_id = getattr(nb, "id", None) or getattr(nb, "notebook_id", "")
                    try:
                        source = await client.sources.add_file(nb_id, Path(self.file_path), wait=True)
                        sid = getattr(source, "source_id", None) or getattr(source, "id", None)
                        result = await _nlm_ask(client, nb_id, _build_mindmap_prompt(self.lang), source_ids=[sid] if sid else None)
                        raw_text = (getattr(result, "answer", None) or str(result)).strip()
                        # Parse JSON — strip any accidental markdown fences
                        import json, re
                        m = re.search(r'\{.*\}', raw_text, re.DOTALL)
                        tree = json.loads(m.group(0)) if m else {"name": title, "children": []}
                        return mind_map.page(tree)
                    finally:
                        # Always clean up the temp notebook
                        try:
                            await client.notebooks.delete(nb_id)
                        except Exception:
                            pass
            html = _run_async(_work())
            self.done.emit(html)
        except Exception as e:
            self.error.emit(str(e))


class MindMapWorkerOnline(QThread):
    """Tạo mind map từ source đã có sẵn trên NbLM (không cần file local)."""
    done  = Signal(str)   # HTML content
    error = Signal(str)

    def __init__(self, notebook_id: str, title: str, source_id: str = "", lang: str = "en"):
        super().__init__()
        self.notebook_id = notebook_id
        self.title       = title
        self.source_id   = source_id
        self.lang        = lang

    def run(self):
        try:
            async def _work():
                async with await _nlm_chat_client() as client:
                    # source_id có thể là "" (tất cả), 1 ID, hoặc nhiều ID phân tách bằng ","
                    if self.source_id:
                        parts = [s.strip() for s in self.source_id.split(",") if s.strip()]
                        sid = parts if parts else None
                    else:
                        sid = None
                    result = await _nlm_ask(client, self.notebook_id, _build_mindmap_prompt(self.lang),
                                            source_ids=sid)
                    raw_text = (getattr(result, "answer", None) or str(result)).strip()
                    import json, re
                    m = re.search(r'\{.*\}', raw_text, re.DOTALL)
                    tree = json.loads(m.group(0)) if m else {"name": self.title, "children": []}
                    return mind_map.page(tree)
            html = _run_async(_work())
            self.done.emit(html)
        except Exception as e:
            self.error.emit(str(e))


class ChatWorker(QThread):
    done  = Signal(str, list)   # the answer and its sources (_cited)
    error = Signal(str)

    def __init__(self, notebook_id: str, question: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.question    = question

    def run(self):
        try:
            async def _chat():
                async with await _nlm_chat_client() as client:
                    return await _nlm_answer(client, self.notebook_id, self.question)
            self.done.emit(*_run_async(_chat()))
        except Exception as e:
            self.error.emit(str(e))


class MultiChatWorker(QThread):
    """Ask several notebooks, _CHAT_PARALLEL at a time; one answer each."""
    done  = Signal(list, list)  # [(notebook, answer, sources)], and [(notebook, why it gave none)]
    error = Signal(str)

    def __init__(self, notebooks: list, question: str):
        super().__init__()
        self.notebooks = notebooks  # [(nb_id, nb_title), ...]
        self.question  = question

    def run(self):
        try:
            async def _ask_one(gate, nb_id: str, nb_title: str):
                async with gate:
                    try:
                        async with await _nlm_chat_client() as client:
                            return nb_title, *await _nlm_answer(client, nb_id, self.question)
                    except Exception as e:
                        return nb_title, str(e)

            async def _ask_all():
                gate = asyncio.Semaphore(_CHAT_PARALLEL)
                return await asyncio.gather(*(_ask_one(gate, *book) for book in self.notebooks))

            results = _run_async(_ask_all())
            self.done.emit([r for r in results if len(r) == 3], [r for r in results if len(r) == 2])
        except Exception as e:
            self.error.emit(str(e))


# ── Lọc nhiễu (bước 1) + gộp bằng Claude (bước 2) cho MultiChat ───────────

_EMPTY_ANSWER_HINTS = (
    "do not contain", "does not contain", "doesn't contain", "no information",
    "not contain information", "unable to find", "could not find", "couldn't find",
    "no relevant information", "no mention", "cannot find", "can't find",
    "do not provide", "does not provide", "not provide any", "no details",
    "không có thông tin", "không đề cập", "không tìm thấy", "nguồn không",
    "không chứa thông tin", "không nói", "chưa có thông tin", "không cung cấp",
    "không có chi tiết", "không có đủ thông tin", "không nêu", "không mô tả",
)


def _is_empty_answer(text: str) -> bool:
    """True nếu câu trả lời thực chất là 'không có thông tin liên quan' (kể cả khi dài dòng)."""
    t = (text or "").strip().lower()
    if not t:
        return True
    # Mở đầu bằng cụm phủ định → câu KHÔNG trả lời được, dù sau đó có giải thích dài
    head = t[:180]
    if any(h in head for h in _EMPTY_ANSWER_HINTS):
        return True
    # Câu ngắn có cụm phủ định ở bất kỳ đâu
    if len(t) < 400 and any(h in t for h in _EMPTY_ANSWER_HINTS):
        return True
    return False


def _build_reduce_prompt(question: str, items: list) -> str:
    """Prompt gộp các câu trả lời notebook thành 1, kèm cổng đánh giá liên quan."""
    parts = [
        f'Câu hỏi của người dùng:\n"{question}"\n',
        "Dưới đây là câu trả lời RIÊNG từ từng notebook. Hãy gộp thành MỘT câu trả lời "
        "cô đọng, chỉ giữ nội dung THỰC SỰ trả lời câu hỏi:",
    ]
    for i, (title, answer, sources) in enumerate(items, 1):
        answer = each_citation(answer, len(sources), lambda _numbers: "")    # each notebook counts from 1
        parts.append(f"\n--- Notebook {i}: {title} ---\n{answer}\n")
    return "\n".join(parts)


class MultiChatReduceWorker(QThread):
    """Gộp N câu trả lời notebook thành 1 câu cô đọng bằng Claude (claude_agent_sdk)."""
    done  = Signal(str)
    error = Signal(str)

    def __init__(self, question: str, items: list):
        super().__init__()
        self.question = question
        self.items    = items   # [(notebook, answer, sources)], as MultiChatWorker gives them

    def run(self):
        try:
            from claude_agent_sdk import query, ClaudeAgentOptions
            from claude_agent_sdk.types import AssistantMessage
            from paths import APP_DIR
            from ui.claude_assistant.cli_locator import find_claude_cli

            system = (
                "Bạn là trợ lý tổng hợp. Gộp câu trả lời từ nhiều notebook thành MỘT câu "
                "trả lời cô đọng, mạch lạc, bằng tiếng Việt. Yêu cầu:\n"
                "- Đánh giá mức liên quan của từng notebook với CÂU HỎI; LOẠI BỎ hẳn "
                "notebook lạc đề hoặc không trả lời được câu hỏi.\n"
                "- Hợp nhất các ý trùng lặp, không lặp lại.\n"
                "- Khi nêu thông tin quan trọng, ghi nguồn gọn dạng [tên notebook].\n"
                "- Kết thúc bằng 1 dòng nhỏ: 'Nguồn: <các notebook đã dùng>' và nếu có "
                "loại bỏ thì thêm '(bỏ qua: <notebook> — không liên quan)'.\n"
                "- KHÔNG bịa thông tin ngoài các câu trả lời được cung cấp."
            )
            options = ClaudeAgentOptions(
                system_prompt=system,
                allowed_tools=[],
                permission_mode="bypassPermissions",
                cwd=APP_DIR,
                max_turns=1,
                cli_path=find_claude_cli() or None,
            )
            prompt = _build_reduce_prompt(self.question, self.items)

            async def _collect():
                buf = []
                async for message in query(prompt=prompt, options=options):
                    if isinstance(message, AssistantMessage):
                        for block in message.content:
                            if hasattr(block, "text") and block.text:
                                buf.append(block.text)
                return "".join(buf)

            text = _run_async(_collect())
            if not (text or "").strip():
                self.error.emit("empty")
                return
            self.done.emit(text)
        except Exception as e:
            self.error.emit(str(e))


class ImageChatWorker(QThread):
    """Vision AI describes the picture, and the notebook is asked with that description."""
    done  = Signal(str, list)
    error = Signal(str)

    _IMG_VISION_PROMPT = (
        "Describe this image in full detail. "
        "If it contains text, transcribe it verbatim. "
        "If it is a diagram, chart, table, or technical drawing, describe ALL elements, "
        "labels, values, connections, and relationships precisely. "
        "Be thorough — the description will be used as context for a Q&A system."
    )

    def __init__(self, notebook_id: str, question: str, image_bytes: bytes):
        super().__init__()
        self.notebook_id = notebook_id
        self.question    = question
        self.image_bytes = image_bytes

    def run(self):
        try:
            import base64
            from core.llm_config import (
                load_llm_config,
                DEFAULT_VISION_GEMINI_MODEL, DEFAULT_VISION_OPENROUTER_MODEL,
            )

            cfg     = load_llm_config()
            img_b64 = base64.b64encode(self.image_bytes).decode()

            # Groq is absent on purpose: none of the models it still serves
            # accepts image input, so trying it only burns one failed round-trip
            # before the next provider gets a turn. See _extract_vision().
            gemini_key     = (cfg.get("gemini_api_key")     or "").strip()
            openrouter_key = (cfg.get("openrouter_api_key") or "").strip()
            gemini_model   = (cfg.get("gemini_model") or DEFAULT_VISION_GEMINI_MODEL).strip()

            providers = []
            if gemini_key:
                providers.append(lambda b, m=gemini_model: AddSourceWorker._call_gemini_vision(
                    api_key=gemini_key, model=m,
                    prompt=self._IMG_VISION_PROMPT, img_b64=b,
                ))
            if openrouter_key:
                providers.append(lambda b: AddSourceWorker._call_openai_compat_vision(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=openrouter_key,
                    model=DEFAULT_VISION_OPENROUTER_MODEL,
                    prompt=self._IMG_VISION_PROMPT, img_b64=b,
                ))

            if not providers:
                raise RuntimeError(
                    "A picture is read by Vision AI first, and there is no key for it yet.\n"
                    "Add one for Gemini or OpenRouter under Config LLM, in the bar at the left.\n"
                    "(Groq has no model that takes pictures.)"
                )

            vision_desc = ""
            last_err    = ""
            for fn in providers:
                try:
                    vision_desc = fn(img_b64)
                    if vision_desc:
                        break
                except Exception as e:
                    last_err = str(e)

            if not vision_desc:
                raise RuntimeError(f"No Vision AI could read the picture. The last one said: {last_err}")

            enriched = (
                f"[Hình ảnh người dùng đính kèm — mô tả tự động bởi Vision AI]\n"
                f"{vision_desc}\n\n"
                f"[Câu hỏi của người dùng]\n"
                f"{self.question}"
            )

            async def _chat():
                async with await _nlm_chat_client() as client:
                    return await _nlm_answer(client, self.notebook_id, enriched)
            self.done.emit(*_run_async(_chat()))
        except Exception as e:
            self.error.emit(str(e))


_TABLE_FORMAT_HINT = (
    "\n\n[Yêu cầu định dạng: Nếu dữ liệu phù hợp trình bày dạng bảng, "
    "hãy dùng markdown table với ký tự | phân cột và dòng --- phân header. "
    "Không cần giải thích thêm về định dạng, chỉ xuất bảng trực tiếp.]"
)

_TABLE_KEYWORDS = {
    "bảng", "table", "liệt kê", "list", "thống kê", "statistic",
    "danh sách", "so sánh", "compare", "tổng hợp", "summary",
    "thông số", "parameter", "dữ liệu", "data", "danh mục", "catalog",
    "chi tiết", "detail", "enumerate", "specification", "spec",
}


def _needs_table_hint(question: str) -> bool:
    q = question.lower()
    return any(kw in q for kw in _TABLE_KEYWORDS)


_SUGGEST_PROMPT = (
    "Based on the previous answer, generate exactly 8 concise follow-up questions "
    "that the user might want to ask next to deepen their understanding. "
    "Return ONLY a numbered list (1. ... 2. ... etc.), no introduction, no other text. "
    "Write questions in the same language as the previous answer."
)


class SuggestQuestionsWorker(QThread):
    """Ask NbLM to suggest follow-up questions based on the last answer."""
    done  = Signal(list)   # list[str] of question strings
    error = Signal(str)

    def __init__(self, notebook_id: str, last_answer: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.last_answer = last_answer

    def run(self):
        try:
            import re
            prompt = f"Previous answer:\n{self.last_answer[:2000]}\n\n{_SUGGEST_PROMPT}"
            async def _ask():
                async with await _nlm_chat_client() as client:
                    result = await _nlm_ask(client, self.notebook_id, prompt)
                    return getattr(result, "answer", None) or getattr(result, "message", None) or str(result)
            raw = _run_async(_ask())
            questions = []
            for line in raw.splitlines():
                line = line.strip()
                m = re.match(r"^\d+[\.\)]\s+(.+)$", line)
                if m:
                    q = m.group(1).strip()
                    if q and q not in questions:
                        questions.append(q)
            self.done.emit(questions[:10])
        except Exception as e:
            self.error.emit(str(e))


class SaveNoteWorker(QThread):
    """Save plain-text content as a note in the notebook."""
    done  = Signal(str)   # note id
    error = Signal(str)

    def __init__(self, notebook_id: str, title: str, content: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.title   = title
        self.content = content

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _save():
                async with await NotebookLMClient.from_storage() as client:
                    note = await client.notes.create(self.notebook_id, self.title, self.content)
                    return getattr(note, "id", "") or ""
            self.done.emit(_run_async(_save()))
        except Exception as e:
            self.error.emit(str(e))


class ListNotesWorker(QThread):
    done  = Signal(list)
    error = Signal(str)

    def __init__(self, notebook_id: str):
        super().__init__()
        self.notebook_id = notebook_id

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _list():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.notes.list(self.notebook_id)
            self.done.emit(_run_async(_list()))
        except Exception as e:
            self.error.emit(str(e))


class ConvertNoteToSourceWorker(QThread):
    done  = Signal(str)   # source id
    error = Signal(str)

    def __init__(self, notebook_id: str, note_id: str, title: str, content: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.note_id  = note_id
        self.title    = title
        self.content  = content

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _conv():
                async with await NotebookLMClient.from_storage() as client:
                    src = await client.sources.add_text(
                        self.notebook_id, self.title, self.content)
                    return getattr(src, "id", "") or getattr(src, "source_id", "") or ""
            self.done.emit(_run_async(_conv()))
        except Exception as e:
            self.error.emit(str(e))


class GetLanguageWorker(QThread):
    done  = Signal(str)   # language code, e.g. "vi"
    error = Signal(str)

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _get():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.settings.get_output_language() or ""
            self.done.emit(_run_async(_get()))
        except Exception as e:
            self.error.emit(str(e))


class SetLanguageWorker(QThread):
    done  = Signal(str)   # language code that was set
    error = Signal(str)

    def __init__(self, code: str):
        super().__init__()
        self.code = code

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _set():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.settings.set_output_language(self.code) or self.code
            result = _run_async(_set())
            self.done.emit(result)
        except Exception as e:
            self.error.emit(str(e))


# ── Studio Workers ────────────────────────────────────────────────────────────

class ListArtifactsWorker(QThread):
    done  = Signal(list)
    error = Signal(str)

    def __init__(self, notebook_id: str):
        super().__init__()
        self.notebook_id = notebook_id

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _list():
                async with await NotebookLMClient.from_storage() as client:
                    return await client.artifacts.list(self.notebook_id)
            self.done.emit(_run_async(_list()))
        except Exception as e:
            self.error.emit(str(e))


# gRPC INVALID_ARGUMENT: how Google answers a Studio item it will not create.
_RPC_INVALID_ARGUMENT = 3


def _is_studio_refusal(exc: Exception) -> bool:
    """True when NotebookLM turned down creating a Studio item, so none was started."""
    from notebooklm.exceptions import ArtifactFeatureUnavailableError
    return (isinstance(exc, ArtifactFeatureUnavailableError)
            or str(getattr(exc, "rpc_code", None)) == str(_RPC_INVALID_ARGUMENT))


class GenerateArtifactWorker(QThread):
    """Generic worker: calls generate_fn(), polls until done, emits artifact id."""
    done    = Signal(str)   # artifact / task id
    status  = Signal(str)   # progress message
    error   = Signal(str)

    def __init__(self, notebook_id: str, kind: str, lang: str = "en",
                 instructions: str = "",
                 source_ids: list | None = None):
        super().__init__()
        self.notebook_id    = notebook_id
        self.kind           = kind
        self.lang           = lang
        self.instructions   = instructions
        self.source_ids     = source_ids or None  # None = dùng tất cả

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _gen():
                async with await NotebookLMClient.from_storage() as client:
                    k   = self.kind
                    sid = self.source_ids  # None = all sources
                    if k == "mind_map":
                        result = await client.artifacts.generate_mind_map(
                            self.notebook_id, source_ids=sid)
                        return result.note_id or ""
                    elif k in ("briefing_doc", "study_guide", "blog_post"):
                        from notebooklm.rpc.types import ReportFormat
                        fmt_map = {
                            "briefing_doc": ReportFormat.BRIEFING_DOC,
                            "study_guide":  ReportFormat.STUDY_GUIDE,
                            "blog_post":    ReportFormat.BLOG_POST,
                        }
                        st = await client.artifacts.generate_report(
                            self.notebook_id, report_format=fmt_map[k],
                            language=self.lang,
                            extra_instructions=self.instructions or None,
                            source_ids=sid,
                        )
                    elif k == "flashcards":
                        st = await client.artifacts.generate_flashcards(
                            self.notebook_id,
                            instructions=self.instructions or None,
                            source_ids=sid,
                        )
                    elif k == "quiz":
                        st = await client.artifacts.generate_quiz(
                            self.notebook_id,
                            instructions=self.instructions or None,
                            source_ids=sid,
                        )
                    elif k == "data_table":
                        try:
                            st = await client.artifacts.generate_data_table(
                                self.notebook_id, language=self.lang,
                                instructions=self.instructions or None,
                                source_ids=sid,
                            )
                        except Exception as e:
                            if not _is_studio_refusal(e):
                                raise
                            # Seen since November 2026 on notebooks whose Studio
                            # has no Data Table tile; the chat still makes one.
                            raise RuntimeError(
                                "NotebookLM would not create a Data Table for this "
                                "notebook. Google seems to have withdrawn it from Studio "
                                "on some accounts. Ask for it in the chat instead, for "
                                "example: \"List the design data as a CSV table\". "
                                f"(NotebookLM said: {e})") from e
                    elif k == "infographic":
                        st = await client.artifacts.generate_infographic(
                            self.notebook_id, language=self.lang,
                            instructions=self.instructions or None,
                            source_ids=sid,
                        )
                    elif k == "slide_deck":
                        st = await client.artifacts.generate_slide_deck(
                            self.notebook_id, language=self.lang,
                            instructions=self.instructions or None,
                            source_ids=sid,
                        )
                    elif k == "audio":
                        st = await client.artifacts.generate_audio(
                            self.notebook_id, language=self.lang,
                            instructions=self.instructions or None,
                            source_ids=sid,
                        )
                    else:
                        raise ValueError(f"Unknown artifact kind: {k}")
                    try:
                        final = await client.artifacts.wait_for_completion(
                            self.notebook_id, st.task_id, timeout=600
                        )
                        return final.task_id or st.task_id
                    except TimeoutError:
                        # For media artifacts the server may still complete after
                        # our poll window. Return the task_id so the artifact
                        # list can be refreshed and the user can open it.
                        return st.task_id
            self.done.emit(_run_async(_gen()))
        except Exception as e:
            self.error.emit(str(e))


class OpenArtifactWorker(QThread):
    """Download artifact content; emits (kind, data) where data is str or bytes path."""
    done  = Signal(str, str)   # kind, content_or_path
    error = Signal(str)

    def __init__(self, notebook_id: str, artifact_id: str, kind: str):
        super().__init__()
        self.notebook_id = notebook_id
        self.artifact_id = artifact_id
        self.kind        = kind

    def run(self):
        import os, tempfile
        _NUM_KIND = {
            "1": "audio", "2": "report", "3": "video",
            "4": "quiz",  "5": "mind_map", "6": "flashcards",
            "7": "infographic", "8": "slide_deck", "9": "data_table",
        }
        try:
            from notebooklm import NotebookLMClient
            async def _open():
                async with await NotebookLMClient.from_storage() as client:
                    k   = _NUM_KIND.get(self.kind, self.kind)
                    tmp = tempfile.mkdtemp(prefix="finder_studio_")
                    if k == "mind_map":
                        # Download saved mind map JSON directly from NbLM (no re-generation)
                        import json as _json
                        path = os.path.join(tmp, "mind_map.json")
                        await client.artifacts.download_mind_map(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        with open(path, encoding="utf-8") as f:
                            tree = _json.load(f)
                        return ("mind_map_saved", _json.dumps(tree, ensure_ascii=False))
                    elif k in ("briefing_doc", "study_guide", "blog_post", "report"):
                        path = os.path.join(tmp, "report.md")
                        await client.artifacts.download_report(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        with open(path, encoding="utf-8") as f:
                            return ("report_md", f.read())
                    elif k == "flashcards":
                        path = os.path.join(tmp, "flashcards.html")
                        await client.artifacts.download_flashcards(
                            self.notebook_id, path,
                            artifact_id=self.artifact_id, output_format="html")
                        with open(path, encoding="utf-8") as f:
                            return ("html_view", f.read())
                    elif k == "quiz":
                        path = os.path.join(tmp, "quiz.html")
                        await client.artifacts.download_quiz(
                            self.notebook_id, path,
                            artifact_id=self.artifact_id, output_format="html")
                        with open(path, encoding="utf-8") as f:
                            return ("html_view", f.read())
                    elif k == "data_table":
                        path = os.path.join(tmp, "data_table.csv")
                        await client.artifacts.download_data_table(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        return ("csv_path", path)
                    elif k == "infographic":
                        path = os.path.join(tmp, "infographic.png")
                        await client.artifacts.download_infographic(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        return ("image_path", path)
                    elif k == "slide_deck":
                        path = os.path.join(tmp, "slides.pdf")
                        await client.artifacts.download_slide_deck(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        return ("file_path", path)
                    elif k == "audio":
                        path = os.path.join(tmp, "audio.mp4")
                        await client.artifacts.download_audio(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        return ("file_path", path)
                    elif k == "video":
                        path = os.path.join(tmp, "video.mp4")
                        await client.artifacts.download_video(
                            self.notebook_id, path, artifact_id=self.artifact_id)
                        return ("file_path", path)
                    else:
                        raise ValueError(f"Unknown kind: {k}")
            kind, data = _run_async(_open())
            self.done.emit(kind, data)
        except Exception as e:
            self.error.emit(str(e))


# ── End Studio Workers ────────────────────────────────────────────────────────


class NlmCall(QThread):
    """One call that needs no job of its own: NlmCall(lambda client: client.notes.delete(nb_id, note_id))."""
    done  = Signal(object)
    error = Signal(str)

    def __init__(self, call):
        super().__init__()
        self._call = call           # the client -> what to wait for

    def run(self):
        try:
            from notebooklm import NotebookLMClient
            async def _do():
                async with await NotebookLMClient.from_storage() as client:
                    return await self._call(client)
            self.done.emit(_run_async(_do()))
        except Exception as e:
            self.error.emit(str(e))


class PageFindWorker(QThread):
    """Runs _find_page_for_citation in background; emits found(page) when done."""
    found = Signal(int)   # page index (0-based)

    def __init__(self, pdf_path: str, cited_text: str):
        super().__init__()
        self.pdf_path   = pdf_path
        self.cited_text = cited_text

    def run(self):
        import re
        try:
            import fitz
            doc = fitz.open(self.pdf_path)
            try:
                # Pass 1: exact snippet (shrinking)
                for length in (60, 40, 20):
                    snippet = self.cited_text[:length].strip()
                    if len(snippet) < 8:
                        continue
                    for i in range(len(doc)):
                        if doc[i].search_for(snippet):
                            self.found.emit(i)
                            return
                # Pass 2: uppercase keyword matching
                keywords = list(dict.fromkeys(
                    re.findall(r'\b[A-Z][A-Z0-9_\-]{3,}\b', self.cited_text)))[:8]
                if keywords:
                    best_page, best_score = None, 0
                    for i in range(len(doc)):
                        score = sum(1 for k in keywords if k in doc[i].get_text())
                        if score > best_score:
                            best_score, best_page = score, i
                    if best_score >= 3:
                        self.found.emit(best_page)
            finally:
                doc.close()
        except Exception:
            pass
        # Not found — do not emit (preview stays at page 0)
