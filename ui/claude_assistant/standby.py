"""ui/claude_assistant/standby.py -- a Claude that waits for the question.

Starting Claude Code took 5 s of every answer, more than looking the logic up did. So one
is started while the question is still being typed, and the one that has answered stays
for the question after it.

At most one waits, and only a question that would start the same one takes it: the same
model, instructions, tools, files to read and session (agent.make_options). Any other
starts its own, as every question used to. So what is prepared decides how soon an answer
comes and never what is in it.

A waiting one holds about 320 MB: it is ended when nothing is asked for KEEP seconds, and
none is started while the computer is short of memory. Qt-free. All of them live on one
asyncio loop, in a thread of its own; what is marked so may be called from any thread.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
from collections import deque
from contextlib import suppress
from dataclasses import replace

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

from core.computer import free_memory
from ui.claude_assistant.sdk_win_patch import apply_no_console_patch

apply_no_console_patch()                    # no console window for the CLI
# The SDK asks the CLI for its version before every start, 1 s, only to log a warning.
os.environ.setdefault("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")

KEEP = 15 * 60                              # s
_ROOM = 1 << 30                             # bytes of memory left free, or none is started ahead
_STDERR_KEEP = 200                          # lines of what it writes to stderr
_CLOSING = 3.0                              # s it may take to end when the app closes


class Claude:
    """One started Claude Code. A task of its own connects it, asks it and ends it, one
    question at a time: the SDK wants all of that done by the same task."""

    def __init__(self, options: ClaudeAgentOptions, ahead: bool = False):
        self.options = options              # what it was started with, and the session it holds
        self.ahead = ahead                  # it has waited: whatever ended it may be old news
        self.stderr: deque[str] = deque(maxlen=_STDERR_KEEP)
        self._client: ClaudeSDKClient | None = None
        self._asked: asyncio.Queue = asyncio.Queue()
        self._life = asyncio.create_task(self._live())
        # What ended it is told by do(); with nobody asking, it is no error to report.
        self._life.add_done_callback(lambda life: life.cancelled() or life.exception())

    async def _live(self) -> None:
        async with ClaudeSDKClient(replace(self.options, stderr=self.stderr.append)) as client:
            self._client = client
            while (asked := await self._asked.get()) is not None:
                work, answer = asked
                try:
                    given = await work(client)
                except Exception as e:      # noqa: BLE001 -- the asker's to deal with
                    answer.set_exception(e)
                    return
                answer.set_result(given)

    async def do(self, work):
        """What work(client) gives, once this Claude is up. Raises what the work raised, or
        what kept it from being done; this Claude has ended then."""
        answer = asyncio.get_running_loop().create_future()
        self._asked.put_nowait((work, answer))
        await asyncio.wait({answer, self._life}, return_when=asyncio.FIRST_COMPLETED)
        if not answer.done():
            self._life.result()
            raise ConnectionError("Claude Code has ended")
        return answer.result()

    async def end(self) -> None:
        """End it after what it is doing. It has written its session down when this returns."""
        self._asked.put_nowait(None)
        await asyncio.wait({self._life})

    async def break_off(self, grace: float) -> None:
        """End it in the middle of what it is doing: tidily, so that its session can be gone
        on with, or after `grace` seconds whatever it is doing."""
        if self._client is not None:                # it is up
            with suppress(Exception):
                await asyncio.wait_for(self._client.interrupt(), grace)
            self._asked.put_nowait(None)
            await asyncio.wait({self._life}, timeout=grace)
        self._life.cancel()
        await asyncio.wait({self._life})


class Standby:
    """Keeps the Claude that waits, and the loop they all live on."""

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiting: Claude | None = None
        self._over: asyncio.TimerHandle | None = None       # when it has waited long enough
        self._ending: set[asyncio.Task] = set()             # held, or the loop forgets them

    # ── from any thread ──
    def run(self, work):
        """Start a coroutine on the loop."""
        if self._loop is None:
            self._loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
            threading.Thread(target=self._loop.run_forever, name="claude", daemon=True).start()
        return asyncio.run_coroutine_threadsafe(work, self._loop)

    def get_ready(self, options: ClaudeAgentOptions) -> None:
        """Have one waiting for a question with these options."""
        self.run(self._get_ready(options))

    def dismiss(self) -> None:
        """Have none waiting: what it was started with counts no more."""
        self.run(self._dismiss())

    def close(self) -> None:
        """The app closes: end the one waiting, so that its session is written down."""
        if self._loop is not None:
            with suppress(Exception):
                self.run(self._dismiss()).result(_CLOSING)

    # ── on the loop ──
    def take(self, options: ClaudeAgentOptions) -> Claude:
        """The one waiting if it is what these options start, else one started now."""
        waiting, self._waiting = self._waiting, None
        if waiting is not None and waiting.options == options:
            return waiting
        self._end(waiting)
        return Claude(options)

    def keep(self, claude: Claude, session: str) -> None:
        """The one that has just answered waits for the next question of its session."""
        claude.options, claude.ahead = replace(claude.options, resume=session or None), True
        self._wait(claude)

    async def _get_ready(self, options: ClaudeAgentOptions) -> None:
        # One that could not be started is left as well: the question will say why.
        if self._waiting is None or self._waiting.options != options:
            self._end(self._let_go())
            if free_memory() > _ROOM:
                self._wait(Claude(options, ahead=True))

    def _wait(self, claude: Claude) -> None:
        self._end(self._waiting)
        self._waiting = claude
        if self._over is not None:
            self._over.cancel()
        self._over = asyncio.get_running_loop().call_later(KEEP, lambda: self._end(self._let_go()))

    def _let_go(self) -> Claude | None:
        waiting, self._waiting = self._waiting, None
        return waiting

    def _end(self, claude: Claude | None) -> None:
        if claude is not None:
            ending = asyncio.create_task(claude.end())
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    async def _dismiss(self) -> None:
        self._end(self._let_go())
        if self._ending:
            await asyncio.wait(self._ending)
