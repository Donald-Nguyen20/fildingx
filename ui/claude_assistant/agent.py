"""ui/claude_assistant/agent.py — ClaudeAgentOptions for claude_agent_sdk.

Two settings decide what the agent can do, and they are easy to confuse:
`tools` is what it can call at all, `allowed_tools` only what it may call
without being asked. Every mode here runs with bypassPermissions, under which
nothing is ever asked -- so a list in allowed_tools alone restricted nothing,
and every mode used to carry every built-in tool, Write and Edit included. The
mode's list now goes into both.

Neither list touches the tools of the account's connectors. Claude Code brings in
every one the user has on claude.ai -- Google Docs, Sheets, BigQuery, a search
engine -- and here they could write, or carry plant data out, with nobody asked.
strict_mcp_config leaves them out, and ToolsGate refuses whatever is not on the
mode's list, wherever it came from.

Two sets of options are equal when they start the same Claude: standby.py goes by it.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

from ui.claude_assistant import shell_gate
from ui.claude_assistant.cli_locator import find_claude_cli

_READ_DENIED = (
    "Read is limited here to the files attached to the question and the page "
    "pictures page_image prints. Take document text from the DB query instead.")

_BASH_DENIED = (
    "Not run: %s. This shell runs only the app's own commands given in your "
    "instructions (%s), with echo, and head, tail, grep, cut, wc, tr, sort or uniq "
    "behind a pipe. Their JSON is short: read it as it is. Nothing is written from "
    "here.")
_TOOL_DENIED = "%s is not used here. The tools of this answer are: %s."
_WRITE_DENIED = (
    "Write works only in the work folder %s, for the script that makes a file the "
    "user asked for. Nothing else on this PC is written to, the document library "
    "least of all.")

# What the SDK will take in one message from the CLI. A Read result comes back
# base64-encoded inside one, so its 1 MB default meant any attached PDF over
# about 750 kB -- most drawings -- killed the whole answer with "JSON message
# exceeded maximum buffer size", and a dense page picture was not far off.
_MAX_MESSAGE = 64 * 1024 * 1024

# The agent works in the foreground only. A question ends at its first result:
# a query left running in the background would be cut off there, its answer
# never read. A command that takes over two minutes is ended and the agent told.
#
# No auto memory: what Claude Code remembers about the folder the app stands in
# is a programmer's notes on this code, and every question carried them.
_ENV = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}

# Steps one answer may take, in every mode. At 30 one question in five was cut
# off, a form took about forty lookups by hand, and Opus 5.6, which looks up more
# than the one before it, took 59 for the trips of one pump. It costs a short
# answer nothing: the agent ends when it has what it needs, and Stop ends a long
# one.
MAX_TURNS = 100

# The system prompt travels on the CLI's command line, and Windows starts no
# program with more than 32,767 characters there. It says "file not found" then,
# which the SDK reports as "Claude Code not found". DATABRAIN.md alone is 23,000,
# so a mode's own instructions reach the limit: a longer prompt goes in a file.
_MAX_INLINE_PROMPT = 24_000


def _system_prompt(text: str) -> Any:
    """The prompt itself, or the file it was put in when it is a long one."""
    if len(subprocess.list2cmdline([text])) <= _MAX_INLINE_PROMPT:
        return text
    from paths import DATABRAIN_SCRATCH
    folder = os.path.join(DATABRAIN_SCRATCH, "prompts")
    os.makedirs(folder, exist_ok=True)
    data = text.encode("utf-8")
    path = os.path.join(folder, hashlib.sha1(data).hexdigest()[:16] + ".md")
    with open(path, "wb") as f:
        f.write(data)
    return {"type": "file", "path": path}


def make_options(
    system_prompt: str = "",
    allowed_tools: list[str] | None = None,
    cwd: str | None = None,
    db_path: str = "",
    dcs_folder: str = "",
    read_paths: list[str] | tuple = (),
    new_files: bool = False,
) -> ClaudeAgentOptions:
    """new_files -- the agent may write a script in the work folder and run it
    there (new_files.py). Without it, it can write nothing at all."""
    from paths import APP_DIR, DATABRAIN_SCRATCH, DATABRAIN_WORK
    if db_path or dcs_folder:
        # DB mode: dùng Bash để chạy db_query.py / logic_query.py, bỏ file-browsing
        # tools. Folder logic cũng cần Bash — không có thì công cụ tra logic vô dụng.
        tools = list(allowed_tools or ["Bash", "WebSearch", "WebFetch"])
    else:
        tools = list(allowed_tools or ["Read", "Glob", "Grep", "WebSearch", "WebFetch"])

    # Read joins a DB or logic mode for what the user attached, the page
    # pictures page_image renders, and the long query results Claude Code parks
    # in its session folder. A gate holds it to those, so an agent with a shell
    # for its queries is not also handed a file browser. An explicit
    # allowed_tools is taken as written -- that is how Web Ask stays on the two
    # web tools whatever else is loaded.
    gates: list[Any] = [HookMatcher(hooks=[ToolsGate(tools)])]     # `tools` as it ends up
    if "Bash" in tools:
        gates.append(HookMatcher(matcher="Bash", hooks=[BashGate()]))
    if (allowed_tools is None and (db_path or dcs_folder or read_paths)
            and "Read" not in tools):
        tools.append("Read")
        gates.append(HookMatcher(
            matcher="Read", hooks=[ReadGate(list(read_paths), [DATABRAIN_SCRATCH])]))
    if new_files and "Bash" in tools:
        os.makedirs(DATABRAIN_WORK, exist_ok=True)
        tools += ["Write", "Edit"]
        gates.append(HookMatcher(matcher="Write|Edit", hooks=[WriteGate(DATABRAIN_WORK)]))

    return ClaudeAgentOptions(
        system_prompt=_system_prompt(
            system_prompt or "Bạn là trợ lý thông minh, trả lời bằng tiếng Việt."),
        tools=tools,
        allowed_tools=tools,
        hooks={"PreToolUse": gates},
        permission_mode="bypassPermissions",
        strict_mcp_config=True,          # none of the account's connectors
        # The user's own Claude Code settings may hold the proxy or the sign-in it
        # works through. The project's are this code's: its CLAUDE.md, 13,000 tokens
        # for programmers, went out with every question asked from source.
        setting_sources=["user"],
        include_partial_messages=True,   # the text as it is written (worker.py)
        cwd=cwd or APP_DIR,
        max_turns=MAX_TURNS,
        max_buffer_size=_MAX_MESSAGE,
        env=dict(_ENV),
        # The same CLI the Login button signs in with; None lets the SDK
        # search for itself and raise its own "not found" explanation.
        cli_path=find_claude_cli() or None,
    )


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


class _Gate:
    """A PreToolUse hook: it refuses a call for the reason refusal() gives.

    A hook, because nothing else holds under bypassPermissions: the SDK's
    can_use_tool callback is consulted only for calls that would have prompted,
    and in this mode none do. An object and not a function made inside another,
    so that two that let the same through are equal."""

    def refusal(self, call: dict) -> str:
        """Why the call is refused, "" when it is let through."""
        raise NotImplementedError

    async def __call__(self, call: Any, _tool_use_id: Any, _context: Any) -> Any:
        why = self.refusal(call)
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": why,
        }} if why else {}


@dataclass
class ToolsGate(_Gate):
    """Refuses every tool not in `tools`."""
    tools: list[str]

    def refusal(self, call: dict) -> str:
        name = str(call.get("tool_name") or "")
        return "" if name in self.tools else _TOOL_DENIED % (name, ", ".join(self.tools))


@dataclass
class BashGate(_Gate):
    """Lets Bash run the app's helpers and nothing else."""

    def refusal(self, call: dict) -> str:
        from paths import HELPERS
        why = shell_gate.refusal(str((call.get("tool_input") or {}).get("command") or ""))
        return _BASH_DENIED % (why, ", ".join(sorted(s[:-3] for s in HELPERS.values()))) if why else ""


@dataclass
class WriteGate(_Gate):
    """Lets Write and Edit change files in one folder."""
    folder: str

    def refusal(self, call: dict) -> str:
        raw = str((call.get("tool_input") or {}).get("file_path") or "")
        # "x.py:stream" names a hidden part of a file; a drive's colon is the only one.
        plain = raw and os.path.isabs(raw) and ":" not in os.path.splitdrive(raw)[1]
        return "" if plain and _inside(_norm(raw), _norm(self.folder)) else _WRITE_DENIED % self.folder


@dataclass
class ReadGate(_Gate):
    """Lets Read open only `files` and what is inside `folders`.

    One more place is let through: Claude Code parks a tool result too long for
    the reply in its own session folder (~/.claude/projects/<project>/<session>/
    tool-results/) and reads it back from there. A large DB query lands there,
    and denying it would cut the agent off from its own query's answer.
    """
    files: list[str]
    folders: list[str]

    def __post_init__(self):
        self._files = {_norm(p) for p in self.files}
        self._folders = [_norm(d) for d in self.folders]
        self._projects = _norm(os.path.join(os.path.expanduser("~"), ".claude", "projects"))

    def refusal(self, call: dict) -> str:
        raw = str((call.get("tool_input") or {}).get("file_path") or "")
        base = call.get("cwd") or os.getcwd()
        path = _norm(raw if os.path.isabs(raw) else os.path.join(base, raw))
        if path in self._files or any(_inside(path, d) for d in self._folders):
            return ""
        session = str(call.get("session_id") or "").lower()
        parts = path.split(os.sep)
        if (_inside(path, self._projects) and "tool-results" in parts
                and (not session or session in parts)):
            return ""
        return _READ_DENIED
