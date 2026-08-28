"""
The token ledger: what Claude Code actually sent and received.

Anthropic reports limits as percentages and never as tokens, so the tokens come
from the other side — Claude Code writes every turn of every conversation to
`~/.claude/projects/**/*.jsonl`, and each assistant message carries its own
`usage` block: input, output, thinking, and the two halves of the cache.

Those transcripts are large (hundreds of megabytes after a few weeks) and only
ever grow at the end, so they are read the way a log is read: remember the byte
offset reached in each file and start there next time. A first pass costs a few
seconds, every pass after that costs nothing.

Deduplication matters here. A single response can be written more than once —
streaming updates rewrite the same message — so each turn is keyed by its
message id and stored once.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from . import config

LEDGER_FILE = os.path.join(config.DATA_DIR, "tokens.db")

# How far back each limit's window reaches from its reset time.
WINDOW_SECONDS = {"session": 5 * 3600, "weekly_all": 7 * 24 * 3600,
                  "weekly_scoped": 7 * 24 * 3600}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    uid        TEXT PRIMARY KEY,
    ts         INTEGER NOT NULL,
    model      TEXT NOT NULL DEFAULT '',
    sent       INTEGER NOT NULL DEFAULT 0,
    received   INTEGER NOT NULL DEFAULT 0,
    thinking   INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_new  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS turns_ts ON turns(ts);
CREATE TABLE IF NOT EXISTS sources (
    path   TEXT PRIMARY KEY,
    offset INTEGER NOT NULL,
    size   INTEGER NOT NULL
);
"""

EMPTY = {"sent": 0, "received": 0, "thinking": 0, "cache_read": 0, "cache_new": 0,
         "turns": 0}


def enabled() -> bool:
    return bool(config.get("track_tokens"))


@contextlib.contextmanager
def _ledger():
    config.ensure_data_dir()
    connection = sqlite3.connect(LEDGER_FILE, timeout=5)
    try:
        connection.executescript(_SCHEMA)
        yield connection
        connection.commit()
    finally:
        connection.close()


def _parse_time(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        return int(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
    except (ValueError, AttributeError):
        return 0


def _turn(record: dict) -> tuple | None:
    """One (uid, ts, model, sent, received, thinking, cache_read, cache_new)."""
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None

    uid = message.get("id") or record.get("requestId") or record.get("uuid")
    if not uid:
        return None

    details = usage.get("output_tokens_details") or {}
    return (
        str(uid),
        _parse_time(record.get("timestamp")),
        str(message.get("model") or ""),
        int(usage.get("input_tokens") or 0),
        int(usage.get("output_tokens") or 0),
        int(details.get("thinking_tokens") or 0) if isinstance(details, dict) else 0,
        int(usage.get("cache_read_input_tokens") or 0),
        int(usage.get("cache_creation_input_tokens") or 0),
    )


def sync() -> int:
    """
    Read whatever the transcripts have grown by. Returns how many turns were new.

    A file that shrank was rotated or replaced, so it is read from the start
    again; anything else resumes from the offset already reached.
    """
    if not enabled():
        return 0
    directory = config.projects_dir()
    if not os.path.isdir(directory):
        return 0

    added = 0
    try:
        with _ledger() as connection:
            known = {row[0]: (row[1], row[2]) for row in
                     connection.execute("select path, offset, size from sources")}

            for path in glob.glob(os.path.join(directory, "**", "*.jsonl"),
                                  recursive=True):
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                offset, seen_size = known.get(path, (0, 0))
                if size == seen_size and offset:
                    continue
                if size < seen_size:
                    offset = 0  # truncated or replaced: start over

                try:
                    with open(path, encoding="utf-8", errors="ignore") as fh:
                        fh.seek(offset)
                        for line in fh:
                            if not line.endswith("\n"):
                                break  # a half-written last line; pick it up next time
                            try:
                                record = json.loads(line)
                            except (json.JSONDecodeError, ValueError):
                                continue
                            turn = _turn(record) if isinstance(record, dict) else None
                            if not turn or not turn[1]:
                                continue
                            cursor = connection.execute(
                                "insert or ignore into turns(uid, ts, model, sent, "
                                "received, thinking, cache_read, cache_new) "
                                "values (?, ?, ?, ?, ?, ?, ?, ?)", turn)
                            added += cursor.rowcount or 0
                        reached = fh.tell()
                except OSError:
                    continue

                connection.execute(
                    "insert or replace into sources(path, offset, size) values (?, ?, ?)",
                    (path, reached, size))
    except (sqlite3.Error, OSError):
        return added

    _prune()
    return added


def _prune() -> None:
    days = int(config.get("token_history_days") or 0)
    if days <= 0:
        return
    cutoff = int(time.time()) - days * 24 * 3600
    with contextlib.suppress(sqlite3.Error, OSError), _ledger() as connection:
        connection.execute("delete from turns where ts < ?", (cutoff,))


def totals(since: datetime | None = None, until: datetime | None = None) -> dict:
    query = ("select coalesce(sum(sent), 0), coalesce(sum(received), 0), "
             "coalesce(sum(thinking), 0), coalesce(sum(cache_read), 0), "
             "coalesce(sum(cache_new), 0), count(*) from turns")
    where, params = [], []
    if since is not None:
        where.append("ts >= ?")
        params.append(int(since.timestamp()))
    if until is not None:
        where.append("ts <= ?")
        params.append(int(until.timestamp()))
    if where:
        query += " where " + " and ".join(where)
    try:
        with _ledger() as connection:
            row = connection.execute(query, params).fetchone()
    except (sqlite3.Error, OSError):
        return dict(EMPTY)
    if not row:
        return dict(EMPTY)
    return {"sent": row[0], "received": row[1], "thinking": row[2],
            "cache_read": row[3], "cache_new": row[4], "turns": row[5]}


def by_model(since: datetime | None = None) -> list[tuple[str, dict]]:
    query = ("select model, sum(sent), sum(received), sum(thinking), "
             "sum(cache_read), sum(cache_new), count(*) from turns")
    params: list = []
    if since is not None:
        query += " where ts >= ?"
        params.append(int(since.timestamp()))
    query += " group by model order by sum(sent) + sum(received) desc"
    try:
        with _ledger() as connection:
            rows = connection.execute(query, params).fetchall()
    except (sqlite3.Error, OSError):
        return []
    return [(row[0] or "?", {"sent": row[1], "received": row[2], "thinking": row[3],
                             "cache_read": row[4], "cache_new": row[5], "turns": row[6]})
            for row in rows]


def by_day(days: int = 14) -> list[tuple[str, dict]]:
    since = int(time.time()) - days * 24 * 3600
    try:
        with _ledger() as connection:
            rows = connection.execute(
                "select date(ts, 'unixepoch', 'localtime') as day, sum(sent), "
                "sum(received), sum(thinking), sum(cache_read), sum(cache_new), "
                "count(*) from turns where ts >= ? group by day order by day",
                (since,)).fetchall()
    except (sqlite3.Error, OSError):
        return []
    return [(row[0], {"sent": row[1], "received": row[2], "thinking": row[3],
                      "cache_read": row[4], "cache_new": row[5], "turns": row[6]})
            for row in rows]


def window_start(kind: str, reset: datetime | None, now: datetime) -> datetime | None:
    length = WINDOW_SECONDS.get(kind)
    if not length:
        return None
    if reset is None:
        return now - timedelta(seconds=length)
    return min(reset - timedelta(seconds=length), now)


def summarise(state: dict) -> dict:
    """
    Tokens spent inside each limit's window, keyed by the limit's kind.

    The same stretch of time the percentage above it is measuring, so the two
    numbers answer the same question from opposite ends: how much of the window
    is gone, and what went into it.
    """
    if not enabled():
        return {}
    sync()
    now = datetime.now(timezone.utc)
    figures: dict[str, dict] = {}
    for limit in state.get("limits", []):
        start = window_start(limit["kind"], limit.get("reset"), now)
        if start is None:
            continue
        figures[limit["kind"]] = totals(since=start)
    return figures


def context_depth() -> dict | None:
    """
    How much context the newest conversation is carrying.

    Claude Code compacts a conversation when it fills its window; the transcript
    does not name the limit, but the last turn's own accounting — what was read
    from cache, plus what was written into it, plus the fresh input — is exactly
    what was in front of the model on that turn.
    """
    directory = config.projects_dir()
    if not os.path.isdir(directory):
        return None
    files = glob.glob(os.path.join(directory, "**", "*.jsonl"), recursive=True)
    if not files:
        return None
    try:
        newest = max(files, key=os.path.getmtime)
        age = time.time() - os.path.getmtime(newest)
    except (OSError, ValueError):
        return None
    if age > 6 * 3600:
        return None

    # Read the tail only: the last usage block in the file is the current depth.
    try:
        with open(newest, "rb") as fh:
            size = os.path.getsize(newest)
            fh.seek(max(0, size - 512 * 1024))
            tail = fh.read().decode("utf-8", "ignore")
    except OSError:
        return None

    for line in reversed(tail.splitlines()):
        try:
            record = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        usage = (record.get("message") or {}).get("usage") if isinstance(record, dict) else None
        if not isinstance(usage, dict):
            continue
        used = (int(usage.get("input_tokens") or 0)
                + int(usage.get("cache_read_input_tokens") or 0)
                + int(usage.get("cache_creation_input_tokens") or 0))
        if not used:
            continue
        return {"used": used, "model": (record.get("message") or {}).get("model") or "",
                "age": int(age),
                "session": os.path.splitext(os.path.basename(newest))[0]}
    return None


def human(count: int) -> str:
    """Token counts at a glance: 812, 45.3k, 1.2M."""
    if count < 1000:
        return str(count)
    if count < 1_000_000:
        value = count / 1000
        return f"{value:.0f}k" if value >= 100 else f"{value:.1f}k"
    value = count / 1_000_000
    return f"{value:.0f}M" if value >= 100 else f"{value:.1f}M"
