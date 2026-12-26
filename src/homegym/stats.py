"""What the editor's Stats page shows: the days you trained in the last 28
days, the sessions of each week, and how often you train (``N``).

Read-only, through :mod:`.stretch_history`: the page counts exactly the
sessions a session plans with, so its numbers and ``N`` cannot disagree. A log
that is missing, empty or unreadable gives a ``state`` the page has a plain
sentence for, never an error.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

from .stretch_history import WINDOW, StretchHistory, read_stretch_history_checked

DAY = dt.timedelta(days=1)


def read_stats(db_path: Path | str, now: dt.datetime) -> dict:
    """The body of ``GET /api/stats`` as of ``now`` (naive local time).

    ``state`` is ``"read"``; ``"empty"``, a log with no session in it;
    ``"none"``, no log; or ``"unreadable"``, and ``problem`` then says why.
    ``sessions_per_week`` and ``sessions_counted`` are as in
    ``GET /api/doc``: ``null`` in every state but ``"read"``. ``log_from`` is
    the date of the log's first session when it is younger than the 28 days,
    else ``null``."""
    history, problem = read_stretch_history_checked(db_path, now)
    if problem is not None:
        state = "unreadable" if _is_there(db_path) else "none"
    else:
        state = "empty" if history.as_of is None else "read"
    known = state == "read"
    return {
        "state": state,
        "problem": problem if state == "unreadable" else None,
        "sessions_per_week": history.sessions_per_week if known else None,
        "sessions_counted": history.counted if known else None,
        "log_from": young.isoformat() if (young := _young(history, now)) else None,
        "days_trained": len({start.date() for start in history.sessions}),
        "weeks": weeks(history, now) if known else [],
    }


def weeks(history: StretchHistory, now: dt.datetime) -> list[dict]:
    """The last 28 days as calendar weeks from Monday, oldest first:
    ``{"sessions", "days": [{"date", "sessions", "inside", "today"}] * 7}``.

    ``inside`` is false for a day the 28 days do not cover, and for a day
    before the log's first session, when nothing was recorded. The 28 days reach back to
    this time of day 28 days ago, so they touch a 29th day; it is inside only
    when a session on it is counted."""
    counts = Counter(start.date() for start in history.sessions)
    today = now.date()
    first = _young(history, now) or min([today - WINDOW + DAY, *counts])
    monday = first - first.weekday() * DAY
    found = []
    while monday <= today:
        days = [monday + n * DAY for n in range(7)]
        found.append(
            {
                "sessions": sum(counts[day] for day in days),
                "days": [
                    {
                        "date": day.isoformat(),
                        "sessions": counts[day],
                        "inside": first <= day <= today,
                        "today": day == today,
                    }
                    for day in days
                ],
            }
        )
        monday += 7 * DAY
    return found


def _young(history: StretchHistory, now: dt.datetime) -> dt.date | None:
    """The day of the log's first session, when that is inside the 28 days."""
    if history.first is None or history.first <= now - WINDOW:
        return None
    return history.first.date()


def _is_there(db_path: Path | str) -> bool:
    try:
        return Path(db_path).exists()
    except (OSError, ValueError):
        return True  # it cannot be looked at: not the same as «no log yet»
