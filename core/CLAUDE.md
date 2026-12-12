# core/ — notes for Claude Code

Loaded when you work with files under `core/`; the repo-wide rules are in the root `CLAUDE.md`.

## Create DB builds

**Incremental re-reads drawings asked for at a finer resolution.** `files.drawing_dpi` records the "OCR drawings" setting a file's sheets were read at (0 none, -1 read before it was recorded, taken as 300). An incremental build normally skips a file whose size and time are unchanged (`_is_unchanged`); `_finer_drawings` overrides that when the setting is now higher and reading finer can see more — always for a drawn sheet, for a scanned one only up to its own scan resolution. So a folder can be built at 300 dpi and its drawings alone brought to 600 later.

**Semantic vectors are made file by file** (`core/semantic.py` `embed_file`): with *Semantic* ticked, each file's chunks are embedded right after they are written and committed with them, and a file an incremental build skips is topped up as it passes; `build_embeddings` at the end only catches what is left. They used to be made only after the last file, and a stop anywhere before that skipped them silently — a 36-hour build stopped near its end had 140,248 chunks and no vector. A build now reports how far the vectors go (`semantic.coverage`: the Done dialog, the status bar, the skip log when incomplete, and Open DB), so a database is never taken for searchable by meaning when it is not. Keep both properties: never defer the vectors to the end, never skip them without saying so.

**A build survives a crash or a power cut** (all in `core/create_index_v3.py`). It commits after every file read by OCR or embedded and at least every `COMMIT_SECONDS` (30), not only every `COMMIT_EVERY` (50) files; writes with `synchronous=FULL`, since NORMAL in rollback-journal mode can corrupt the file on a power cut; and keeps Windows awake while it runs (`_keep_awake`, per thread). While it runs, `<db>_inprogress.json` (`progress_marker`) says which file it is reading; a build that ends in any way deletes it, so finding it means the last one was cut off — Open DB then says so and ticks Incremental, and Start without Incremental asks (`_carry_on_check`). Each cut-off while reading a file counts against it in `interrupted_reads`; at `CRASHES_TO_SKIP` (2) the file is left out, with the reason in the skip log, until it changes — a damaged PDF that crashes MuPDF or the OCR runtime would otherwise end every build at the same place. A build never indexes skip logs or markers (`_is_build_artefact`: `x_skipped.txt` beside `x.db`), and removes those an older build indexed.

## OCR

**OCR changes are measured, not tested.** `ocr_bench.py` reads a fixed set of text-layer pages (and any drawing sheets you name) the way Create DB does and prints the share of words read, the full KKS tags found and the seconds per page. Run it before and after touching `core/ocr_engine.py`, `core/kks.py` or the OCR paths of `core/create_index_v3.py`, with the app's own build stopped so the GPU is free:

```bash
python ocr_bench.py --docs "<folder of PDFs>" --sheet "<P&ID.pdf>=<drawing no>" --register "<sqlite with kks_xref>"
```

The page choice is kept in `ocr_bench_set.json` (gitignored) so runs compare like with like. On an RTX 4060 the last measurement was A4 98.2% at 0.7 s a page, A3 93.9% at 2.0 s, and the MAW P&ID at 600 dpi 17 of its 18 printed tags in 17 s. Differences under about 10% in time are run-to-run noise.

## LLM clients and grouping

- **`core/llm_client.py`** — four providers (`ollama`, `openrouter`, `groq`, `gemini`) behind `create_llm_client(provider_key, model_override="")`. The token budgets near the top each carry a comment recording the *measured* reason they are what they are (reasoning models spend the same budget on hidden thinking; Groq's free tier reserves prompt + `max_tokens` up front and returns HTTP 413). Change them only against a new measurement.
- **`core/ai_grouper.py`** — grouping is split on purpose: duplicate detection is deterministic and fully offline via `core/doc_naming.py` (`classify`, `duplicate_sets`), and only "what is this about" goes to a model. `_build_note()` reports a partial grouping rather than failing.

## Obsidian

- **`core/obsidian_note.py`** is the NotebookLM tab's 📝 Obsidian button: it writes the answer on screen into the vault's `00-Inbox` in the vault's own form (`YYYYMMDD-HHMMSS-<slug>.md`, frontmatter `id` / `type` / `tags` / `created` / `source`). The vault sits on Google Drive for desktop, whose drive letter differs per machine, so `obsidian_config.json` keeps its path *without* the letter and `find_vault` tries every mounted letter for a folder holding `.obsidian` (last one found first, network drives last). Never store a vault path with its drive letter. Qt-free.
- **`core/obsidian_map.py`** (`python -m core.obsidian_map <export folder> <vault>`) writes the NotebookLM library into the vault as a map, `40-Sources/VP1`: one note per notebook and one per system code, each document a line ending in a block id (`block_id(<number>)`). It reads only the document headers of the Markdown export, never its 800 MB of page text. A saved answer links to the notebooks, systems and cited documents the map has (`[[GA#^vp1-c-l3-r-ga-24011|…]]`, `map_names`), so a map note's backlinks are the questions asked about it. A document whose number names another system than the export filed it under is listed under both, or the link built from its number would miss. The vault is on Drive, so a note is written only when its text changes, dated by the export; text below the `KEEP` line survives a rebuild, a same-named note it did not write is never touched, and stale notes are reported, not deleted. Qt-free.
