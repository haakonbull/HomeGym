"""The session log: what was actually trained, in a local SQLite file.

The log is a by-product of running a session, never a chore attached to it:
:meth:`SessionLog.start` opens a session, :meth:`SessionLog.record_exercise`
is called for each exercise and :meth:`SessionLog.record_stretch` for each
stretch **once it has run to completion**, and :meth:`SessionLog.finish` closes
the session. Nothing is ever typed, confirmed or corrected by hand.

**Only completed items are recorded.** ``record_exercise`` and
``record_stretch`` are the only ways a row reaches the log, and the runner calls
them only after an exercise's whole interval, or a stretch's whole hold, has
elapsed. A skipped exercise, or one still running when the session is
restarted, is simply never passed in, so it cannot appear — the log records
training, not intentions.

**The log never blocks training.** Every write opens its own connection and
swallows any :class:`sqlite3.Error` or :class:`OSError`: a database that is
missing, locked, or unwritable degrades the log to a no-op for the rest of the
run and is reported afterwards through :attr:`failure`, rather than raising in
the middle of a workout. Recording training is worth less than doing it.

SQLite is in the standard library, so this adds no dependency.

The same module reads the log back: :func:`read_history` returns the
:class:`TrainingHistory` the history page renders, degrading to an empty
history rather than raising when the database is missing, empty or
unreadable — so the page always renders.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

# Two levels of detail: one row per session (which workout, when it started,
# when it ended) and one row per completed exercise inside it; and, beside the
# exercises, one row per completed stretch (which stretch set, which row of it,
# the part spoken), which weekly frequency counts against.
#
# Every table is created with IF NOT EXISTS when a session starts, so a log
# written before a table existed gains it on its next session and keeps every
# row it already had. A new table is only ever added this way: no existing
# table, column or row is changed. Every table keys on AUTOINCREMENT like the
# first two, so ``sqlite_sequence`` keeps one counter row per table, as it
# already does for them.
#
# ``stretch_row`` is the stretch-set row's cell text, as written (the row's
# identity), not the sheet row number that ``StretchRow.row`` in content.py
# holds. ``name`` is the part spoken. ``ended_at`` is
# left NULL until the session finishes, so a session interrupted by a restart
# is visibly unfinished rather than silently indistinguishable from a whole one.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workout TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS completed_exercises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    completed_at TEXT NOT NULL
);
"""

# Created in a write of its own, after the session row: a log where this
# cannot be made (an index or a view already has the name) loses only the
# stretch rows, never the session.
_STRETCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS completed_stretches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    position INTEGER NOT NULL,
    stretch_set TEXT,
    stretch_row TEXT NOT NULL,
    name TEXT NOT NULL,
    completed_at TEXT NOT NULL
);
"""


class _Gone(FileNotFoundError):
    """The log was there, and is not any more."""


class SessionLog:
    """Writes one training session to a SQLite database, degrading quietly.

    Construct with the database path, then call :meth:`start` once, then
    :meth:`record_exercise` for each exercise that ran to completion, then
    :meth:`finish` once. If any write fails the log stops trying for the rest of
    the session and records the reason in :attr:`failure`; every method is safe
    to keep calling afterwards and simply does nothing. :meth:`record_stretch`
    is the exception: its failure stops only the stretch rows.

    With ``must_exist`` the database is never made: for a run after a restart,
    when the log was there before (:func:`.main._speak_and_record`).
    """

    def __init__(self, db_path: Path | str, must_exist: bool = False) -> None:
        self._db_path = Path(db_path)
        self._must_exist = must_exist
        self._session_id: int | None = None
        self._stretch_set: str | None = None
        self._failure: str | None = None
        self._degraded = False
        # Stretches are a side record: a failure to write one stops only the
        # stretch rows, never the session or its exercises.
        self._stretch_failure: str | None = None
        # The error behind the failure that is told.
        self._reason: str | None = None
        # The log was moved away; and all but the last write went well.
        self._gone = False
        self._only_the_end = False

    def start(
        self,
        workout: str,
        started_at: dt.datetime,
        stretch_set: str | None = None,
    ) -> None:
        """Open a session for ``workout``, remembering its row id for the
        exercises and stretches that follow, and ``stretch_set`` for the
        stretches. A failure to open the session degrades the whole log; a
        failure to make the stretch table stops only the stretch rows."""
        self._stretch_set = stretch_set

        def op(conn: sqlite3.Connection) -> None:
            conn.executescript(_SCHEMA)
            cursor = conn.execute(
                "INSERT INTO sessions (workout, started_at) VALUES (?, ?)",
                (workout, started_at.isoformat()),
            )
            self._session_id = cursor.lastrowid

        self._write(op)
        if self._degraded:
            self._session_id = None  # the row was never kept
        if self._session_id is not None:
            self._write(lambda conn: conn.executescript(_STRETCH_SCHEMA), stretch=True)

    def record_exercise(self, name: str, completed_at: dt.datetime) -> None:
        """Record one exercise that ran to completion. A no-op if the session
        never opened (its start failed) or the log has since degraded."""
        if self._session_id is None:
            return
        session_id = self._session_id

        def op(conn: sqlite3.Connection) -> None:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM completed_exercises WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            conn.execute(
                "INSERT INTO completed_exercises "
                "(session_id, position, name, completed_at) VALUES (?, ?, ?, ?)",
                (session_id, count + 1, name, completed_at.isoformat()),
            )

        self._write(op)

    def record_stretch(self, name: str, row: str, completed_at: dt.datetime) -> None:
        """Record one stretch that ran to completion: ``name`` is the part
        spoken, ``row`` the stretch-set row it came from as its cell is
        written. A no-op if the session never opened or the log has since
        degraded. A failure here stops only the stretch rows: the session and
        its exercises go on being recorded."""
        if self._session_id is None or self._stretch_failure is not None:
            return
        session_id = self._session_id
        stretch_set = self._stretch_set

        def op(conn: sqlite3.Connection) -> None:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM completed_stretches WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            conn.execute(
                "INSERT INTO completed_stretches "
                "(session_id, position, stretch_set, stretch_row, name, completed_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    count + 1,
                    stretch_set,
                    row,
                    name,
                    completed_at.isoformat(),
                ),
            )

        self._write(op, stretch=True)

    def finish(self, ended_at: dt.datetime) -> None:
        """Stamp the session's end time. A session that is never finished (a
        restart mid-run) keeps its NULL ``ended_at`` and reads as unfinished."""
        if self._session_id is None:
            return
        session_id = self._session_id

        def op(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE sessions SET ended_at = ? WHERE id = ?",
                (ended_at.isoformat(), session_id),
            )

        whole = self.failure is None
        self._write(op)
        self._only_the_end = whole and self._degraded

    @property
    def failure(self) -> str | None:
        """A one-line description of why logging degraded, or ``None`` if every
        write succeeded. The caller reports this after the session, never during
        it. A failure to record stretches is reported here too, when nothing
        worse happened."""
        return self._failure or self._stretch_failure

    @property
    def trouble(self) -> str | None:
        """The same for the user, as whole sentences: what was not recorded,
        why, and what to do."""
        if self._reason is None:
            return None
        if self._failure is None:
            what = "Not all the stretches of this training were recorded"
        elif self._session_id is None:
            what = "This training was not recorded"
        elif self._only_the_end:
            what = "Only the end time of this training was not recorded"
        else:
            what = "This training was only partly recorded"
        if self._gone:
            return (
                f"{what}: {self._reason}. If you moved the log, move it back. "
                f"Otherwise the next session begins a new one."
            )
        return (
            f"{what}: {self._reason}. The training log is {self._db_path}. "
            f"Close any program that has it open, and check that the disk is "
            f"not full and that files in that folder can be changed."
        )

    def _write(self, op, stretch: bool = False) -> None:
        """Run ``op`` against a fresh connection, committing on success and
        swallowing any database or filesystem error into a degraded state so a
        failing log can never interrupt the session.

        The configured path's parent directory is created first, so a nested
        ``SESSION_LOG_PATH`` whose folder does not exist yet records from the
        first run rather than degrading silently. Creating it is best-effort like
        every other write: a parent that cannot be made (e.g. it is really a
        file) is caught below and degrades the log, never the workout.

        Once the session is recorded, its file must stay: a log that is gone,
        moved away under a running session, is never made again as an empty
        one in its place, which would later pass for the training history.
        ``must_exist`` says the same of a session not recorded yet.

        A ``stretch`` write that fails sets only the stretch failure, so the
        session row and its exercises are still recorded."""
        if self._degraded:
            return
        conn = None
        try:
            recorded = self._must_exist or self._session_id is not None
            if recorded and not self._db_path.exists():
                raise _Gone(f"{self._db_path} is gone")
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path)
            op(conn)
            conn.commit()
        except (sqlite3.Error, OSError) as exc:
            if stretch:
                self._stretch_failure = (
                    f"session log: completed stretches not recorded: {exc}"
                )
                self._reason, self._gone = str(exc), isinstance(exc, _Gone)
                return
            self._degraded = True
            self._reason, self._gone = str(exc), isinstance(exc, _Gone)
            if self._failure is None:
                self._failure = f"session log unavailable, training not recorded: {exc}"
        finally:
            if conn is not None:
                conn.close()


# --- Reading the log back: the training history ---
#
# The history is the log seen from the other side. Where the writer above never
# lets a broken database stop a workout, the reader never lets one stop the
# *view*: a missing, empty or unreadable log simply reads as no history at all,
# so the history page can always render — an empty page for a first-time user is
# a correct answer, not an error.


@dataclass(frozen=True)
class SessionSummary:
    """One recorded session, rolled up for the history: which workout, when it
    started and ended (``ended_at`` is ``None`` for a session interrupted before
    it finished), and how many exercises ran to completion inside it."""

    workout: str
    started_at: str
    ended_at: str | None
    exercise_count: int

    @property
    def finished(self) -> bool:
        return self.ended_at is not None


@dataclass(frozen=True)
class ExerciseTotal:
    """How much of one movement has been trained across every recorded session
    — the count of completed occurrences of ``name``."""

    name: str
    count: int


@dataclass(frozen=True)
class VolumePoint:
    """One point on the volume-over-time trend: how many exercises ran to
    completion on one calendar ``day`` across every session that day. ``day``
    is an ISO date string (``YYYY-MM-DD``); the points read oldest-first so the
    trend reads left-to-right as a timeline."""

    day: str
    exercise_count: int


@dataclass(frozen=True)
class TrainingHistory:
    """The whole read-only history: the sessions trained over time, the
    per-exercise totals across all of them, and the volume trained per day over
    time. The three answer "how often do I train?", "how much have I done of
    this one movement?" and "how is my volume trending over time?"."""

    sessions: tuple[SessionSummary, ...]
    exercise_totals: tuple[ExerciseTotal, ...]
    # Defaulted so an empty history and existing two-field callers keep working;
    # a real ``read_history`` always fills it from the completed-exercise rows.
    volume_over_time: tuple[VolumePoint, ...] = ()
    # Why a log that is there could not be read; the history is then empty.
    problem: str | None = None

    @property
    def is_empty(self) -> bool:
        return not self.sessions and not self.exercise_totals

    def to_dict(self) -> dict:
        """A JSON-friendly view of the history."""
        return {
            "empty": self.is_empty,
            "sessions": [
                {
                    "workout": s.workout,
                    "started_at": s.started_at,
                    "ended_at": s.ended_at,
                    "finished": s.finished,
                    "exercise_count": s.exercise_count,
                }
                for s in self.sessions
            ],
            "exercise_totals": [
                {"name": t.name, "count": t.count} for t in self.exercise_totals
            ],
            "volume_over_time": [
                {"day": v.day, "exercise_count": v.exercise_count}
                for v in self.volume_over_time
            ],
        }


def open_read_only(path: Path) -> sqlite3.Connection:
    """The log at ``path``, opened so that reading it cannot change it."""
    name = quote(path.resolve().as_posix(), safe="/:")
    # The part between «file://» and the next slash names a machine, and SQLite
    # takes none there. So a network path (//server/share/...) keeps both its
    # slashes after an empty one; Path.as_uri would put the server there.
    root = "" if name.startswith("/") else "/"
    return sqlite3.connect(f"file://{root}{name}?mode=ro", uri=True)


def why_not_read(path: Path | str, exc: Exception) -> str:
    """Why the log at ``path`` could not be read, in a few words."""
    why = str(exc)
    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_READONLY_ROLLBACK:
        why = (
            "it was left in the middle of a write, as after a power cut. The next "
            "workout puts it right"
        )
    return f"the session log {path} cannot be read: {why}"


def read_history(db_path: Path | str) -> TrainingHistory:
    """Read the training history back from the SQLite log, degrading to an empty
    history on any problem.

    Read-only and side-effect-free: a database that does not exist yet is left
    uncreated (a first run has no history, and asking for it must not conjure an
    empty file), and a database that is present but empty, locked or unreadable
    reads as no history rather than raising, with ``problem`` saying why — the
    history page must render for a first-time user exactly as it does for one with
    months of sessions. The log is opened read-only.

    Sessions come back oldest-first so the history reads as a timeline; the
    per-exercise totals come back busiest-first; the volume-over-time points come
    back oldest-day-first so the trend reads left-to-right.
    """
    path = Path(db_path)
    if not path.exists():
        return TrainingHistory((), ())

    conn = None
    try:
        conn = open_read_only(path)
        session_rows = conn.execute(
            "SELECT s.workout, s.started_at, s.ended_at, COUNT(c.id) "
            "FROM sessions s "
            "LEFT JOIN completed_exercises c ON c.session_id = s.id "
            "GROUP BY s.id, s.workout, s.started_at, s.ended_at "
            "ORDER BY s.started_at, s.id"
        ).fetchall()
        total_rows = conn.execute(
            "SELECT name, COUNT(*) FROM completed_exercises "
            "GROUP BY name ORDER BY COUNT(*) DESC, name"
        ).fetchall()
        # Bucket completed exercises by the calendar day they were recorded — the
        # volume-over-time trend. ``date()`` reads the day off the stored ISO
        # timestamp; the day-first ordering makes it a timeline.
        volume_rows = conn.execute(
            "SELECT date(completed_at) AS day, COUNT(*) "
            "FROM completed_exercises GROUP BY day ORDER BY day"
        ).fetchall()
    except (sqlite3.Error, OSError, ValueError) as exc:
        return TrainingHistory((), (), problem=why_not_read(path, exc))
    finally:
        if conn is not None:
            conn.close()

    sessions = tuple(
        SessionSummary(
            workout=workout,
            started_at=started_at,
            ended_at=ended_at,
            exercise_count=count,
        )
        for workout, started_at, ended_at, count in session_rows
    )
    totals = tuple(ExerciseTotal(name=name, count=count) for name, count in total_rows)
    volume = tuple(
        VolumePoint(day=day, exercise_count=count) for day, count in volume_rows
    )
    return TrainingHistory(
        sessions=sessions, exercise_totals=totals, volume_over_time=volume
    )
