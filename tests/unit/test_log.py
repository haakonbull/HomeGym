"""The session log records only what actually happened.

The log writes to a SQLite file; tests point it at a throwaway database under
``tmp_path`` and read the rows back with a plain ``sqlite3`` connection, so they
assert the persisted record rather than the log's internal state. What the log
*refuses* to record — a skipped or interrupted exercise, a session on an
unwritable database — is asserted as carefully as what it does record.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from homegym import log as log_module
from homegym.log import SessionLog, read_history
from homegym.stretch_history import read_stretch_history_checked

T0 = dt.datetime(2026, 8, 9, 18, 0, 0)


def _read(db):
    conn = sqlite3.connect(db)
    try:
        sessions = conn.execute(
            "SELECT id, workout, started_at, ended_at FROM sessions ORDER BY id"
        ).fetchall()
        exercises = conn.execute(
            "SELECT session_id, name FROM completed_exercises ORDER BY position"
        ).fetchall()
    finally:
        conn.close()
    return sessions, exercises


def test_records_the_session_and_each_completed_exercise(tmp_path):
    db = tmp_path / "log.sqlite3"
    log = SessionLog(db)
    log.start("Monday", T0)
    log.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    log.record_exercise("deadlift", T0 + dt.timedelta(minutes=11))
    log.finish(T0 + dt.timedelta(minutes=12))

    assert log.failure is None
    sessions, exercises = _read(db)
    assert len(sessions) == 1
    _id, workout, started_at, ended_at = sessions[0]
    assert workout == "Monday"
    assert started_at == T0.isoformat()
    assert ended_at is not None  # a finished session carries an end time
    assert [name for _session_id, name in exercises] == ["prepare", "deadlift"]


def test_a_skipped_or_still_running_exercise_is_never_recorded(tmp_path):
    # Only exercises passed to record_exercise (i.e. run to completion) appear.
    # "deadlift" was skipped past / still running, so it is simply never handed
    # in and cannot be in the log.
    db = tmp_path / "log.sqlite3"
    log = SessionLog(db)
    log.start("Monday", T0)
    log.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    log.finish(T0 + dt.timedelta(minutes=6))

    _sessions, exercises = _read(db)
    names = [name for _session_id, name in exercises]
    assert names == ["prepare"]
    assert "deadlift" not in names


def test_an_unfinished_session_reads_as_unfinished(tmp_path):
    # A restart interrupts the first session before it finishes: its end time
    # stays NULL and it holds only the exercises that completed before the
    # restart, distinct from the second, finished session.
    db = tmp_path / "log.sqlite3"
    first = SessionLog(db)
    first.start("Monday", T0)
    first.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    # no finish(): the process restarted while "deadlift" was still running.

    second = SessionLog(db)
    second.start("Monday", T0 + dt.timedelta(minutes=6))
    second.record_exercise("prepare", T0 + dt.timedelta(minutes=11))
    second.finish(T0 + dt.timedelta(minutes=12))

    sessions, exercises = _read(db)
    assert [ended_at for _id, _w, _s, ended_at in sessions] == [None, sessions[1][3]]
    assert sessions[0][3] is None  # first session never finished
    assert sessions[1][3] is not None  # second session finished
    first_id = sessions[0][0]
    assert [name for sid, name in exercises if sid == first_id] == ["prepare"]


def test_a_nested_path_with_a_missing_parent_is_created_on_first_write(tmp_path):
    # A configured SESSION_LOG_PATH may point deep inside folders that do not
    # exist yet on a first run. The log creates the parent directory before
    # connecting, so the session is recorded and the database file appears rather
    # than the log degrading silently.
    db = tmp_path / "deeply" / "nested" / "dir" / "log.sqlite3"
    log = SessionLog(db)
    log.start("Monday", T0)
    log.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    log.finish(T0 + dt.timedelta(minutes=6))

    assert log.failure is None
    assert db.exists()
    sessions, exercises = _read(db)
    assert len(sessions) == 1
    assert [name for _session_id, name in exercises] == ["prepare"]


def test_an_unwritable_database_degrades_quietly_and_reports_afterwards(tmp_path):
    # A path whose parent cannot be made a directory (here it is really a file)
    # cannot be opened even after the mkdir attempt. The whole session must
    # proceed without raising, nothing is written, and the failure surfaces only
    # afterwards through .failure.
    blocker = tmp_path / "not_a_dir"
    blocker.write_bytes(b"i am a file, not a folder")
    db = blocker / "log.sqlite3"  # parent is a file, so mkdir/connect must fail
    log = SessionLog(db)
    log.start("Monday", T0)  # does not raise
    log.record_exercise("prepare", T0)  # does not raise
    log.finish(T0)  # does not raise

    assert log.failure is not None
    assert not db.exists()


# --- Reading the log back: the training history ------------------------------


def _seed_two_sessions(db):
    # A finished Monday (prepare + deadlift) and a later, unfinished Tuesday
    # (deadlift only) — enough to exercise both levels of detail and the
    # finished/unfinished distinction.
    first = SessionLog(db)
    first.start("Monday", T0)
    first.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    first.record_exercise("deadlift", T0 + dt.timedelta(minutes=11))
    first.finish(T0 + dt.timedelta(minutes=12))

    second = SessionLog(db)
    second.start("Tuesday", T0 + dt.timedelta(days=1))
    second.record_exercise("deadlift", T0 + dt.timedelta(days=1, minutes=6))
    # no finish(): interrupted before it ended.


def test_history_reports_sessions_over_time_and_per_exercise_totals(tmp_path):
    db = tmp_path / "log.sqlite3"
    _seed_two_sessions(db)

    history = read_history(db)

    assert not history.is_empty
    # Sessions read oldest-first, as a timeline.
    assert [s.workout for s in history.sessions] == ["Monday", "Tuesday"]
    monday, tuesday = history.sessions
    assert monday.exercise_count == 2 and monday.finished is True
    assert tuesday.exercise_count == 1 and tuesday.finished is False
    assert monday.started_at == T0.isoformat()
    # Totals aggregate the one movement across both sessions, busiest first.
    totals = {t.name: t.count for t in history.exercise_totals}
    assert totals == {"deadlift": 2, "prepare": 1}
    assert history.exercise_totals[0].name == "deadlift"  # busiest first


def test_history_reports_volume_over_time_bucketed_by_day(tmp_path):
    # The volume-over-time trend: the completed exercises are bucketed by the
    # calendar day they were recorded, oldest day first. Monday recorded two on
    # 2026-08-09; Tuesday recorded one on 2026-08-10.
    db = tmp_path / "log.sqlite3"
    _seed_two_sessions(db)

    history = read_history(db)

    assert [v.day for v in history.volume_over_time] == ["2026-08-09", "2026-08-10"]
    volume = {v.day: v.exercise_count for v in history.volume_over_time}
    assert volume == {"2026-08-09": 2, "2026-08-10": 1}


def test_history_of_a_missing_log_is_empty_and_creates_no_file(tmp_path):
    # A first run has no history; asking for it must not conjure a database.
    db = tmp_path / "never_created.sqlite3"
    history = read_history(db)
    assert history.is_empty
    assert history.sessions == () and history.exercise_totals == ()
    assert not db.exists()


def test_history_of_an_empty_or_unreadable_log_is_empty(tmp_path):
    # A file that exists but holds no session tables (e.g. touched but never
    # written) reads as no history rather than raising.
    db = tmp_path / "empty.sqlite3"
    db.write_bytes(b"")
    history = read_history(db)
    assert history.is_empty
    assert db.read_bytes() == b""
    assert "no such table" in history.problem  # said, not taken for a new log


def test_a_log_left_in_the_middle_of_a_write_is_said_in_plain_words(tmp_path):
    log = tmp_path / "log.sqlite3"
    _seed_two_sessions(log)
    left = tmp_path / "left.sqlite3"
    conn = sqlite3.connect(log, isolation_level=None)
    # So small a cache that the write reaches the file before it is done.
    conn.execute("PRAGMA cache_size = 1")
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany(
        "INSERT INTO sessions (workout, started_at) VALUES (?, '2026-08-11T18:00:00')",
        [("Legs" * 100,)] * 1000,
    )
    shutil.copy(log, left)
    shutil.copy(f"{log}-journal", f"{left}-journal")
    conn.execute("ROLLBACK")
    conn.close()

    says = (
        f"the session log {left} cannot be read: it was left in the middle of a "
        "write, as after a power cut. The next workout puts it right"
    )
    assert read_history(left).problem == says
    now = dt.datetime(2026, 8, 12)
    assert read_stretch_history_checked(left, now)[1] == says
    # And so it does.
    SessionLog(left).start("Legs", now)
    history = read_history(left)
    assert history.problem is None and len(history.sessions) == 3


@pytest.mark.parametrize(
    "path, uri",
    [
        ("C:/a b/#1 %20.sqlite3", "file:///C:/a%20b/%231%20%2520.sqlite3?mode=ro"),
        ("//server/share/a.sqlite3", "file:////server/share/a.sqlite3?mode=ro"),
    ],
)
@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_a_log_on_the_network_has_no_server_in_front_of_its_path(
    monkeypatch, path, uri
):
    # SQLite refuses «file://server/share/...», where the server is an authority.
    asked = []
    monkeypatch.setattr(Path, "resolve", lambda self: self)
    monkeypatch.setattr(log_module.sqlite3, "connect", lambda t, uri: asked.append(t))
    log_module.open_read_only(Path(path))
    assert asked == [uri]


def test_only_a_log_that_is_there_can_be_a_problem(tmp_path):
    assert read_history(tmp_path / "none.sqlite3").problem is None
    db = tmp_path / "log.sqlite3"
    _seed_two_sessions(db)
    before = db.read_bytes()
    assert read_history(db).problem is None
    assert db.read_bytes() == before
    damaged = tmp_path / "damaged.sqlite3"
    damaged.write_bytes(b"not a database" * 100)
    assert "not a database" in read_history(damaged).problem


def test_history_to_dict_is_json_friendly(tmp_path):
    import json

    db = tmp_path / "log.sqlite3"
    _seed_two_sessions(db)
    payload = json.loads(json.dumps(read_history(db).to_dict()))
    assert payload["empty"] is False
    assert [s["workout"] for s in payload["sessions"]] == ["Monday", "Tuesday"]
    assert {t["name"]: t["count"] for t in payload["exercise_totals"]} == {
        "deadlift": 2,
        "prepare": 1,
    }
    assert {v["day"]: v["exercise_count"] for v in payload["volume_over_time"]} == {
        "2026-08-09": 2,
        "2026-08-10": 1,
    }


# --- Completed stretches: what weekly frequency counts against --------------------

# The log as it was written before completed_stretches existed: the two tables
# exactly as the old code created them.
_OLD_SCHEMA = """
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workout TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE completed_exercises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    completed_at TEXT NOT NULL
);
"""


def _stretches(db):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT session_id, position, stretch_set, stretch_row, name, "
            "completed_at FROM completed_stretches ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


def _master(db):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    finally:
        conn.close()


def _sequence(db):
    conn = sqlite3.connect(db)
    try:
        return [name for (name,) in conn.execute("SELECT name FROM sqlite_sequence")]
    finally:
        conn.close()


def _dump(db, tables):
    """Each table's CREATE statement and every row, to compare before and after."""
    conn = sqlite3.connect(db)
    try:
        return {
            table: (
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE name = ?", (table,)
                ).fetchone(),
                conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall(),
            )
            for table in tables
        }
    finally:
        conn.close()


def test_records_each_completed_stretch_with_its_set_and_row(tmp_path):
    db = tmp_path / "log.sqlite3"
    log = SessionLog(db)
    log.start("Monday", T0, "Everyday")
    log.record_stretch("neck rolls", "neck rolls", T0 + dt.timedelta(minutes=3))
    log.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    log.record_stretch(
        "calf left", "calf [left && right]", T0 + dt.timedelta(minutes=6)
    )
    log.finish(T0 + dt.timedelta(minutes=12))
    assert log.failure is None

    assert _stretches(db) == [
        (1, 1, "Everyday", "neck rolls", "neck rolls", "2026-08-09T18:03:00"),
        (
            1,
            2,
            "Everyday",
            "calf [left && right]",
            "calf left",
            "2026-08-09T18:06:00",
        ),
    ]
    # Exercises are recorded as before, numbered on their own.
    assert _read(db)[1] == [(1, "prepare")]


def test_a_session_with_no_stretch_set_records_its_stretches_without_one(tmp_path):
    db = tmp_path / "log.sqlite3"
    log = SessionLog(db)
    log.start("Monday", T0)
    log.record_stretch("neck rolls", "neck rolls", T0)
    assert _stretches(db)[0][2] is None


def test_a_stretch_before_start_or_after_a_failure_is_not_recorded(tmp_path):
    db = tmp_path / "log.sqlite3"
    SessionLog(db).record_stretch("neck rolls", "neck rolls", T0)
    assert not db.exists()

    blocked = tmp_path / "blocked"
    blocked.mkdir()
    log = SessionLog(blocked)  # a directory: every write fails
    log.start("Monday", T0, "Everyday")
    log.record_stretch("neck rolls", "neck rolls", T0)
    assert log.failure is not None


def test_an_older_log_gains_the_stretch_table_and_keeps_everything_it_had(tmp_path):
    db = tmp_path / "log.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(_OLD_SCHEMA)
    conn.execute(
        "INSERT INTO sessions (workout, started_at, ended_at) VALUES (?, ?, ?)",
        ("Legs", "2026-08-01T18:00:00", "2026-08-01T19:00:00"),
    )
    conn.execute(
        "INSERT INTO sessions (workout, started_at) VALUES (?, ?)",
        ("Legs", "2026-08-02T18:00:00"),
    )
    conn.execute(
        "INSERT INTO completed_exercises (session_id, position, name, completed_at) "
        "VALUES (1, 1, 'squats', '2026-08-01T18:10:00')"
    )
    conn.commit()
    conn.close()
    before = _dump(db, ("sessions", "completed_exercises"))
    master_before = _master(db)
    sequence_before = _sequence(db)
    # The old log reads as it always did.
    assert len(read_history(db).sessions) == 2

    log = SessionLog(db)
    log.start("Monday", T0, "Everyday")
    log.record_stretch("neck rolls", "neck rolls", T0)
    log.record_exercise("prepare", T0)
    log.finish(T0)
    assert log.failure is None

    after = _dump(db, ("sessions", "completed_exercises"))
    # The old tables are created exactly as before; their old rows are untouched
    # and the new session is simply appended.
    for table in ("sessions", "completed_exercises"):
        assert after[table][0] == before[table][0]
        assert after[table][1][: len(before[table][1])] == before[table][1]
    assert len(after["sessions"][1]) == 3
    assert _stretches(db) == [
        (3, 1, "Everyday", "neck rolls", "neck rolls", "2026-08-09T18:00:00")
    ]
    assert [s.workout for s in read_history(db).sessions] == ["Legs", "Legs", "Monday"]
    # The schema gains the one table and nothing else: no index, no trigger,
    # no view, and every old entry is as it was.
    added = [entry for entry in _master(db) if entry not in master_before]
    assert [(kind, name) for kind, name, _sql in added] == [
        ("table", "completed_stretches")
    ]
    assert set(master_before) <= set(_master(db))
    # sqlite_sequence keeps one counter per AUTOINCREMENT table, as before.
    assert set(_sequence(db)) == set(sequence_before) | {"completed_stretches"}


def _whole_session(log):
    """Start, one stretch, two exercises, a second stretch and the finish, as a
    run writes them."""
    log.start("Monday", T0, "Everyday")
    log.record_stretch("neck rolls", "neck rolls", T0 + dt.timedelta(minutes=3))
    log.record_exercise("prepare", T0 + dt.timedelta(minutes=5))
    log.record_stretch("calf", "calf", T0 + dt.timedelta(minutes=6))
    log.record_exercise("deadlift", T0 + dt.timedelta(minutes=11))
    log.finish(T0 + dt.timedelta(minutes=12))


def test_a_stretch_table_of_another_shape_never_costs_the_session(tmp_path):
    # A log whose completed_stretches has other columns: IF NOT EXISTS leaves
    # it, and every stretch insert fails.
    db = tmp_path / "log.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE completed_stretches (id INTEGER PRIMARY KEY, x TEXT)")
    conn.commit()
    conn.close()

    log = SessionLog(db)
    _whole_session(log)

    sessions, exercises = _read(db)
    assert [(s[1], s[3]) for s in sessions] == [("Monday", "2026-08-09T18:12:00")]
    assert exercises == [(1, "prepare"), (1, "deadlift")]
    assert log.failure is not None
    assert "completed stretches not recorded" in log.failure
    # The other table is left as it was.
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT * FROM completed_stretches").fetchall() == []
    finally:
        conn.close()


class _LockedForStretches(sqlite3.Connection):
    """A connection that finds the database locked when a stretch is
    written, as another process holding a write lock would."""

    def execute(self, sql, *args):
        if "completed_stretches" in sql and not sql.lstrip().startswith("CREATE"):
            raise sqlite3.OperationalError("database is locked")
        return super().execute(sql, *args)


def test_a_locked_database_during_a_stretch_write_never_costs_the_session(
    tmp_path, monkeypatch
):
    db = tmp_path / "log.sqlite3"
    real_connect = sqlite3.connect
    monkeypatch.setattr(
        log_module.sqlite3,
        "connect",
        lambda path, **kw: real_connect(path, factory=_LockedForStretches, **kw),
    )
    log = SessionLog(db)
    _whole_session(log)
    monkeypatch.undo()

    sessions, exercises = _read(db)
    assert sessions[0][3] == "2026-08-09T18:12:00"  # finished
    assert exercises == [(1, "prepare"), (1, "deadlift")]
    assert log.failure == (
        "session log: completed stretches not recorded: database is locked"
    )
    assert _stretches(db) == []


def test_a_session_whose_first_write_is_not_kept_was_not_recorded(
    tmp_path, monkeypatch
):
    # The row is written, and then the commit fails, as on a full disk.
    real = sqlite3.connect

    class Full(sqlite3.Connection):
        def commit(self):
            raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(sqlite3, "connect", lambda path: real(path, factory=Full))
    log = SessionLog(tmp_path / "log.sqlite3")
    assert log.trouble is None
    _whole_session(log)
    assert log.trouble.startswith(
        "This training was not recorded: database or disk is full. The training log is "
    )


def test_when_only_the_end_is_lost_it_says_only_that(tmp_path):
    log = SessionLog(tmp_path / "log.sqlite3")
    log.start("Monday", T0)
    log.record_exercise("prepare", T0)
    log._db_path = tmp_path  # a directory: the next write fails
    log.finish(T0)
    assert log.trouble.startswith(
        "Only the end time of this training was not recorded: unable"
    )
    assert "Close any program" in log.trouble


def test_a_log_that_was_moved_away_is_told_as_that(tmp_path):
    db = tmp_path / "log.sqlite3"
    log = SessionLog(db)
    log.start("Monday", T0)
    db.rename(tmp_path / "moved.sqlite3")
    log.record_exercise("prepare", T0)
    log.finish(T0)
    assert log.trouble == (
        f"This training was only partly recorded: {db} is gone. If you moved the "
        f"log, move it back. Otherwise the next session begins a new one."
    )


def test_a_session_failure_is_reported_over_a_stretch_failure(tmp_path):
    db = tmp_path / "log.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE completed_stretches (id INTEGER PRIMARY KEY, x TEXT)")
    conn.commit()
    conn.close()
    log = SessionLog(db)
    log.start("Monday", T0, "Everyday")
    log.record_stretch("neck rolls", "neck rolls", T0)
    assert "completed stretches not recorded" in log.failure
    assert log.trouble.startswith("Not all the stretches of this training were")
    log._db_path = tmp_path  # a directory: the next write degrades the log
    log.record_exercise("prepare", T0)
    assert log.trouble.startswith("This training was only partly recorded: unable")
    assert log.failure.startswith("session log unavailable")
    assert "completed stretches" not in log.failure


@pytest.mark.parametrize(
    "taken_by",
    [
        "CREATE INDEX completed_stretches ON sessions (workout)",
        "CREATE VIEW completed_stretches AS SELECT * FROM sessions",
    ],
)
def test_a_stretch_table_that_cannot_be_made_never_costs_the_session(
    tmp_path, taken_by
):
    # Another object already has the table's name, so even IF NOT EXISTS
    # fails: only the stretch rows are lost.
    db = tmp_path / "log.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(_OLD_SCHEMA)
    conn.execute(taken_by)
    conn.commit()
    conn.close()

    log = SessionLog(db)
    _whole_session(log)

    sessions, exercises = _read(db)
    assert [(s[1], s[3]) for s in sessions] == [("Monday", "2026-08-09T18:12:00")]
    assert exercises == [(1, "prepare"), (1, "deadlift")]
    assert "completed stretches not recorded" in log.failure
