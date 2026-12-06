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

**Build (PyInstaller).** The complete, current onedir command lives in the docstring at the top of `Finding9.py` — copy it from there rather than reconstructing it. The three `.spec` files on disk are gitignored and drift, so they are not a reliable source. New modules under `ui/` or `core/` are picked up by Analysis automatically and need no spec change; new *data* files (JSON, the CLI helpers) do.

PyInstaller 6 puts everything listed in `datas` under `_internal/`, but `paths.APP_DIR` is the folder holding the `.exe` — so a file the app opens through `APP_DIR` cannot be shipped through the spec at all. **`DATABRAIN.md` has to be copied beside the `.exe` by hand after the build**; the `--add-data` copy inside the bundle is only the fallback `_load_domain_md()` reaches for when the outer one is missing, so the notes stay editable without a rebuild. The two CLI helpers need no copying — see below. No dist built before this was carried any of them, which is why Data Brain's DB mode had never worked from a packaged build.

**Build (Nuitka).** Double-click `build_nuitka.bat` (asks CPU or GPU, activates `venv`), or run `.\build_nuitka.ps1` (`-Gpu` for the CUDA build under `build_nuitka\gpu\`, `-ReleaseName` to skip the prompt). It asks for the release name *before* building (Enter = `Finding<DefaultVersion>`) and lays it out like a PyInstaller onedir: `<release>\_internal\` is the whole Nuitka dist, and `<release>\<release>.exe` beside it is a ~70 KB C# launcher, compiled by the .NET Framework's `csc.exe`, that starts `_internal\<release>.exe` with the same arguments. The name names the folder and both exes, and the version number in it (`Finding9.6.3` → 9.6.3) becomes their Windows file version, so a new release needs no edit to the script. The launcher exists because Nuitka cannot separate its exe from its DLLs. `DATABRAIN.md`, the OCR model and Chromium ship inside `_internal\` and need no copying; the build ships no JSON. Chromium has to go in through `--include-raw-dir`: `--include-data-dir` silently drops every `.exe`, `.dll` and `.bin`, and every Nuitka build until 2026-11-17 shipped a Chromium folder without `chrome.exe` or `chrome.dll`, so NotebookLM's login failed with Playwright's "Executable doesn't exist". Check any packaged build with `<exe> --selftest`, which prints one JSON line of imports and resolved paths, down to the `chrome.exe` Playwright will launch. Two Nuitka traps, both confirmed in its source: `sys.executable` is a `<dist>\python.exe` that does not exist, and `__compiled__.containing_dir` is the folder *above* the dist. `paths._nuitka_exe()` uses `__compiled__.process_exe`, and `paths.program_exe()` is what the CLI-helper commands run — before this, every Nuitka build missed `DATABRAIN.md`, the English OCR model and the bundled Chromium.

OCR recognises text with PaddleOCR's English model, `models/ocr/en_PP-OCRv4_rec_mobile.onnx` (7.6 MB, gitignored — `paths.ocr_rec_model()` says where it comes from). A fresh clone has to fetch it; without it OCR falls back to RapidOCR's bundled Chinese recogniser, which runs English words together, and Create DB's OCR notice says the model is missing. The build ships it with `--add-data "models/ocr;models/ocr"`.

**There is no test suite, no linter and no packaging config.** No `pytest`, `pyproject.toml`, `setup.cfg` or `tox.ini` exists anywhere in the tree. Do not invent a test command. The two checks actually used here are:

```bash
python -c "import ast; ast.parse(open('ui/main_window.py', encoding='utf-8').read())"   # syntax
python -c "from ui.main_window import FileSearchApp; print('ok')"                       # import smoke test
```

The app is normally running live under the VS Code debugger while you work — never kill stray `python.exe` processes without checking which one it is.

**OCR changes are measured, not tested.** `ocr_bench.py` reads a fixed set of text-layer pages (and any drawing sheets you name) the way Create DB does and prints the share of words read, the full KKS tags found and the seconds per page. Run it before and after touching `core/ocr_engine.py`, `core/kks.py` or the OCR paths of `core/create_index_v3.py`, with the app's own build stopped so the GPU is free:

```bash
python ocr_bench.py --docs "<folder of PDFs>" --sheet "<P&ID.pdf>=<drawing no>" --register "<sqlite with kks_xref>"
```

The page choice is kept in `ocr_bench_set.json` (gitignored) so runs compare like with like. On an RTX 4060 the last measurement was A4 98.2% at 0.7 s a page, A3 93.9% at 2.0 s, and the MAW P&ID at 600 dpi 17 of its 18 printed tags in 17 s. Differences under about 10% in time are run-to-run noise.

**The two read-only CLI helpers.** These exist so the Data Brain agent can drive them through `Bash`, and they are also the fastest way for you to inspect the data yourself:

```bash
python db_query.py "<db path>" "SELECT ..."       # SELECT only; opens file:...?mode=ro
python logic_query.py cpus  <dcs_folder>
python logic_query.py find  <dcs_folder> <signal>
python logic_query.py why   <dcs_folder> <signal>   # what makes this signal go true
python logic_query.py tree  <dcs_folder> <signal>
python logic_query.py trace <dcs_folder> <signal>
```

Each prints exactly one JSON object on stdout; failures print `{"error": ...}` and exit non-zero. Signals are addressed by name or by `ref` = `"<db file>|<sheet>|<net>"`.

A packaged build ships no `python.exe`, so `python db_query.py …` cannot run there. The exe dispatches both scripts itself: `Finding9.py` checks for `--db-query` / `--logic-query` before Qt is imported and hands the remaining arguments to the same `main()`, and the literal `import db_query` / `import logic_query` in that block is also what makes PyInstaller bundle them. **Prompts must build the command from `paths.db_query_cmd()` / `paths.logic_query_cmd()`**, never spell out `python db_query.py`, or they break in the frozen app. Both return the `python …` form from source, so the scripts stay usable on their own and dev behaviour is unchanged.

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

**Selecting a DB Search result shows where the keyword is** — a crop of its page with the hit boxed in red, ◀ ▶ through the places, *Whole page* to see them all, double-click to open, Ctrl+wheel to zoom about the mouse, left-drag to move a picture larger than the panel. `_PreviewCanvas` paints the pixmap at the zoomed size rather than scaling it, so zooming costs no memory; once the wheel stops, a picture shown larger than its pixels is drawn again finer (`render(scale=)`, within `ZOOM_MAX_DPI` / `ZOOM_MAX_PX`). Every new picture — another row, ◀ ▶, *Whole page* — starts back at the panel's width. `core/hit_preview.py` (Qt-free) finds the spots and renders them; `_PreviewJob` runs it off the UI thread, one at a time, and a sequence number drops answers for a row no longer selected. Spots come from two places: a tag on a page PaddleOCR read is in the `tag_boxes` table (fractions of the rendered page; filled by `extract_pages(places=...)` and `insert_tag_boxes`), and a tag or phrase on a text-layer page is found in the PDF's words when the row is selected — text coordinates are of the *unrotated* page, so they go through `page.rotation_matrix`, while a render `clip=` is in rotated coordinates. A phrase on an OCR'd page has no position and its page shows whole, unmarked; so does every hit in a database built before `tag_boxes`. `tag_boxes` is optional: never refuse a database for lacking it.

**Incremental re-reads drawings asked for at a finer resolution.** `files.drawing_dpi` records the "OCR drawings" setting a file's sheets were read at (0 none, -1 read before it was recorded, taken as 300). An incremental build normally skips a file whose size and time are unchanged (`_is_unchanged`); `_finer_drawings` overrides that when the setting is now higher and reading finer can see more — always for a drawn sheet, for a scanned one only up to its own scan resolution. So a folder can be built at 300 dpi and its drawings alone brought to 600 later.

**Semantic vectors are made file by file** (`core/semantic.py` `embed_file`): with *Semantic* ticked, each file's chunks are embedded right after they are written and committed with them, and a file an incremental build skips is topped up as it passes; `build_embeddings` at the end only catches what is left. They used to be made only after the last file, and a stop anywhere before that skipped them silently — a 36-hour build stopped near its end had 140,248 chunks and no vector. A build now reports how far the vectors go (`semantic.coverage`: the Done dialog, the status bar, the skip log when incomplete, and Open DB), so a database is never taken for searchable by meaning when it is not. Keep both properties: never defer the vectors to the end, never skip them without saying so.

**A build survives a crash or a power cut** (all in `core/create_index_v3.py`). It commits after every file read by OCR or embedded and at least every `COMMIT_SECONDS` (30), not only every `COMMIT_EVERY` (50) files; writes with `synchronous=FULL`, since NORMAL in rollback-journal mode can corrupt the file on a power cut; and keeps Windows awake while it runs (`_keep_awake`, per thread). While it runs, `<db>_inprogress.json` (`progress_marker`) says which file it is reading; a build that ends in any way deletes it, so finding it means the last one was cut off — Open DB then says so and ticks Incremental, and Start without Incremental asks (`_carry_on_check`). Each cut-off while reading a file counts against it in `interrupted_reads`; at `CRASHES_TO_SKIP` (2) the file is left out, with the reason in the skip log, until it changes — a damaged PDF that crashes MuPDF or the OCR runtime would otherwise end every build at the same place. A build never indexes skip logs or markers (`_is_build_artefact`: `x_skipped.txt` beside `x.db`), and removes those an older build indexed.

DB Search shows Name, System, Rev, Source and Pages (the path is the Name tooltip); its columns can be resized and dragged, and a header click sorts (names naturally, Pages by how many pages hold the keyword); each new search starts back in relevance order. Both result tables take the **Source** label (OCR / Text+OCR / Text / Scanned), its colour and tooltip, and the **Pages** text from `core/doc_source.py`, which is Qt-free. `files.ocr` counts the pages read by OCR; a database built before it has no such column, so `doc_source.ocr_column()` selects NULL and its scans show as "Scanned/OCR". That is a display fallback for one optional column, not a limited mode — the required-schema refusal above still applies. `ui/index_search_window.py` keeps its query layer (`search_database`) Qt-free, and fetches `_RESULT_LIMIT + 1` rows so it can tell the user there are more results than it is showing.

### `ui/dcs_logic/` is a vendored copy

It is a verbatim copy of `T_Designer_Lite/core`, kept unmodified so upstream fixes can be re-copied rather than re-merged. **Do not refactor, restyle or tidy anything inside it.** Only `__init__.py` is local. Two deliberate departures from upstream, both documented in place:

- `dbreader.connect()` opens `file:...?mode=ro` — the design masters are never written.
- `project_index` writes its index to a caller-supplied `out_path=` under `DATA_DIR`, hashed per DCS folder, instead of the shared `~/.tdesigner_index.db`.

The importer, the Qt UI, the symbol geometry and the simulators were deliberately left behind. Entry points `logic_query.py` uses: `project_index.find`, `cond_tree.formula` / `build` / `blockers`, `signal_graph.trace_project`.

### The LLM layer

- **`core/llm_config.py` is the one place a default model name may live.** The three names originally shipped had all been withdrawn and were 404-ing from six separate call sites; `LEGACY_MODEL_REPLACEMENTS` now silently upgrades retired names on load. Vision defaults are separate (`DEFAULT_VISION_*`) because Groq serves no image-input model. The config file resolves in `paths.DATA_DIR` (see Runtime state); writes are atomic (tmp + fsync + `os.replace`); loading never raises — it falls back to `DEFAULT_CONFIG`.
- **`core/llm_client.py`** — four providers (`ollama`, `openrouter`, `groq`, `gemini`) behind `create_llm_client(provider_key, model_override="")`. The token budgets near the top each carry a comment recording the *measured* reason they are what they are (reasoning models spend the same budget on hidden thinking; Groq's free tier reserves prompt + `max_tokens` up front and returns HTTP 413). Change them only against a new measurement.
- **`core/ai_grouper.py`** — grouping is split on purpose: duplicate detection is deterministic and fully offline via `core/doc_naming.py` (`classify`, `duplicate_sets`), and only "what is this about" goes to a model. `_build_note()` reports a partial grouping rather than failing.
- **`ui/claude_assistant/agent.py`** switches its tool set on mode: with a `db_path` or `dcs_folder` set it gives the agent `["Bash", "WebSearch", "WebFetch"]` so it drives `db_query.py` / `logic_query.py`; otherwise `["Read", "Glob", "Grep", ...]`. An explicit `allowed_tools=` overrides both, which is how **Web Ask** gets `["WebSearch", "WebFetch"]` and nothing else even while a DB is loaded — see `_web_options` in `ui/claude_assistant/widget.py`.
- **`ui/claude_assistant/cli_locator.py`** is the one place the Claude Code CLI is found. A packaged build carries no `claude.exe`, so on any other machine it comes from the native installer (`%USERPROFILE%\.local\bin`, probed by path so no restart is needed) or from the `claude.exe` inside npm's package. npm's `claude.cmd` shim is never used: the SDK refuses to spawn it. The Login button, the sign-in badge and every `ClaudeAgentOptions` (`cli_path=`) take the same path, so a machine cannot sign in through one CLI and ask through another. Do not tell users to `npm install` on Windows.
- **`ui/claude_assistant/web_research.py`** is the Web Ask mode: the research/citation contract on one side, and on the other the audit that checks it. `ui/claude_assistant/worker.py` emits `tool_call(name, input)` beside `tool_used(name)`, the widget records every call in `_tool_calls`, and `tool_urls` / `audit` compare the URLs in the answer's `SOURCES:` block against the pages `WebFetch` actually opened. A model will credit a figure to a URL it only saw in a search snippet, so each source card says whether its page was really read, and the prompt is told the audit exists. The module is Qt-free on purpose — it is text in, text out, so the parser can be exercised from a plain script.
- **`ui/claude_assistant/history.py`** keeps every Data Brain turn, in every mode, in `paths.DATABRAIN_HISTORY` (`databrain_history.db` in `DATA_DIR`, covered by `*.db` in `.gitignore`). The widget opens a record in `_begin_turn` when a question is sent and files it in `_end_turn` when the answer is complete, across a retry, which is still the same question; a turn that failed before any text arrived is not kept. Each record carries the SQL and URLs the agent used, and each cited document's *latest* revision at the time, so reopening it (`_show_saved_turn`) can say a document has been revised since. `history_popup.py` is the 🕘 list: questions only, the answer shown in the chat on click with no call to Claude. Saved answers are never fed back to the model; the diagnosis precedents in `copilot.py` remain the only reuse. Qt-free, like `web_research.py`.
- **`core/obsidian_note.py`** is the NotebookLM tab's 📝 Obsidian button: it writes the answer on screen into the vault's `00-Inbox` in the vault's own form (`YYYYMMDD-HHMMSS-<slug>.md`, frontmatter `id` / `type` / `tags` / `created` / `source`). The vault sits on Google Drive for desktop, whose drive letter differs per machine, so `obsidian_config.json` keeps its path *without* the letter and `find_vault` tries every mounted letter for a folder holding `.obsidian` (last one found first, network drives last). Never store a vault path with its drive letter. Qt-free.
- **`core/obsidian_map.py`** (`python -m core.obsidian_map <export folder> <vault>`) writes the NotebookLM library into the vault as a map, `40-Sources/VP1`: one note per notebook and one per system code, each document a line ending in a block id (`block_id(<number>)`). It reads only the document headers of the Markdown export, never its 800 MB of page text. A saved answer links to the notebooks, systems and cited documents the map has (`[[GA#^vp1-c-l3-r-ga-24011|…]]`, `map_names`), so a map note's backlinks are the questions asked about it. A document whose number names another system than the export filed it under is listed under both, or the link built from its number would miss. The vault is on Drive, so a note is written only when its text changes, dated by the export; text below the `KEEP` line survives a rebuild, a same-named note it did not write is never touched, and stale notes are reported, not deleted. Qt-free.
- `llm_config.json` holds the API keys and is gitignored. Never print a key value — report it as `<set, N chars>`.

### Theming and icons

- `ui/themes.py` holds **8** themes (0 Metal Blue … 7 Daylight). `_current_index` is module-level and **not persisted**, so every launch starts on **5 Arctic**, the ice-blue one. The only way to switch is the hidden keyword `@colour0`…`@colour7` typed into the Keyword box (matched in `ui/main_window.py` around line 821). There is no visible picker.
- Three surfaces, three questions, and a theme may answer them separately: `is_light()` for the frame (toolbar, sidebar, buttons), `light_page()` for the content page (tree, text views) and `light_bar()` for the window behind the tab bar. Arctic answers False / True / True — a near-white window framing a white page while wearing the dark frame. A theme may also carry its own `"chrome"` dict, which `chrome()` merges last and which beats all three; Arctic uses it for its sidebar.
- The theme QSS styles the results-tree body too, and its background is **white under Metal Blue, Arctic and Daylight but dark under the other five** — any fixed colour chosen against a white tree will fail on the dark ones.
- `ui/icons.py` embeds 25 monochrome Lucide SVGs. **Qt does not resolve SVG `currentColor` — it renders black.** Icons are tinted by painting the shape, then `QPainter.CompositionMode_SourceIn` + `fillRect(colour)`. That is why every call site passes an explicit colour.
- Which colour depends on the surface. *Themed* widgets live under `self.main_widget` and follow `themes.ink()`. *Native* surfaces — `QMenu`, `MultiFolderDialog`, anything parented straight to the `QMainWindow` — are light Windows surfaces and must use the fixed dark `icons.INK_NATIVE`.
- **A widget's own `setStyleSheet` overrides the theme QSS** applied to `main_widget`. This is why parts of the chrome stay blue in every theme.
- `HudPanel` in `ui/hud_widgets.py` is never instantiated, so all seven `"hud"` dicts in `ui/themes.py` are dead configuration.

### The File Search keyword DSL

The keyword box is a small language implemented in `core/search_engine.py` and `core/percent_exclude_search.py`:

| Input | Meaning |
|---|---|
| `A,B` | name contains A **or** B (any number of comma-separated terms) |
| `A%B` | contains A, does **not** contain B |
| `A*B` | contains both, in either order |
| anything else | case-insensitive substring |

### Runtime state

Almost every file the app writes is gitignored — the repo is code only: `containers_data.json`, `container_parents.json`, `db_list.json`, `claude_db.json`, `llm_config.json`, `gsheet_config.json`, `sync_config.json`, `file_stats.json`, `synonyms.json`, `summaries.json`, `exe_addons.json`, `nlm_source_map.json`, `obsidian_config.json`, plus all `*.db`, `images/`, `mindmaps/` and `reports/`. (`ui_state.json` is the one that *is* tracked.) Reach them through `paths.py` and assume they may be absent.

They live in `paths.DATA_DIR`, not `APP_DIR`: the repo root from source, beside the `.exe` under PyInstaller, and the release folder above `_internal\` under Nuitka — beside the program rather than inside it, so an update that replaces the program keeps the config, and users drop their JSON there. `APP_DIR` / `bundle_dir()` are for the read-only files the build ships. `migrate_user_data()` copies config found beside a Nuitka exe out to `DATA_DIR` once and never overwrites.

## Conventions

- **Write new code, comments and UI strings in English.** Much of the existing code and its docstrings are Vietnamese; leave what you are not otherwise touching alone, but do not add new Vietnamese.
- PySide6 traps that have bitten this codebase before: compare `item.checkState(0) == Qt.Checked` (never wrap it in `int()`); guard checkbox handlers with the `self._blocking` flag or they loop; `QPushButton.clicked` passes a `bool checked` argument, so connect with `lambda:` when the slot takes none.
- Files are CRLF in the working tree (`core.autocrlf=true`). When writing Python that rewrites a source file, use `io.open(..., newline="\r\n")`.
- The console here is cp1258 — a script that prints Vietnamese or emoji needs `sys.stdout.reconfigure(encoding="utf-8")`.
- Git: the working branch is **`new-layout`**, not `main`. `origin` is a **public** GitHub repo — plant PDFs and the vendor-manual-derived `macro_catalog.json` / `macro_manual.json` must never be pushed, and are gitignored. Never `git add -A` or `git add .`; stage named files.

## About `CODEBASE.md`

There is a second architecture document, `CODEBASE.md`, in Vietnamese. It is useful background but **verifiably stale**: it documents a `core/rag/` package and a root `vector_store_builder.py` that do not exist, says "6 bộ màu" where `ui/themes.py` has 7, and predates `ui/claude_assistant/`, `ui/dcs_logic/`, `ui/icons.py`, `core/ai_grouper.py`, `logic_query.py` and `db_query.py`. Prefer this file, and verify anything you take from `CODEBASE.md` against the code.
