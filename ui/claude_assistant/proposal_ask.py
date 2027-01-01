"""ui/claude_assistant/proposal_ask.py -- an operating proposal in the user's own words.

The user says what they want to do; the agent writes it as a case
(core/proposal_case.py), runs it with proposal_check.py and tells what came out. Its
part is the reading and the telling: what the DCS does is worked out by running the
logic, and the prompt says so.

What the agent understood has to be easy to check, so every case it ran is linked
under its answer. A link carries the whole case and opens the window that shows it as
fields and runs it again, second by second (proposal_dialog.py).

Qt-free: what the helper printed in, a prompt or HTML out.
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote, unquote

import paths
from core import feed_pumps, mills
from core import proposal_case as pc
from ui.claude_assistant import chat_render
from ui.paper import esc

LINK_SCHEME = "case:"
_TEXT = r'"(?:[^"\\]|\\.)*"'
# A case that was tried, in the JSON of proposal_check.py. Read this way and not whole,
# since the agent may have asked for the first lines only.
_RAN = re.compile(rf'"case": ({_TEXT}),\s+"before": ({_TEXT}),\s+"steps": (\[\s*{_TEXT}(?:,\s*{_TEXT})*\s*\])')
_NO_FOLDER = """
A PROPOSAL about the feedwater pumps, the mills, the Hold button or a load change is tried on the DCS
logic before it is answered. No DCS folder is set, so this one cannot be: say that first, and that
a click on "No logic folder" at the top of this tab sets it. What the documents say comes after it, as that and no
more.
"""


# ── the prompt ───────────────────────────────────────────────────────────────

def _steps_text() -> str:
    """The steps a case may have, one a line. T-BFP B takes the same as T-BFP A, and
    mills B to E the same as mill A."""
    rows = []
    for action in pc.BY_KEY.values():
        if action.key.split(".")[0] not in ("b", "pb", "pc", "pd", "pe"):
            takes = f" <{action.unit}>" if action.unit else " <ref>" if action.signal else ""
            lasts = " [for <s>]" if action.lasting else ""
            alone = " (pumps only; with the mills use u.target)" if action.key not in mills.BY_KEY else ""
            rows.append((action.key + takes + lasts, f"{action.group}: {action.text}{alone}"))
    wide = max(len(step) for step, _text in rows) + 2
    return "\n".join(f"    {step:<{wide}}{text}" for step, text in rows)


def prompt_block(dcs_folder: str) -> str:
    """How to try a proposal on the logic, for the mode that answers freely."""
    if not dcs_folder:
        return _NO_FOLDER
    usual = feed_pumps.State()
    return f"""
TRYING A PROPOSAL ON THE LOGIC (feedwater pumps, mills, Hold button, load changes)
For "can we", "what if", "what happens when" about running, starting, stopping or losing
the feedwater pumps (T-BFP A and B, turbine driven; M-BFP, motor driven) or the mills
(pulverisers A to E), about the Hold button (10CJA10EE071), the pulveriser executive (PES,
which starts and stops mills by the load) or a load change, in whatever words: this
command carries the steps out on the logic of all controllers together, in time, and says
what the DCS does. It comes before any other reading of the logic there.

  {paths.proposal_check_cmd()} "{dcs_folder}" "<case>" ["<case>" ...]

Give the call a timeout of 300000: the first one on a folder takes a minute or more. Up to
8 cases in a call, worked out side by side: put all that the question needs into ONE call,
the case you would only try next among them. A case is the plant before it, then the steps,
one line:

  "running A,B,M; load 600; 0 a.trip; 300 b.trip"
  "mills A,B,D,E; load 480 net; hold on; 0 u.target 330 net"

  running  the pumps running before the first step (left out: A,B)
  load     MW GROSS, as the DCS counts: full load, 660 net, is 716 (left out: {usual.load:g}).
           Operators and flow charts mostly speak of net: write "net" after such a figure,
           here and in u.target, and it is turned into gross
  speed    rpm of a running T-BFP (left out: {usual.speed:g})
  travel   seconds an outlet valve takes end to end (left out: {usual.travel:g}, a guess)
  mills    the mills in service (left out: as many as the load takes)
  hold     on or off, the Hold button (left out: on)
  pes      on or off, whether the PES is in progress (left out: on)
  steps    "<second> <step> [value] [for <seconds>]", {pc.MAX_STEPS} at most:
{_steps_text()}
  T-BFP B takes the steps of T-BFP A: b.close, b.trip and so on; mill B those of mill A:
  pb.start, pb.trip. <ref> is the `ref` of a signal as `find` gives it. After "for" things
  are put back: a valve closed "for 300" opens again at 300 s.
  A case with one of the words mills, hold, pes, or with a step of the mills or the load
  target, is run with the mills and followed for two hours; any other with the pumps alone,
  which is quicker. Leave the mills out when the question is about pumps only.

- WRITING THE CASE IS YOUR WORK. Take what the user said, leave out what they did not
  say, and do not send them to a form or a list of questions. Where their words can be
  read two ways, try both. Ask only when no case can be written.
- What they describe is often a state, not a step: "run all three pumps" is `running
  A,B; 0 m.start`, and then what can happen in it, `running A,B,M` with a pump lost.
  Where the load decides, try a high one and one about half.
- A LOAD CHANGE is `u.target` alone: how fast the load moves, and when a mill is started
  or stopped on the way, the run works out. Where Hold matters, try it on and off. To put a
  step in the middle ("Hold off while the load is held"), read the time in a first run.
- THE RUN DECIDES, NOT YOU. Report its `verdict`, `findings` and times as they are,
  never one you expect or remember. When a case gives an `error`, put the case right
  and run it again.
- "clear" says only that the DCS does nothing against it by itself. It is not "safe" or
  "allowed": do not write either. Flows and levels are not followed (`not_looked_at`):
  whether the pumps can carry the load, and what they are designed for, you look up in
  the documents (design duty, operation manual, set points) and cite.
- `then_lost` says what follows when a pump or a mill still running is lost too; where the
  order of two losses matters, it gives each. A pump lost at high load with no runback
  means nothing brings the load down: say it, it is what an operator would not expect, and
  give what the pumps left can deliver.
- "auto" findings are what the DCS moves by itself without a trip: a mill the PES starts or
  stops, the load held by Hold, the PES dropping out. Say where the proposal expects
  something else. Once the PES has dropped out no mill is started or stopped for the load
  and Hold holds nothing: tell it whenever it happens.
- LOGIC COMES FROM THE LOGIC: a threshold, a delay, a rate or a runback target is the run's,
  or what the lookup of CONTROL LOGIC reads, with its sheet. A document that gives another figure is told beside
  it, as a difference to confirm, never in its place.
- A figure in MW is gross in what the run says. Give it as gross and, when the user spoke
  of net, the net beside it (gross × 660/716).
- ANSWER in the user's language, short, the verdict and the largest risk first. Then one
  line on how you understood the proposal, with the values assumed; what the DCS does, in
  order, each with its time and sheet, causes in plain words; what the documents say;
  what is left to confirm and with whom. A time marked "(assumed time)" is given as
  assumed. No timeline copied out, no case line, no step code: the app puts a link to
  each run under your answer.
- Any other system (condensate, air and gas, turbine, AGC) is not described there. Read it
  as CONTROL LOGIC says, and say that the logic was read and not run.
"""


# ── the runs behind an answer ────────────────────────────────────────────────

def runs_in(name: str, args: dict, printed: str) -> list:
    """The cases one tool call tried, each {"case": its line, "said": the case in words},
    from what the helper printed: one it refused is not there, whatever the call asked."""
    command = str(args.get("command") or "") if name == "Bash" else ""
    if "proposal_check" not in command and "--proposal-check" not in command:
        return []
    runs = []
    for m in _RAN.finditer(printed):
        line, before, steps = (json.loads(part) for part in m.groups())
        travel = pc.parse(line).state.travel
        if travel != feed_pumps.State().travel:
            before += f", valve travel {travel:g} s"
        runs.append({"case": line, "said": f"{before} → " + "; ".join(" ".join(s.split()) for s in steps)})
    return runs


def with_runs(runs: list, more: list) -> list:
    """`runs` and those of `more` it does not hold yet."""
    known = {run["case"] for run in runs}
    return [*runs, *(run for run in more if run["case"] not in known)]


def links_html(runs) -> str:
    """A link for each case the answer rests on; "" when it ran none."""
    if not runs:
        return ""
    rows = "".join(f'<br><a href="{LINK_SCHEME}{quote(run["case"], safe="")}">{esc(run["said"])}</a>' for run in runs)
    return chat_render.note_html(f"Tried on the DCS logic. Open a run to see it second by second, or to change it:{rows}",
                                 "2", "list-checks", "accent")


def case_of(link: str) -> pc.Case | None:
    """The case a link carries, or None when it does not hold one any more."""
    try:
        return pc.parse(unquote(link.removeprefix(LINK_SCHEME)))
    except pc.CaseError:
        return None
