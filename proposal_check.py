"""proposal_check.py -- tries an operating proposal for the feedwater pumps and the mills on the DCS logic, as JSON.

Companion to logic_query.py. That one says what makes a signal; this one runs the
logic of every controller together, in time, and says what the DCS does when the
steps of a proposal are carried out (core/logic_sim.py). Data Brain writes the case
from what the user said in their own words; the verdict is the logic's, not the
model's.

Usage:
    python proposal_check.py "<dcs folder>" "<case>" ["<case>" ...]

    case  the plant before it, then the steps, as core/proposal_case.py reads them:
          "running A,B,M; load 600; 0 a.trip; 300 b.trip"
          "mills A,B,D,E; load 510; hold on; 0 u.target 400"

Prints one JSON object: for each case how it was understood, the verdict, the
findings, what happens second by second, and what follows when a pump still
running after it is lost too. A case that cannot be tried has an "error" of its
own; failures of the whole are {"error": ...} with a non-zero exit. The DCS
databases are only read; the first run on a folder takes a minute or so and
leaves its network in paths.DATA_DIR.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_CASES = 8                              # in one call
_LINES = 60                             # of one timeline
_CAUSES = 3                             # signals named behind a line; a finding names all
_LISTED = 6                             # alarms or commands named in one line
_QUIET = ("alarm", "command")           # lines left out first when there are too many


def _where(net, signal: int) -> dict:
    """The sheet that makes the signal, and its ref for logic_query."""
    return {"sheet": net.sheet_label(signal), "ref": net.ref(signal)} if signal >= 0 else {}


def _finding(net, item) -> dict:
    out = {"kind": item.kind, "text": item.text}
    if item.kind in ("effect", "auto", "blocked"):
        out["at_s"] = round(item.at, 1)
    if item.detail:
        out["because" if item.kind in ("effect", "auto") else "detail"] = list(item.detail)
    return {**out, **_where(net, item.signal)}


def _line(net, line) -> str:
    """One row of the timeline: "124.3 s  M-BFP counts as running  [TSQ_B TM944] <- cause",
    with the load after the time where it is followed."""
    act = "** " if line.kind in ("trip", "runback") else ""
    text = f"{round(line.at, 1):g} s  {line.reads + '  ' if line.reads else ''}{act}{line.text}"
    if line.assumed:
        text += " (assumed time)"
    if line.signal >= 0:
        text += f"  [{net.sheet_label(line.signal)}]"
    if line.listed:
        more = f"; and {len(line.detail) - _LISTED} more" if len(line.detail) > _LISTED else ""
        return text + ": " + "; ".join(line.detail[:_LISTED]) + more
    return text + "".join(f" <- {item}" for item in line.detail[:_CAUSES])


def _timeline(net, lines: list) -> dict:
    shown = lines if len(lines) <= _LINES else [x for x in lines if x.kind not in _QUIET]
    out = {"timeline": [_line(net, x) for x in shown[:_LINES]]}
    left = len(lines) - min(len(shown), _LINES)
    return {**out, "timeline_left_out": f"{left} lines, alarms and commands first"} if left else out


def _case(checker, text: str) -> dict:
    """What the logic does with one case."""
    from core import feed_pumps, proposal, proposal_case as pc
    try:
        case = pc.parse(text)
        result = checker.check(case)
        losses = checker.losses(case, result)
    except (pc.CaseError, feed_pumps.ModelError) as exc:
        return {"case": text, "error": str(exc)}
    net = checker.net
    out = {"case": pc.write(case), "before": pc.start_text(case.state),
           "steps": [f"{line.at:g} s  {line.text}" for line in result.lines if line.kind == proposal.STEP]}
    if case.unsaid:
        out["not_given_so_assumed"] = pc.unsaid_text(case)
    out.update(verdict=f"{result.verdict}: {proposal.HEADLINE[result.verdict]}",
               findings=[_finding(net, f) for f in result.findings], **_timeline(net, result.lines))
    if losses:
        out["then_lost"] = [{"lost": x.lost, "then": x.said()} for x in losses]
    out["assumed"] = list(result.model.assumed)
    out["not_looked_at"] = list(result.model.limits)
    return out


def _shared(cases: list) -> dict:
    """What every case assumes and leaves out, said once; a case keeps what is its own."""
    out, tried = {}, [case for case in cases if "error" not in case]
    for name in ("assumed", "not_looked_at"):
        common = [x for x in (tried[0][name] if tried else ()) if all(x in case[name] for case in tried)]
        if common:
            out[name] = common
        for case in tried:
            own = [x for x in case.pop(name) if x not in common]
            if own:
                case[name] = own
    return out


def check(folder: str, texts: list) -> dict:
    from core import proposal_case as pc
    checker = pc.checker(folder)
    cases = [_case(checker, text) for text in texts]
    shared = _shared(cases)
    return {"dcs_folder": folder, "cases": cases, **shared}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if not 2 <= len(args) <= _CASES + 1:
        print(json.dumps({"error": f'usage: proposal_check.py "<dcs folder>" "<case>" ["<case>" ...], '
                                   f"at most {_CASES} cases"}))
        sys.exit(1)
    try:
        out = check(args[0], args[1:])
    except Exception as exc:                            # noqa: BLE001 -- one JSON object, always
        print(json.dumps({"error": str(exc) or type(exc).__name__}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
