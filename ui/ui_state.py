"""
ui/ui_state.py — what the app remembers of how it is used: ticks, orders, the last folder.

One small file (paths.UI_STATE_FILE) that every tab writes its own keys in. It is read again
before each change, so no tab puts back what another has changed since. A file that is
missing, or cannot be read or written, only means that nothing is remembered.
"""
import json
import os

import paths


def _read() -> dict:
    try:
        with open(paths.UI_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def get(key: str, default=None):
    return _read().get(key, default)


def put(key: str, value) -> None:
    state = _read()
    state[key] = value
    try:
        tmp = paths.UI_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, paths.UI_STATE_FILE)
    except OSError:
        pass
