"""ui/claude_assistant/shell_gate.py -- which commands Data Brain's shell may run.

The agent has Bash for the app's own helper commands, and all of those only
read. Its prompt always said to run nothing else; what it did all the same was to
write a drawing into the document library. refusal() is what now holds it: a
command passes when every part of it is known, and everything else is turned down
with a reason the agent can act on.

Known are the helpers (paths.HELPERS), cd to the app's folder, echo and ls, the
filters that shorten a result behind a pipe, and "for ... do ... done" round
them. A result can be thrown away (2>/dev/null) and never sent to a file.

It reads a command the way bash does and refuses what it does not follow, a
command inside a command above all: a gate that guesses is no gate.

Qt-free: a command in, a reason or "" out.
"""
from __future__ import annotations

import os
import re
import sys

import paths

_FILTERS = {"head", "tail", "wc", "grep", "egrep", "fgrep", "cut", "tr", "sort", "uniq"}
_PYTHONS = {"python", "python.exe", "python3", "python3.exe", "py", "py.exe"}
# Throwing output away, or joining the error output to it: "2>/dev/null", "2>&1".
_DROPPED = re.compile(r"(?:\d|&)?>>?[ \t]*(?:&\d|/dev/null)(?=[\s;|&]|$)")
# A variable the command sets for itself. Not one a program reads: PATH, IFS.
_VARIABLE = re.compile(r"(?:[a-z_][a-z0-9_]*|[A-Z]\d?|DB|DCS|PYTHONIOENCODING|PYTHONUTF8)")
_EXPANDS = re.compile(r"\$(?:\w+|\{\w+\}|(?![\w({\[\'\"`]))")


class _Refused(Exception):
    pass


def _expansion(text: str, i: int) -> int:
    """Past the variable at i. Anything but its plain value can run a command."""
    m = _EXPANDS.match(text, i)
    if not m:
        raise _Refused("a command inside a command, $(...), is not run")
    return m.end()


def _parse(text: str) -> list[tuple[str, list[str]]]:
    """The simple commands in a line of shell, each with what stands before it."""
    out: list[tuple[str, list[str]]] = [("", [])]
    word: list[str] | None = None
    i, n = 0, len(text)

    def end_word():
        nonlocal word
        if word is not None:
            out[-1][1].append("".join(word))
            word = None

    while i < n:
        ch = text[i]
        if ch in " \t":
            end_word()
            i += 1
        elif ch == "\\":
            if i + 1 >= n:
                raise _Refused("it ends in a backslash")
            if text[i + 1] != "\n":
                word = (word or []) + [text[i + 1]]
            i += 2
        elif ch == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise _Refused("a quote is not closed")
            word = (word or []) + [text[i + 1:end]]
            i = end + 1
        elif ch == '"':
            word = word or []
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] in '$`"\\\n':
                    word.append("" if text[i + 1] == "\n" else text[i + 1])
                    i += 2
                elif text[i] == "`":
                    raise _Refused("a command inside a command, `...`, is not run")
                elif text[i] == "$":
                    # In quotes a $ before the closing one is a plain character.
                    end = i + 1 if text[i + 1:i + 2] == '"' else _expansion(text, i)
                    word.append(text[i:end])
                    i = end
                else:
                    word.append(text[i])
                    i += 1
            if i >= n:
                raise _Refused("a quote is not closed")
            i += 1
        elif ch == "$":
            end = _expansion(text, i)
            word = (word or []) + [text[i:end]]
            i = end
        elif ch == "#" and word is None:
            end = text.find("\n", i)
            end = n if end < 0 else end
            if re.search(r"[;&|<>`'\"\\]", text[i:end]):
                raise _Refused("leave comments out of the command")
            i = end
        elif ch in "<>&" or (ch.isdigit() and word is None and _DROPPED.match(text, i)):
            m = _DROPPED.match(text, i)
            if m:
                end_word()
                i = m.end()
            elif text.startswith("&&", i):
                end_word()
                out.append(("&&", []))
                i += 2
            elif ch == "&":
                raise _Refused("nothing is run in the background")
            else:
                raise _Refused("input and output cannot be sent from or to a file")
        elif ch in ";|\n":
            end_word()
            op = "||" if text.startswith("||", i) else ch
            out.append((op, []))
            i += len(op)
        elif ch in "()`":
            raise _Refused("a command inside a command is not run")
        else:
            word = (word or []) + [ch]
            i += 1
    end_word()
    return out


def _norm(path: str) -> str:
    drive = re.match(r"/([A-Za-z])(/|$)", path)          # /d/folder, as Git Bash writes it
    if drive:
        path = drive.group(1) + ":/" + path[3:]
    return os.path.normcase(os.path.normpath(path))


def _is_helper(words: list[str]) -> bool:
    if len(words) < 2:
        return False
    if paths.is_frozen():
        return _norm(words[0]) == _norm(paths.program_exe()) and words[1] in paths.HELPERS
    if words[0].lower() not in _PYTHONS and _norm(words[0]) != _norm(sys.executable):
        return False
    script = _norm(os.path.join(paths.APP_DIR, words[1]) if not re.match(r"/[A-Za-z]/", words[1])
                   else words[1])
    return script in {_norm(os.path.join(paths.APP_DIR, s)) for s in paths.HELPERS.values()}


def _check(before: str, words: list[str]) -> None:
    if words and words[0] == "do":
        words = words[1:]
    while words and "=" in words[0] and _VARIABLE.fullmatch(words[0].split("=", 1)[0]):
        words = words[1:]
    if not words or words == ["done"]:
        return
    name, args = words[0], words[1:]
    if name == "for":
        if len(args) >= 2 and _VARIABLE.fullmatch(args[0]) and args[1] == "in":
            return
    elif name in ("echo", "ls", "pwd", "true"):
        return
    elif name == "cd":
        if len(args) == 1 and _norm(args[0]) == _norm(paths.APP_DIR):
            return
        raise _Refused("cd goes to the app's folder only, where the shell already is")
    elif name in _FILTERS and before == "|":
        # sort -o and a second name after uniq are files they write.
        if name == "sort" and any("$" in a or a.startswith("--") or re.match(r"-\w*o", a)
                                  for a in args):
            raise _Refused("sort takes only its short options here, without -o")
        if name == "uniq" and any(not re.fullmatch(r"-[cdiuf0-9s]+", a) for a in args):
            raise _Refused("uniq takes only its short options here")
        return
    elif _is_helper(words):
        return
    raise _Refused(f"'{name[:60]}' is not one of the commands allowed here")


def refusal(command: str) -> str:
    """Why a command is not run, or "" when it may be."""
    try:
        for before, words in _parse(command):
            _check(before, words)
    except _Refused as why:
        return str(why)
    return ""
