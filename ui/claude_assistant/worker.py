"""ui/claude_assistant/worker.py — QThread chạy claude_agent_sdk.

One worker is one question. It goes through ClaudeSDKClient rather than query()
for the one thing query() cannot do: stop. stop() asks the CLI to interrupt what
it is doing, which ends the command it is running and closes the session tidily,
in about 2 s, so the next question can still carry on from it.

A question carries on from the one before by resuming its Claude Code session
(options.resume). When that session is no longer on this PC -- Claude Code
clears them after a month, and another machine never had it -- the worker asks
again without it, with `lost_prompt`, which holds the earlier turns as text.

The answer comes twice: letter by letter as it is written (text_delta), then each
piece whole (text_chunk). The whole piece is the one that counts. The letters are
there to be read meanwhile, and are wrong when Claude Code drops a broken-off
piece and asks for it again.
"""
from __future__ import annotations

import asyncio
import dataclasses
import sys
from collections import deque
from contextlib import suppress

import claude_agent_sdk
from PySide6.QtCore import QThread, Signal
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ProcessError
from claude_agent_sdk.types import (
    AssistantMessage, ResultMessage, StreamEvent, SystemMessage, ToolResultBlock,
    UserMessage,
)

from ui.claude_assistant.sdk_win_patch import apply_no_console_patch

# Ẩn cửa sổ console của Claude CLI trên Windows
apply_no_console_patch()

# When the CLI dies before it answers, the SDK reports only "Command failed
# with exit code 1 ... Check stderr output for details" -- the reason itself
# went to the CLI's stderr, which nothing was reading. Keep its tail so the
# error line can show it.
_STDERR_KEEP = 200        # lines held while the CLI runs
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

# Workers still running, held here: a retry replaces the widget's own reference
# while the finished worker's thread is still winding down, and a QThread
# destroyed while it runs takes the program with it.
_RUNNING: set[AgentWorker] = set()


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


class AgentWorker(QThread):
    text_delta = Signal(str)   # a few letters more of the piece being written
    text_chunk = Signal(str)   # that piece, whole
    # A tool and its arguments: what the chat says is being looked up, and what
    # web research audits the answer's sources against.
    tool_call  = Signal(str, dict)
    tool_result = Signal(str, dict, str)   # the same call, once it has worked, and what it gave
    session    = Signal(str)   # the Claude Code session this question runs in
    # Exactly one of these ends every question.
    done       = Signal()
    error      = Signal(str)
    stopped    = Signal()

    def __init__(self, prompt: str, options: ClaudeAgentOptions, lost_prompt: str = "", fill=None):
        """fill(text) puts into a piece of the answer, once it is whole, what the agent left
        to the app (logic_fence.filled)."""
        super().__init__()
        self._fill = fill or str
        self._prompt = prompt
        self._options = options
        self._lost_prompt = lost_prompt or prompt
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._stopping = False
        self._client: ClaudeSDKClient | None = None
        self._calls: dict[str, tuple] = {}          # tool use id -> (tool, arguments)

    def launch(self) -> None:
        """start(), kept alive until the thread ends."""
        _RUNNING.add(self)
        self.finished.connect(lambda: _RUNNING.discard(self))
        self.start()

    def stop(self) -> None:
        """End the answer now. Called from the UI thread; `stopped` follows."""
        self._stopping = True
        loop, event = self._loop, self._stop
        if loop is not None and event is not None:
            with suppress(RuntimeError):          # the loop has just closed
                loop.call_soon_threadsafe(event.set)

    def run(self):
        try:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())
            asyncio.run(self._run_async())
        except Exception as e:
            self.error.emit(str(e))

    async def _run_async(self):
        self._stop = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        if self._stopping:                        # stopped before the loop was up
            self._stop.set()
        work = asyncio.create_task(self._work())
        stop = asyncio.create_task(self._stop.wait())
        await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
        if self._stop.is_set() and not work.done():
            if self._client is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self._client.interrupt(), _STOP_GRACE)
                await asyncio.wait({work}, timeout=_STOP_GRACE)
            if not work.done():
                work.cancel()
        stop.cancel()
        failed = ""
        try:
            failed = await work
        except asyncio.CancelledError:
            pass
        # Whatever the CLI made of being interrupted is not an error to show.
        if self._stopping:
            self.stopped.emit()
        elif failed:
            self.error.emit(failed)
        else:
            self.done.emit()

    async def _work(self) -> str:
        """Ask, and hand on what comes back. Returns why it failed, or ""."""
        tail: deque[str] = deque(maxlen=_STDERR_KEEP)
        options = self._options
        if options.stderr is None:
            # A copy, so the caller's options are left as they were given.
            options = dataclasses.replace(options, stderr=tail.append)
        try:
            await self._ask(self._prompt, options)
        except Exception as e:                    # noqa: BLE001 -- shown in the chat
            lost = options.resume and any(_NO_SESSION in line for line in tail)
            if not lost or self._stopping:
                return _error_text(e, tail)
            tail.clear()
            try:
                await self._ask(self._lost_prompt, dataclasses.replace(options, resume=None))
            except Exception as again:            # noqa: BLE001
                return _error_text(again, tail)
        return ""

    async def _ask(self, prompt: str, options: ClaudeAgentOptions) -> None:
        async with ClaudeSDKClient(options) as client:
            self._client = client
            held: list[AssistantMessage] = []
            try:
                await client.query(prompt)
                async for message in client.receive_response():
                    if isinstance(message, AssistantMessage):
                        # A usage limit or a failed sign-in comes as an answer
                        # and again as the result: shown once, as the error.
                        if message.error:
                            held.append(message)
                        else:
                            self._hand_on(message)
                    elif isinstance(message, UserMessage):
                        self._hand_back(message)
                    elif isinstance(message, StreamEvent):
                        delta = message.event.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            self.text_delta.emit(delta["text"])
                    elif isinstance(message, SystemMessage) and message.subtype == "init":
                        self.session.emit(str(message.data.get("session_id") or ""))
                    elif isinstance(message, ResultMessage):
                        why = _result_error(message)
                        if why:
                            raise _AnswerFailed(why)
                        for late in held:
                            self._hand_on(late)
            finally:
                self._client = None

    def _hand_on(self, message: AssistantMessage) -> None:
        for block in message.content:
            if hasattr(block, "text") and block.text:
                self.text_chunk.emit(self._fill(block.text))
            elif hasattr(block, "name"):
                args = getattr(block, "input", None)
                args = args if isinstance(args, dict) else {}
                self._calls[getattr(block, "id", "")] = block.name, args
                self.tool_call.emit(block.name, args)

    def _hand_back(self, message: UserMessage) -> None:
        """What the calls gave; one that was refused or failed gave nothing."""
        for block in message.content if isinstance(message.content, list) else ():
            if isinstance(block, ToolResultBlock) and not block.is_error and block.tool_use_id in self._calls:
                parts = block.content if isinstance(block.content, list) else [{"text": block.content}]
                text = "\n".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
                self.tool_result.emit(*self._calls[block.tool_use_id], text)
