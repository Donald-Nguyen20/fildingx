"""ui/claude_assistant/agent.py — ClaudeAgentOptions for claude_agent_sdk.

Two settings decide what the agent can do, and they are easy to confuse:
`tools` is what it can call at all, `allowed_tools` only what it may call
without being asked. Every mode here runs with bypassPermissions, under which
nothing is ever asked -- so a list in allowed_tools alone restricted nothing,
and every mode used to carry every built-in tool, Write and Edit included. The
mode's list now goes into both.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

from ui.claude_assistant.cli_locator import find_claude_cli

_READ_DENIED = (
    "Read is limited here to the files attached to the question and the page "
    "pictures page_image prints. Take document text from the DB query instead.")

# What the SDK will take in one message from the CLI. A Read result comes back
# base64-encoded inside one, so its 1 MB default meant any attached PDF over
# about 750 kB -- most drawings -- killed the whole answer with "JSON message
# exceeded maximum buffer size", and a dense page picture was not far off.
_MAX_MESSAGE = 64 * 1024 * 1024

# The agent works in the foreground only. A question ends at its first result:
# a query left running in the background would be cut off there, its answer
# never read. A command that takes over two minutes is ended and the agent told.
_ENV = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}

# Steps one answer may take, in every mode. At 30 one question in five was cut
# off, and a form took about forty lookups by hand. It costs a short answer
# nothing: the agent ends when it has what it needs, and Stop ends a long one.
MAX_TURNS = 60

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
) -> ClaudeAgentOptions:
    from paths import APP_DIR, DATABRAIN_SCRATCH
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
    hooks: Any = None
    if (allowed_tools is None and (db_path or dcs_folder or read_paths)
            and "Read" not in tools):
        tools.append("Read")
        hooks = {"PreToolUse": [HookMatcher(
            matcher="Read", hooks=[read_gate(list(read_paths), [DATABRAIN_SCRATCH])])]}

    return ClaudeAgentOptions(
        system_prompt=_system_prompt(
            system_prompt or "Bạn là trợ lý thông minh, trả lời bằng tiếng Việt."),
        tools=tools,
        allowed_tools=tools,
        hooks=hooks,
        permission_mode="bypassPermissions",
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


def read_gate(files: list[str], folders: list[str]):
    """A PreToolUse hook that lets Read open only `files` and what is inside `folders`.

    A hook, because nothing else holds under bypassPermissions: the SDK's
    can_use_tool callback is consulted only for calls that would have prompted,
    and in this mode none do.

    One more place is let through: Claude Code parks a tool result too long for
    the reply in its own session folder (~/.claude/projects/<project>/<session>/
    tool-results/) and reads it back from there. A large DB query lands there,
    and denying it would cut the agent off from its own query's answer.
    """
    allowed_files = {_norm(p) for p in files}
    allowed_dirs = [_norm(d) for d in folders]
    projects = _norm(os.path.join(os.path.expanduser("~"), ".claude", "projects"))

    async def gate(input_data: Any, _tool_use_id: Any, _context: Any) -> Any:
        raw = str((input_data.get("tool_input") or {}).get("file_path") or "")
        base = input_data.get("cwd") or os.getcwd()
        path = _norm(raw if os.path.isabs(raw) else os.path.join(base, raw))
        if path in allowed_files or any(_inside(path, d) for d in allowed_dirs):
            return {}
        session = str(input_data.get("session_id") or "").lower()
        parts = path.split(os.sep)
        if (_inside(path, projects) and "tool-results" in parts
                and (not session or session in parts)):
            return {}
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": _READ_DENIED,
        }}

    return gate
