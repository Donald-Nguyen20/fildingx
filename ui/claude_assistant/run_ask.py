"""ui/claude_assistant/run_ask.py -- something supposed about the plant, in the user's own words.

"The level of LP heater 4 rises 50 mm in 10 seconds: what does its valve do?" "From 660 to 264 MW
with mills A, B, D and E, Hold on and off?" The agent turns that into cases (core/bench_case.py),
runs them with logic_run.py and tells what came of it. What the logic makes of it is worked out
by running the logic; the prompt says so.

The helper leaves the whole curves of a run in paths.DATABRAIN_RUNS, and prints its number. The
app reads them from there as the command ends, so that the picture under the answer
(run_chart.py) never hangs on how much of the output the agent asked for; they are kept with the
answer in the history. A scratch file is gone after a day.

Qt-free: what the helper printed in, a prompt or the runs out.
"""
from __future__ import annotations

import json
import os
import re

import paths
from core import bench_case as bc
from core import mills, plant_history

LINK_SCHEME = "run:"                            # the number of a run; "+" and that of the one compared with it
_PERIODS = 12                                   # of the history told to the agent
_APART = 2                                      # things two cases compared may differ in
_NUMBER = re.compile(r'"run": "([0-9a-f]{12})"')


_NO_FOLDER = """
WHAT HAPPENS WHEN (a trip, a valve, a level, a load change, a button) is run on the DCS logic before it
is answered. No DCS logic folder is set, so this one cannot be: say that first, and that a click on
"No logic folder" at the top of this tab sets it. What the documents say comes after it, as that and
no more.
"""
_NOT_READY = """
WHAT HAPPENS WHEN (a trip, a valve, a level, a load change, a button) is run on the DCS logic by a command that
works from the app's own copy of the logic. That copy is being made this minute. Answer from the
logic as it is read, say that nothing was run, and that the same question asked again once the folder's
button at the top of this tab says "ready" gives the run with its charts.
"""
_TWINS = ("b", "pb", "pc", "pd", "pe")          # take the steps of T-BFP A and of mill A


def _unit_steps() -> str:
    """The steps of the unit, one a line, those of a pump or a mill like another left out."""
    rows = []
    for action in mills.ACTIONS:
        if action.key.split(".")[0] not in _TWINS:
            takes = f" = <{action.unit}>" if action.unit else ""
            rows.append((action.key + takes + (" [for <s>]" if action.lasting else ""), f"{action.group}: {action.text}"))
    wide = max(len(step) for step, _text in rows) + 2
    return "\n".join(f"    {step:<{wide}}{text}" for step, text in rows)


def _recorded() -> str:
    """How a case starts from what the plant recorded; "" while nothing is loaded."""
    there = plant_history.periods(paths.PLANT_HISTORY)
    if not there:
        return ""
    rows = "\n".join(f"    Unit {p.plant}: {plant_history.clock(p.begins)} to {plant_history.clock(p.ends)}" for p in there[:_PERIODS])
    return f"""
THE PLANT AS IT WAS RECORDED. In the place of `load`, `mills` and every other <thing> = <value> of before, a
case may take the state of the whole unit at a moment of its history, by the plant's own clock:

  "recorded = {plant_history.clock(there[0].begins + (there[0].ends - there[0].begins) // 2)}; at 10 CEP A = tripped; watch CONDR HTWL LVL"

  Loaded, and nothing else can be taken:
{rows}
  Use it when the user speaks of a day, a time, an event or "the real data", or asks what would have
  happened then. Otherwise take `load`, and do not choose a moment for them unasked. What is to differ
  from the record is a step, "at 0 <signal> = <value>". Every measurement, mode, valve position and
  controller output that is recorded stands as it did; the steps of the unit are taken as above, where the
  unit was one in service. Say in the answer which moment it starts from, and that what follows is worked out
  by the logic and is not what the plant recorded after it.
"""


def prompt_block(dcs_folder: str, worked_out: bool) -> str:
    """How to run a supposed case, for the mode that answers freely. worked_out: the folder has its
    logic table, in which the names of a case are found."""
    if not dcs_folder or not worked_out:
        return _NOT_READY if dcs_folder else _NO_FOLDER
    usual = mills.State()
    return f"""
RUNNING WHAT IS SUPPOSED ON THE LOGIC (any system, in time)
For "what happens if / when", "can we", "how does it respond", "how fast", "how long until",
"what is the difference between": a device that trips, starts or is put in reserve, a valve, a level, a
pressure, a demand or a button that changes, a load change, an operating proposal, a gain, a time or a
limit set otherwise. This command runs the logic of all controllers together, with its PIDs,
integrals, timers, sequences and stations, and gives what comes of it second by second. The app
draws it under your answer, so run it whenever something is supposed to happen, before you read on.

  {paths.logic_run_cmd()} "{dcs_folder}" "<case>" ["<case>" ...]
  {paths.logic_run_cmd()} "{dcs_folder}" --block "<signal>; <signal>"

Give the call a timeout of 600000. Up to 6 cases in a call, worked out side by side: put all that
the question needs into ONE call. A case is one line:

  "load = 660 net; mills = A,B,D,E; hold = on; at 0 u.target = 264 net; watch MWD"
  "load = 716; at 10 CEP A = tripped; watch CONDR HTWL LVL"
  "LP HTR 4 LVL = 0; LP HTR 4 LCV SV = 0; GEN MW(%) = 90; start LP HTR 4 LCV AUTO = 40; at 10 LP HTR 4 LVL = 50 over 10; watch LP HTR 4 LCV POSN CMD; run 120"

  <thing> = <value>            how the plant stood before, for long
  at <s> <thing> = <value> [over <s>] [for <s>]
                               what happens: at once, or in a straight line "over" some seconds
                               ("falls to -490 in a minute"); after "for" it is given back
  watch <signal>               what the question is about, up to {bc.MOST_WATCHED}; a device gives its commands
  start <signal> = <figure>    where the output of a station or an integral stands at the start;
                               the signal is one that it gives
  set <signal> <no> = <figure> another value for a setting of the block that makes the signal;
                               --block lists the numbers, with the values of the DCS
  devices stay                 no motor or valve does what the logic tells it. Left out, each does
                               at once, and a control valve stands where its station puts it
  run <s>                      how long it is followed, {bc.LONGEST:g} s at most; left out, as long as the
                               case needs

Things are named as for `about` and `whatif`, an address ("#11|653|a2") too, and a device may be
running, stopped, tripped, opened or closed. {bc.MOST_STEPS} steps at most.

THE UNIT IN SERVICE. A case that says one of these words, or takes one of the steps below, starts
from the unit running at that load: nothing tripped, its big machines on, and its pumps, mills and
load then do what the logic asks of them. Say `load` in every question about the unit in service,
whatever the system; leave it out for one loop or one valve by itself.

  load          MW GROSS, as the DCS counts: full load, 660 net, is 716 (left out: {usual.load:g}).
                Operators and flow charts mostly speak of net: write "net" after such a figure, here
                and in u.target, and it is turned into gross
  mills         those in service, "A,B,D,E" (left out: as many as the load takes)
  feed pumps    "A,B" the turbine driven ones, M the motor driven one (left out: A,B)
  hold          on or off: the Hold button 10CJA10EE071 (left out: on)
  pes           on or off: the pulveriser executive, which starts and stops mills by the load (on)
  speed, travel rpm of a running T-BFP ({usual.speed:g}), and the seconds an outlet valve of
                a feed pump takes end to end ({usual.travel:g}, a guess)

  Its steps, "at <s> <step>"; anything else that happens is an ordinary step beside them:
{_unit_steps()}
  T-BFP B takes the steps of T-BFP A (b.trip), mills B to E those of mill A (pb.start).
  Of these pumps and mills take these steps, not "MBFP = stopped": only then does the motor run down,
  the valve travel and the sequence take its time.
{_recorded()}
WRITING THE CASE IS YOUR WORK
- Take what the user said and do not send them to a list of questions. Where their words can be read
  two ways, run both. Ask only when no case can be written.
- TWO WAYS COMPARED (Hold on and off, a mill more or less, a setting before and after) are two cases in
  one call, one after the other, alike in all else and watching the same signals: the app lays them
  over each other in one chart, and draws two such charts at most. Run what was asked first; what you
  try after it is a link.
- Watch what the user wants to see, no gains or set points that stand still: for the unit "MWD", the
  load, and the figure or the contact the question turns on. A unit's run draws its load, the hold, the
  runbacks, the MFT and the mills by itself as they move.
- A LOAD CHANGE is `u.target` alone: how fast the load moves, and which mill starts or stops on the way, the
  run works out. To put a step in the middle, read the time in a first run.
- What they describe is often a state, not a step: "run all three feed pumps" is `feed pumps = A,B,M`,
  then what can happen in it, with a pump lost; where the load decides, at a high one and about half.
- For a signal that is none of the unit's, first find it, in one call: `about` the measurement and the
  valve or machine. For a controller watch what goes to the valve, mostly named "... POSN CMD" or "... OPR
  CMD". The "MV" of a PID is how much its output changes each half second, not where it stands.
- A change needs a place to start from: state the measurement before it moves ("rises by 50" is
  = 0, then = 50, or from the usual value where the limits are in real units), and the set
  point the same where the loop is meant to be at rest. Without `load`, state the load a gain, a time
  or a set point hangs on, by the signal the block reads.
- `not_stated` names the figures without which a watched signal stays "not known": state them and
  run again, in their own units. Take a value the user gave, else a usual one, and say in the answer
  which are yours. Never answer from a run in which the signal asked about is not known.
- Without `load` nothing stated is a plant at a standstill: MFT, "ALL … STPD" and other trips may be at 1
  from the start. What stood so before the first step was not brought about by it.
- Look at `names_read_as`: the figure may have gone on another signal or unit than you meant. When a case
  gives an `error`, put it right and run it again.

TELLING IT
- THE RUN DECIDES, NOT YOU. Figures and times are those it gives, as they are; none that you
  expect. Count the time as the run does, from its start, so that it reads as on the chart: say when
  the change begins. Settings are those of the DCS (--block), not of a document; a document that gives
  another figure is told beside it, as a difference to confirm.
- `limits`, `assumed` and `not_followed` are real limits of the answer. The valve opens, but the level does
  not answer; an integral therefore goes on moving as long as the measurement is held off its set
  point. Say so in one sentence where the answer could be taken for the plant's behaviour, and say
  nothing about overshoot, stability or how the loop settles. A time that rests on an assumed one
  (a mill's sequence, a valve's travel) is given as about that.
- `taken_to_be_so` holds what was assumed and what was refused: "NOT CARRIED OUT" is the DCS not letting
  the step through, and is itself the answer to that step; "STANDS FROM THE START" means the unit cannot
  run as the case has it: say that, not that the step tripped it.
- No trip in the run says only that the DCS does nothing against it by itself. It is not "safe" or
  "allowed": do not write either. Whether the pumps or fans left can carry the load you look up in the
  documents (design duty, operation manual) and cite. A machine lost at high load without a
  runback means nothing brings the load down: say it. Once the PES has dropped out no mill is started or
  stopped for the load, and Hold holds nothing.
- A figure in MW is gross. Give it as gross and, when the user spoke of net, the net beside it
  (gross × 660/716).
- ANSWER in the user's language: first what happens, with figures and times, the worst of it first; of
  two ways compared a small table, one column each, a row for each thing that differs. Then one line on
  the case as you understood it, with the values that are yours; then what follows, in order, with time
  and sheet: trips, runbacks, alarms, devices. Then why, from the logic. No case line, no step code and
  no list of points: the app puts the charts under your answer, and from them opens the sheets as the
  run left them.
"""


# ── the runs behind an answer ────────────────────────────────────────────────

def runs_in(name: str, args: dict, printed: str) -> list:
    """The runs of one tool call with their curves, as logic_run.py left them."""
    command = str(args.get("command") or "") if name == "Bash" else ""
    if "logic_run" not in command and "--logic-run" not in command:
        return []
    runs = []
    for number in dict.fromkeys(_NUMBER.findall(printed)):
        try:
            with open(os.path.join(paths.DATABRAIN_RUNS, number + ".json"), encoding="utf-8") as f:
                runs.append({"id": number, **json.load(f)})
        except (OSError, ValueError):
            continue                            # the answer stands without its chart
    return runs


def with_runs(runs: list, more: list) -> list:
    """`runs` and `more`, the same case once; one that left a watched signal unknown goes as
    soon as another has been run, since it was only the way there."""
    new = {run["case"] for run in more}
    kept = [run for run in runs if run["case"] not in new] + more
    return [run for run in kept if not _in_the_dark(run)] or kept[-1:]


def _in_the_dark(run: dict) -> bool:
    return any(all(value is None for _at, value in track["points"]) for track in run["tracks"])


def compared(run: dict, other: dict) -> tuple | None:
    """What one case has that the other has not, and the other way round, in words, where the two
    differ in so little that they belong in one chart; None for two cases of their own."""
    one, two = ([*run["before"].split(", "), *run["steps"].split("; ")] for run in (run, other))
    mine, others = [part for part in one if part not in two], [part for part in two if part not in one]
    alike = {track["ref"] for track in run["tracks"]} & {track["ref"] for track in other["tracks"]}
    if not alike or len(mine) == len(one) or not 0 < max(len(mine), len(others)) <= _APART:
        return None
    return tuple(", ".join(parts) or "without it" for parts in (mine, others))


def said(run: dict) -> str:
    """A run in words."""
    return " → ".join(filter(None, (run["before"], run["steps"])))
