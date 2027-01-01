"""ui/claude_assistant/conversation.py -- what the next question can lean on.

Every question used to start an agent that knew nothing of the last: "tiếp tục
nào" was answered that there was no earlier context, and two of the first five
questions ever asked here were follow-ups. A question now resumes the Claude
Code session of the one before it (worker.py), so the agent still has what it
read, not only what it answered.

There are two conversations, and they stay apart. The one about the plant's
documents runs through every mode that reads the DB. Web Ask has its own: the
document answers are never handed to it, because what it is given it may type
into a search engine. The other way is harmless and useful, so web answers given
since the last document question are handed on with the next, as text.

The conversation is what is on screen: clearing the chat ends it, and one
opened from the list at the left (history.py) is gone on with by the next
question, which is kept in it.

Qt-free.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ui.claude_assistant import citations

# Text handed over in place of a session: enough of the last few turns to follow
# up on them, not the whole afternoon.
_TURNS = 4
_TURN_MAX = 8_000

_JSON_BLOCK = re.compile(r"```json\s*\n.*?```", re.S | re.I)

_EARLIER = "EARLIER IN THIS CONVERSATION"
_FROM_WEB = "ALSO ANSWERED IN THIS CONVERSATION, FROM THE WEB (not from the plant's documents)"
_NOW = "--- The question now:\n"


def _clip(answer: str) -> str:
    text = citations.plain(_JSON_BLOCK.sub("", answer or "")).strip()
    if not text:                                # nothing but the block: it is the answer
        text = (answer or "").strip()
    return text if len(text) <= _TURN_MAX else text[:_TURN_MAX] + "\n[… cut]"


def _as_text(turns: list[tuple[str, str]], title: str) -> str:
    if not turns:
        return ""
    out = [title]
    for question, answer in turns[-_TURNS:]:
        out.append(f"--- The user asked:\n{question.strip()}\n--- The answer was:\n{_clip(answer)}")
    return "\n".join(out) + "\n\n"


@dataclass
class Conversation:
    session: str = ""             # the Claude Code session holding it, "" for none
    # Every turn as text: what is handed over when the session is gone, and all
    # there is of a saved answer from before sessions were kept.
    turns: list[tuple[str, str]] = field(default_factory=list)
    unseen: list[tuple[str, str]] = field(default_factory=list)   # web answers since
    files: set[str] = field(default_factory=set)                  # attachments given in it

    def __bool__(self) -> bool:
        return bool(self.session or self.turns)

    def lead(self, resumed: bool) -> str:
        """What goes in front of the question: the earlier turns when there is no
        session to hold them, and the web answers it has not seen."""
        text = (("" if resumed else _as_text(self.turns, _EARLIER))
                + _as_text(self.unseen, _FROM_WEB))
        return text + _NOW if text else ""

    def began(self, session: str) -> None:
        """A question reached Claude: its session now holds what was handed over."""
        if session:
            self.session = session
            self.unseen.clear()

    def add(self, question: str, answer: str) -> None:
        self.turns.append((question, answer))
        del self.turns[:-_TURNS]
