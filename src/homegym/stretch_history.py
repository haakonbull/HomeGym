"""Weekly frequency's view of the session log: how often you train, and when
each stretch was last done.

Read-only. The log is opened with SQLite's ``mode=ro``, so reading it can
neither create the file nor change a byte of it. A log that is missing, empty
or unreadable reads as :data:`EMPTY`: no stretch done, and one session a week.
A log written before ``completed_stretches`` existed still gives the sessions
per week, with no stretch done.

**A training occasion.** A restart opens a new row in ``sessions``, so rows
that start less than :data:`OCCASION_GAP` after the previous row are one
occasion. It counts as a session when at least one exercise in it was
completed, also when it was stopped before the end.

**Sessions per week** (``N``) is the number of counted occasions in the last
:data:`WINDOW` days, per week. A log younger than that is divided by the days
it covers, never fewer than :data:`MIN_SPAN`. ``N`` is never below 1.

**Done** maps each stretch row (normalized, across every stretch set) to the
start of each occasion it was completed in. A stretch done twice in one
occasion, before and after a restart, counts once.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from .content import normalize_name
from .log import open_read_only, why_not_read

OCCASION_GAP = dt.timedelta(hours=3)
WINDOW = dt.timedelta(days=28)
MIN_SPAN = dt.timedelta(days=7)
WEEK = dt.timedelta(days=7)


@dataclass(frozen=True)
class StretchHistory:
    sessions_per_week: float = 1.0
    # Normalized stretch row -> the start of each occasion it was done in,
    # oldest first.
    done: Mapping[str, tuple[dt.datetime, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    # The ``now`` the log was read as of; None for the empty history.
    as_of: dt.datetime | None = None
    # The occasions with an exercise in the window N was counted from; 0
    # when N is the floor of 1 for want of any.
    counted: int = 0
    # When each of those occasions started, oldest first.
    sessions: tuple[dt.datetime, ...] = ()
    # When the log's first occasion started, also one with no exercise: N is
    # divided by the days since then. None for the empty history.
    first: dt.datetime | None = None

    def done_since(self, row: str, since: dt.datetime) -> int:
        """How many occasions since ``since`` (inclusive) ``row`` was done in."""
        return sum(1 for at in self.done.get(normalize_name(row), ()) if at >= since)

    def done_within(self, row: str, span: dt.timedelta) -> int:
        """How many occasions in the ``span`` up to :attr:`as_of` ``row`` was
        done in; 0 for the empty history."""
        if self.as_of is None:
            return 0
        return self.done_since(row, self.as_of - span)


EMPTY = StretchHistory()


def read_stretch_history(db_path: Path | str, now: dt.datetime) -> StretchHistory:
    """The history as of ``now``, read without writing; :data:`EMPTY` on any
    problem. Rows that start after ``now`` are left out.

    ``now`` is naive local time, as the log writes its times. An aware ``now``
    is converted to local time first.

    A UNC path (``\\\\server\\share\\...``) is not opened: it reads as
    :data:`EMPTY`, like any log that cannot be read."""
    return read_stretch_history_checked(db_path, now)[0]


def read_stretch_history_checked(
    db_path: Path | str, now: dt.datetime
) -> tuple[StretchHistory, str | None]:
    """:func:`read_stretch_history`, and why the log could not be read: None
    when it was read, also when it holds no session; else a few words, such as
    that there is no file. The import tells the two apart: it converts with N
    from a log with no session (N = 1), and refuses to guess N from a log it
    cannot read."""
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    conn = None
    try:
        path = Path(db_path)
        if path.exists() and not path.is_file():
            return EMPTY, f"the session log {path} cannot be read: it is not a file"
        if not path.is_file():
            return EMPTY, f"there is no session log at {path}"
        conn = open_read_only(path)
        sessions = conn.execute(
            "SELECT s.id, s.started_at, COUNT(c.id) FROM sessions s "
            "LEFT JOIN completed_exercises c ON c.session_id = s.id "
            "GROUP BY s.id ORDER BY s.started_at, s.id"
        ).fetchall()
        has_stretches = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'completed_stretches'"
        ).fetchone()
        stretches = (
            conn.execute(
                "SELECT session_id, stretch_row FROM completed_stretches ORDER BY id"
            ).fetchall()
            if has_stretches
            else []
        )
    except (sqlite3.Error, OSError, ValueError) as exc:
        return EMPTY, why_not_read(db_path, exc)
    finally:
        if conn is not None:
            conn.close()

    # Group the rows into occasions, oldest first.
    occasion_of: dict[int, int] = {}  # session id -> occasion index
    occasions: list[list] = []  # [start, last row start, completed exercises]
    for session_id, started_at, exercises in sessions:
        start = _when(started_at)
        if start is None or start > now:
            continue
        if occasions and start - occasions[-1][1] < OCCASION_GAP:
            occasions[-1][1] = start
            occasions[-1][2] += exercises
        else:
            occasions.append([start, start, exercises])
        occasion_of[session_id] = len(occasions) - 1
    if not occasions:
        return EMPTY, None

    since = now - WINDOW
    trained = tuple(s for s, _, ex in occasions if ex > 0 and s >= since)
    counted = len(trained)
    span = min(WINDOW, max(MIN_SPAN, now - occasions[0][0]))
    per_week = max(1.0, counted / (span / WEEK))

    done: dict[str, set[dt.datetime]] = {}
    for session_id, row in stretches:
        occasion = occasion_of.get(session_id)
        if occasion is None or not isinstance(row, str):
            continue
        done.setdefault(normalize_name(row), set()).add(occasions[occasion][0])
    history = StretchHistory(
        counted=counted,
        sessions=trained,
        first=occasions[0][0],
        sessions_per_week=per_week,
        done=MappingProxyType({k: tuple(sorted(v)) for k, v in done.items()}),
        as_of=now,
    )
    return history, None


def _when(text) -> dt.datetime | None:
    """A stored start time, or None when it is not one the log writes (local
    time, no time zone)."""
    try:
        when = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is None else None
