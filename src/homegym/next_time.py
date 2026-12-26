"""Times for next time: the + and − of a running session.

A click in the session view never changes the session that is running: not
the countdown, not the finish time, not a later exercise. It changes the time
the *next* session reads. Where that time lives is decided here, per line of
the plan:

* an exercise-set row with a time of its own: that time, on the row;
* otherwise, an exercise in the exercise pool: the pool's time, so every set
  that uses the exercise follows (also when the pool has no time yet, and the
  session ran on the fallback);
* otherwise, an exercise that is not in the pool at all: its own row in the
  set, which then gets a time; nothing is added to the pool;
* a stretch-set row with a time of its own: that time, on the row;
* otherwise the stretch pool's time.

A row whose name cell is not one plain name (``//`` or ``&&``) takes no
time for next time, and nor does anything read from a workbook: only a
workout file is written.

The session collects the clicks in memory (:class:`Pending`) and writes them
once, when it ends (:func:`write_pending`), through the same checks as the
editor's save: the whole document is validated, a backup of the file as it
was is kept, the write is atomic, and it is refused when the file changed
between the read and the write. A field is only written when it still holds
what the session read: a time someone changed in the meantime, in the editor
or by hand, is left as it is and reported. Clicks are lost when the process
is killed before the end; that is the price of writing once.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import store
from .content import MalformedWorkbookError, is_blank, normalize_name
from .merge import PlannedStretch, SessionPlan
from .namecell import NameCellError, parse_name_cell
from .resolve import ResolvedWorkout
from .settings import Settings

EXERCISE_ROW = "exercise row"
EXERCISE_POOL = "exercise pool"
STRETCH_ROW = "stretch row"
STRETCH_POOL = "stretch pool"

# A time for next time stays within these bounds, whatever is clicked.
SHORTEST = dt.timedelta(seconds=1)
LONGEST = dt.timedelta(hours=3)

# How many times a write is tried again when the file changed between its
# read and its write.
ATTEMPTS = 3

_TIME = "time"


@dataclass(frozen=True)
class Target:
    """Where a time for next time is written, and what the session read
    there.

    ``read`` is the field as the session read it, None when it was blank;
    ``used`` is the time the session ran with, where a change starts from.

    For a row, ``set_name`` is its set and ``rows_read`` a snapshot of that
    set's rows as the session read them: every field of every row but its
    time. While it is the same, the row is where it was. When it changed,
    a row whose name no other row of the set had (``unique``), and that had
    a time of its own to know it by, is found by its name; any other is not
    guessed, and its change is left. An exercise row's ``row`` is its
    number in the set, from 1. A stretch row's name is unique in its set.

    For a pool entry, ``set_name`` is the set the session ran and
    ``own_read`` how many of its rows with this name had a time of their
    own: a row that gets one meanwhile no longer follows the pool, and the
    report says so."""

    kind: str
    name: str  # the row's name as written, or the pool entry's name
    read: dt.timedelta | None
    used: dt.timedelta
    set_name: str | None = None
    row: int | None = None
    unique: bool = True
    rows_read: tuple = ()
    own_read: int = 0

    @property
    def where(self) -> str:
        """The place, as a report names it."""
        if self.kind == EXERCISE_ROW:
            return f"exercise set {self.set_name!r}, row {self.row} ({self.name})"
        if self.kind == STRETCH_ROW:
            return f"stretch set {self.set_name!r}, {self.name!r}"
        pool = "exercise" if self.kind == EXERCISE_POOL else "stretch"
        return f"the {pool} pool, {self.name!r} (every set that uses it)"

    @property
    def short_where(self) -> str:
        """The place in a few words, as the session view shows it."""
        if self.kind == EXERCISE_ROW:
            if self.read is None:
                return "exercise set row (not in Exercises)"
            return "exercise set row"
        if self.kind == STRETCH_ROW:
            return "stretch set row"
        pool = "Exercises" if self.kind == EXERCISE_POOL else "Stretches"
        return f"default in {pool} (all sets that use it)"


@dataclass(frozen=True)
class PlanTargets:
    """The target of every exercise and every placed stretch of a plan, in
    the plan's order; None where a line takes no time for next time."""

    exercises: tuple[Target | None, ...]
    stretches: tuple[tuple[Target | None, ...], ...]

    @classmethod
    def none(cls, plan: SessionPlan) -> PlanTargets:
        """No targets at all: a session read from a workbook."""
        return cls(
            exercises=tuple(None for _ in plan.exercises),
            stretches=tuple(tuple(None for _ in e.stretches) for e in plan.exercises),
        )


def plan_targets(
    document,
    resolved: ResolvedWorkout,
    plan: SessionPlan,
    stretch_set: str | None,
) -> PlanTargets:
    """The targets of ``plan``, read from ``document``: the workout file as
    the session read it. ``resolved`` is the workout the plan was merged
    from, one exercise per planned exercise, and ``stretch_set`` the stretch
    set its stretches were drawn from (None for no stretches).

    The last exercise has no target: no rest follows it, so it lasts its
    exercise time at most, however much time it is given."""
    exercise_set = _find_set(document, "exercise_sets", resolved.heading)
    stretch_rows = (
        None
        if stretch_set is None
        else _find_set(document, "stretch_sets", stretch_set)
    )
    exercise_pool = _pool(document, "exercises")
    stretch_pool = _pool(document, "stretches")
    exercises = []
    stretches = []
    for resolved_exercise, planned in zip(resolved.exercises, plan.exercises):
        exercises.append(
            _readable(_exercise_target, resolved_exercise, exercise_set, exercise_pool)
        )
        stretches.append(
            tuple(
                _readable(_stretch_target, s, stretch_set, stretch_rows, stretch_pool)
                for s in planned.stretches
            )
        )
    exercises[-1:] = [None]
    return PlanTargets(exercises=tuple(exercises), stretches=tuple(stretches))


def _readable(make, *args) -> Target | None:
    """The target ``make`` finds, or None where a time cannot be read: a
    file the session could run from has none such, but a target is never
    worth a failed session."""
    try:
        return make(*args)
    except _Unreadable:
        return None


def _exercise_target(exercise, set_block, pool) -> Target | None:
    if set_block is None or not exercise.plain_row or exercise.source_row is None:
        return None
    heading, rows = set_block
    number = exercise.source_row
    if not 1 <= number <= len(rows) or not isinstance(rows[number - 1], dict):
        return None
    row = rows[number - 1]
    name = row.get("name")
    if not isinstance(name, str) or normalize_name(name) != normalize_name(
        exercise.name
    ):
        return None  # not the row the session ran from
    unique = _only(rows, name) is not None
    own = _time_of(row)
    entry = None if own is not None else _entry(pool, exercise.name)
    if entry is not None:
        return Target(
            EXERCISE_POOL,
            entry["name"],
            read=_time_of(entry),
            used=exercise.interval,
            set_name=heading,
            own_read=_own_times(rows, entry["name"]),
        )
    # Its own time; or, not in the pool at all, the row itself.
    return Target(
        EXERCISE_ROW,
        name,
        read=own,
        used=exercise.interval,
        set_name=heading,
        row=number,
        unique=unique,
        rows_read=_snapshot(rows),
    )


def _stretch_target(
    stretch: PlannedStretch, stretch_set: str | None, set_block, pool
) -> Target | None:
    if set_block is None:
        return None
    cell = stretch.row or stretch.name
    try:
        if not parse_name_cell(cell).is_plain:
            return None
    except NameCellError:
        return None
    heading, rows = set_block
    row = _only(rows, cell)
    if row is None:
        return None
    own = _time_of(row)
    if own is not None:
        return Target(
            STRETCH_ROW,
            row["name"],
            read=own,
            used=stretch.time,
            set_name=heading,
            rows_read=_snapshot(rows),
        )
    entry = _entry(pool, cell)
    if entry is None or _time_of(entry) is None:
        return None
    return Target(
        STRETCH_POOL,
        entry["name"],
        read=_time_of(entry),
        used=stretch.time,
        set_name=heading,
        own_read=_own_times(rows, entry["name"]),
    )


# --- Collecting the clicks ---------------------------------------------------


class Pending:
    """The times for next time the session's clicks have set so far, by
    target. Two lines with the same target (one exercise twice in a set,
    both inheriting the pool's time) share one time. Kept across a restart:
    the targets of the new plan are equal to the old ones."""

    def __init__(self) -> None:
        self._times: dict[Target, dt.timedelta] = {}

    def next_time(self, target: Target) -> dt.timedelta:
        """The time the next session gets at ``target``, as it stands now."""
        return self._times.get(target, target.used)

    def nudge(self, target: Target, delta: dt.timedelta) -> dt.timedelta:
        """Move the time for next time at ``target`` by ``delta``, kept
        within :data:`SHORTEST` and :data:`LONGEST`; returns the new time.
        A bound only stops a click: a time already beyond it is not moved
        the other way."""
        if delta % dt.timedelta(seconds=1):
            raise ValueError(f"not a whole number of seconds: {delta}")
        now = self.next_time(target)
        moved = now + delta
        if delta > dt.timedelta(0):
            moved = min(moved, max(now, LONGEST))
        else:
            moved = max(moved, min(now, SHORTEST))
        self._times[target] = moved
        return moved

    def changes(self) -> list[tuple[Target, dt.timedelta]]:
        """Every target whose time for next time differs from the one the
        session ran with, in the order they were first clicked."""
        return [(t, time) for t, time in self._times.items() if time != t.used]

    def __bool__(self) -> bool:
        return bool(self.changes())


def line_state(pending: Pending, target: Target) -> dict:
    """What the session view shows for a line: the time for next time, how
    far it is from this session's, and where it lands."""
    next_time = pending.next_time(target)
    return {
        "seconds": int(next_time.total_seconds()),
        "delta": int((next_time - target.used).total_seconds()),
        "where": target.short_where,
    }


# --- Writing them ------------------------------------------------------------


@dataclass
class WriteReport:
    """What :func:`write_pending` did, for the lines after the session."""

    written: list[tuple[Target, dt.timedelta]] = field(default_factory=list)
    already: list[tuple[Target, dt.timedelta]] = field(default_factory=list)
    skipped: list[tuple[Target, str]] = field(default_factory=list)
    # Something to know about a time that was written.
    remarks: list[tuple[Target, str]] = field(default_factory=list)
    backup: Path | None = None
    failure: str | None = None
    # The file's version before and after the write, None when nothing was.
    before: str | None = None
    after: str | None = None

    def lines(self) -> list[str]:
        out = []
        if self.failure is not None:
            out.append(
                f"times for next time were not saved: {self.failure}; "
                f"the workout file is unchanged"
            )
            return out
        for target, time in self.written:
            out.append(
                f"next time: {target.where} gets {_clock(time)} "
                f"(this session had {_clock(target.used)})"
            )
        for target, remark in self.remarks:
            out.append(f"note for next time: {target.where} — {remark}")
        for target, time in self.already:
            out.append(f"next time: {target.where} already holds {_clock(time)}")
        for target, reason in self.skipped:
            out.append(f"not saved for next time: {target.where} — {reason}")
        if self.backup is not None:
            out.append(f"the workout file before this change: {self.backup}")
        return out


def write_pending(path: Path, pending: Pending, settings: Settings) -> WriteReport:
    """Write the times for next time into the workout file at ``path``.

    The file is read again; each time is put where the session read it, and
    only when that field still holds what the session read. The document is
    then validated like an editor save and written atomically, with a
    backup, refused when the file changed in between; then it is all tried
    again, up to :data:`ATTEMPTS` times. Nothing is written when nothing is
    to change, or when anything fails: the report says why."""
    # The editor's own check of a whole document, and its count of versions.
    from .edit import validate, version_of

    changes = pending.changes()
    if not changes:
        return WriteReport()
    path = Path(path)
    for _ in range(ATTEMPTS):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return WriteReport(failure=f"{path} is gone")
        except OSError as exc:
            return WriteReport(failure=f"{path} cannot be read — {exc.strerror or exc}")
        try:
            document = store.loads(data.decode("utf-8-sig"), path.name)
        except UnicodeDecodeError:
            return WriteReport(failure=f"{path} is not UTF-8 text")
        except MalformedWorkbookError as exc:
            return WriteReport(failure=str(exc))
        report = _apply(document, changes)
        if not report.written:
            return report
        errors = validate(document, settings)
        if errors:
            first = errors[0]
            where = f"{first['where']}: " if first.get("where") else ""
            return WriteReport(
                failure=f"the file would not be valid ({where}{first['message']})"
            )
        text = store.dumps(document)
        try:
            report.backup = store.write_atomically(path, text, expected=data)
        except store.FileChanged:
            continue
        except OSError as exc:
            return WriteReport(
                failure=f"{path} cannot be written — {exc.strerror or exc}"
            )
        report.before = version_of(data)
        report.after = version_of(text.encode("utf-8"))
        return report
    return WriteReport(failure=f"{path} kept changing while it was written")


def _apply(document, changes) -> WriteReport:
    """Put each change into ``document`` where it belongs and still fits."""
    report = WriteReport()
    for target, time in changes:
        place, why_not, remark = _place_of(document, target)
        if place is None:
            report.skipped.append((target, why_not))
            continue
        try:
            now = _time_of(place)
        except _Unreadable:
            report.skipped.append((target, "its time there cannot be read"))
            continue
        if now == time:
            report.already.append((target, time))
        elif now == target.read:
            place[_TIME] = store.format_duration(time)
            report.written.append((target, time))
            if remark is not None:
                report.remarks.append((target, remark))
        else:
            shown = "blank" if now is None else _clock(now)
            how = (
                "it was changed, or rows of the same name traded places"
                if not target.unique
                else "it was changed"
            )
            report.skipped.append(
                (
                    target,
                    f"its time there is now {shown}, not what the session read: {how}",
                )
            )
    return report


_GONE = "it is no longer in the workout file"


def _place_of(document, target: Target) -> tuple[dict | None, str, str | None]:
    """The row or pool entry ``target`` names, in ``document`` as it is now;
    when there is none, why; and a remark on the one found."""
    pool_kinds = {EXERCISE_POOL: "exercises", STRETCH_POOL: "stretches"}
    set_key = (
        "exercise_sets"
        if target.kind in (EXERCISE_ROW, EXERCISE_POOL)
        else "stretch_sets"
    )
    if target.kind in pool_kinds:
        entry = _entry(_pool(document, pool_kinds[target.kind]), target.name)
        if entry is None:
            return None, _GONE, None
        return entry, "", _pool_remark(document, set_key, target)
    block = _find_set(document, set_key, target.set_name)
    if block is None:
        return None, _GONE, None
    _, rows = block
    if _snapshot(rows) == target.rows_read:
        # The set's rows are as the session read them: the row is in place.
        if target.kind == EXERCISE_ROW:
            return rows[target.row - 1], "", None
        return _only(rows, target.name), "", None
    # The rows changed. A row is never guessed when the change could land on
    # another: one that had no time of its own (a set renamed, and a new
    # one made under the old name, would hand over its blank row), or one
    # whose name another row has.
    changed = "the rows of its set changed after the session read it"
    if target.read is None:
        return (
            None,
            f"{changed}, and the row had no time of its own to know it by",
            None,
        )
    if not target.unique:
        return (
            None,
            f"{changed}, and another row has the same name, so which one it "
            f"is cannot be told",
            None,
        )
    named = _named(rows, target.name)
    if not named:
        return None, _GONE, None
    if len(named) > 1:
        return (
            None,
            "another row of its set got the same name after the session read "
            "it, so which one it is cannot be told",
            None,
        )
    row = named[0]
    return (
        row,
        "",
        "the rows of its set changed after the session read it; found by its name",
    )


def _pool_remark(document, set_key: str, target: Target) -> str | None:
    """A word when rows of the session's set that followed the pool entry
    got a time of their own meanwhile: for them the pool's time no longer
    counts."""
    block = _find_set(document, set_key, target.set_name)
    if block is None:
        return None
    try:
        now = _own_times(block[1], target.name)
    except _Unreadable:
        return None
    gained = now - target.own_read
    if gained <= 0:
        return None
    kind = "exercise" if set_key == "exercise_sets" else "stretch"
    rows = "a row" if gained == 1 else f"{gained} rows"
    return (
        f"in {kind} set {target.set_name!r}, {rows} of this name got a time of "
        f"their own after the session read it, and that time wins there"
    )


# --- Reading the document ----------------------------------------------------


class _Unreadable(Exception):
    pass


def _time_of(obj: dict) -> dt.timedelta | None:
    """The ``time`` field as a duration; None when it is absent or blank."""
    value = obj.get(_TIME)
    if value is None or (isinstance(value, str) and is_blank(value)):
        return None
    try:
        parsed = store.parse_duration(value)
    except (OverflowError, ValueError):
        raise _Unreadable() from None
    if not isinstance(parsed, dt.timedelta):
        raise _Unreadable()
    return parsed


def _snapshot(rows: list) -> tuple:
    """A set's rows, in order, each with every field but its time: what
    tells the rows apart, so a row in its place can be trusted."""
    return tuple(
        (
            tuple(
                sorted(
                    (key, json.dumps(value, sort_keys=True))
                    for key, value in row.items()
                    if key != _TIME
                )
            )
            if isinstance(row, dict)
            else json.dumps(row, sort_keys=True, default=str)
        )
        for row in rows
    )


def _own_times(rows: list, name: str) -> int:
    """How many rows named ``name`` have a time of their own."""
    wanted = normalize_name(name)
    return sum(
        1
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("name"), str)
        and normalize_name(row["name"]) == wanted
        and _time_of(row) is not None
    )


def _find_set(document, key: str, heading: str) -> tuple[str, list] | None:
    """The set named ``heading`` under ``key``: its name as written, and its
    rows."""
    if not isinstance(document, dict) or not isinstance(document.get(key), list):
        return None
    wanted = normalize_name(heading)
    found = [
        block
        for block in document[key]
        if isinstance(block, dict)
        and isinstance(block.get("name"), str)
        and normalize_name(block["name"]) == wanted
        and isinstance(block.get("rows"), list)
    ]
    if len(found) != 1:
        return None
    return found[0]["name"], found[0]["rows"]


def _pool(document, key: str) -> list:
    if not isinstance(document, dict) or not isinstance(document.get("pools"), dict):
        return []
    entries = document["pools"].get(key)
    return entries if isinstance(entries, list) else []


def _entry(entries: list, name: str) -> dict | None:
    """The one pool entry with ``name``, compared as the reader compares."""
    return _only(entries, name)


def _only(items: list, name: str) -> dict | None:
    found = _named(items, name)
    return found[0] if len(found) == 1 else None


def _named(items: list, name: str) -> list[dict]:
    """Every item named ``name``, compared as the reader compares."""
    wanted = normalize_name(name)
    return [
        item
        for item in items
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and normalize_name(item["name"]) == wanted
    ]


def _clock(time: dt.timedelta) -> str:
    return store.format_duration(time)
