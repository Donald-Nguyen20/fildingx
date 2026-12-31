"""ui/claude_assistant/worker.py -- asks Claude, and hands on what comes back.

One AgentWorker serves the tab for as long as it is open, a question at a time. It goes
through ClaudeSDKClient rather than query() for two things query() cannot do. It can
stop: stop() asks the CLI to interrupt what it is doing, which ends the command it is
running and closes the session tidily, in about 2 s, so the next question can still carry
on from it. And it can be started before there is a question (standby.py).

What the app looks up for a question by itself (own_lookup.py) is looked up here, while
Claude comes up: the user sees it first, and it goes along under the question.

A question carries on from the one before in the Claude that still holds it, or by
resuming its Claude Code session (options.resume). When that session is no longer on
this PC -- Claude Code clears them after a month, and another machine never had it -- the
worker asks again without it, with `lost_prompt`, which holds the earlier turns as text.

The answer comes twice: letter by letter as it is written (text_delta), then each
piece whole (text_chunk). The whole piece is the one that counts. The letters are
there to be read meanwhile, and are wrong when Claude Code drops a broken-off
piece and asks for it again.
"""
from __future__ import annotations

import asyncio
import functools
from collections import deque
from dataclasses import dataclass, field, replace

import claude_agent_sdk
from PySide6.QtCore import QObject, Signal
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ProcessError
from claude_agent_sdk.types import (
    AssistantMessage, ResultMessage, StreamEvent, SystemMessage, ToolResultBlock,
    UserMessage,
)

from ui.claude_assistant.standby import Claude, Standby

# When the CLI dies before it answers, the SDK reports only "Command failed
# with exit code 1 ... Check stderr output for details" -- the reason itself
# went to the CLI's stderr, which nothing was reading. Keep its tail so the
# error line can show it.
_STDERR_SHOW = 8          # lines appended to the error message
_STDERR_LINE_MAX = 300    # chars per shown line

# ResultError is newer than SDK 0.2.99; with an older SDK nothing matches it.
_ResultError = getattr(claude_agent_sdk, "ResultError", ())

# What the CLI says on stderr when asked to resume a session it does not have.
_NO_SESSION = "No conversation found"

# How long the CLI is given to end a stopped question by itself; measured at
# 2.2 s with a command running. After that it is closed whatever it is doing.
_STOP_GRACE = 8.0

OUT_OF_TURNS = ("This question took more steps than one answer is allowed, and was cut "
                "off here. Send \"continue\" to go on from this point.")


class _AnswerFailed(Exception):
    """The CLI ended the answer with an error of its own; the text says which."""


def _error_text(exc: Exception, stderr_tail: deque[str]) -> str:
    """The error message, with the CLI's last stderr lines when it failed on its own.

    A ResultError already carries the CLI's own explanation, so only a bare
    ProcessError gets the tail -- in place of the SDK's placeholder line.
    """
    msg = str(exc)
    if not isinstance(exc, ProcessError) or isinstance(exc, _ResultError) or not stderr_tail:
        return msg
    head = msg.split("\nError output:", 1)[0]
    lines = [ln if len(ln) <= _STDERR_LINE_MAX else ln[:_STDERR_LINE_MAX] + "…"
             for ln in list(stderr_tail)[-_STDERR_SHOW:]]
    return head + "\nClaude CLI output:\n" + "\n".join(lines)


def _result_error(result: ResultMessage) -> str:
    """Why the CLI says the answer failed; "" when it did not."""
    if not result.is_error:
        return ""
    if result.subtype == "error_max_turns":
        return OUT_OF_TURNS
    # A failed API call comes back as a "success" whose result is the message.
    return ("; ".join(result.errors or []) or result.result
            or f"Claude Code ended the answer with {result.subtype}")


@dataclass
class _Question:
    """One question while it is worked on."""
    prompt: str
    options: ClaudeAgentOptions
    lost_prompt: str                        # the same, for when its session is gone
    fill: object                            # fill(text): a whole piece, made complete by the app
    look_up: object                         # look_up(): the own_lookup.Found of it, or None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    claude: Claude | None = None            # the one it was put to
    heard: bool = False                     # something has come back
    session: str = ""                       # the Claude Code session it runs in
    calls: dict = field(default_factory=dict)       # tool use id -> (tool, arguments)


class AgentWorker(QObject):
    looked_up  = Signal(str)   # what the app found by itself, as HTML, before all of the answer
    text_delta = Signal(str)   # a few letters more of the piece being written
    text_chunk = Signal(str)   # that piece, whole
    # A tool and its arguments: what the chat says is being looked up, and what
    # web research audits the answer's sources against.
    tool_call  = Signal(str, dict)
    tool_result = Signal(str, dict, str)   # the same call, once it has worked, and what it gave
    session    = Signal(str)   # the Claude Code session the question runs in
    # Exactly one of these ends every question.
    done       = Signal()
    error      = Signal(str)
    stopped    = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.standby = Standby()
        self._question: _Question | None = None

    def ask(self, prompt: str, options: ClaudeAgentOptions, lost_prompt: str = "", fill=None, look_up=None) -> None:
        """Put a question to Claude. fill(text) puts into a piece of the answer, once it is
        whole, what the agent left to the app (logic_fence.filled). look_up() is called on a
        thread of its own and gives what goes under the question."""
        self._question = _Question(prompt, options, lost_prompt or prompt, fill or str, look_up)
        self.standby.run(self._answer(self._question))

    def stop(self) -> None:
        """End the answer now; `stopped` follows."""
        if self._question is not None:
            self.standby.run(self._set(self._question.stop))

    # ── on the loop of the Claudes ──
    @staticmethod
    async def _set(event: asyncio.Event) -> None:
        event.set()

    async def _answer(self, question: _Question) -> None:
        """See a question through to one of done, error and stopped."""
        work = asyncio.create_task(self._work(question))
        stop = asyncio.create_task(question.stop.wait())
        await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        if not work.done():
            await question.claude.break_off(_STOP_GRACE)
            await asyncio.wait({work})
        elif work.exception() is None and not work.result():
            self.standby.keep(question.claude, question.session)
        # Whatever the CLI made of being interrupted is not an error to show.
        if question.stop.is_set():
            self.stopped.emit()
        elif work.exception() is not None:
            self.error.emit(str(work.exception()) or type(work.exception()).__name__)
        elif work.result():
            self.error.emit(work.result())
        else:
            self.done.emit()

    async def _work(self, question: _Question) -> str:
        """Ask, and hand on what comes back. Returns why there is no answer, or ""."""
        options = question.options
        claude = question.claude = self.standby.take(options)
        if question.look_up is not None:
            found = await asyncio.get_running_loop().run_in_executor(None, question.look_up)
            if question.stop.is_set():
                return "Stopped."
            question.prompt += found.block
            question.lost_prompt += found.block
            if found.card:
                self.looked_up.emit(found.card)
        prompt = question.prompt
        while True:
            question.claude = claude
            try:
                await claude.do(functools.partial(self._ask, question, prompt))
            except Exception as e:                # noqa: BLE001 -- shown in the chat
                if question.stop.is_set():
                    return "Stopped."
                if options.resume and any(_NO_SESSION in line for line in claude.stderr):
                    prompt, options = question.lost_prompt, replace(options, resume=None)
                elif question.heard or not claude.ahead:
                    return _error_text(e, claude.stderr)
                # One that had waited may have ended long before it was asked.
                claude = Claude(options)
            else:
                return ""

    async def _ask(self, question: _Question, prompt: str, client: ClaudeSDKClient) -> None:
        held: list[AssistantMessage] = []
        answered = False
        await client.query(prompt)
        async for message in client.receive_response():
            question.heard = True
            if isinstance(message, AssistantMessage):
                # A usage limit or a failed sign-in comes as an answer
                # and again as the result: shown once, as the error.
                if message.error:
                    held.append(message)
                else:
                    self._hand_on(question, message)
            elif isinstance(message, UserMessage):
                self._hand_back(question, message)
            elif isinstance(message, StreamEvent):
                delta = message.event.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    self.text_delta.emit(delta["text"])
            elif isinstance(message, SystemMessage) and message.subtype == "init":
                question.session = str(message.data.get("session_id") or "")
                self.session.emit(question.session)
            elif isinstance(message, ResultMessage):
                answered = True
                why = _result_error(message)
                if why:
                    raise _AnswerFailed(why)
                for late in held:
                    self._hand_on(question, late)
        if not answered:
            raise _AnswerFailed("Claude Code ended before it had answered.")

    def _hand_on(self, question: _Question, message: AssistantMessage) -> None:
        for block in message.content:
            if hasattr(block, "text") and block.text:
                self.text_chunk.emit(question.fill(block.text))
            elif hasattr(block, "name"):
                args = getattr(block, "input", None)
                args = args if isinstance(args, dict) else {}
                question.calls[getattr(block, "id", "")] = block.name, args
                self.tool_call.emit(block.name, args)

    def _hand_back(self, question: _Question, message: UserMessage) -> None:
        """What the calls gave; one that was refused or failed gave nothing."""
        for block in message.content if isinstance(message.content, list) else ():
            if isinstance(block, ToolResultBlock) and not block.is_error and block.tool_use_id in question.calls:
                parts = block.content if isinstance(block.content, list) else [{"text": block.content}]
                text = "\n".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
                self.tool_result.emit(*question.calls[block.tool_use_id], text)
