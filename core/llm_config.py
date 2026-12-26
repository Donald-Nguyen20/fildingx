# llm_config.py
import json, os, sys
from typing import Dict, Any
from pathlib import Path

# Default model per provider, named once here rather than repeated in every
# fallback that needs one. Cloud providers retire models without warning, and
# the name then rots in as many places as it was written: the three this file
# shipped with -- llama-3.3-70b-versatile, gemini-2.0-flash and
# llama-3.3-70b-instruct:free -- had all been withdrawn by August 2026, and
# every call was answering 404 in six different spots. One name, one edit.
DEFAULT_OLLAMA_MODEL     = "llama3.1:8b"
DEFAULT_OPENROUTER_MODEL = "google/gemma-4-31b-it:free"
DEFAULT_GROQ_MODEL       = "openai/gpt-oss-120b"
DEFAULT_GEMINI_MODEL     = "gemini-3.6-flash"

# Reading a drawing needs a model that accepts images. Groq had one and no
# longer does -- of the models it still serves, none take image input at all --
# so vision has to name its own model instead of borrowing the chat one.
DEFAULT_VISION_GEMINI_MODEL     = "gemini-3.6-flash"
DEFAULT_VISION_OPENROUTER_MODEL = "google/gemma-4-31b-it:free"

# Data Brain asks Claude through Claude Code, on the user's Claude account. The
# model is named here, not left to Claude Code: its own word "opus" means the
# newest Opus that version of the program knew, and the one inside
# claude_agent_sdk 2.1.175 still answered with Opus 4.8 long after 5.6 was out.
# Fable 5.2 is left out: that same version refuses it (2.1.290 or newer needed).
CLAUDE_MODELS = (                       # id, name, what to choose it for
    ("claude-opus-5-6", "Opus 5.6", "looks up the most, best for plant questions"),
    ("claude-sonnet-5-6", "Sonnet 5.6", "uses less of the account's limit"),
    ("claude-haiku-5-5", "Haiku 5.5", "uses the least, for simple questions"),
)
DEFAULT_CLAUDE_MODEL = CLAUDE_MODELS[0][0]
CLAUDE_EFFORTS = (                      # as Claude Code takes them, all three models
    ("low", "Low"), ("medium", "Medium"), ("high", "High"),
    ("xhigh", "Extra high"), ("max", "Max"),
)
DEFAULT_CLAUDE_EFFORT = "medium"        # the models' own default

LEGACY_MODEL_REPLACEMENTS = {
    "groq_model": {
        "llama-3.3-70b-versatile": DEFAULT_GROQ_MODEL,
        "llama-3.1-8b-instant": "openai/gpt-oss-20b",
        "qwen/qwen3-32b": DEFAULT_GROQ_MODEL,
        "meta-llama/llama-4-scout-17b-16e-instruct": DEFAULT_GROQ_MODEL,
    },
    "gemini_model": {
        "gemini-2.0-flash": DEFAULT_GEMINI_MODEL,
        "gemini-2.5-flash": DEFAULT_GEMINI_MODEL,
        "gemini-3.5-flash": DEFAULT_GEMINI_MODEL,
    },
}

DEFAULT_CONFIG = {
    "openrouter_api_key": "",
    "groq_api_key": "",
    "gemini_api_key": "",
    "ollama_host": "http://localhost:11434",
    "ollama_model": DEFAULT_OLLAMA_MODEL,
    "openrouter_model": DEFAULT_OPENROUTER_MODEL,
    "groq_model": DEFAULT_GROQ_MODEL,
    "gemini_model": DEFAULT_GEMINI_MODEL,
    "translate_provider": "gemini",
}

CONFIG_NAME = "llm_config.json"



def get_config_path() -> str:
    # DATA_DIR sits beside the program when packaged (above _internal\ for Nuitka)
    # and is the repo root from source, so the API keys survive an update that
    # replaces the program and stay editable.
    import paths
    return str(Path(paths.DATA_DIR) / CONFIG_NAME)


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    # nếu folder không ghi được -> sẽ raise PermissionError
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def load_llm_config() -> Dict[str, Any]:
    path = get_config_path()

    # chưa có -> tạo mới ngay cạnh app
    if not os.path.exists(path):
        try:
            _atomic_write_json(path, dict(DEFAULT_CONFIG))
        except Exception:
            # không tạo được (thường do permission) -> trả default để app vẫn chạy
            return dict(DEFAULT_CONFIG)
        return dict(DEFAULT_CONFIG)

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        # file hỏng JSON / bị lock / encoding lỗi -> trả default (và có thể tự sửa lại)
        return dict(DEFAULT_CONFIG)

    cfg = dict(DEFAULT_CONFIG)
    if isinstance(data, dict):
        cfg.update({k: v for k, v in data.items() if k in cfg})
    for key, replacements in LEGACY_MODEL_REPLACEMENTS.items():
        model = str(cfg.get(key) or "").strip()
        cfg[key] = replacements.get(model, model or DEFAULT_CONFIG[key])
    return cfg


def save_llm_config(cfg: Dict[str, Any]) -> None:
    path = get_config_path()
    safe = dict(DEFAULT_CONFIG)
    safe.update({k: cfg.get(k, safe[k]) for k in safe.keys()})

    # có -> ghi đè, chưa có -> tạo mới
    _atomic_write_json(path, safe)
