# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

This file covers the **application codebase**: `Finding9.py`, a PySide6 desktop app for searching plant documents.

The **document-database domain** — the schema of `Databasev3.db`, the VP1 document naming convention and the operation-report workflow — lives in `DATABRAIN.md`. Read that file when asked to answer a question *from the documents* rather than change code. It is not merely documentation: `_load_domain_md()` in `ui/claude_assistant/widget.py` loads it at runtime as the Data Brain agent's system prompt, so editing it changes how the shipped app answers.

## Commands

```bash
pip install -r requirements.txt
python Finding9.py                    # run the app; no CLI arguments; Ctrl+C is ignored, close the window
```

`requirements.txt` does **not** list `claude_agent_sdk`, which `ui/claude_assistant/agent.py` imports. Install it separately if the Data Brain tab fails to load.

`notebooklm-py` is pinned `>=0.8.6,<1.0`. NotebookLM moved to `notebook.google.com` in July 2026; older versions still fetch their tokens from the old host, lose the cookies on its redirect and fail with "CSRF token not found", which the NotebookLM tab shows as "Auth expired". 1.0 drops the `async with await NotebookLMClient.from_storage()` form the tab uses throughout.

**Building a release** (PyInstaller or Nuitka): load the `build-release` skill (`.claude/skills/build-release/SKILL.md`) first — it holds the commands, the release layout, what has to be copied beside the exe by hand, and the traps of the frozen paths. Check any packaged build with `<exe> --selftest`.

OCR recognises text with PaddleOCR's English model, `models/ocr/en_PP-OCRv4_rec_mobile.onnx` (7.6 MB, gitignored — `paths.ocr_rec_model()` says where it comes from). A fresh clone has to fetch it; without it OCR falls back to RapidOCR's bundled Chinese recogniser, which runs English words together, and Create DB's OCR notice says the model is missing. The build ships it with `--add-data "models/ocr;models/ocr"`.

**There is no test suite, no linter and no packaging config.** No `pytest`, `pyproject.toml`, `setup.cfg` or `tox.ini` exists anywhere in the tree. Do not invent a test command. The two checks actually used here are:

```bash
python -c "import ast; ast.parse(open('ui/main_window.py', encoding='utf-8').read())"   # syntax
python -c "from ui.main_window import FileSearchApp; print('ok')"                       # import smoke test
```

The app is normally running live under the VS Code debugger while you work — never kill stray `python.exe` processes without checking which one it is.

**OCR changes are measured, not tested**, with `ocr_bench.py` — how and when is in `core/CLAUDE.md`.

**The three read-only CLI helpers.** These exist so the Data Brain agent can drive them through `Bash`, and they are also the fastest way for you to inspect the data yourself:

```bash
python db_query.py "<db path>" "SELECT ..."       # SELECT only; opens file:...?mode=ro
python logic_query.py cpus  <dcs_folder>
python logic_query.py find  <dcs_folder> <signal>
python logic_query.py why   <dcs_folder> <signal>   # what makes this signal go true
python logic_query.py tree  <dcs_folder> <signal>
python logic_query.py trace <dcs_folder> <signal>
python page_image.py "<db path>" <file id|doc_number> <page> [RxC:n]   # a page as a PNG for the agent's Read
python page_image.py --file "<pdf or picture>" <page> [RxC:n]          # the same for a file in no DB (an attachment)
```

Each prints exactly one JSON object on stdout; failures print `{"error": ...}` and exit non-zero. Signals are addressed by name or by `ref` = `"<db file>|<sheet>|<net>"`.

A packaged build ships no `python.exe`, so `python db_query.py …` cannot run there. The exe dispatches the scripts itself: `Finding9.py` checks for `--db-query` / `--logic-query` / `--page-image` before Qt is imported and hands the remaining arguments to the same `main()`, and the literal imports in that block are also what makes PyInstaller bundle them. **Prompts must build the command from `paths.db_query_cmd()` / `paths.logic_query_cmd()` / `paths.page_image_cmd()`**, never spell out `python db_query.py`, or they break in the frozen app. From source the first two return the `python …` form, so the scripts stay usable on their own; `page_image_cmd()` names the running interpreter instead, because it needs PyMuPDF and Pillow. `page_image.py` writes its PNG to `paths.DATABRAIN_SCRATCH` (system temp), the folder the agent's `Read` gate opens.

## Architecture

### The shell

`Finding9.py` sets `PLAYWRIGHT_BROWSERS_PATH` when frozen, then hands everything to `FileSearchApp(QMainWindow)` in `ui/main_window.py`. `_setup_body()` builds three regions:

- a fixed 80 px `QFrame#sidebar` — three *checkable* panel buttons (Containers / Tools / Add-ons) plus a *non-checkable* **Config LLM** button. That last button is deliberately excluded from `_sidebar_btns` / `_sidebar_icons` so it never latches or lights up green; keep it that way.
- `self._search_tabs` — four tabs in order: **File Search** (built inline), **DB Search** (`ui/index_search_window.py`), **NotebookLM** (`ui/notebooklm_window.py`), **Data Brain** (`ui/claude_assistant/widget.py`).
- `self._right_stack` — a `QStackedWidget` whose pages 0/1/2 are containers / tools / exe add-ons, revealed by the sidebar buttons.

`core/` is UI-free logic and should stay importable without Qt; the exceptions are `core/workers.py` and `core/ai_grouper.py`, which own the `QThread` workers. `ui/` is all PySide6.

**Never hardcode a path.** `paths.py` defines every one, and `get_app_dir()` returns `os.path.dirname(sys.executable)` when frozen but the module directory otherwise. A hardcoded path works in development and breaks the packaged exe silently.

### One database schema, read by two tabs

This is the most important structural rule in the repo.

| Tab | Config file | Database | Access |
|---|---|---|---|
| **DB Search** | `db_list.json` | a Create DB database — `files_fts` / `chunks_fts` phrase search plus `LIKE` on the name, `kks_tags` for a typed tag, `chunks.page_start/page_end` for the Pages column and `doc_revisions` for Rev / "Latest revision only"; always `name != 'BASE_PATH'`, `_RESULT_LIMIT = 500` | read-only |
| **Data Brain** | `claude_db.json` | a Create DB database plus a `dcs_folder` of Toshiba DCS CAD databases | read-only |

Both tabs read the schema `core/create_index_v3.py` writes (Tools → Create DB), so one file can serve both; the two config files stay separate and may point at the same database. This replaced, on 2026-10-22, the old split in which DB Search read the simple `create_index2.1.py` schema of `AB Drawings.db`.

DB Search **refuses** a database that lacks `chunks`, `doc_revisions`, `kks_tags`, the two FTS tables or the chunk page columns — `AB Drawings.db`, and any Create DB build from before those were added — with a message to rebuild it (into a new file, or with *Incremental* unticked, since an incremental run leaves already-indexed files without pages or tags) and an offer to drop it from `db_list.json`. Do not add cross-schema detection or a "limited mode" that searches such a database in part. Always open with `sqlite3.connect(f"file:{path}?mode=ro", uri=True)` and never write: `AB Drawings.db` is still the live daily database, and the DCS databases are the plant's design masters.

The KKS tag pattern lives in `core/kks.py` (unit prefix `00`/`10`/`20` only), shared by the indexer and DB Search so a typed tag is read exactly as it was stored. `kks.search_globs()` turns a typed tag into `kks_tags.tag_norm` patterns: any spacing or dash, and a tag typed without its unit (`MAW85 AA001`) stands for it on every unit, one indexed pattern per prefix.

**Both search boxes run one query**, `core/fts_search.py` (Qt-free): DB Search's keyword mode and the Create DB window's own search. A keyword is found as a phrase in the FTS index (words together and in order, across line breaks and dashes, last word a prefix), in a file name by `LIKE`, or as a KKS tag; after those, marked `loose` and shown in grey italics, come files holding every space-separated term apart. Keep the two boxes on it — they used to disagree, one matching every word anywhere and the other a raw `LIKE` substring that missed a phrase split by a line break. The measurements behind the choice are in the module docstring.

**Selecting a DB Search result shows where the keyword is**, boxed in red on a crop of its page. `_PreviewCanvas` paints the pixmap at the zoomed size rather than scaling it, so zooming costs no memory; once the wheel stops, a picture shown larger than its pixels is drawn again finer (`render(scale=)`, within `ZOOM_MAX_DPI` / `ZOOM_MAX_PX`). Every new picture — another row, ◀ ▶, *Whole page* — starts back at the panel's width. `core/hit_preview.py` (Qt-free) finds the spots and renders them; `_PreviewJob` runs it off the UI thread, one at a time, and a sequence number drops answers for a row no longer selected. Spots come from two places: a tag on a page PaddleOCR read is in the `tag_boxes` table (fractions of the rendered page; filled by `extract_pages(places=...)` and `insert_tag_boxes`), and a tag or phrase on a text-layer page is found in the PDF's words when the row is selected — text coordinates are of the *unrotated* page, so they go through `page.rotation_matrix`, while a render `clip=` is in rotated coordinates. A phrase on an OCR'd page has no position and its page shows whole, unmarked; so does every hit in a database built before `tag_boxes`. `tag_boxes` is optional: never refuse a database for lacking it.

How a Create DB build behaves — incremental re-reads of drawings asked for finer, semantic vectors made file by file, surviving a crash or a power cut — is in `core/CLAUDE.md`, which loads when you work under `core/`.

Both result tables take the **Source** label (OCR / Text+OCR / Text / Scanned), its colour and tooltip, and the **Pages** text from `core/doc_source.py`, which is Qt-free. `files.ocr` counts the pages read by OCR; a database built before it has no such column, so `doc_source.ocr_column()` selects NULL and its scans show as "Scanned/OCR". That is a display fallback for one optional column, not a limited mode — the required-schema refusal above still applies. `ui/index_search_window.py` keeps its query layer (`search_database`) Qt-free, and fetches `_RESULT_LIMIT + 1` rows so it can tell the user there are more results than it is showing.

### `ui/dcs_logic/` is a vendored copy

It is a verbatim copy of `T_Designer_Lite/core`, kept unmodified so upstream fixes can be re-copied rather than re-merged. **Do not refactor, restyle or tidy anything inside it.** Only `__init__.py` is local. Two deliberate departures from upstream, both documented in place:

- `dbreader.connect()` opens `file:...?mode=ro` — the design masters are never written.
- `project_index` writes its index to a caller-supplied `out_path=` under `DATA_DIR`, hashed per DCS folder, instead of the shared `~/.tdesigner_index.db`.

The importer, the Qt UI, the symbol geometry and the simulators were deliberately left behind. Entry points `logic_query.py` uses: `project_index.find`, `cond_tree.formula` / `build` / `blockers`, `signal_graph.trace_project`.

### The LLM layer

- **`core/llm_config.py` is the one place a default model name may live.** The three names originally shipped had all been withdrawn and were 404-ing from six separate call sites; `LEGACY_MODEL_REPLACEMENTS` now silently upgrades retired names on load. Vision defaults are separate (`DEFAULT_VISION_*`) because Groq serves no image-input model. The config file resolves in `paths.DATA_DIR` (see Runtime state); writes are atomic (tmp + fsync + `os.replace`); loading never raises — it falls back to `DEFAULT_CONFIG`.
- `core/CLAUDE.md` covers `core/llm_client.py`'s measured token budgets, `core/ai_grouper.py` and the two Obsidian modules (`obsidian_note.py`, `obsidian_map.py`); `ui/claude_assistant/CLAUDE.md` covers Data Brain's internals — the tool set per mode in `agent.py`, `cli_locator.py`, Web Ask's citation audit in `web_research.py`, and `history.py`. Two of their rules apply anywhere: do not tell users to `npm install` Claude Code on Windows, and never store an Obsidian vault path with its drive letter.
- `llm_config.json` holds the API keys and is gitignored. Never print a key value — report it as `<set, N chars>`.

### Theming and icons

In `ui/CLAUDE.md`, which loads when you work under `ui/`: the 8 themes and the hidden `@colour0`…`@colour7` switch, the three light/dark questions a theme answers, and why every icon call passes an explicit colour.

### The File Search keyword DSL

The keyword box is a small language — `A,B` either, `A%B` A but not B, `A*B` both in any order, anything else a case-insensitive substring — implemented in `core/search_engine.py` and `core/percent_exclude_search.py`.

### Runtime state

Almost every file the app writes is gitignored (`.gitignore` lists them) — the repo is code only; `ui_state.json` is the one that *is* tracked. Reach them through `paths.py` and assume they may be absent.

They live in `paths.DATA_DIR`, not `APP_DIR`: the repo root from source, beside the `.exe` under PyInstaller, and the release folder above `_internal\` under Nuitka — beside the program rather than inside it, so an update that replaces the program keeps the config, and users drop their JSON there. `APP_DIR` / `bundle_dir()` are for the read-only files the build ships. `migrate_user_data()` copies config found beside a Nuitka exe out to `DATA_DIR` once and never overwrites.

## Conventions

- **Write new code, comments and UI strings in English.** Much of the existing code and its docstrings are Vietnamese; leave what you are not otherwise touching alone, but do not add new Vietnamese.
- PySide6 traps that have bitten this codebase before: compare `item.checkState(0) == Qt.Checked` (never wrap it in `int()`); guard checkbox handlers with the `self._blocking` flag or they loop; `QPushButton.clicked` passes a `bool checked` argument, so connect with `lambda:` when the slot takes none.
- Files are CRLF in the working tree (`core.autocrlf=true`). When writing Python that rewrites a source file, use `io.open(..., newline="\r\n")`.
- The console here is cp1258 — a script that prints Vietnamese or emoji needs `sys.stdout.reconfigure(encoding="utf-8")`.
- Git: the working branch is **`new-layout`**, not `main`. `origin` is a **public** GitHub repo — plant PDFs and the vendor-manual-derived `macro_catalog.json` / `macro_manual.json` must never be pushed, and are gitignored. Never `git add -A` or `git add .`; stage named files.

## About `CODEBASE.md`

There is a second architecture document, `CODEBASE.md`, in Vietnamese. It is useful background but **verifiably stale**: it documents a `core/rag/` package and a root `vector_store_builder.py` that do not exist, says "6 bộ màu" where `ui/themes.py` has 8, and predates `ui/claude_assistant/`, `ui/dcs_logic/`, `ui/icons.py`, `core/ai_grouper.py`, `logic_query.py` and `db_query.py`. Prefer this file, and verify anything you take from `CODEBASE.md` against the code.
