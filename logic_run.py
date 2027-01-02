"""logic_run.py -- runs something supposed about the plant on the whole DCS logic, in time, as JSON.

Companion to logic_query.py, whose `whatif` says what follows from a fact: this one moves any
signal, device or the unit's load, and gives what the PIDs, the integrals, the timers and the
trips make of it second by second (core/bench_case.py on the bench of core/sheet_sim.py). Data
Brain writes the case from what the user said in their own words; the figures are the logic's.

Usage:
    python logic_run.py "<dcs folder>" "<case>" ["<case>" ...]
    python logic_run.py "<dcs folder>" --block "<signal; another>"

    case     "LP HTR 4 LVL = 0; at 10 LP HTR 4 LVL = 50 over 20; watch LP HTR 4 LCV POSN CMD; run 120",
             or "load = 660 net; hold = off; at 0 u.target = 264 net; watch MWD", as
             core/bench_case.py reads it
    --block  what makes a signal: its settings as the DCS has them, each with its number for
             "set <signal> <no> = <figure>", and the signals on its pins

Several cases are worked out side by side: this program starts others like it, each for one
case, as far as the computer has processors and memory for them.

Prints one JSON object. A case that cannot be run has an "error" of its own; failures of the
whole are {"error": ...} with a non-zero exit. The DCS databases are only read. The curves of
each run, whole, are left in paths.DATABRAIN_RUNS for the app to draw.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import paths                            # noqa: E402 -- beside this file, as core is
from core.computer import free_memory   # noqa: E402

_CASES = 6                              # in one call
_ROOM = 900 << 20                       # bytes of free memory asked for each program that works on them
_LONGEST = 280                          # s a case may take in a program of its own
_QUIETLY = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_OF_THE_UNIT = ("assumed", "not_followed")     # said once for all the cases
_BLOCKS = 6
_SAMPLES = 16                           # values of a curve told in the JSON
_TURNS = 12                             # changes of an on-off signal told
_LIMITS = (
    "What a valve or a pump does to a level, a flow, a pressure or a temperature is not followed, so a loop is not "
    "closed. A measurement moves when a step moves it and not otherwise; with the unit in service the load follows too, "
    "and a loop nobody moves by hand is taken to hold what it regulates",
    "An on-off input nothing states is taken as 0, and every control station as in automatic",
)


def _at(track) -> dict:
    return {"signal": track.name, "sheet": track.sheet, "ref": track.ref}


def _values(points: tuple) -> str:
    """A curve in some points: evenly spaced over the time it moves in."""
    moving = [b for a, b in zip(points, points[1:]) if a[1] != b[1]]
    if not moving:
        return ""
    began = max(p[0] for p in points if p[0] <= moving[0][0] and p[1] == points[0][1])
    ended = moving[-1][0]
    step, told, due = (ended - began) / (_SAMPLES - 1), [], began
    for (at, value), (following, _value) in zip(points, [*points[1:], (math.inf, None)]):
        if began <= at <= ended and at < following and (at >= due - 1e-6 or at == ended):
            told.append("%.4g s: %s" % (at, _figure(value)))
            due = max(due + step, at)
    return ", ".join(told)


def _figure(value) -> str:
    return "not known" if value is None else "%.5g" % value


def _track(track) -> dict:
    """A signal as it went, short enough to be read."""
    out, points = _at(track), track.points
    if track.unit:
        out["unit"] = track.unit
    if track.on_off:
        turns = ["%d at %.4g s" % (value, at) if value is not None else "not known at %.4g s" % at
                 for (_at, before), (at, value) in zip(points, points[1:]) if value != before]
        out["went"] = " -> ".join([_figure(points[0][1]), *turns[:_TURNS]]) if turns else "stays " + _figure(points[0][1])
        return out
    known = [p for p in points if p[1] is not None]
    if not known:
        return {**out, "went": "not known throughout: see not_stated"}
    out.update({"from": _figure(points[0][1]), "to": _figure(points[-1][1])})
    low, high = min(known, key=lambda p: p[1]), max(known, key=lambda p: p[1])
    if low[1] != high[1]:
        out["lowest"], out["highest"] = ("%s at %.4g s" % (_figure(p[1]), p[0]) for p in (low, high))
        out["values"] = _values(points)
    if track.note:
        out["is"] = track.note
    return out


def _case(folder: str, text: str, ask) -> dict:
    from core import bench_case as bc
    try:
        played = bc.play(folder, bc.parse(text), ask)
    except bc.CaseError as exc:
        return {"case": text, "error": _told(exc)}
    before, steps = bc.said(played.case)
    out = {"case": bc.write(played.case), "before": before, "steps": steps, "run": _kept(played, before, steps),
           "names_read_as": list(played.taken), "signals": [_track(track) for track in played.tracks]}
    if played.moved:
        out["other_figures_that_moved"] = [
            "%s  [%s]  %s -> %s  ref %s" % (t.name, t.sheet, _figure(t.points[0][1]), _figure(t.points[-1][1]), t.ref)
            for t in played.moved]
    out["events"] = ["%.4g s  %s  [%s]" % (round(e.at, 3), e.text, e.sheet) for e in played.events]
    if played.events_left:
        out["events_left_out"] = played.events_left
    if played.needs:
        out["not_stated"] = [{"signal": name, "unit": unit, "sheet": sheet, "ref": ref}
                             for name, unit, sheet, ref in played.needs]
    out["taken_to_be_so"] = list(played.notes)
    out.update({name: list(said) for name, said in zip(_OF_THE_UNIT, (played.assumed, played.limits)) if said})
    return out


def _apart(folder: str, text: str):
    """The case worked out in a program of its own; None when that went wrong."""
    try:
        done = subprocess.run(paths.helper_args("--logic-run", folder, text), capture_output=True,
                              stdin=subprocess.DEVNULL, creationflags=_QUIETLY, timeout=_LONGEST)
        said = json.loads(done.stdout.decode("utf-8"))
        return {**said["cases"][0], **{name: said[name] for name in _OF_THE_UNIT if name in said}}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


def _all(folder: str, texts: list, ask) -> list:
    """The answers in the order of the cases: the first is worked out here, as many of the
    others as there is room for elsewhere."""
    from core import logic_net
    room = min(len(texts), (os.cpu_count() or 1) // 2, free_memory() // _ROOM) - 1
    if room < 1:
        return [_case(folder, text, ask) for text in texts]
    if not logic_net.stored(folder):
        logic_net.open_net(folder)      # made here once, and not by each of them
    with ThreadPoolExecutor(room) as pool:
        others = [pool.submit(_apart, folder, text) for text in texts[1:]]
        cases = [_case(folder, texts[0], ask), *(other.result() for other in others)]
    return [case or _case(folder, text, ask) for case, text in zip(cases, texts)]


def _shared(cases: list) -> dict:
    """What the cases with the unit in service assume and leave out, said once for them all."""
    out = {}
    for name in _OF_THE_UNIT:
        said = list(dict.fromkeys(line for case in cases for line in case.pop(name, ())))
        if said:
            out[name] = said
    return out


def _told(exc: Exception):
    """What went wrong; the lookup says it as JSON where it has names to offer."""
    try:
        return json.loads(str(exc))
    except ValueError:
        return str(exc)


def _kept(played, before: str, steps: str) -> str:
    """Leave the run with its whole curves where the app finds it; its number."""
    from core import bench_case as bc
    number = uuid.uuid4().hex[:12]
    os.makedirs(paths.DATABRAIN_RUNS, exist_ok=True)
    with open(os.path.join(paths.DATABRAIN_RUNS, number + ".json"), "w", encoding="utf-8") as f:
        json.dump({"case": bc.write(played.case), "before": before, "steps": steps, "until": played.until,
                   "tracks": [track._asdict() for track in played.tracks], "still": played.still,
                   "moved": [track._asdict() for track in played.moved],
                   "events": [event._asdict() for event in played.events], "events_left": played.events_left}, f)
    return number


def _block(made) -> dict:
    """What makes one signal."""
    out = _at(made)
    if made.about is None:
        return {**out, "made_by": "nothing in the logic: it comes from the plant or the operator"}

    def wire(one) -> str:
        return "%d %s: %s%s%s  [%s]  ref %s" % (
            one.pin, one.called, "NOT " if one.inverted else "", one.name or "(no name)",
            "" if one.value is None else " = %s" % _figure(one.value), one.sheet, one.ref)

    about = made.about
    return {**out, "made_by": "%s %s" % (about.code, about.name), "does": about.said,
            "settings": ["%s %s = %s" % (s.number, s.name, s.value) for s in about.settings if s.value],
            "ins": [wire(one) for one in made.ins], "outs": [wire(one) for one in made.outs]}


def run(folder: str, texts: list) -> dict:
    import logic_query
    ask = logic_query._ask(folder)
    if texts[0] != "--block":
        cases = _all(folder, texts, ask)
        return {"cases": cases, **_shared(cases), "limits": list(_LIMITS)}
    from core import bench_case as bc
    out = []
    for name in filter(None, (part.strip() for part in " ; ".join(texts[1:]).split(";")[:_BLOCKS])):
        try:
            out += [_block(made) for made in bc.made_by(folder, name, ask)]
        except bc.CaseError as exc:
            out.append({"signal": name, "error": _told(exc)})
    return {"blocks": out}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    block = len(args) > 1 and args[1] == "--block"
    if len(args) < 2 + block or len(args) > _CASES + 1 and not block:
        print(json.dumps({"error": 'usage: logic_run.py "<dcs folder>" "<case>" ["<case>" ...], at most %d cases, '
                                   'or logic_run.py "<dcs folder>" --block "<signal; another>"' % _CASES}))
        sys.exit(1)
    try:
        out = run(args[0], args[1:])
    except Exception as exc:                            # noqa: BLE001 -- one JSON object, always
        print(json.dumps({"error": str(exc) or type(exc).__name__}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
