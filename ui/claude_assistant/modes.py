"""ui/claude_assistant/modes.py -- the ways of asking Data Brain, in the order they stand over the input line.

Each has a picture and a colour of its own, by which the list of old questions tells what kind
of answer a row holds.
"""
from __future__ import annotations

from typing import NamedTuple


class Mode(NamedTuple):
    label: str
    picture: str            # in ui/icons.py
    tint: str
    key: str                # the kind of turn it makes, as the history keeps it
    before: str             # words it puts in front of the question
    what: str               # what it is for
    hint: str               # in the empty input line; none for one that starts from a dialog


ASK = Mode("Ask", "message-circle", "#1e6fd0", "chat", "",
           "Ask the plant's documents and its control logic anything. The next question may follow up on "
           "the last answer.", "Type a question, or drop a file here")
FIND_DOCS = Mode("Find Docs", "search", "#0d8a86", "chat", "Find in document DB about: ",
                 "List the documents about a subject.", "Find documents about…")
MAKE_REPORT = Mode("Make Report", "clipboard-list", "#a05a1d", "chat", "Create operation report about: ",
                   "An operation report on a subject, written in the chat.", "What the report is about…")
DIAGNOSE = Mode("Diagnose", "stethoscope", "#c2453a", "diagnose", "",
                "From a symptom to its likely causes, each with its evidence.", "Describe the symptom of the fault…")
QUICK_CARD = Mode("Quick Card", "id-card", "#6d52cf", "quickcard", "",
                  "One page to carry to the machine, as a Word file: ratings, set points, faults.",
                  "Name of the equipment…")
WORK_PACK = Mode("Work Pack", "wrench", "#566a80", "workpackage", "",
                 "What a job needs, as a Word file: procedures, drawings, set points, parts.",
                 "Describe the job…  e.g. Replace IDF-A bearing")
CREATE_FILE = Mode("Create File", "file-plus", "#2d8c47", "form", "",
                   "Fill in a form of your own from the documents.", "")
TREND_DATA = Mode("Trend Data", "trending-up", "#c58208", "trend", "",
                  "Draw exported trends with their alarm and trip levels, and have them analysed.", "")
# An Ask as well: the steps are said in the user's own words, and the agent tries them on
# the DCS logic (proposal_ask.py).
CHECK_PROPOSAL = Mode("Check Proposal", "list-checks", "#bb3f7c", "chat", "Check this proposal against the DCS logic: ",
                      "Say in your own words what you want to do. It is tried on the DCS logic: what trips, runs back "
                      "or is refused (feedwater pumps, mills, Hold, load changes).",
                      "Describe the proposal…  e.g. run all three feed pumps at 600 MW")
# The one that does not read this plant's documents at all: it answers from the live web and
# has to show where each sentence came from. Last, apart from those that read the DB.
WEB_ASK = Mode("Web Ask", "globe", "#2f86a8", "web", "",
               "Answers from the internet, not from the document DB, each with its source.", "Ask the internet…")

MODES = (ASK, FIND_DOCS, MAKE_REPORT, DIAGNOSE, QUICK_CARD, WORK_PACK, CREATE_FILE, TREND_DATA, CHECK_PROPOSAL, WEB_ASK)


def of(key: str) -> Mode:
    """The mode of a kind of turn. A KV-OP report is made from a diagnosis, under Diagnose."""
    return next((mode for mode in MODES if mode.key == key), DIAGNOSE if key == "report" else ASK)


def said(key: str, question: str) -> tuple:
    """(mode, the user's own words) of a question: those a mode puts in front of it say which it was."""
    for mode in MODES:
        if mode.before and question.startswith(mode.before.strip()):
            return mode, question[len(mode.before.strip()):].strip() or question
    return of(key), question
