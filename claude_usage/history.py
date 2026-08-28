"""
The trail of readings, so the widget can show where a number came from.

A percentage on its own says how much is gone; the same percentage with the last
few hours behind it says whether it is going fast. That is the difference
between "34 % used" and "34 % used, and it was 12 % an hour ago", which is what
decides whether to start something big now or after the reset.

Kept in SQLite next to the config. Small — one row per limit per refresh, with
identical consecutive readings collapsed — and entirely disposable: delete the
file and the widget carries on, minus the sparklines.
"""

from __future__ import annotations

import contextlib
import sqlite3
import time
from datetime import datetime, timezone

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    ts    INTEGER NOT NULL,
    kind  TEXT NOT NULL,
    used  REAL NOT NULL,
    PRIMARY KEY (ts, kind)
);
CREATE INDEX IF NOT EXISTS readings_kind_ts ON readings(kind, ts);
"""

KEEP_DAYS = 30


@contextlib.contextmanager
def _db():
    config.ensure_data_dir()
    connection = sqlite3.connect(config.HISTORY_DB, timeout=5)
    try:
        connection.executescript(_SCHEMA)
        yield connection
        connection.commit()
    finally:
        connection.close()


def record(state: dict) -> None:
    """
    Store this refresh, skipping readings that repeat the last one.

    Refreshing every couple of minutes through a quiet evening would otherwise
    write a thousand identical rows and draw a flat line nobody needs.
    """
    stamp = int(time.time())
    with contextlib.suppress(sqlite3.Error, OSError), _db() as connection:
        for limit in state.get("limits", []):
            kind = limit["kind"]
            row = connection.execute(
                "select used from readings where kind = ? order by ts desc limit 1",
                (kind,)).fetchone()
            if row and abs(row[0] - limit["used"]) < 0.0005:
                continue
            connection.execute(
                "insert or replace into readings(ts, kind, used) values (?, ?, ?)",
                (stamp, kind, limit["used"]))
        connection.execute("delete from readings where ts < ?",
                           (stamp - KEEP_DAYS * 24 * 3600,))


def series(kind: str, hours: int = 6) -> list[tuple[int, float]]:
    """(unix seconds, fraction used) for one limit over the last `hours`."""
    since = int(time.time()) - hours * 3600
    try:
        with _db() as connection:
            return connection.execute(
                "select ts, used from readings where kind = ? and ts >= ? order by ts",
                (kind, since)).fetchall()
    except (sqlite3.Error, OSError):
        return []


def recent(hours: int = 6) -> dict[str, list[tuple[int, float]]]:
    """Every limit's recent trail, keyed by kind."""
    since = int(time.time()) - hours * 3600
    try:
        with _db() as connection:
            rows = connection.execute(
                "select kind, ts, used from readings where ts >= ? order by ts",
                (since,)).fetchall()
    except (sqlite3.Error, OSError):
        return {}
    trails: dict[str, list[tuple[int, float]]] = {}
    for kind, ts, used in rows:
        trails.setdefault(kind, []).append((ts, used))
    return trails


def rate(kind: str, hours: int = 3) -> float | None:
    """
    Percentage points per hour, over the readings that exist.

    None when there is not enough trail to say — better than a number invented
    from two points a minute apart.
    """
    points = series(kind, hours)
    if len(points) < 2:
        return None
    (first_ts, first_used), (last_ts, last_used) = points[0], points[-1]
    span = (last_ts - first_ts) / 3600
    if span < 0.2:
        return None
    # A reset shows up as the figure falling; the rate since then is the honest
    # one, so the trail is measured from the lowest point after any drop.
    lowest_index = min(range(len(points)), key=lambda i: points[i][1])
    if lowest_index and points[lowest_index][1] < first_used:
        first_ts, first_used = points[lowest_index]
        span = (last_ts - first_ts) / 3600
        if span < 0.2:
            return None
    return (last_used - first_used) * 100 / span


def eta(kind: str, used: float) -> datetime | None:
    """When this limit runs out at the current rate, or None."""
    speed = rate(kind)
    if not speed or speed <= 0:
        return None
    remaining_points = (1.0 - used) * 100
    hours_left = remaining_points / speed
    if hours_left > 24 * 14:
        return None
    return datetime.fromtimestamp(time.time() + hours_left * 3600, timezone.utc)
