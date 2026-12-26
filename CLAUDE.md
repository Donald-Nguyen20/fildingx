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

OCR recognises text with PP-OCRv6 medium and the English PP-OCRv4 together (`core/CLAUDE.md`, OCR): three files in `models/ocr/` (84 MB, gitignored — `paths.OCR_MODEL_FILES` says where they come from). A fresh clone has to fetch them; without v6 the v4 one reads alone, without either OCR falls back to RapidOCR's bundled Chinese recogniser, which runs English words together, and Create DB's OCR notice names what is missing. The build ships them with `--add-data "models/ocr;models/ocr"`.

**There is no test suite, no linter and no packaging config.** No `pytest`, `pyproject.toml`, `setup.cfg` or `tox.ini` exists anywhere in the tree. Do not invent a test command. The two checks actually used here are:

```bash
python -c "import ast; ast.parse(open('ui/main_window.py', encoding='utf-8').read())"   # syntax
python -c "from ui.main_window import FileSearchApp; print('ok')"                       # import smoke test
```

The app is normally running live under the VS Code debugger while you work — never kill stray `python.exe` processes without checking which one it is.

**OCR changes are measured, not tested**, with `ocr_bench.py` — how and when is in `core/CLAUDE.md`.

**The read-only CLI helpers.** These exist so the Data Brain agent can drive them through `Bash`, and they are also the fastest way for you to inspect the data yourself:

```bash
python db_query.py "<db path>" "SELECT ..."       # SELECT only; opens file:...?mode=ro
python logic_query.py cpus  <dcs_folder>
python logic_query.py find  <dcs_folder> <signal>
python logic_query.py why   <dcs_folder> <signal>   # what makes this signal go true
python logic_query.py tree  <dcs_folder> <signal>
python logic_query.py trace <dcs_folder> <signal>
python page_image.py "<db path>" <file id|doc_number> <page> [RxC:n]   # a page as a PNG for the agent's Read
python page_image.py --file "<pdf or picture>" <page> [RxC:n]          # the same for a file in no DB (an attachment)
python page_image.py "<db path>" <file id> <page> "x0,y0,x1,y1[@90]" "x,y;x,y"   # a crop, turned, with numbered points on it
python tag_card.py "<db path>" <KKS tag> ["<dcs folder>"]              # what the Properties panel reads for a tag
```

Two more serve the files the agent makes (`ui/claude_assistant/CLAUDE.md`): `work_script.py "<script>"` runs a script it wrote, with `paths.DATABRAIN_WORK` as the only folder it can write to, and `file_pages.py "<file>"` shows it the pages of a file there. Data Brain's shell runs these six and nothing else, so a new helper goes into `paths.HELPERS`.

Each prints exactly one JSON object on stdout; failures print `{"error": ...}` and exit non-zero. Signals are addressed by name or by `ref` = `"<db file>|<sheet>|<net>"`.

A packaged build ships no `python.exe`, so `python db_query.py …` cannot run there. The exe dispatches the scripts itself: `Finding9.py` checks for `--db-query` / `--logic-query` / `--page-image` / `--tag-card` / `--work-script` / `--file-pages` (`paths.HELPERS`) before Qt is imported and hands the remaining arguments to the same `main()`, and the literal imports in that block are also what makes PyInstaller bundle them. **Prompts must build the command from `paths.db_query_cmd()` / `paths.logic_query_cmd()` / `paths.page_image_cmd()` / `paths.tag_card_cmd()` / `paths.work_script_cmd()` / `paths.file_pages_cmd()`**, never spell out `python db_query.py`, or they break in the frozen app. From source the first two return the `python …` form, so the scripts stay usable on their own; the others name the running interpreter instead, because they need PyMuPDF, Pillow and more. `page_image.py` writes its PNG to `paths.DATABRAIN_SCRATCH` (system temp), the folder the agent's `Read` gate opens.

## Architecture

### The shell

`Finding9.py` sets `PLAYWRIGHT_BROWSERS_PATH` when frozen, then hands everything to `FileSearchApp(QMainWindow)` in `ui/main_window.py`. `_setup_body()` builds three regions:

- a fixed 80 px `QFrame#sidebar` — three *checkable* panel buttons (Containers / Tools / Add-ons) plus a *non-checkable* **Config LLM** button. That last button is deliberately excluded from `_sidebar_btns` / `_sidebar_icons` so it never latches or lights up green; keep it that way.
- `self._search_tabs` — four tabs in order: **File Search** (built inline), **DB Search** (`ui/index_search_window.py`), **NotebookLM** (`ui/notebooklm_window.py`), **Data Brain** (`ui/claude_assistant/widget.py`).
- `self._right_stack` — a `QStackedWidget` whose pages 0/1/2 are containers / tools / exe add-ons, revealed by the sidebar buttons.

`core/` is UI-free logic and should stay importable without Qt; the exceptions are `core/workers.py`, which owns the `QThread` workers, and `core/create_index_v3.py`, which is the Create DB window as well as the indexer. `ui/` is all PySide6.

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

**Both search boxes run one query**, `core/fts_search.py` (Qt-free): DB Search's keyword mode and the Create DB window's own search. A keyword is found as a phrase in the FTS index (words together and in order, across line breaks and dashes, last word a prefix), in a file name by `LIKE`, or as a KKS tag; after those, marked `loose` and shown in grey italics, come files holding every space-separated term apart. Keep the two boxes on it — they used to disagree, one matching every word anywhere and the other a raw `LIKE` substring that missed a phrase split by a line break. The measurements behind the choice are in the module docstring. A tag is found by its places in `tag_boxes` too (`conditions(boxes=)`, `hit_pages`): OCR can read a drawing's label right where it stands and wrong in the page's text — the 10.5 kV switchgear diagram's text has "=1OHFE11ANO E11ANO01" for 10HFE11AN001 — and 16,198 of the library's 330,558 tag places had no `kks_tags` row on their page. A build now writes one for every tag it places (`add_placed_tags`, `core/CLAUDE.md`), so whatever reads `kks_tags` alone — the card's P&ID line, the data sheets, Data Brain's SQL — finds them too; the searches keep reading `tag_boxes` for a database not built since.

**Selecting a DB Search result shows where the keyword is**, boxed in red on a crop of its page. `_PreviewCanvas` paints the pixmap at the zoomed size rather than scaling it, so zooming costs no memory; once the wheel stops, a picture shown larger than its pixels is drawn again finer (`render(scale=)`, within `ZOOM_MAX_DPI` / `ZOOM_MAX_PX`). Every new picture — another row, ◀ ▶, *Whole page* — starts back at the panel's width. A crop is shaped like the panel (`render(room=)`, `_crop`): at least `CONTEXT` round the hit, the same lines above it, and as much more below and across as the panel holds at the usual scale — a fixed margin showed 6 rows of a set point list in a panel with room for 16, the rest left empty. A resize draws it again to the new shape once it stops (`_reshape_preview`), unless the view is zoomed in; the finer drawing of a zoom reuses the room the picture was shaped for, so it is the same part of the page. `core/hit_preview.py` (Qt-free) finds the spots and renders them; `_PreviewJob` runs it off the UI thread, one at a time, and a sequence number drops answers for a row no longer selected. Spots come from two places: a tag on a page PaddleOCR read is in the `tag_boxes` table (fractions of the rendered page; filled by `extract_pages(places=...)` and `insert_tag_boxes`), and a tag or phrase on a text-layer page is found in the PDF's words when the row is selected — text coordinates are of the *unrotated* page, so they go through `page.rotation_matrix`, while a render `clip=` is in rotated coordinates. A phrase on an OCR'd page has no position and its page shows whole, unmarked; so does every hit in a database built before `tag_boxes`. `tag_boxes` is optional: never refuse a database for lacking it.

How a Create DB build behaves — incremental re-reads of drawings asked for finer, semantic vectors made file by file, surviving a crash or a power cut, which files and pages it reads (`core/build_files.py`), files gone from the folder leaving the index — and the library report it shares those rules with (`core/library_report.py`) are in `core/CLAUDE.md`, which loads when you work under `core/`.

Both result views take the **Source** label (OCR / Text+OCR / Text / Scanned), its colour and tooltip, and the **Pages** text from `core/doc_source.py`, which is Qt-free — the Create DB window as a column, DB Search in the Name tooltip only, since it has no Source column. `files.ocr` counts the pages read by OCR; a database built before it has no such column, so `doc_source.ocr_column()` selects NULL and its scans show as "Scanned/OCR". That is a display fallback for one optional column, not a limited mode — the required-schema refusal above still applies. `ui/index_search_window.py` keeps its query layer (`search_database`) Qt-free, and fetches `_RESULT_LIMIT + 1` rows so it can tell the user there are more results than it is showing. It folds identical copies — the same name, size and page count in two folders — into one row, the others listed in its tooltip (`_fold_copies`), and ticks *Latest revision only* by default, remembered in `ui_state.json`. `DATABRAIN.md` gives Data Brain the same two defaults in its query recipes.

**DB Search groups its results by function** (*Group by function*, ticked by default and remembered in `ui_state.json`): P&ID, Piping, Logic, Instruments & control, Manuals, Equipment, Electrical, Commissioning & tests, Layout & structure, Training, Other, in that order whichever column is clicked (`_Group.__lt__`). What a document is for comes from `core/doc_category.py` (Qt-free), computed at search time and stored nowhere, so a rule change needs no rebuild: the title in the file name first, then the folder, the first page, the discipline letter, with a Training or Commissioning folder overriding the title. The rules are ordered and the first match wins; the module docstring says why each order holds and what was measured. With a `dcs_folder` set in `claude_db.json` (Data Brain's), a **Logic in the DCS** group lists the signals whose name holds the keyword (`logic_query.cmd_find`, off the UI thread); clicking one draws its logic in the preview panel (`cmd_tree` → `logic_diagram.parse` / `render`), double-clicking opens `logic_diagram.show_viewer`. DCS signal names are English descriptions ("HP HEATER 6 LEVEL HI"), so a typed KKS tag rarely finds one.

**A Properties panel beside the preview shows what matters most about a searched tag**, and only that: the user asked for the few values, not the rows they came from nor the selected document's details. It appears when the search is a whole KKS tag with its equipment part (`tag_data.tag_of`: `10PAC01AP001`, `10LAD10CL003`) and is hidden otherwise. `core/tag_data.py` (Qt-free) reads the library's lists off the UI thread (`_TagCardJob`): for a measurement its trip, interlock and alarm points, the most serious first, each with its reset value and what it acts on, and one range; for a valve its type, size, rating, design pressure and temperature, body material, actuator and fail position; for a motor its power, voltage, full-load current, speed and starting method; for any equipment an equipment list names, its capacity as the list writes it ("55490 m3/hr D.H.: 19.56 m", "2000 t/h"; `tag_data.capacity` -- only the Lot 3 list's *Specification* column gives it in rows, so about a third of Unit 1's motors have one, and the boiler's and turbine's machines have theirs only on scanned or multi-case data sheets, which are not read); and for a motor or a valve what feeds it (below). Each value links to its list page, which opens in the preview with the tag boxed. Two lists that disagree are both shown. A row is the cells of the table's grid (`_Grid`), because the boiler set point list writes the tag and its values on different lines of a cell and the water treatment lists wrap their PURPOSE; the dotted row lines of lists printed from Excel exist only as clip paths (`get_drawings(extended=True)`). Where the lines make no cells, the tag's line of text is split at its gaps. Rows marked "delete" or struck through are left out: the lists keep withdrawn set points in place. A scanned list, and a data sheet laid out as a form, give nothing. Check a change to the reading against the real lists, page beside values; there is no test for it. PyMuPDF is not thread-safe, so `_PreviewJob`, `tag_data.gather` (with the `tag_supply` and `tag_dcs` readers it calls), `tag_measures.find` and `tag_sheets.find` share `hit_preview.FITZ_LOCK`; anything else that opens PDFs on a worker thread beside them must take it too.

**What feeds a motor or a valve** (`core/tag_supply.py`, Qt-free; called by `tag_data.gather` on the rows it has read, 0.01-0.03 s more) closes those values: *Fed from* and *Breaker* (or *Feeder*, where only a cable list tells) for a motor or a motor-operated valve; *Air supply*, *On air failure* and *Solenoid from* / *Control panel* for a pneumatic one; nothing for a manual valve. The board comes from the Motor List, the Electrical Load List's title block and the power cables of the cable lists; the breaker is matched on the single line diagrams by position, straight below the load, on the pages that carry the load in their text or as a place (`_diagram_pages`). Lists that name different boards are all shown, each saying which list it is: never pick one, someone may isolate by it. A breaker OCR missed is left out, not guessed. Its place comes from `tag_boxes`, so a diagram sheet an older build passed over gives none until an incremental build with "OCR drawings" has read it (`SHEET_RULES`, `core/CLAUDE.md`).

**Where the tag is and what the DCS calls it** follow (`core/tag_place.py`, `core/tag_dcs.py`, both Qt-free and called by `gather`): *Location* is the compartment the Lot 2 cable schedules give the end of a cable that is the tag ("TG-GFL (T8-TF)") or an instrument list's PHYSICAL LOCATION, and codes no legend explains are left out; *P&ID* is each P&ID drawing that carries the tag, the one the IO list names first; *DCS* is the item's name, controller and logic sheets from the Unit DCS IO list and the OPC item lists. The Unit DCS IO list is written in Unit 1's numbers for both units, so a Unit 2 tag with no row of its own takes its twin's row and says so.

**Below them, the DCS logic** (`tag_dcs.logic`, `_TagLogicJob`, run beside the card when Data Brain has a `dcs_folder`): every control block (SWGR, MOV, SOV) and alarm block (ALM) in the DCS databases carries the KKS tag as its first parameter, so the tag finds its block -- never match by signal name. A control block's inputs are named by `ui/dcs_logic/macro_pins.json`: *Forced stop* is "F-SP", *Start inhibited* "ST INH", a valve's *Forced close* "F-CL", and so on; the logic on each wired pin is followed to the sheet that makes it, its constants folded (a branch the designer switched off by an AND with 0 drops out), and shown on one line, a click drawing it in the preview. A fixed alarm block holds its settings (ALM2F: 2H, 1H, 1L, 2L in parameters 3, 5, 7, 9, unit in 11); they agreed with the set point lists on all 16 tags compared. The DCS folder is one unit's (its project name, "VanPhong#1"), so the other unit's tags show none.

**Then the measurements on a machine** (`core/tag_measures.py`, Qt-free; `_TagMeasuresJob`, started after the card so the values never wait for its 1-6 s): for any tag but a measurement or a valve, the instruments of its system section (the first seven characters: 10LCB10 of CEP A) with their trip, interlock and alarm points from the set point lists, read as a measurement's own are, those that trip it first and ten shown before "N more"; a click opens the list page with the instrument boxed. A measurement no list gives shows its fixed DCS alarm block's settings (`tag_dcs.alarms`), and one whose block and lists disagree shows both. Lists are chosen by title (`_SETPOINT_LIST`): "Setting" alone also names the relay setting calculation and "Alarm" the ESP fire alarm drawings, 3.5 s a page for nothing. The two Lot 2 lists are not copies -- the vendor's Rev.3 has signals the AB0 dropped -- so both are read; when one level then has two values the points are shown signal by signal, each named, and otherwise on one line. The main set point lists give Unit 1's tags only, so a Unit 2 machine with none takes its Unit 1 twin's section and says so. A level both lists give is shown from the one with a VP1 number, the as-built (`_pages`). A section can hold two machines (10LAC10: the feed pump and its booster), which is why the panel names the section rather than claiming them for the machine. About a third of Unit 1's motors have some.

**Under those values the panel shows the equipment's data sheets** (`core/tag_sheets.py`, Qt-free; `_TagSheetsJob` runs after the card, so the values never wait for it): the first page of each as a picture, the tag boxed, and a click opens it in the preview, where ◀ ▶ turn the sheet's pages. A sheet is found by the tag standing in a document titled data sheet or specification, or by the number the tag's motor or valve list row cites (`Card.cited`); a measurement also gets the sheets of the machine in its system section (10LAC10CT062 -> the boiler feed pump 10LAC10AP010). The module docstring says how the page is told from an index or a divider. Nothing is read out of a sheet. Most valves have none: their maker's drawings name them only in a table of the whole order, which is not shown. Check a change against the real sheets by eye, as with the lists.

**A tag clicked anywhere shows its own card.** Under the preview, the KKS tags on the page it shows are listed by what they are (`core/page_tags.py`, Qt-free: the page's `kks_tags` and `tag_boxes`, a signal under its equipment's tag; `_PageTagsJob`), the list only as tall as its tags, a third of the column at most (`_fit_page_tags`); while another file loads it is emptied but keeps its room, so the new crop is drawn again only when the new list is taller or shorter. A click marks the tag on that page (`_PreviewJob(page=)`: its first place there, else the page whole) and shows its card in Properties; so does a load's tag in a board's panel. ◀ above the card goes back to what was searched, a tag's card or a board's panel, and ✕ closes a card when the search was neither. A card read whole is kept for the search (`_card_cache`), so going back reads nothing again.

**A switchboard searched shows what it feeds** (`core/board_loads.py`, Qt-free; `_BoardJob`): its code ("10BFD01"; a section's, "10BFD04", marks that section's loads) or its name ("MCC-STG-1B"). The loads are the rows of the board's own pages in the Electrical Load List, whose title block names the board (184 boards, read once per database); each load's breaker comes from the single line diagrams, matched by position as `tag_supply` matches it, and its drawer from a cable list. Loads only the Motor List, a power cable or a diagram put on the board are listed apart, each saying which list and where the load list puts it: never pick one. Above them, what feeds the board — the other board's load list row for it or for its transformer (10BFA01GT001 feeds LV-STG-1A), with that board's breaker, and the power cables that end at it. A breaker of the board with no load read above it is listed as such, never given a load. Two traps of the drawings, measured: boards share the first five characters of their code (ACDB-CCB-11 10BJL01, ACDB-CCB-12 10BJL02), and the sheet of ACDB-CCB-12 writes its breakers 10BJL01GS1xx, so a sibling's sheet is told by where the load list puts most of its loads and a breaker written with a sibling's code is flagged in amber; and nine board codes break KKS's no-I-no-O rule (10BFI01 LV-ESP-11A), read in the load list with `kks.LOOSE_RE` but absent from the index, so their breakers are not found. Check a change against the real lists and diagrams by eye.

### `ui/dcs_logic/` is a vendored copy

It is a verbatim copy of `T_Designer_Lite/core`, kept unmodified so upstream fixes can be re-copied rather than re-merged. **Do not refactor, restyle or tidy anything inside it.** Only `__init__.py` is local. Two deliberate departures from upstream, both documented in place:

- `dbreader.connect()` opens `file:...?mode=ro` — the design masters are never written.
- `project_index` writes its index to a caller-supplied `out_path=` under `DATA_DIR`, hashed per DCS folder, instead of the shared `~/.tdesigner_index.db`.

**`logic_sem.json` gives a digital switch (4018H, `D_CONS_I`, "DSW-1") the value 0 whatever it is set to.** Its setting is parameter 2 of the block (Control Logic Programming Manual, VP1-C-L2-I-CB-00019, p. 118 and 192), and 221 of Unit 1's 479 are at 1. `logic_query._annotate` puts it right on a built tree, so every tree from `cond_tree.build` has to go through it before its constants are folded; until 2026-12-26 a trip in service, ANDed with its switch, was left out of the Properties panel as switched off (the M-BFP's winding temperature among them).

The importer, the Qt UI, the symbol geometry and the simulators were deliberately left behind. Entry points `logic_query.py` uses: `project_index.find`, `cond_tree.formula` / `build` / `blockers`, `signal_graph.trace_project`.

### The LLM layer

- **`core/llm_config.py` is the one place a default model name may live.** The three names originally shipped had all been withdrawn and were 404-ing from six separate call sites; `LEGACY_MODEL_REPLACEMENTS` now silently upgrades retired names on load. Vision defaults are separate (`DEFAULT_VISION_*`) because Groq serves no image-input model. Data Brain's Claude models are there too (`CLAUDE_MODELS`; a new Claude is one line). The config file resolves in `paths.DATA_DIR` (see Runtime state); writes are atomic (tmp + fsync + `os.replace`); loading never raises — it falls back to `DEFAULT_CONFIG`.
- `core/CLAUDE.md` covers `core/llm_client.py`'s measured token budgets and the two Obsidian modules (`obsidian_note.py`, `obsidian_map.py`); `ui/claude_assistant/CLAUDE.md` covers Data Brain's internals — the tool set per mode in `agent.py`, what it may write and how a file is changed, `cli_locator.py`, Web Ask's citation audit in `web_research.py`, and `history.py`. Two of their rules apply anywhere: do not tell users to `npm install` Claude Code on Windows, and never store an Obsidian vault path with its drive letter.
- `llm_config.json` holds the API keys and is gitignored. Never print a key value — report it as `<set, N chars>`.

### Theming and icons

In `ui/CLAUDE.md`, which loads when you work under `ui/`: the 8 themes and the hidden `@colour0`…`@colour7` switch, the three light/dark questions a theme answers, and why every icon call passes an explicit colour.

### The File Search keyword DSL

The keyword box is a small language — `A,B` either, `A%B` A but not B, `A*B` both in any order, anything else a case-insensitive substring — implemented in `core/search_engine.py` and `core/percent_exclude_search.py`.

Its files are grouped by function as DB Search's are (*Group by function*, on unless turned off, kept in `ui_state.json` as `file_search_group_by_function`): `doc_category.classify_name` applies the same rules to the name and folder alone, with the discipline from `core/doc_naming.py`, and opens no file -- 7,853 of the library's 7,883 files land where DB Search puts them (the rest are told by the first page there, or carry an EPC number Create DB does not read). A group's header (`_FunctionGroup` in `ui/main_window.py`) has no path and no box to tick, and every action on the results passes it over; the groups keep their order whichever column is sorted.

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

There is a second architecture document, `CODEBASE.md`, in Vietnamese. It is useful background but **verifiably stale**: it documents a `core/rag/` package and a root `vector_store_builder.py` that do not exist, says "6 bộ màu" where `ui/themes.py` has 8, and predates `ui/claude_assistant/`, `ui/dcs_logic/`, `ui/icons.py`, `logic_query.py` and `db_query.py`. Prefer this file, and verify anything you take from `CODEBASE.md` against the code.
