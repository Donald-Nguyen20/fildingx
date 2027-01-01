"""ui/claude_assistant/copilot.py — Co-Pilot Sự Cố.

Orchestrator điều phối Claude suy luận đa tầng (multi-hop) trên DB tài liệu VP1:
    triệu chứng → thiết bị → alarm setpoint → interlock → O&M troubleshooting
                → cây nguyên nhân gốc (có bằng chứng trích dẫn) → báo cáo KV-OP.

Module thuần logic, KHÔNG phụ thuộc Qt — dễ test và tái dùng.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from difflib import SequenceMatcher
from typing import Optional

from core import fts_search
from paths import DATA_DIR, db_query_cmd, logic_query_cmd, page_image_cmd, tag_card_cmd
from ui.claude_assistant import answer_check, citations

_HISTORY_FILE = os.path.join(DATA_DIR, "diagnosis_history.json")
_HISTORY_MAX = 50


# ── System prompt: tra cứu logic điều khiển DCS ───────────────────────────

def build_logic_block(dcs_folder: str, worked_out: bool = False) -> str:
    """Instructions for the DCS logic lookup, appended in every mode. worked_out: the app has
    its logic table of the folder ready, which answers more with less reading.

    Separate from the document-DB instructions because it answers a different
    question. The document DB says which drawing mentions a signal; this says
    what actually drives it -- read from the CAD databases the logic was
    engineered in, where the wiring between blocks still exists.

    Returns '' when no folder is set, so callers can concatenate unconditionally.
    """
    if not dcs_folder:
        return ""
    if worked_out:
        return _worked_out_block(dcs_folder)
    return f"""
CONTROL LOGIC (Toshiba DCS engineering databases)
Folder: "{dcs_folder}"  — one SQLite file per controller.
Query it ONLY through this command (read-only):

  {logic_query_cmd()} <command> "{dcs_folder}" <args>

The folder comes right after the command, before anything else, `find` included.

  find  "<words>" [how many]  the signals whose names are nearest to the words, best
                            first: English, Vietnamese or the drawings' abbreviations,
                            in any order
  why   "<signal>"          one-line cause, e.g. AND( a, /b )
  tree  "<signal>" [depth] [inputs]   what makes that signal, read on across sheets
  uses  "<signal>" [depth]  what that signal does: everything it reaches, and what
                            holding it at 1 or at 0 does to each
  trace "<signal>" [depth]  the wires it travels by, across sheets and CPUs
  cpus                      list the controllers

RULES
- Address signals BY NAME, as the drawings word them (e.g. "ALL CWP RUN",
  "PULV A PRG STRT PERMIT", "MFT"). Start with `find` when unsure of the wording, and
  give it one thing at a time: "stop mill C", not the whole question.
- Do NOT look logic up by KKS tag. A KKS tag sits on an I/O block, not on a
  gate, so it answers "via <block>" and tells you nothing. Use the document DB
  for tags, this for signal names.
- A name existing in several places returns `also_at` with a `ref`
  ("<file>|<sheet>|<net>"). Pass a ref in place of the name to pin the lookup.
- `/x` in a formula means x inverted. Leaf kinds: cross-reference (made on another
  sheet), source (a plant input), operator button, unresolved (block semantics
  unknown). `2OF3` is two out of its three inputs.
- `tree` reads on, nearest the signal first, until it holds 24 inputs. The third
  argument says how many: `tree "<signal>" 40 60` reads further, `tree "<signal>" 40 0`
  stays on the signal's own sheet. `@113-35` after a name is the sheet that makes it,
  with the controller's name when it is another one: that is the sheet to cite. An
  input without one is on the sheet of the gate it feeds.
- `#01|1127|09` at the end of an input's line is its address: give `01|1127|09` in place
  of a name, to `tree`, `uses` or `why`, to read on from there. An input that stands
  several times has it on the first line only. It is for you: cite the `@` sheet, never
  the address.
- A cross-reference still in the tree is a signal whose own logic you have NOT read.
  Run `tree` on its address before you say what decides it, or that something plays no
  part in it.
- `operator button  10CJA10EE071 UNT LD DMD HOLD  [ON]` is a button on the operator's
  screen, with the side that is pressed. Give its tag and name. How it stands today is
  not in the files: write "when it is ON".
- `uses` lines are all about the signal you asked for: "at 1 it is forced to 0" is
  what happens to that line's signal while yours is 1, whatever the other conditions
  are; "follows it" and "is its opposite" hold both ways; "depends on other conditions
  too" is not decided by yours alone, and is not read on; "through a switch" says what
  value or curve yours selects at 1 and at 0. Use it before you say what
  switching something off, forcing it or holding it does. Another path may still make
  the same output: run `tree` on the output to see which.
- `curves` are the function generators behind a COMPARE on a worked-out value, with
  their points ("465 -> 3, 466 -> 4" steps at 465) and, in `when`, the switch that puts
  each one in. The threshold an operator knows is there, not in the COMPARE's bracket,
  and a button can move it: give both values and which state has which.
- `find` ALWAYS GIVES THE NEAREST NAMES, near or not, and it compares names, not
  meanings: for "not tripped" the tripped one comes first. Read a name before you use it;
  the designers abbreviate (STRT, STP, SD, PRMT, INHBT, BLK, CONDT, CYC, OPRT, E/STP).
- NOT AMONG THEM IS NOT "NO SUCH LOGIC". Try other words, and `uses` / `tree` on the
  signals it would have to come from or act on. If it still does not show, say where you
  looked, not that the DCS has none.
- A signal that comes straight out of a DCS block (a sequence master SEQ-S, an
  alarm block ALM1F) prints as `via SEQ-S  <signal>` with that block's wired
  inputs under it, each led by the pin it enters: `Start: cross-reference  X`.
  The pins say what each input is for, but the block's own logic is not in the
  tree: never read its inputs as an AND or an OR, and say that it decides.
- Settings are printed where the drawing sets them. `[550 degC, reset 545]` on a
  COMPARE line is the setpoint and its reset — between the two the output holds
  its last state, so that pair IS the deadband. `[35.8 MW]` alone means set and
  reset are the same value.
- Timers (Toshiba manual VP1-C-L2-I-CB-00019): `(through DI (timer/pulse) 3s)`
  means the condition must persist 3 seconds before it counts. DIL is the same
  with its time in minutes (`30min`). DT keeps the signal at 1 for its time after
  the condition has gone. PO gives one pulse of its time; TDWO the same, ended
  at once when the condition goes. So AND(X, NOT X through DIL 30min) is X for at
  most 30 minutes.
- A COMPARE with no bracket, or a timer with no time, takes its value from a
  wire rather than a parameter — the number is set elsewhere. Say the setting is
  not fixed on this sheet; do NOT go looking for a figure to fill the gap.
- A line ending `[depth limit reached]` or `[loop]` is a branch the walk stopped
  at, not a branch that ends there. Raise `depth`, or run `tree` on the line's
  address, before concluding anything that depends on it.
- Failures come back as {{"error": ...}} with `did_you_mean`. Read it and retry
  with a suggested name rather than inventing one.
- Quote what the tool returned. Never state an interlock the tool did not show.
- A condition with only a general name does not say what is measured: run `tree` on
  it before you put it in words. "CEP A TEMP HI HI" is the motor's windings, not a
  bearing.
- `CONST=1  switch DSW-1, set to 1` is a switch the engineers set, as it stands in
  the DCS file; the plant's may stand otherwise today. An AND with one at 0 does not
  act: give that branch as switched off in the file, not as something that trips the
  machine. One at 1 changes nothing in an AND.

ANSWERING WITH A TREE
- Lead with the reading in plain language: what the signal is, then what has to
  be true for it, grouped by meaning. Do NOT restate the tree line by line —
  that paragraph is the part an operator acts on.
- Carry every setpoint and delay into that paragraph, with its unit. "Trips when
  bearing temperature reaches 90 degC, after a 3 s delay" is the answer; "trips
  on bearing temperature high" is the question restated.
- Then paste the `tree` field VERBATIM inside a ``` fence, in the chat, where the
  app draws it (a file takes a picture instead: LOGIC IN A FILE). When a tree is long,
  run it again with fewer inputs and paste that one. The fence is not optional: without it the chat window strips the indentation, and indentation
  is the only thing carrying the structure — the tree collapses into a flat
  list, which is worse than showing no tree at all.
- Do not redraw it, reorder it, or tidy up the names. The paragraph is your
  reading of the logic; the fenced block is the evidence, and it only works as
  evidence while it is still exactly what the tool printed.
- If any branch is `unresolved` or was cut, say so and name it with its sheet. An
  interlock read off a tree with an unread branch is not a complete
  answer — state what you could not see rather than filling it in.
"""


def _worked_out_block(dcs_folder: str) -> str:
    """The same once the app has worked the folder's logic out (core/logic_table.py). The
    answers from there are whole and in words, so what kept the agent from misreading an
    outline, 1,200 words sent again at every step, is not needed."""
    return f"""
CONTROL LOGIC (Toshiba DCS engineering databases)
Folder: "{dcs_folder}". The app has worked out the logic of all its controllers: what makes
each signal, what each brings about, what stops, blocks and starts each motor, valve and
breaker. Ask it ONLY through this command (read-only, a tenth of a second):

  {logic_query_cmd()} <command> "{dcs_folder}" <args>

  about   "<thing>; <thing>" [rows]
          all about each: of a device what stops it, keeps it from starting and starts it; of
          a signal what makes it and what it makes; then the same of every signal named
          there, on across sheets to the plant's contacts
  whatif  "<fact>; <fact>" ["<facts that hold already>"]
          what follows from them together, and then from that
  compare "<thing>" "<thing>"
          where two devices or two signals differ; or a command against a proposal:
          "CEP A: stops" "[CONDR HTWL LVL LO LO] OR ([CEP A OTL VLV CLS] AND [CEP A RUN]) for 5 s"
  find    "<words>" [how many]
          the names nearest to some words: English, Vietnamese or DCS spelling

A thing is a device ("CEP A", "10LCB10AP010"), a signal by its name in the DCS, or an
address the tool printed ("#11|653|a2"). A fact is SIGNAL=1 or =0, a measurement by name or
KKS tag at a figure or going from one to another (MWD=430, MWD=480->430), or DEVICE=stopped,
tripped, running, opened, closed. Tripped is stopped by itself, not by the operator, which is
when the one in reserve is started. A figure given for a measurement's name is read so by all
of its transmitters; given for the tag of one of them, by that one alone.

ASKING
- Ask for several things in one call. The answer is complete and exact: do not read the same
  logic again, and do not look a condition, a setting or a delay of the logic up in the
  documents. They are for what the logic does not hold: procedures, what a machine stands,
  what is left to the operator.
- Ask again only for what an answer leaves open: "Not read on", "12 conditions: ask about
  it", "… and 37 more" (a number behind the things shows that many lines of each list).
- Do not guess names. `about` a name nothing bears gives the nearest ones; `find` does so
  for words, one thing at a time. It compares names, not meanings: "not tripped" brings the
  tripped one first. Not among them is not "no such logic": try other words, ask about what
  it would act on, and say where you looked.
- `tree "<thing>" [depth] [inputs]` gives the gates as they are drawn, for a question about
  the wiring itself.

READING
- `@TSQ_A 155-13` is the sheet that makes a signal: cite that, controller and number. An
  address (#…) is for your next call, never cited. "#03" right behind a name tells two
  signals of one name apart; a name with AND, OR or NOT in it stands in '…'.
- `[≤ -480 mm, back at -475, 2 of 3]` is a limit, where it goes off again, and how many of
  the like have to agree. "Unless cut out": `about` that signal says while when it counts.
  `[stops CEP A]` is what it does to a device.
- "for 5 s": once it has stood that long. "and 3 s after": that much longer. "a 5 s pulse",
  "for at most 30 min": no longer than that. "held until": it stays until then. Of an effect,
  "for at least 5 min": that long for certain, after it the facts alone do not decide. "In
  the first 5 s", "5 min gone by": counted from the facts.
- "Behind these" has a line for each signal named above. It says what a general name
  measures -- "CEP A TEMP HI HI" is the motor's windings -- so read it before you word one.
- "Curves and set figures in it": a limit that moves. "465 → 3, 466 → 4" steps at 465. Give
  each figure with the state of the switch that puts it in.
- "Switched off in the DCS file": in the design, out of service by a switch the engineers
  set. The plant's may stand otherwise today: say both.
- whatif: "Taken as" says which signal your figure was put on, and its unit: ask again if you
  meant another unit, or one it "left out". "For certain", whatever else is so. "Once this
  has happened: CEP A stopped" takes for granted that the devices did as told: say so. "Only
  together with something else" names what else it takes; a limit there moves with another
  signal, or your figure lies between it and "back at". What is not listed the facts alone do
  not decide.
- The logic knows no physics. A machine that stops or a valve that shuts takes a pressure, a
  flow or a level with it, and the trips on those are what happens next. "Not by a wire, but
  to be expected of the plant" has the few the app can tell by name. For the others, where the
  question is what comes of it, ask about the limits on what would fall or rise before you
  write that nothing trips. Say of this part that the plant does it, not a wire.
- How a button or a selector stands is not in the files: write "when it is ON". "Made inside
  blocks that are not worked out here" is not known: say so where the answer rests on it.

ANSWERING
- Lead with the reading in plain language, grouped by meaning, each setpoint and delay with
  its unit and its sheet. Never an interlock the tool did not show.
- Then the drawing, which the app makes from a fence that names it and holds nothing else:
  ```logic
  CEP A: stops
  ```
  A device and what it is told, as `about` heads its lists ("CEP A OTL VLV: closes", "MBFP:
  cannot start"), or a signal. One for one question, two at most; never an outline typed by
  you. logic_image.py takes the same names for a file.
"""


# ── System prompt: a request compared with the logic ──────────────────────

def build_request_block(dcs_folder: str, worked_out: bool = False) -> str:
    """How to hold a flow chart, a procedure or a proposal against the DCS logic, for
    the mode that answers freely and can make a file of it.

    Written after a report on an operating flow chart that the first reading got wrong
    three times: a hold it called 30 s was 30 min, a function it could not find was
    there under another word, and the effect of switching one off was guessed at."""
    if not dcs_folder:
        return ""
    read, does = ("""`about` for the signals and devices it
   touches, all in one call, `whatif` for what switching, forcing or holding one does, and
   `compare` where it gives the condition of a signal or a command: that names the cases in
   which the two differ.""", "whatif") if worked_out else ("""`tree` for what makes the signals it
   touches, `uses` with depth 3 for what they do.""", "uses")
    return f"""
A REQUEST AGAINST THE LOGIC
When the user gives a flow chart, a procedure, a proposal or a "what if", and wants to
know whether the DCS agrees with it or what it does to the unit:
1. Take it apart into its separate requests, each one condition and one action, with
   its own step number or box and in its own words. Of a flow chart look at the page
   itself: the arrows and the yes / no of each branch are not in its text.
2. For each request read the logic both ways: {read}
   A button, a permit, a delay, a setting it names has to be found, not assumed.
3. Say which it is: the same; different; prevented (the DCS will not do it, or undoes
   it); not in the logic (left to the operator). "Different" names the difference
   exactly -- a condition more or less, a delay, a setting, an order -- and the case it
   shows in: "valve shut, pump stopped: the DCS gives no stop, the request does".
4. Say what it does to the unit, from what `{does}` showed: what trips, runs back, stops,
   holds the load or cannot be started, after how long, and what has to be reset by
   hand. When a function is switched off, say what else still acts on the same output.
5. Give it as a table, the most serious first, before any detail:
   | Request | What the DCS does (signal, sheet) | Same / different / prevented | Effect on the unit |
   then the points to confirm and who can: I&C for a setting or a switch in service, the
   maker for what a machine stands, operation for what a button is used for.
- That the logic allows something does not make it safe: say so where the DCS checks
  nothing. What you conclude beyond the logic and the documents is marked as yours.
- Say once that the files are the design of one unit as they were copied, with the date
  if the folder's name has one ("{os.path.basename(os.path.normpath(dcs_folder))}"): a
  change made since is not in them.
"""


# ── System prompt: looking at a document's page ───────────────────────────

def build_page_block(db_path: str) -> str:
    """Instructions for page_image.py, appended in every mode that has a DB.

    The DB carries each document's text, and for a drawing or a scan that text
    is what OCR read off it -- the words without the drawing. This lets the
    agent look at the page when the text falls short. The Read tool it needs
    is given to every DB mode, gated to the pictures (agent.ReadGate).

    Returns '' when no DB is set, so callers can concatenate unconditionally.
    """
    if not db_path:
        return ""
    return f"""
ORIGINAL PAGES
The DB holds each document's text -- for a drawing or a scan, what OCR read off
it, which keeps the words and loses the drawing: symbols, lines, which value
sits beside which tag, a table that came out garbled. When that text is not
enough to answer, look at the page itself. This command is allowed beside the
DB query (read-only):

  {page_image_cmd()} "{db_path}" <file id | doc_number> <page> [tile]

- The file id is files.id; the page is chunks.page_start, counted from 1. A
  doc_number shared by several revisions answers with the candidates -- pass the
  id of the one you mean, normally the latest revision.
- It prints JSON with "image", a PNG path. Open that path with the Read tool to
  see the page.
- A drawing sheet is large and the picture about 1,600 px across, so its small
  print will not be legible whole. Look at the whole page first, then zoom with
  a tile: "2x2:1" to "2x2:4", or "3x3:1" to "3x3:9", left to right, top to
  bottom; up to 6x6 where the print is smallest.
- A FIGURE FROM A DATA SHEET, A FORM OR A TABLE is read on the page, not in the
  text, unless the equipment card gave it. The text runs columns together and sets a
  value beside the wrong label, and nothing in it shows that: a pump whose page says
  rated flow 1950 and maximum 2250 stands in the DB as "Rated Flow (m3/h) 2250".
- Otherwise look only when the text falls short. A few pictures per question at
  most: each one costs as much as several queries.
- Say which document and page you looked at. A value read off a picture is your
  reading of it: say so when it is hard to make out, and never present it as
  text quoted from the DB.

READING A P&ID
- A tile comes with "tags": the tags the DB places on it and where. Match each
  symbol to the nearest one and copy the tag from there. Labels stand close
  together, and small print is easily taken for its neighbour's.
- A filled (black) valve is normally closed, an outlined one normally open; L.C and
  L.O are locked closed and locked open, NC and NO normally closed and open. The
  letters win over the drawing of the symbol.
- To say what is before and after a valve, follow the line on a tile zoomed far
  enough to see every branch, to the tank, pump or header at each end. The normal
  path is the one through the open valves. Name each branch, and call the one
  through a closed valve what it is (drain, bypass, filling), never the way the
  medium normally goes.
- An arrow or a flag at the end of a line says where it goes and on which drawing
  it goes on. Open that drawing only when the question is about what is beyond it.
"""


# ── System prompt: the equipment card ─────────────────────────────────────

def build_card_block(db_path: str, dcs_folder: str = "") -> str:
    """Instructions for tag_card.py, appended in every mode that has a DB.

    Left to search for a machine's limits with SQL the agent took them from a
    commissioning procedure's acceptance table, and missed one of a pump's three
    trips; the card reads the set point lists themselves (core/tag_data.py).

    Returns '' when no DB is set, so callers can concatenate unconditionally.
    """
    if not db_path:
        return ""
    folder = f' "{dcs_folder}"' if dcs_folder else ""
    return f"""
EQUIPMENT CARD
For ONE piece of equipment or one instrument -- its ratings, what feeds it, its
alarm and trip points, what stops it, its spare parts, its data sheet -- run this
FIRST, before searching with SQL. It reads the plant's own lists (motor, valve, load, cable,
set point, IO) and takes a few seconds. This command is allowed beside the DB
query (read-only):

  {tag_card_cmd()} "{db_path}" <KKS tag>{folder}

- <KKS tag> is one whole tag with its unit and equipment part: 10LCB10AP010,
  10HFC10CT022. Not a system (10LCB10), a pattern or a signal suffix.
- Only a name is known: the Motor List gives the tag at once. Search one keyword
  of the name as the lists write it, in English --
    SELECT f.name, c.page_start, c.content FROM chunks_fts
    JOIN chunks c ON c.id=chunks_fts.rowid JOIN files f ON f.id=c.file_id
    JOIN doc_revisions r ON r.file_id=f.id AND r.is_latest=1
    WHERE chunks_fts MATCH '"pulverizer"' AND f.name LIKE '%motor list%' LIMIT 3
  -- and take the tag without its "=" and "-M01": =10HFC10AJ001-M01 is
  10HFC10AJ001. Tags of Unit 2 begin with 20, of the common plant with 00.
- Each value carries "source" (document, revision and page): cite exactly that.
  "file_id" is files.id, for page_image and SQL. The words to quote from the page
  are an item's "name", which is the list's own; "points" are worded by the app.
- "measurements" are the instruments of the whole system section, which may hold
  a second machine: read each one's name before giving its limits as this
  machine's.
- Two values for one thing come from two lists that disagree: give both, each
  with its source. Never pick one -- someone may isolate by it.
- "Maker's drawing" of a valve is the number of the drawing its maker made, and its
  "source" the page that shows it, or the list that gives the number where no such
  drawing was found.
- "also_in" are the other list pages that carry the same instrument. A level the
  as-built list (AB0) has is cited from it, not from a vendor's list.
- "spare_parts" are the first rows of the plant's spare part lists for it: the part,
  its maker, its drawings with the page that shows it. "quantity" is what the lists
  call for, for both units: never say it is in the store. "count" is how many there
  are: for one that is not among the rows shown, search "lists" -- content LIKE
  '%<the part>%' with that file_id and page_start IN its pages.
- "named_in_text" is what a document's text calls a tag no list names. "twins" are
  the like machines (fan B beside fan A, one mill beside another), with their names
  when nothing names this one. Documents often write out one of them only: when
  this machine's give nothing, look the twin's tag up too, and say in the answer
  that it was read for the twin and which one.
- What the card does not give (procedures, causes, how it works) and equipment it
  does not know: search the documents as usual.

THE ALARMS AND TRIPS OF A MACHINE take two lookups after the card. The lists and
the logic do not say what is left to the operator.
- Its O&M manual: trips the maker asked for and the plant's logic left out, and
  what the operator has to do at HIGH HIGH instead. With the machine's short and
  full name in the place of the mill's:
    SELECT f.id, f.name, c.page_start, c.content FROM chunks_fts
    JOIN chunks c ON c.id=chunks_fts.rowid JOIN files f ON f.id=c.file_id
    WHERE chunks_fts MATCH '(alarm OR trip) AND (withdrawn OR recommend* OR operator)'
    AND (f.name LIKE '%manual%' OR f.name LIKE '%O&M%')
    AND (f.name LIKE '%mill%' OR f.name LIKE '%pulverizer%')
    AND f.id NOT IN (SELECT file_id FROM doc_revisions WHERE is_latest=0)
    ORDER BY rank LIMIT 8
- The as-built set point list to its last page, by the machine's name as the list
  writes it (content LIKE '%PULVERIZER A%' with that file_id): what trips a machine
  can be measured in another system, such as the tank a pump draws from.
"""


# ── System prompt: before something is called missing ─────────────────────

def build_missing_block(db_path: str) -> str:
    """What to have looked at before an answer says that something is not there.

    Appended in every mode that has a DB. "Not in the as-built list" was said of
    figures on its page 37, left out by the query's own LIMIT; "this tag is not in
    the KKS table" of one that stands on a superseded drawing. Someone who reads
    that stops looking.

    Returns '' when no DB is set, so callers can concatenate unconditionally.
    """
    if not db_path:
        return ""
    return """
BEFORE SAYING THAT SOMETHING IS NOT THERE
"Not found" is a statement about the plant's documents, and the reader stops
looking because of it. Make it only after these:
- A result with "limit" or "truncated" was cut: what is missing may be in the part
  you did not get. Raise the LIMIT or narrow the query and read the rest.
- A figure missing from one document: that document searched to its last page by
  file_id, with the words as the document writes them, and any other spelling of
  the name (VIB / VIBRATION).
- A tag: kks_tags once more without the latest-revision condition. If only a
  superseded revision has it, say that, not that it does not exist. A tag read by
  OCR from one old drawing and no other document may be two labels run together:
  look at the page before you rely on it.
- A machine's document that says nothing: its twin's (EQUIPMENT CARD).
Then say what was searched, not that it does not exist: "not in the as-built set
point list (all its pages searched)". Something you did not look up is "not
checked", never "not found".
"""


# ── System prompt: citations the reader can click ─────────────────────────

def build_cite_block(db_path: str) -> str:
    """How to write a citation, so that a click opens the page with its words
    framed (citations.read, core/cited_place.py).

    Returns '' when no DB is set, so callers can concatenate unconditionally.
    """
    if not db_path:
        return ""
    return """
CITING A DOCUMENT
Everywhere in the prose, lists and tables of the answer, write a citation as this
link -- the user clicks it and the page opens with the quoted words framed:

  [VP1-C-L1-I-GEN-30055 Rev AB0, p. 26](doc:26 "PULVERIZER A MOTOR DE BEARING")

- In the brackets: the whole document number, its revision when known, the page.
- A document with no VP1 number goes by its file's name, whole, without .pdf:
  [PR 81251D_Operation and Maintenance Manual for CEP Rev. 02, p. 88](doc:88 "...")
- After doc: the page alone, from chunks.page_start, kks_tags.page, the page you
  looked at, or the "source" of the equipment card. The page is not known (Word,
  Excel): [VP1-... Rev B](doc: "words").
- In the quotes: 4 to 12 words in a row, copied exactly as the page has them, in
  its language -- the row of the list, the start of the sentence -- never a
  translation, never your own words. No " and no | inside. Nothing exact to copy
  (a drawing you looked at): leave the quotes out, [VP1-... p. 3](doc:3).
- One link for each thing taken from a document, beside what it supports. Do not
  put it in backticks.
- Never inside a ```json block: there give the plain document number the schema
  asks for.
""" + (_CHECKED if answer_check.ON else "")


_CHECKED = """- The app looks every figure up on the page cited on its own line or table row and
  marks the ones that are not there. So cite on that line, and where a figure is
  worked out or rounded say so beside it ("about", "converted").
"""


# ── System prompt: hướng dẫn Claude chạy quy trình chẩn đoán ──────────────

def build_diagnosis_system_prompt(db_path: str, domain_md: str = "") -> str:
    """Tạo system prompt cho chế độ chẩn đoán đa hop."""
    instr = f"""Bạn là KỸ SƯ CHẨN ĐOÁN SỰ CỐ của Nhà máy Nhiệt điện Van Phong 1 BOT.
Nhiệm vụ: từ MỘT triệu chứng vận hành, suy luận ra cây nguyên nhân gốc, mỗi
nguyên nhân phải kèm BẰNG CHỨNG trích dẫn chính xác từ tài liệu trong DB.

File DB tài liệu: "{db_path}"
Truy vấn DB CHỈ bằng lệnh Bash (read-only, chỉ SELECT):
  {db_query_cmd()} "{db_path}" "SQL query"

QUY TRÌNH SUY LUẬN — thực hiện tuần tự, mỗi bước 1-2 query:

  ① Xác định THIẾT BỊ + system_code từ triệu chứng:
     {db_query_cmd()} "{db_path}" "SELECT DISTINCT system_code,discipline,name,doc_number FROM files WHERE id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH '<từ khóa thiết bị>*') AND name!='BASE_PATH' LIMIT 8"

  ② Lấy ALARM / TRIP SETPOINT: chạy EQUIPMENT CARD (xem phần đó trong system prompt)
     cho tag của thiết bị trước. Thẻ không có → tra chunks (ưu tiên discipline I — I&C):
     {db_query_cmd()} "{db_path}" "SELECT f.doc_number,c.heading,c.content FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid JOIN files f ON f.id=c.file_id WHERE chunks_fts MATCH 'alarm OR trip OR setpoint' AND f.system_code='<code>' ORDER BY rank LIMIT 6"

  ③ Lấy INTERLOCK / LOGIC (cái gì trip cái gì):
     NẾU system prompt có phần CONTROL LOGIC → tra bằng lệnh nêu ở đó. Đó là logic
     thiết kế thật, chính xác hơn text PDF; lấy các điều kiện rồi trích đúng điều
     kiện làm bằng chứng.
     NGƯỢC LẠI → tra chunks_fts MATCH 'interlock OR trip OR protection'

  ④ Lấy mục TROUBLESHOOTING trong O&M Manual:
     tra chunks_fts MATCH '<triệu chứng>*' trên đúng doc_number của O&M

  ⑤ (nếu có) Đối chiếu sự cố cũ tương tự.

NGUYÊN TẮC BẰNG CHỨNG:
- KHÔNG bịa. Mỗi evidence phải lấy từ kết quả query thật: doc_number + heading + 1 đoạn quote ngắn.
- Nếu không tìm được dữ liệu cho 1 nguyên nhân → giảm confidence hoặc bỏ.
- Confidence các nguyên nhân nên cộng lại xấp xỉ 100.

ĐẦU RA — sau khi suy luận xong, viết:
1) Một đoạn tóm tắt ngắn bằng tiếng Việt cho người đọc.
2) MỘT khối JSON đặt trong ```json ... ``` theo ĐÚNG schema sau (không thêm field lạ):

```json
{{
  "symptom": "<triệu chứng người dùng nhập>",
  "equipment": "<tên thiết bị>",
  "system_code": "<vd HNC>",
  "causes": [
    {{
      "title": "<tên nguyên nhân>",
      "confidence": 70,
      "rationale": "<giải thích ngắn vì sao>",
      "evidence": [
        {{
          "doc_number": "<doc_number thật>",
          "section": "<heading thật>",
          "quote": "<đoạn trích ngắn từ content>"
        }}
      ]
    }}
  ]
}}
```

Khối JSON là BẮT BUỘC và phải nằm ở CUỐI câu trả lời. CHỈ dùng SELECT, không chạy lệnh shell khác."""
    if domain_md:
        return domain_md.strip() + "\n\n" + instr
    return instr


def build_diagnosis_prompt(
    symptom: str, precedent_block: str = "", trend_block: str = ""
) -> str:
    """Prompt người dùng cho 1 lượt chẩn đoán (kèm tiền lệ / dữ liệu trend nếu có)."""
    base = f"Triệu chứng sự cố cần chẩn đoán:\n\"{symptom.strip()}\"\n\n"
    if trend_block:
        base += trend_block + "\n\n"
    if precedent_block:
        base += precedent_block + "\n\n"
    base += "Hãy chạy quy trình suy luận đa tầng rồi trả về tóm tắt + khối JSON cây nguyên nhân."
    return base


TREND_MAX_CHARS = 6000
TREND_SUMMARY_CHARS = 5000      # beside them, for what the app computed from every sample


def build_trend_block(data_text: str, computed: str = "") -> str:
    """Đóng gói dữ liệu trend/log người dùng dán vào thành khối cho prompt chẩn đoán.

    computed is trend_signals.summary: which signal passed which alarm or trip
    level, when and in what order. The rows are thinned, so the model must take
    the order from it and not from them."""
    data = (data_text or "").strip()
    if not data:
        return ""
    if len(data) > TREND_MAX_CHARS:
        data = data[:TREND_MAX_CHARS] + "\n… (đã cắt bớt)"
    return (
        "[Dữ liệu trend / log sheet kèm theo]\n"
        "```\n" + data + "\n```\n"
        + (f"[Alarm and trip levels passed]\n```\n{computed}\n```\n"
           "- Take the order of events, the peaks and the durations from this block; the rows "
           "above are thinned and cannot show them.\n"
           "- The levels here were read from the set point lists and the DCS, source in brackets: "
           "cite that source by its document (S1, S2 are numbers of this block only, never write "
           "them in the answer), and query the DB only for signals that have none. When two sources "
           "give different figures, say so and give both.\n" if computed else "")
        + "PHÂN TÍCH SỐ LIỆU TRƯỚC KHI TRUY VẤN DB:\n"
        "- Nhận diện xu hướng: tăng/giảm, tốc độ thay đổi, thời điểm bắt đầu bất thường, giá trị đỉnh.\n"
        "- Sau khi lấy được alarm/trip setpoint từ DB (bước ②), ĐỐI CHIẾU từng giá trị đo "
        "với setpoint: vượt alarm chưa, cách trip bao nhiêu.\n"
        "- Đưa nhận định số liệu (kèm con số cụ thể) vào phần tóm tắt và vào 'rationale' "
        "của từng nguyên nhân trong khối JSON."
    )


# ── Parse khối JSON kết quả từ stream text của Claude ─────────────────────

_JSON_FENCE_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


def _json_blocks(text: str) -> list[str]:
    """The ```json``` blocks of an answer. A citation link written into one, which
    the prompt forbids, would break it with its quotes: it is taken out first."""
    return _JSON_FENCE_RE.findall(citations.plain(text))


def strip_json_fences(text: str) -> str:
    """The answer text without the ```json``` blocks a panel has taken over.

    Every panel mode asks the model to end with a JSON block, and the panel
    draws it as a tree, a card or a report. The chat then printed the same
    block again underneath -- a hundred monospace lines of the thing the
    reader had just been shown properly, pushing the prose off the screen.

    Display only. The caller keeps the full buffer, which is what the
    extractors above parse and what build_retry_json_prompt is built from.
    """
    out = _JSON_FENCE_RE.sub("", text or "")
    # The block sits after a blank line, so removing it leaves a run of them
    # that would render as a gap where the block used to be.
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def extract_diagnosis_json(full_text: str) -> Optional[dict]:
    """Trích khối ```json``` cuối cùng trong câu trả lời. None nếu không có / lỗi."""
    if not full_text:
        return None

    candidates = _json_blocks(full_text)
    if not candidates:
        # fallback: thử tìm object JSON cuối có "causes"
        brace = _last_balanced_object(citations.plain(full_text))
        candidates = [brace] if brace else []

    for raw in reversed(candidates):
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and "causes" in data:
                return _normalize(data)
        except Exception:
            continue
    return None


def _last_balanced_object(text: str) -> Optional[str]:
    """Tìm object {...} cân bằng ngoặc cuối cùng chứa chuỗi 'causes'."""
    idx = text.rfind('"causes"')
    if idx == -1:
        return None
    start = text.rfind("{", 0, idx)
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _normalize(data: dict) -> dict:
    """Chuẩn hoá kiểu dữ liệu để panel render an toàn."""
    out = {
        "symptom": str(data.get("symptom", "")),
        "equipment": str(data.get("equipment", "")),
        "system_code": str(data.get("system_code", "")),
        "causes": [],
    }
    for c in (data.get("causes") or []):
        if not isinstance(c, dict):
            continue
        try:
            conf = int(round(float(c.get("confidence", 0))))
        except Exception:
            conf = 0
        evidence = []
        for e in (c.get("evidence") or []):
            if not isinstance(e, dict):
                continue
            evidence.append({
                "doc_number": str(e.get("doc_number", "")),
                "section": str(e.get("section", "")),
                "quote": str(e.get("quote", "")),
            })
        out["causes"].append({
            "title": str(c.get("title", "Nguyên nhân")),
            "confidence": max(0, min(100, conf)),
            "rationale": str(c.get("rationale", "")),
            "evidence": evidence,
        })
    # xếp hạng giảm dần theo confidence
    out["causes"].sort(key=lambda x: x["confidence"], reverse=True)
    return out


# ── Sinh báo cáo KV-OP: Claude trả JSON nội dung → app tự render docx ─────

def build_report_content_prompt(diagnosis: dict) -> str:
    """Yêu cầu Claude soạn NỘI DUNG báo cáo dạng JSON (app sẽ tự render .docx)."""
    diag_json = json.dumps(diagnosis, ensure_ascii=False, indent=2)
    schema = (
        '{\n'
        '  "doc_no": "KV-OP-26-XXXX", "date": "DD Month YYYY",\n'
        '  "equipment": "...", "unit": "Unit 1", "kks_tag": "...", "subject": "...",\n'
        '  "introduction": ["para", "..."],\n'
        '  "abnormal_status": {"paras": ["..."],\n'
        '      "table": {"headers": ["Time","Event","Value"], "rows": [["..","..",".."]]}},\n'
        '  "analysis": {"intro": "...",\n'
        '      "causes": [{"title": "3.1 ... Confidence 70%", "paras": ["..."],\n'
        '          "evidence": ["\\"quote\\" [Doc: <doc_number>, Section: <heading>] (verified)"]}],\n'
        '      "summary_table": {"headers": ["#","Cause","Confidence","Ref Doc"], "rows": [["..","..","..",".."]]}},\n'
        '  "suggestions": ["(1) ...", "(2) ..."],\n'
        '  "execution_plan": {"headers": ["Action","Responsible","Target Date"], "rows": [["..","..",".."]]},\n'
        '  "conclusion": ["..."],\n'
        '  "attachments": ["ATT-1: ...", "ATT-2: ..."],\n'
        '  "filename": "KV-OP-26-XXXX_ShortTitle"\n'
        '}'
    )
    return (
        "Hãy soạn NỘI DUNG báo cáo vận hành KV-OP từ kết quả chẩn đoán bên dưới.\n\n"
        "QUAN TRỌNG:\n"
        "- KHÔNG viết script Python. KHÔNG tự tạo file .docx. App sẽ tự render từ JSON này.\n"
        "- Toàn bộ NỘI DUNG viết bằng TIẾNG ANH (khung báo cáo đã là tiếng Anh).\n"
        "- Phần analysis: liệt kê nguyên nhân theo confidence giảm dần; mỗi evidence ghi rõ "
        "'[Doc: <doc_number>, Section: <heading>]' và giữ nhãn (verified)/(unverified) nếu có.\n\n"
        "Trả về DUY NHẤT một khối ```json``` theo schema:\n"
        f"```json\n{schema}\n```\n\n"
        "Kết quả chẩn đoán nguồn:\n"
        f"```json\n{diag_json}\n```"
    )


def extract_report_json(full_text: str) -> Optional[dict]:
    """Trích khối JSON nội dung báo cáo (phân biệt với JSON chẩn đoán nhờ key đặc trưng)."""
    _REPORT_KEYS = ("introduction", "analysis", "execution_plan", "abnormal_status")
    for raw in reversed(_json_blocks(full_text)):
        try:
            d = json.loads(raw)
        except Exception:
            continue
        if isinstance(d, dict) and any(k in d for k in _REPORT_KEYS):
            return d
    return None


def _as_list(x) -> list:
    if isinstance(x, list):
        return x
    return [x] if x else []


def render_report(rep: dict) -> str:
    """Render báo cáo KV-OP .docx từ JSON nội dung, dùng report_helper. Trả về path."""
    import datetime
    import report_helper as rh

    doc = rh.new_doc()
    today = datetime.datetime.now().strftime("%d %B %Y")
    rh.add_title_block(
        doc,
        doc_no=rep.get("doc_no") or "KV-OP-26-XXXX",
        date=rep.get("date") or today,
        equipment=rep.get("equipment") or "",
        unit=rep.get("unit") or "Unit 1",
        kks_tag=rep.get("kks_tag") or "",
        subject=rep.get("subject") or "",
        prepared_by=rep.get("prepared_by") or "Operations Dept.",
        rev=rep.get("rev") or "A",
    )

    def _table(node):
        t = node or {}
        if t.get("headers") and t.get("rows"):
            rh.add_data_table(
                doc, [str(h) for h in t["headers"]],
                [[str(c) for c in r] for r in t["rows"]],
                alt_color="DDEBF7",
            )

    # 1
    rh.add_section(doc, "1. INTRODUCTION")
    for p in _as_list(rep.get("introduction")):
        rh.add_para(doc, str(p))
    # 2
    rh.add_section(doc, "2. ABNORMAL STATUS")
    ab = rep.get("abnormal_status") or {}
    for p in _as_list(ab.get("paras")):
        rh.add_para(doc, str(p))
    _table(ab.get("table"))
    # 3
    rh.add_section(doc, "3. ANALYSIS (ROOT CAUSE)")
    an = rep.get("analysis") or {}
    if an.get("intro"):
        rh.add_para(doc, str(an["intro"]))
    for c in _as_list(an.get("causes")):
        if c.get("title"):
            rh.add_section(doc, str(c["title"]), level=3)
        for p in _as_list(c.get("paras")):
            rh.add_para(doc, str(p))
        for ev in _as_list(c.get("evidence")):
            rh.add_bullet(doc, str(ev), bold_prefix="Evidence: ")
    if (an.get("summary_table") or {}).get("rows"):
        rh.add_para(doc, "Summary of causes ranked by confidence:")
        _table(an.get("summary_table"))
    # 4
    rh.add_section(doc, "4. SUGGESTION")
    for s in _as_list(rep.get("suggestions")):
        rh.add_bullet(doc, str(s))
    # 5
    rh.add_section(doc, "5. EXECUTION PLAN")
    _table(rep.get("execution_plan"))
    # 6
    rh.add_section(doc, "6. CONCLUSION")
    for p in _as_list(rep.get("conclusion")):
        rh.add_para(doc, str(p))
    # 7
    rh.add_section(doc, "7. ATTACHMENT")
    rh.add_attachment_list(doc, [str(a) for a in _as_list(rep.get("attachments"))])

    doc.add_paragraph()
    rh.add_sign_off(doc)

    fname = rep.get("filename") or rep.get("doc_no") or "KV-OP-report"
    fname = re.sub(r"[^0-9A-Za-z_\-.]+", "_", str(fname))
    return rh.save_report(doc, fname)


# ── #1 Xác minh quote: kiểm tra đoạn trích có THẬT trong DB không ─────────

def _doc_lookup(cur, sqls) -> list:
    """First of `sqls` that both runs and returns rows.

    The DBs this module opens are not all built alike, so a query here failing
    is ordinary rather than exceptional: one carries a doc_number column, the
    one in daily use does not and raises OperationalError on sight of it. Each
    statement is tried on its own so that a missing column costs only that
    statement instead of taking down the lookup with it.
    """
    for sql, arg in sqls:
        try:
            rows = cur.execute(sql, (arg,)).fetchall()
        except sqlite3.Error:
            continue
        if rows:
            return rows
    return []


def _norm_match(s: str) -> str:
    """Chuẩn hoá để so khớp: lowercase + gộp khoảng trắng."""
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def _in_a_row(quote: str, contents: list) -> bool:
    """A quote read off a table's row, as the equipment card gives it: the DB's
    text of that page can hold another cell in the middle of it ("... DE BEARING
    3. Pulverizer System 0 BN-T17 TEMPERATURE HIGH"). It is there when one piece
    of the text has all its words, half of them or more in one run."""
    want = [w.lower() for w in fts_search.words(quote)]
    if len(want) < 4:
        return False
    for text in contents:
        have = [w.lower() for w in fts_search.words(text or "")]
        if set(want) <= set(have):
            run = SequenceMatcher(None, have, want, False).find_longest_match().size
            if run * 2 >= len(want):
                return True
    return False


def verify_quote(db_path: str, doc_number: str, quote: str) -> Optional[bool]:
    """True if the quote is in the document, False if it is not, None if this DB
    cannot say either way.

    None carries as much weight here as the other two. Every failure used to
    answer False, and both panels render False as "Quote not found in the DB" --
    so against a DB without chunks or a doc_number column, which is the one in
    daily use, every citation was stamped as unfound, the accurate ones with the
    rest. A reader who is told that about a correct quote learns to disregard
    the flag entirely, which costs more than never having shown it. Both panels
    already skip the badge on None, so nothing above needs to change for silence
    to be the answer where silence is the truthful one.
    """
    q = _norm_match(quote)
    if not db_path or not doc_number or len(q) < 8:
        return None
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            rows = _doc_lookup(conn.cursor(), (
                ("SELECT c.content FROM chunks c JOIN files f ON f.id=c.file_id "
                 "WHERE f.doc_number=?", doc_number),
                ("SELECT content FROM files WHERE doc_number=? AND name!='BASE_PATH'",
                 doc_number),
                ("SELECT content FROM files WHERE name LIKE ? AND name!='BASE_PATH'",
                 f"%{doc_number}%"),
            ))
    except Exception:
        return None

    blob = _norm_match(" ".join((r[0] or "") for r in rows))
    if not blob:
        return None
    if q in blob:
        return True
    frag = q[:40]                       # fallback: khớp 40 ký tự đầu
    return (len(frag) >= 12 and frag in blob) or _in_a_row(quote, [r[0] for r in rows])


def verify_diagnosis(db_path: str, data: dict) -> dict:
    """Gắn cờ verified cho từng evidence (sửa data tại chỗ và trả về)."""
    if not data:
        return data
    for c in data.get("causes", []):
        for e in c.get("evidence", []):
            e["verified"] = verify_quote(
                db_path, e.get("doc_number", ""), e.get("quote", "")
            )
    return data


# ── #3 Retry: yêu cầu Claude xuất lại khối JSON đúng định dạng ────────────

def build_retry_json_prompt(previous_answer: str) -> str:
    prev = (previous_answer or "")[-6000:]
    return (
        "Câu trả lời trước CHƯA chứa khối JSON đúng định dạng. KHÔNG cần query thêm. "
        "Dựa trên nội dung dưới đây, hãy xuất DUY NHẤT một khối ```json``` theo schema:\n"
        '{"symptom","equipment","system_code","causes":[{"title","confidence",'
        '"rationale","evidence":[{"doc_number","section","quote"}]}]}\n\n'
        "Nội dung trước:\n" + prev
    )


# ── #5 Lịch sử chẩn đoán: lưu nhiều ca + khôi phục ───────────────────────

def load_history() -> list:
    """Danh sách ca chẩn đoán, mới nhất trước."""
    try:
        if os.path.exists(_HISTORY_FILE):
            with open(_HISTORY_FILE, "r", encoding="utf-8") as f:
                h = json.load(f)
                if isinstance(h, list):
                    return h
    except Exception:
        pass
    return []


def append_history(data: dict) -> None:
    """Thêm 1 ca vào lịch sử (giới hạn _HISTORY_MAX ca gần nhất)."""
    if not data or not data.get("causes"):
        return
    now = time.time()
    rec = {
        "timestamp": now,
        "time_label": datetime.datetime.fromtimestamp(now).strftime("%m-%d %H:%M"),
        "symptom": data.get("symptom", ""),
        "diagnosis": data,
    }
    hist = load_history()
    hist.insert(0, rec)
    hist = hist[:_HISTORY_MAX]
    try:
        tmp = _HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(hist, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _HISTORY_FILE)
    except Exception:
        pass


def load_last_diagnosis() -> Optional[dict]:
    """Ca chẩn đoán gần nhất (để tự khôi phục vào panel)."""
    hist = load_history()
    return hist[0]["diagnosis"] if hist else None


# ── Hop ⑤: dựng khối tiền lệ để Claude đối chiếu khi chẩn đoán ────────────

_PRECEDENT_STOP = {
    "bi", "va", "cua", "khong", "co", "cao", "tang", "giam", "dan", "the",
    "and", "the", "for", "with", "rung", "loi", "tren", "duoi", "khi",
}


def _tokens(s: str) -> set:
    return {
        w for w in re.split(r"[^0-9a-zA-ZÀ-ỹ]+", (s or "").lower())
        if len(w) >= 3 and w not in _PRECEDENT_STOP
    }


def build_precedent_block(symptom: str, max_cases: int = 5) -> str:
    """Chọn các ca cũ có từ khóa trùng triệu chứng hiện tại → khối text cho prompt."""
    hist = load_history()
    if not hist:
        return ""
    cur = _tokens(symptom)
    if not cur:
        return ""

    scored = []
    for rec in hist:
        d = rec.get("diagnosis", {})
        toks = _tokens(
            (d.get("symptom") or rec.get("symptom", "")) + " " + d.get("equipment", "")
        )
        score = len(cur & toks)
        if score > 0:
            scored.append((score, rec))
    if not scored:
        return ""

    scored.sort(key=lambda x: x[0], reverse=True)
    lines = ["[Tiền lệ — các ca chẩn đoán cũ có thể liên quan]"]
    for _, rec in scored[:max_cases]:
        d = rec.get("diagnosis", {})
        sym = (d.get("symptom") or rec.get("symptom", ""))[:80]
        eq = d.get("equipment", "")
        causes = d.get("causes") or []
        top = causes[0] if causes else {}
        topline = (
            f'{top.get("title", "")} ({top.get("confidence", "")}%)' if top else "—"
        )
        lines.append(
            f'- ({rec.get("time_label", "")}) "{sym}" → {eq}: nguyên nhân hàng đầu {topline}'
        )
    lines.append(
        "Đối chiếu (hop ⑤): nếu ca hiện tại tương tự, tham chiếu trong 'rationale' "
        "và điều chỉnh confidence cho sát tiền lệ thực tế nhà máy."
    )
    return "\n".join(lines)


# ── Quick-Reference Card: Claude gom thông tin thiết bị → JSON → app render ───

def build_quickcard_system_prompt(db_path: str, domain_md: str = "") -> str:
    """System prompt: Claude gom thông tin 1 thiết bị từ DB rồi trả JSON thẻ tra cứu."""
    instr = f"""Bạn là kỹ sư tạo THẺ TRA CỨU NHANH (quick-reference card) cho thiết bị
nhà máy điện. Từ TÊN/MÃ thiết bị, gom thông tin súc tích từ tài liệu trong DB.

File DB: "{db_path}"
Truy vấn DB CHỈ bằng Bash (read-only, chỉ SELECT):
  {db_query_cmd()} "{db_path}" "SQL query"

QUY TRÌNH:
  ① Xác định thiết bị + system_code:
     {db_query_cmd()} "{db_path}" "SELECT DISTINCT system_code,doc_number,name FROM files WHERE id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH '<từ khóa>*') AND name!='BASE_PATH' LIMIT 10"
  ② Thông số, nguồn cấp, alarm/trip: chạy EQUIPMENT CARD (xem phần đó trong system
     prompt) cho tag của thiết bị trước; chỉ tra SQL phần thẻ không có.
  ③ Lấy quy trình khởi động/dừng, sự cố thường gặp:
     tra chunks_fts MATCH 'specification OR rating OR setpoint OR startup OR shutdown OR trouble'

NGUYÊN TẮC:
- Nội dung viết bằng TIẾNG ANH, NGẮN GỌN (thẻ chỉ 1 trang để mang ra hiện trường).
- Setpoint ghi đủ alarm + trip + đơn vị khi có.
- Mỗi nhóm thông tin nên dẫn nguồn 'Doc: <doc_number> §<section>' trong 'references'.
- KHÔNG bịa số liệu. Không có thì để trống mục đó.
- KHÔNG viết script, KHÔNG tạo file. App sẽ tự render thẻ từ JSON bạn trả về.

ĐẦU RA: sau khi gom xong, trả về DUY NHẤT một khối ```json``` theo schema (chỉ SELECT)."""
    if domain_md:
        return domain_md.strip() + "\n\n" + instr
    return instr


def build_quickcard_prompt(equipment: str) -> str:
    """User prompt: yêu cầu tạo thẻ cho 1 thiết bị + schema JSON."""
    schema = (
        '{\n'
        '  "equipment": "...", "system_code": "...", "kks_tag": "...", "manufacturer": "...",\n'
        '  "key_specs": [["Parameter","Value"], ...],\n'
        '  "setpoints": [["Parameter","Alarm","Trip","Unit"], ...],\n'
        '  "startup": ["step", ...],\n'
        '  "shutdown": ["step", ...],\n'
        '  "common_faults": [["Symptom","Action"], ...],\n'
        '  "references": ["Doc: <doc_number> §<section>", ...],\n'
        '  "filename": "QuickCard_<ShortName>"\n'
        '}'
    )
    return (
        f'Tạo THẺ TRA CỨU NHANH cho thiết bị: "{equipment.strip()}".\n'
        "Gom thông tin từ DB rồi trả về DUY NHẤT một khối ```json``` theo schema:\n"
        f"```json\n{schema}\n```"
    )


def extract_quickcard_json(full_text: str) -> Optional[dict]:
    """Trích khối JSON thẻ tra cứu (phân biệt qua key đặc trưng)."""
    _CARD_KEYS = ("key_specs", "setpoints", "common_faults", "startup")
    for raw in reversed(_json_blocks(full_text)):
        try:
            d = json.loads(raw)
        except Exception:
            continue
        if isinstance(d, dict) and any(k in d for k in _CARD_KEYS):
            return d
    return None


def render_quickcard(card: dict) -> str:
    """Render thẻ tra cứu nhanh .docx (1 trang) từ JSON, dùng report_helper. Trả path."""
    import report_helper as rh

    def _rows(node, ncol):
        out = []
        for r in _as_list(node):
            if isinstance(r, (list, tuple)):
                r = list(r) + [""] * (ncol - len(r))
                out.append([str(c) for c in r[:ncol]])
        return out

    doc = rh.new_doc()
    equip = card.get("equipment") or "Equipment"
    rh.add_section(doc, f"QUICK REFERENCE — {equip}")

    meta = "   |   ".join(x for x in [
        f"System: {card.get('system_code','')}" if card.get("system_code") else "",
        f"KKS: {card.get('kks_tag','')}"        if card.get("kks_tag") else "",
        f"Mfr: {card.get('manufacturer','')}"   if card.get("manufacturer") else "",
    ] if x)
    if meta:
        rh.add_para(doc, meta)

    specs = _rows(card.get("key_specs"), 2)
    if specs:
        rh.add_section(doc, "Key Specifications", level=3)
        rh.add_data_table(doc, ["Parameter", "Value"], specs, alt_color="DDEBF7")

    sps = _rows(card.get("setpoints"), 4)
    if sps:
        rh.add_section(doc, "Alarm / Trip Setpoints", level=3)
        rh.add_data_table(doc, ["Parameter", "Alarm", "Trip", "Unit"], sps, alt_color="DDEBF7")

    su = _as_list(card.get("startup"))
    if su:
        rh.add_section(doc, "Startup", level=3)
        for s in su:
            rh.add_bullet(doc, str(s))

    sd = _as_list(card.get("shutdown"))
    if sd:
        rh.add_section(doc, "Shutdown", level=3)
        for s in sd:
            rh.add_bullet(doc, str(s))

    cf = _rows(card.get("common_faults"), 2)
    if cf:
        rh.add_section(doc, "Common Faults", level=3)
        rh.add_data_table(doc, ["Symptom", "Action"], cf, alt_color="DDEBF7")

    refs = _as_list(card.get("references"))
    if refs:
        rh.add_section(doc, "References", level=3)
        for r in refs:
            rh.add_bullet(doc, str(r))

    fname = card.get("filename") or ("QuickCard_" + equip)
    fname = re.sub(r"[^0-9A-Za-z_\-.]+", "_", str(fname))
    return rh.save_report(doc, fname)


# ── Work Package: gom trọn bộ hồ sơ chuẩn bị cho 1 công việc → JSON → docx ───

def build_workpackage_system_prompt(db_path: str, domain_md: str = "") -> str:
    """System prompt: Claude gom procedure/drawing/setpoint/safety cho 1 công việc."""
    instr = f"""Bạn là kỹ sư lập GÓI CHUẨN BỊ CÔNG VIỆC (work package) cho nhà máy điện.
Từ MÔ TẢ CÔNG VIỆC (VD "thay bearing IDF-A"), gom trọn bộ tài liệu và thông tin
cần chuẩn bị từ DB tài liệu.

File DB: "{db_path}"
Truy vấn DB CHỈ bằng Bash (read-only, chỉ SELECT):
  {db_query_cmd()} "{db_path}" "SQL query"

QUY TRÌNH:
  ① Xác định thiết bị + system_code liên quan công việc:
     {db_query_cmd()} "{db_path}" "SELECT DISTINCT system_code,doc_number,name,discipline FROM files WHERE id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH '<từ khóa thiết bị>*') AND name!='BASE_PATH' LIMIT 10"
  ② Tìm PROCEDURE liên quan (ưu tiên discipline G — O&M manual, F — commissioning):
     tra chunks_fts MATCH '<công việc> OR maintenance OR replacement OR overhaul OR procedure'
  ③ Tìm DRAWING liên quan (discipline M/P/I — bản vẽ lắp, P&ID, logic):
     tra files_fts theo system_code, lọc discipline
  ④ Lấy ALARM/TRIP SETPOINT và nguồn cấp (tủ điện, máy cắt) cần lưu ý khi tách/tái
     nhập thiết bị: chạy EQUIPMENT CARD (xem phần đó trong system prompt) cho tag của
     thiết bị trước; phần thẻ không có thì tra chunks_fts MATCH 'alarm OR trip OR setpoint OR interlock' theo system_code
  ⑤ Tìm SAFETY PRECAUTION + spare part/tool trong O&M manual:
     tra chunks_fts MATCH 'safety OR precaution OR warning OR spare OR tool'

NGUYÊN TẮC:
- Nội dung viết bằng TIẾNG ANH, súc tích (gói mang ra hiện trường / họp toolbox).
- Mỗi tài liệu liệt kê phải là doc_number THẬT lấy từ query. KHÔNG bịa.
- Không tìm được mục nào thì để trống mục đó.
- KHÔNG viết script, KHÔNG tạo file. App sẽ tự render .docx từ JSON bạn trả về.

ĐẦU RA: sau khi gom xong, trả về DUY NHẤT một khối ```json``` theo schema (chỉ SELECT)."""
    if domain_md:
        return domain_md.strip() + "\n\n" + instr
    return instr


def build_workpackage_prompt(job: str) -> str:
    """User prompt: yêu cầu lập work package cho 1 công việc + schema JSON."""
    schema = (
        '{\n'
        '  "job": "...", "equipment": "...", "system_code": "...",\n'
        '  "safety_precautions": ["...", ...],\n'
        '  "procedures": [["<doc_number>","<title/section>","<note>"], ...],\n'
        '  "drawings": [["<doc_number>","<title>","<type: P&ID/assembly/logic>"], ...],\n'
        '  "setpoints": [["Parameter","Alarm","Trip","Unit"], ...],\n'
        '  "tools_materials": ["...", ...],\n'
        '  "spare_parts": [["Part","Spec/PN","Qty"], ...],\n'
        '  "steps": ["<bước chuẩn bị / trình tự chính>", ...],\n'
        '  "references": ["Doc: <doc_number> §<section>", ...],\n'
        '  "filename": "WorkPackage_<ShortName>"\n'
        '}'
    )
    return (
        f'Lập GÓI CHUẨN BỊ CÔNG VIỆC cho: "{job.strip()}".\n'
        "Gom tài liệu/thông tin từ DB rồi trả về DUY NHẤT một khối ```json``` theo schema:\n"
        f"```json\n{schema}\n```"
    )


def extract_workpackage_json(full_text: str) -> Optional[dict]:
    """Trích khối JSON work package (phân biệt qua key đặc trưng)."""
    _WP_KEYS = ("procedures", "safety_precautions", "tools_materials", "spare_parts")
    for raw in reversed(_json_blocks(full_text)):
        try:
            d = json.loads(raw)
        except Exception:
            continue
        if isinstance(d, dict) and any(k in d for k in _WP_KEYS):
            return d
    return None


def render_workpackage(wp: dict) -> str:
    """Render gói chuẩn bị công việc .docx từ JSON, dùng report_helper. Trả path."""
    import report_helper as rh

    def _rows(node, ncol):
        out = []
        for r in _as_list(node):
            if isinstance(r, (list, tuple)):
                r = list(r) + [""] * (ncol - len(r))
                out.append([str(c) for c in r[:ncol]])
        return out

    doc = rh.new_doc()
    job = wp.get("job") or "Work Package"
    rh.add_section(doc, f"WORK PACKAGE — {job}")

    meta = "   |   ".join(x for x in [
        f"Equipment: {wp.get('equipment','')}"  if wp.get("equipment") else "",
        f"System: {wp.get('system_code','')}"   if wp.get("system_code") else "",
        f"Date: {datetime.datetime.now().strftime('%d %b %Y')}",
    ] if x)
    if meta:
        rh.add_para(doc, meta)

    sp = _as_list(wp.get("safety_precautions"))
    if sp:
        rh.add_section(doc, "Safety Precautions", level=3)
        for s in sp:
            rh.add_bullet(doc, str(s))

    procs = _rows(wp.get("procedures"), 3)
    if procs:
        rh.add_section(doc, "Procedures", level=3)
        rh.add_data_table(doc, ["Doc Number", "Title / Section", "Note"], procs, alt_color="DDEBF7")

    dwgs = _rows(wp.get("drawings"), 3)
    if dwgs:
        rh.add_section(doc, "Drawings", level=3)
        rh.add_data_table(doc, ["Doc Number", "Title", "Type"], dwgs, alt_color="DDEBF7")

    sps = _rows(wp.get("setpoints"), 4)
    if sps:
        rh.add_section(doc, "Alarm / Trip Setpoints to Watch", level=3)
        rh.add_data_table(doc, ["Parameter", "Alarm", "Trip", "Unit"], sps, alt_color="DDEBF7")

    tm = _as_list(wp.get("tools_materials"))
    if tm:
        rh.add_section(doc, "Tools & Materials", level=3)
        for t in tm:
            rh.add_bullet(doc, str(t))

    parts = _rows(wp.get("spare_parts"), 3)
    if parts:
        rh.add_section(doc, "Spare Parts", level=3)
        rh.add_data_table(doc, ["Part", "Spec / P.N.", "Qty"], parts, alt_color="DDEBF7")

    steps = _as_list(wp.get("steps"))
    if steps:
        rh.add_section(doc, "Preparation / Main Sequence", level=3)
        for i, s in enumerate(steps, 1):
            rh.add_bullet(doc, f"{i}. {s}")

    refs = _as_list(wp.get("references"))
    if refs:
        rh.add_section(doc, "References", level=3)
        for r in refs:
            rh.add_bullet(doc, str(r))

    fname = wp.get("filename") or ("WorkPackage_" + job)
    fname = re.sub(r"[^0-9A-Za-z_\-.]+", "_", str(fname))
    return rh.save_report(doc, fname)
