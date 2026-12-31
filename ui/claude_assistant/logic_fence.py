"""ui/claude_assistant/logic_fence.py -- the logic drawings of an answer, put in by the app.

The agent used to run `logic_query.py tree` for the drawing under its answer and to copy the
outline out letter by letter: a step more, some ten seconds of writing, and a line it tidied
on the way turned the drawing back into text. Now it names what is to be drawn,

    ```logic
    CEP A: stops
    ```

and the outline is put there by filled(), read from the DCS databases at that moment. That is
done before a piece of the answer is shown or kept, so the history, the exports and the next
question hold the outline itself, as they always did. Its first line ends with the signal's
address ("  #11 TSQ A.db|738|04"), by which the chat shows the sheet that makes the signal in
its place (sheet_pictures.py). Qt-free.
"""
from __future__ import annotations

import json
import re

from ui.claude_assistant import logic_diagram

_FENCE = re.compile(r"^[ \t]*```[ \t]*logic[ \t]*\n(.*?)\n[ \t]*```[ \t]*$", re.M | re.S | re.I)
_INPUTS = re.compile(r"[\s,;(]+inputs?\s*[=:]\s*(\d+)\)?$", re.I)
_MOST = 4                            # drawings in one piece of an answer
_WIDTH = 12                          # inputs of a drawing, when the fence does not say


def filled(text: str, folder: str) -> str:
    """A piece of an answer with every ```logic fence turned into the outline it asks for."""
    if not folder or "```" not in text:
        return text
    drawn: list = []
    return _FENCE.sub(lambda fence: _outlines(fence.group(1), folder, drawn), text)


def _outlines(asked: str, folder: str, drawn: list) -> str:
    if logic_diagram.parse(asked):           # an outline after all, copied out as it was printed
        return "```\n%s\n```" % asked
    parts = []
    for line in filter(None, map(str.strip, asked.splitlines())):
        inputs = _INPUTS.search(line)
        name = line[:inputs.start()] if inputs else line
        try:
            for outline, off, ref in _read(folder, name.strip("\"'` "), int(inputs.group(1)) if inputs else _WIDTH):
                if outline in drawn or len(drawn) >= _MOST:
                    continue
                drawn.append(outline)
                head, sep, rest = outline.partition("\n")
                parts.append("```\n%s%s%s\n```" % (head + ("  #%s" % ref if ref else ""), sep, rest))
                if off:
                    parts.append("*Switched off in the DCS file: %s*" % "; ".join(off))
        except Exception as e:               # noqa: BLE001 -- the answer stands without its drawing
            parts.append("*No drawing of “%s”: %s*" % (name, _why(e)))
    return "\n\n".join(parts)


def _read(folder: str, name: str, inputs: int):
    """[(outline, what it leaves out, its signal's address)] of a signal, or of each signal that
    gives a device the command named: a fan has one to stop it from the DCS and one from outside."""
    import logic_image
    outline, off, facts = logic_image.signal_outline(folder, name, inputs)
    yield outline, off, facts.get("ref") or ""
    if ":" in name:
        for other in facts.get("also_at") or ():
            outline, off, more = logic_image.signal_outline(folder, other["ref"], inputs)
            yield outline, off, more.get("ref") or other["ref"]


def _why(e: Exception) -> str:
    """The reason in a refusal, which may be JSON with the names that are near."""
    try:
        return json.loads(str(e))["error"]
    except (ValueError, KeyError, TypeError):
        return str(e)
