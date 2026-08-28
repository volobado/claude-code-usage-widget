"""
Paths, defaults and user overrides.

Every value Anthropic could plausibly rename lives here and can be overridden in
`~/.claude-usage/config.json` without touching code — the escape hatch that
keeps people running while a proper release is prepared.

Example `~/.claude-usage/config.json`:

    {
      "refresh_seconds": 120,
      "language": "ru",
      "effects": false
    }
"""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any

DATA_DIR = os.path.join(os.path.expanduser("~"), ".claude-usage")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
UI_FILE = os.path.join(DATA_DIR, "ui.json")
HISTORY_DB = os.path.join(DATA_DIR, "history.db")

# Where Claude Code keeps its own state.
CLAUDE_DIR = os.path.join(os.path.expanduser("~"), ".claude")
CREDENTIALS_FILE = os.path.join(CLAUDE_DIR, ".credentials.json")
PROJECTS_DIR = os.path.join(CLAUDE_DIR, "projects")

DEFAULTS: dict[str, Any] = {
    # The endpoint Claude Code itself asks for limits. The beta header is not
    # optional: without it the call is rejected.
    "usage_url": "https://api.anthropic.com/api/oauth/usage",
    "beta_header": "oauth-2025-04-20",
    "user_agent": "claude-usage-widget",

    "credentials_file": "",   # empty: use ~/.claude/.credentials.json
    "projects_dir": "",       # empty: use ~/.claude/projects

    "refresh_seconds": 120,
    "request_timeout": 30,

    # Colour thresholds, in percent of the limit *used* — the same two numbers
    # the widget this replaces called warn and danger.
    "warn_percent": 75,
    "danger_percent": 90,

    # The token ledger reads Claude Code's own transcripts. History older than
    # `token_history_days` is dropped on the next sync; 0 keeps everything.
    "track_tokens": True,
    "token_history_days": 90,

    # UI. Empty language follows the built-in English.
    "language": "",
    "effects": True,
}

_cache: dict[str, Any] | None = None


def ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def load() -> dict[str, Any]:
    """Defaults merged with the user's overrides. Cached for the process."""
    global _cache
    if _cache is not None:
        return _cache
    values = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            values.update(json.load(fh))
    except (OSError, json.JSONDecodeError):
        pass
    _cache = values
    return values


def get(key: str) -> Any:
    return load()[key]


def set_values(**pairs: Any) -> None:
    """Persist overrides into `~/.claude-usage/config.json`."""
    ensure_data_dir()
    current: dict[str, Any] = {}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            current = json.load(fh)
    except (OSError, json.JSONDecodeError):
        pass
    current.update(pairs)
    write_json(CONFIG_FILE, current)
    global _cache
    _cache = None


def credentials_file() -> str:
    return get("credentials_file") or CREDENTIALS_FILE


def projects_dir() -> str:
    return get("projects_dir") or PROJECTS_DIR


def read_json(path: str, fallback: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return fallback


def write_json(path: str, payload: Any) -> None:
    """Atomic write, with the pid in the temporary name so two writers cannot
    interleave into one half-and-half file."""
    ensure_data_dir()
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
