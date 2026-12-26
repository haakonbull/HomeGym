"""Weekly frequency's read of the session log: sessions per week and the
stretches done.

Every log here is built under ``tmp_path``, with the real :class:`SessionLog`
or with plain SQL for a log the old code wrote. The reader must never write:
each test that reads an existing file checks its bytes are unchanged.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3

import pytest

from homegym.log import SessionLog
from homegym.stretch_history import (
    EMPTY,
    StretchHistory,
    read_stretch_history,
    read_stretch_history_checked,
)

NOW = dt.datetime(2026, 12, 22, 12, 0, 0)
DAY = dt.timedelta(days=1)
HOUR = dt.timedelta(hours=1)


def _session(db, start, exercises=1, stretches=(), finished=True):
    """One row in ``sessions``, the way a run writes it."""
    log = SessionLog(db)
    log.start("Legs", start, "Everyday")
    for n in range(exercises):
        log.record_exercise(f"exercise {n}", start + n * dt.timedelta(minutes=5))
    for row in stretches:
        log.record_stretch(row, row, start)
    if finished:
        log.finish(start + HOUR)
    assert log.failure is None


def _read(db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    history = read_stretch_history(db, NOW)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    return history


def test_a_missing_log_is_empty_and_is_not_created(tmp_path):
    db = tmp_path / "log.sqlite3"
    assert read_stretch_history(db, NOW) == EMPTY
    assert not db.exists()
    assert EMPTY.sessions_per_week == 1.0
    assert EMPTY.done_since("neck rolls", NOW - 7 * DAY) == 0


@pytest.mark.parametrize(
    "content", [b"", b"not a database at all, just some bytes" * 100]
)
def test_an_empty_or_unreadable_log_is_empty(tmp_path, content):
    db = tmp_path / "log.sqlite3"
    db.write_bytes(content)
    assert _read(db) == EMPTY


def test_a_folder_in_the_logs_place_is_not_called_missing(tmp_path):
    db = tmp_path / "log.sqlite3"
    db.mkdir()
    history, why = read_stretch_history_checked(db, NOW)
    assert history == EMPTY
    assert why == f"the session log {db} cannot be read: it is not a file"


def test_a_log_with_no_sessions_is_empty(tmp_path):
    db = tmp_path / "log.sqlite3"
    SessionLog(db).start("Legs", NOW + DAY)  # only a row after now
    assert _read(db) == EMPTY


def test_eight_occasions_in_four_weeks_are_two_a_week(tmp_path):
    db = tmp_path / "log.sqlite3"
    _session(db, NOW - 60 * DAY)  # long before the window: only the span
    for days in range(1, 29, 3)[:8]:
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == pytest.approx(2.0)


def test_a_restart_within_three_hours_is_the_same_occasion(tmp_path):
    db = tmp_path / "log.sqlite3"
    _session(db, NOW - 40 * DAY)
    for days in range(1, 9):
        start = NOW - days * DAY - 8 * HOUR
        _session(db, start, finished=False)
        _session(db, start + 2 * HOUR)  # a restart: the same occasion
        if days <= 4:
            _session(db, start + 5 * HOUR)  # three hours after the last row
    # 8 occasions with a restart and 4 more: 12 in four weeks, not 20.
    assert _read(db).sessions_per_week == pytest.approx(12 / 4)


def test_a_stopped_occasion_counts_and_one_with_no_exercise_does_not(tmp_path):
    db = tmp_path / "log.sqlite3"
    _session(db, NOW - 40 * DAY)
    for days in range(1, 9):
        _session(db, NOW - days * DAY, exercises=1, finished=False)  # stopped
    for days in range(10, 14):
        _session(db, NOW - days * DAY, exercises=0)  # nothing completed
    assert _read(db).sessions_per_week == pytest.approx(8 / 4)


def test_a_young_log_is_divided_by_the_days_it_covers(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in (14, 10, 6, 2):
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == pytest.approx(4 / 2)


def test_a_log_younger_than_a_week_counts_as_a_week(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in (3, 2, 1):
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == pytest.approx(3.0)


def test_after_a_long_break_it_is_one_a_week(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in range(40, 70, 2):
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == 1.0


def test_done_counts_each_occasion_once_and_matches_names_loosely(tmp_path):
    db = tmp_path / "log.sqlite3"
    first = NOW - 9 * DAY
    _session(db, first, stretches=("Neck  Rolls",), finished=False)
    _session(db, first + HOUR, stretches=("neck rolls",))  # after a restart
    second = NOW - 3 * DAY
    _session(db, second, stretches=("neck rolls", "calf // [left && right]"))
    history = _read(db)
    assert history.done["neck rolls"] == (first, second)
    assert history.done_since("NECK ROLLS", NOW - 7 * DAY) == 1
    assert history.done_since("neck rolls", NOW - 14 * DAY) == 2
    assert history.done_since("calf // [left && right]", NOW - 7 * DAY) == 1
    assert history.done_since("hamstrings", NOW - 70 * DAY) == 0


def test_a_log_from_before_the_stretch_table_still_gives_sessions_per_week(
    tmp_path,
):
    db = tmp_path / "log.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT,
            workout TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT);
        CREATE TABLE completed_exercises (id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL, position INTEGER NOT NULL,
            name TEXT NOT NULL, completed_at TEXT NOT NULL);
        """
    )
    for n, days in enumerate((30, 20, 12, 8, 4, 1), 1):
        start = (NOW - days * DAY).isoformat()
        conn.execute(
            "INSERT INTO sessions (workout, started_at) VALUES ('Legs', ?)", (start,)
        )
        conn.execute(
            "INSERT INTO completed_exercises (session_id, position, name, "
            "completed_at) VALUES (?, 1, 'squats', ?)",
            (n, start),
        )
    conn.commit()
    conn.close()
    history = _read(db)
    assert history.sessions_per_week == pytest.approx(5 / 4)
    assert dict(history.done) == {}
    # Reading did not add the table the writer adds.
    conn = sqlite3.connect(db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    assert "completed_stretches" not in tables


def test_a_start_time_the_log_never_writes_is_left_out(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in (3, 2):
        _session(db, NOW - days * DAY)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO sessions (workout, started_at) VALUES ('Legs', 'yesterday')"
    )
    conn.execute(
        "INSERT INTO sessions (workout, started_at) VALUES ('Legs', ?)",
        ((NOW - DAY).isoformat() + "+00:00",),
    )
    conn.commit()
    conn.close()
    assert _read(db).sessions_per_week == pytest.approx(2.0)


def test_the_history_is_a_plain_value():
    assert StretchHistory() == EMPTY
    with pytest.raises(TypeError):
        EMPTY.done["neck rolls"] = ()  # type: ignore[index]


def test_rows_two_hours_apart_chain_into_one_occasion(tmp_path):
    # Each row is 2 h after the previous one, so all six are one occasion,
    # though the last starts 10 h after the first.
    db = tmp_path / "log.sqlite3"
    first = NOW - 3 * DAY
    for hours in range(0, 12, 2):
        _session(db, first + hours * HOUR, stretches=("neck rolls",))
    history = _read(db)
    assert history.done["neck rolls"] == (first,)
    assert history.sessions_per_week == pytest.approx(1 / 1)  # 1 in 7 days


def test_a_row_exactly_28_days_old_is_inside_the_window(tmp_path):
    db = tmp_path / "log.sqlite3"
    _session(db, NOW - 40 * DAY, exercises=0)
    for days in (28, 21, 14, 7, 1):
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == pytest.approx(5 / 4)


def test_a_log_exactly_seven_days_old_is_divided_by_one_week(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in (7, 5, 3, 1):
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == pytest.approx(4.0)


def test_the_span_starts_at_the_first_row_even_with_no_exercise(tmp_path):
    db = tmp_path / "log.sqlite3"
    _session(db, NOW - 14 * DAY, exercises=0)  # not counted, but starts the span
    for days in (6, 4, 2, 1):
        _session(db, NOW - days * DAY)
    assert _read(db).sessions_per_week == pytest.approx(4 / 2)


@pytest.mark.parametrize("folder", ["with space", "hash#mark", "what?mark"])
def test_a_path_with_uri_characters_is_read(tmp_path, folder):
    try:
        (tmp_path / folder).mkdir()
    except OSError:
        pytest.skip(f"this file system has no folder named {folder!r}")
    db = tmp_path / folder / "log #1.sqlite3"
    for days in (3, 2, 1):
        _session(db, NOW - days * DAY, stretches=("neck rolls",))
    history = _read(db)
    assert history.sessions_per_week == pytest.approx(3.0)
    assert len(history.done["neck rolls"]) == 3


def test_a_read_leaves_no_journal_wal_or_shm_file(tmp_path):
    folder = tmp_path / "logs"
    db = folder / "log.sqlite3"
    for days in (3, 2, 1):
        _session(db, NOW - days * DAY, stretches=("neck rolls",))
    before = sorted(p.name for p in folder.iterdir())
    assert before == ["log.sqlite3"]
    _read(db)
    assert sorted(p.name for p in folder.iterdir()) == before


def test_an_aware_now_is_taken_as_local_time(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in (3, 2, 1):
        _session(db, NOW - days * DAY)
    aware = NOW.astimezone()  # the same instant, with the local zone
    assert read_stretch_history(db, aware) == read_stretch_history(db, NOW)


def test_a_path_that_cannot_be_checked_reads_as_empty(tmp_path, monkeypatch):
    def denied(self):
        raise PermissionError("access denied")

    monkeypatch.setattr(type(tmp_path), "is_file", denied)
    assert read_stretch_history(tmp_path / "log.sqlite3", NOW) == EMPTY
