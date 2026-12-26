"""One-time import of an Excel workbook into a workout file, and its check.

    python -m homegym.import_xlsx BOOK.xlsx [OUT.json] [--overwrite]
    python -m homegym.import_xlsx BOOK.xlsx [OUT.json] --verify

The import reads the workbook *raw* — an empty cell stays absent, so a row
keeps inheriting its default — and writes the workout file (schema 4): each
workout becomes an exercise set, each stretch pool a stretch set, and the
defaults the pools. The stretch pool keeps no probability: a default
probability is written onto every row that inherited it, so each row in a
stretch set carries its own and no plan changes. A default probability no row
inherited is not carried over, and the report names it. A stretch pool built
only of formulas that copy another pool row by row and divide its probability
by a constant is a *mirror*: it becomes no stretch set of its own, since the
scale is picked when you train (``tonight.stretch_scale``). When the
workbook's stretch pointer names a mirror, tonight's stretch set is the
mirror's source and its scale is tonight's stretch scale; otherwise the file
holds no scale. Any other pool is copied as the values Excel last calculated.

Each probability then becomes a weekly frequency, ``f = p × N``
(:mod:`~.frequency`): ``N`` is the sessions a week the session log shows
today, read read-only, or the number given with ``--per-week``. 1 and blank
become blank (every session). The report prints ``N`` and what each
probability became.

The stretch markers in workout names, read with the run's marker settings,
become ticks (``no_stretch_after``) and leave the names: ``_x_`` on row k
ticks row k; ``_nopri_`` on row k ticks rows 1 to k-1, the last one deciding;
``_noafter_`` on row k ticks rows k to the end, the first one deciding; and
the stretch-start marker on row k ticks rows 1 to k-1, the first one
deciding. On a row that ``&&`` splits into parts the start marker also keeps
the rests inside the row silent, which a tick cannot say; that case is
listed with what is not carried over. Everything the import does not
carry over is listed: sheets the program never reads, cells outside every
block, fields no block uses, and names worth a second look.

``--verify`` writes nothing. It checks that the workout file gives the same
content as the workbook for every workout and every stretch pool — a mirror
X = S x k against the stretch set S scaled by k — the same plan for every
workout and pool with seeds 1 to 10, the same choice for tonight, and the
same bytes when loaded and written again. The file's frequencies are read
with ``N`` locked and no stretch done yet, so each row's chance must equal
the workbook's probability within round-off. The import runs the same check
after writing, with the ``N`` it converted with; a later ``--verify`` reads
``N`` again, so pass ``--per-week`` to check against the conversion day.

The workbook is opened read-only and is never saved.
"""

import argparse
import dataclasses
import datetime as dt
import math
import os
import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import data_files, first_run, store
from .frequency import Converted, convert_stretch_sets
from .frequency import report as conversion_report
from .content import (
    DEFAULT_VALUES_HEADING,
    NO_STRETCHES,
    MalformedWorkbookError,
    RawBlock,
    RawCell,
    RawContent,
    RawLookup,
    RawRow,
    WorkbookContent,
    build_content,
    is_blank,
    normalize_name,
    selected_stretch_block,
    selected_workout,
)
from .merge import chance, merge, probability_calibration
from .plan_report import render, startup_notes
from .namecell import NameCellError, parse_name_cell
from .resolve import resolve_workout, strip_all_markers
from .output import use_utf8
from .settings import Settings, SettingsError, load_settings
from .stretch_history import EMPTY, StretchHistory, read_stretch_history_checked
from .workbook import (
    DEFAULT_EXERCISES_BLOCK,
    DEFAULT_SETTINGS_BLOCK,
    DEFAULT_STRETCHES_BLOCK,
    DEFAULT_VALUES_SHEET,
    EXERCISES_SHEET,
    STRETCHES_SHEET,
    _excel_duration,
    _find_blocks,
    _looks_like_legacy_default_values_table,
    column_letter,
    read_raw_workbook,
    read_sheet_grids,
)

SEEDS = range(1, 11)

_READ_SHEETS = (EXERCISES_SHEET, STRETCHES_SHEET, DEFAULT_VALUES_SHEET)
_WORKOUT_FIELDS = {"name", "time"}
_POOL_FIELDS = {"name", "time", "probability", "effort"}
_EXERCISE_DEFAULT_FIELDS = {"name", "time", "exercise time"}
_STRETCH_DEFAULT_FIELDS = {"name", "time", "probability", "effort"}
# What a row in a stretch set can hold, and what of it the stretch pool keeps
# as a default. The rest is written onto the rows that inherited it.
_STRETCH_ROW_FIELDS = ("time", "probability", "effort")
_STRETCH_POOL_FIELDS = ("time", "effort")
# What the stretch pool no longer keeps: it is written onto the rows.
_MOVED_FIELDS = tuple(f for f in _STRETCH_ROW_FIELDS if f not in _STRETCH_POOL_FIELDS)

# Formulas a mirror pool is built of, one per field. ``$`` may pin a reference.
_REF = r"\$?([A-Z]+)\$?(\d+)"
_COPY = re.compile(rf"={_REF}")
_COPY_IF_SET = re.compile(rf'=IF\({_REF}<>"",\$?([A-Z]+)\$?(\d+),""\)', re.I)
_DIVIDE = re.compile(rf"={_REF}/(\d+(?:\.\d+)?)")
_MULTIPLY = re.compile(rf"={_REF}\*(\d+(?:\.\d+)?)")

_PROBABILITY_TOLERANCE = 1e-9


@dataclass(frozen=True)
class Mirror:
    source: str  # the source pool's heading
    scale: float


@dataclass
class Imported:
    document: dict
    # mirror heading -> its source and scale; a mirror is no stretch set
    mirrors: dict[str, Mirror]
    skipped: list[str]  # what the workout file does not carry over
    # The sessions a week the probabilities were converted with, where that
    # number came from, and what each stretch set row became.
    per_week: float = 1.0
    per_week_source: str = ""
    converted: list[Converted] = dataclasses.field(default_factory=list)
    # Exercise set rows whose time only repeated the pool default, and was
    # left out so the row inherits it.
    blanked: list["Blanked"] = dataclasses.field(default_factory=list)
    # The same for stretch set rows and the Stretches defaults.
    blanked_stretches: list["Blanked"] = dataclasses.field(default_factory=list)
    # Names that lost a leading ``___``, and any clash that made.
    cleaned: list["Cleaned"] = dataclasses.field(default_factory=list)


@dataclass(frozen=True)
class Blanked:
    set_name: str  # the exercise set or stretch set
    row: str
    time: str  # as the pool writes it


@dataclass(frozen=True)
class Cleaned:
    """A name that lost a leading ``___``. ``clash`` says, when it is not
    None, what the cleaned name now meets: a pool name the row did not read
    before (its plan can change), or another name in the same list."""

    place: str  # "exercise set 'X'", "stretch set 'X'", "Exercises", "Stretches"
    before: str
    after: str
    clash: str | None = None
    # "clean" (no clash), "note" (a clash that changes nothing) or "stop" (a
    # clash that would change the row: nothing is written).
    outcome: str = "clean"

    @property
    def stops(self) -> bool:
        return self.outcome == "stop"


# --- Reading the workbook as grids --------------------------------------------


class _Grid:
    """A sheet as a plain grid, shaped like the Excel reader's sheets so its
    block finder can run on it."""

    def __init__(self, name: str, rows: list[tuple]):
        self.name = name
        ncols = max((len(r) for r in rows), default=0)
        self.grid = [r + (None,) * (ncols - len(r)) for r in rows]
        self.ncols = ncols

    def cell(self, r: int, c: int):
        if r < len(self.grid) and c < self.ncols:
            return self.grid[r][c]
        return None


def _load_grids(path: Path, data_only: bool) -> dict[str, _Grid]:
    grids = {}
    for name, rows in read_sheet_grids(path, formulas=not data_only).items():
        key = normalize_name(name)
        grids[name] = _Grid(key if key in _READ_SHEETS else name, rows)
    return grids


# --- The import -----------------------------------------------------------------


def import_workbook(
    path: Path, settings: Settings | None = None, per_week: float | None = None
) -> Imported:
    """The workout file a workbook becomes, with its mirrors and the list of
    what it leaves behind. The workbook is only read. ``settings`` names the
    stretch markers, as for a run, and the session log ``N`` is read from
    when ``per_week`` is not given."""
    settings = settings if settings is not None else Settings()
    if per_week is None:
        per_week, source = log_per_week(settings)
    else:
        source = "as given with --per-week"
    raw = read_raw_workbook(path)
    values = _load_grids(path, data_only=True)
    formulas = _load_grids(path, data_only=False)
    by_key = {grid.name: name for name, grid in values.items()}
    stretches_name = by_key[STRETCHES_SHEET]

    skipped: list[str] = []
    mirrors, mirror_notes = detect_mirrors(
        formulas[stretches_name], values[stretches_name]
    )
    skipped.extend(mirror_notes)
    skipped.extend(_skipped_cells(values, formulas, mirrors))
    ticked, marker_notes = ticks_for_markers(raw, settings)
    skipped.extend(_odd_names(ticked))
    skipped.extend(marker_notes)
    skipped.extend(_dropped_defaults(ticked, mirrors))
    document = to_document(ticked, mirrors)
    document["stretch_sets"], converted = convert_stretch_sets(
        document["stretch_sets"], per_week
    )
    document, cleaned = clean_names(document, settings)
    if any(c.stops for c in cleaned):
        raise NameClash(cleaned)
    document, blanked, blanked_stretches = blank_all_default_times(document)
    return Imported(
        document=document,
        mirrors=mirrors,
        skipped=skipped,
        per_week=per_week,
        per_week_source=source,
        converted=converted,
        blanked=blanked,
        blanked_stretches=blanked_stretches,
        cleaned=cleaned,
    )


def blank_all_default_times(document: dict) -> tuple[dict, list, list]:
    """The document with every exercise set and stretch set row time that
    only repeats its pool default left out, and the rows for each."""
    document = dict(document)
    pools = document.get("pools", {})
    found = {}
    for key, pool_key in (
        ("exercise_sets", "exercises"),
        ("stretch_sets", "stretches"),
    ):
        if key in document:  # a file may leave a list out: none of it
            document[key], found[key] = blank_default_times(
                document[key], pools.get(pool_key, [])
            )
    return document, found.get("exercise_sets", []), found.get("stretch_sets", [])


def blank_default_times(
    exercise_sets: list[dict], exercise_pool: list[dict]
) -> tuple[list[dict], list[Blanked]]:
    """The sets (exercise sets or stretch sets) with every time that only
    repeats the pool default left out, and the rows it was left out of. Only
    a plain name is blanked:
    the session then reads the same default for it, so every plan stays the
    same, and a later change to the default reaches the row. A row with
    ``//`` or ``&&`` keeps its time, which applies to every part. Equal means
    the same whole seconds, as the file reads both."""
    defaults = {
        normalize_name(entry["name"]): entry["time"]
        for entry in exercise_pool
        if "time" in entry
    }
    blanked: list[Blanked] = []
    sets = []
    for exercise_set in exercise_sets:
        rows = []
        for row in exercise_set["rows"]:
            default = _plain_default(row, defaults)
            if default is not None and _same_duration(row["time"], default):
                row = {key: value for key, value in row.items() if key != "time"}
                blanked.append(Blanked(exercise_set["name"], row["name"], default))
            rows.append(row)
        sets.append({**exercise_set, "rows": rows})
    return sets, blanked


def _plain_default(row: dict, defaults: dict[str, object]):
    """The pool's time for a row with a time and a plain name, else None."""
    if "time" not in row:
        return None
    try:
        cell = parse_name_cell(row["name"])
    except NameCellError:
        return None
    if not cell.is_plain:
        return None
    return defaults.get(normalize_name(cell.all_parts()[0]))


def _same_duration(a, b) -> bool:
    try:
        a, b = store.parse_duration(a), store.parse_duration(b)
    except (OverflowError, ValueError):
        return False  # no duration the file can hold: never the default
    return isinstance(a, dt.timedelta) and isinstance(b, dt.timedelta) and a == b


def blanked_report(blanked: list[Blanked], pool: str = "Exercises") -> list[str]:
    """The rows whose time was left blank, for the import's report."""
    count = len(blanked)
    lines = [
        f"time equal to the {pool} default, left blank so it inherits: "
        f"{count} row{'' if count == 1 else 's'}"
    ]
    lines += [f"  {b.set_name!r}: {b.row} ({b.time})" for b in blanked]
    return lines


# A run of three or more underscores, and all the white space after it (a
# no-break space too), where a name starts: at the start of the cell, and
# after '//', '&&' or '['. A way of setting a row apart in the workbook,
# never part of what is said.
_LEADING_UNDERSCORES = re.compile(r"(^|//|&&|\[)(\s*)_{3,}\s*")


def clean_name(name: str) -> str:
    """``name`` with a leading ``___`` and the spaces after it taken off
    every name the cell holds: the cell's own, and each ``//`` alternative,
    ``&&`` part and bracket choice in it, so a part keeps the name of the
    pool entry it reads, which is cleaned the same way. A name that would be
    left empty, or a cell that would read as other parts, stays as it is."""
    cleaned = _LEADING_UNDERSCORES.sub(r"\1\2", name)
    if cleaned == name or not cleaned.strip():
        return name
    try:
        before, after = parse_name_cell(name), parse_name_cell(cleaned)
    except NameCellError:
        return name
    if [len(a.parts) for a in before.alternatives] != [
        len(a.parts) for a in after.alternatives
    ]:
        return name
    return cleaned


class NameClash(Exception):
    """A cleaned name would change what a row does: nothing is written."""

    def __init__(self, cleaned: list["Cleaned"]):
        self.cleaned = cleaned
        super().__init__(
            "a cleaned name would change a row, so nothing is written — decide "
            "it by hand first:\n"
            + "\n".join(f"  !!! {_cleaned_line(c)}" for c in cleaned if c.stops)
        )


def _clash_outcome(changes_a_value: bool) -> str:
    """A clash that leaves every value of every row as it was is a ``note``,
    and the names are cleaned; one that would change a value is a ``stop``."""
    return "stop" if changes_a_value else "note"


_POOLS = (("exercises", "Exercises"), ("stretches", "Stretches"))
_SETS = (
    ("exercise_sets", "exercises", "exercise set"),
    ("stretch_sets", "stretches", "stretch set"),
)


def clean_names(
    document: dict, settings: Settings | None = None
) -> tuple[dict, list[Cleaned]]:
    """The document with a leading ``___`` taken off every name in the pools
    and the sets (each part of an expression included), and what was
    cleaned.

    Every value each row and each of its parts runs with (its interval and
    exercise time, or its time and effort) is worked out before and after,
    from the pools before and after. A row that changes, or that now reads
    another pool entry, or a cleaned name that meets another name in its
    list, is a clash: a note when no value changes, and a stop
    (``Cleaned.stops``) when one would, or when two stretch rows or two pool
    entries would share a name. The caller writes nothing when any cleaned
    name stops."""
    settings = settings if settings is not None else Settings()
    result = dict(document)
    found: list[Cleaned] = []
    lists = {}  # where a list is -> (place, rows before, rows after, twins stop)
    if "pools" in document:
        result["pools"] = dict(document["pools"])
    for key, label in _POOLS:
        rows = document.get("pools", {}).get(key, [])
        lists[("pools", key)] = (label, rows, True)
    for key, _, label in _SETS:
        for s, block in enumerate(document.get(key, [])):
            # Two rows of one name: fine in an exercise set, refused in a
            # stretch set.
            lists[(key, s)] = (
                f"{label} {block['name']!r}",
                block["rows"],
                key == "stretch_sets",
            )
    after = {}
    for where, (place, rows, _) in lists.items():
        after[where] = [
            {**row, "name": clean_name(row["name"])} if isinstance(row, dict) else row
            for row in rows
        ]
    pools_before = {
        key: _pool(document.get("pools", {}).get(key, [])) for key, _ in _POOLS
    }
    pools_after = {key: _pool(after[("pools", key)]) for key, _ in _POOLS}
    # The stretch history is kept by row name alone, across every set:
    # (place, set, name before, name after) for each stretch row.
    histories = [
        (lists[w][0], w[1], normalize_name(old["name"]), normalize_name(new["name"]))
        for w in lists
        if w[0] == "stretch_sets"
        for old, new in zip(lists[w][1], after[w])
        if isinstance(old, dict)
    ]

    for where, (place, rows, twins_stop) in lists.items():
        pool_key = (
            where[1]
            if where[0] == "pools"
            else dict((k, p) for k, p, _ in _SETS)[where[0]]
        )
        new_rows = after[where]
        for i, (old, new) in enumerate(zip(rows, new_rows)):
            if not isinstance(old, dict):
                continue
            renamed = old["name"] != new["name"]
            clashes, changes = [], []
            # Said once, by the name that changed.
            twins = renamed and [
                j + 1
                for j, other in enumerate(new_rows)
                if j != i
                and isinstance(other, dict)
                and normalize_name(other["name"]) == normalize_name(new["name"])
                and normalize_name(rows[j]["name"]) != normalize_name(old["name"])
            ]
            if twins:
                clashes.append(
                    f"same name as row {', '.join(map(str, twins))} in {place}"
                )
            shared = (
                renamed
                and where[0] == "stretch_sets"
                and sorted(
                    {
                        other
                        for other, s, name_before, name_after in histories
                        if s != where[1]
                        and name_after == normalize_name(new["name"])
                        and name_before != normalize_name(old["name"])
                    }
                )
            )
            for other in shared or ():
                clashes.append(
                    f"same name as a row in {other}: the two would share one "
                    f"stretch history, so each would count the other's sessions"
                )
            if where[0] != "pools":
                read = _read_entries(
                    old, new, pools_before[pool_key], pools_after[pool_key]
                )
                label = dict(_POOLS)[pool_key]
                for old_entry, new_entry in read:
                    if new_entry is not None and renamed:
                        clashes.append(
                            f"now shares its spoken name and the session log's "
                            f"history with the {label} entry {new_entry['name']!r}, "
                            f"and a COLLISIONS line in the settings file can match it"
                        )
                    elif new_entry is not None:
                        clashes.append(
                            f"now reads the {label} entry {new_entry['name']!r}, "
                            f"which it did not before"
                        )
                    else:
                        clashes.append(
                            f"no longer reads the {label} entry {old_entry['name']!r}"
                        )
                changes = _changed_values(
                    old,
                    new,
                    pools_before[pool_key],
                    pools_after[pool_key],
                    pool_key,
                    settings,
                )
            if not renamed and not clashes and not changes:
                continue
            clash = None
            outcome = "clean"
            if clashes or changes:
                clash = "; ".join(dict.fromkeys(clashes))
                if changes:
                    clash += (
                        "; " if clash else ""
                    ) + f"it would now take {', '.join(changes)}"
                elif where[0] != "pools" and not shared:
                    clash += "; its values stay as they were"
                # A shared history changes how often a row comes: never a note.
                outcome = _clash_outcome(
                    bool(changes) or (bool(twins) and twins_stop) or bool(shared)
                )
            found.append(Cleaned(place, old["name"], new["name"], clash, outcome))

    for key, _ in _POOLS:
        if key in result.get("pools", {}):
            result["pools"][key] = after[("pools", key)]
    for key, _, _ in _SETS:
        if key in document:
            result[key] = [
                {**block, "rows": after[(key, s)]}
                for s, block in enumerate(document[key])
            ]
    return result, found


def _pool(entries) -> dict[str, dict]:
    return {normalize_name(e["name"]): e for e in entries if isinstance(e, dict)}


def _parts(name: str) -> tuple[str, ...]:
    """Every name a cell reads, each part of each alternative."""
    try:
        return parse_name_cell(name).all_parts()
    except NameCellError:
        return (name,)


def _read_entries(old: dict, new: dict, before: dict, after: dict):
    """``(entry before, entry after)`` for each part of a row that reads
    another pool entry once the names are cleaned."""
    moved = []
    for old_part, new_part in zip(_parts(old["name"]), _parts(new["name"])):
        old_entry = before.get(normalize_name(old_part))
        new_entry = after.get(normalize_name(new_part))
        same = (
            old_entry is not None
            and new_entry is not None
            and clean_name(old_entry["name"]) == new_entry["name"]
        )
        if (old_entry is not None or new_entry is not None) and not same:
            moved.append((old_entry, new_entry))
    return moved


def _changed_values(old, new, before, after, pool_key, settings) -> list[str]:
    """Each value a row or one of its parts runs with that the cleaning
    would change, as ``field old -> new``."""
    was = _row_values(old, before, pool_key, settings)
    now = _row_values(new, after, pool_key, settings)
    several = len(now) > 1
    changes = []
    for (_, old_values), (part, new_values) in zip(was, now):
        for field_name, old_value in old_values.items():
            if old_value != new_values[field_name]:
                prefix = f"{part!r} " if several else ""
                changes.append(
                    f"{prefix}{field_name} {_shown_value(old_value)} -> "
                    f"{_shown_value(new_values[field_name])}"
                )
    return changes


def _row_values(row: dict, pool: dict, pool_key: str, settings: Settings):
    """``(part, values)`` for each part of a set row, as a session works them
    out: an exercise's interval (row, pool, the global fallback) and
    exercise time (pool, the global default, never past the interval); a
    stretch's time (row, pool) and effort (row, then the pool for a plain
    row, then 2)."""
    parts = _parts(row["name"])
    out = []
    for part in parts:
        entry = pool.get(normalize_name(part), {})
        if pool_key == "exercises":
            interval = _seconds_of(row.get("time"))
            if interval is None:
                interval = _seconds_of(entry.get("time"))
            if interval is None:
                interval = settings.fallback_interval.total_seconds()
            exercise_time = _seconds_of(entry.get("exercise_time"))
            if exercise_time is None:
                exercise_time = settings.default_exercise_time.total_seconds()
            if isinstance(exercise_time, float) and isinstance(interval, float):
                exercise_time = min(exercise_time, interval)
            values = {"time": interval, "exercise_time": exercise_time}
        else:
            time = _seconds_of(row.get("time"))
            if time is None:
                time = _seconds_of(entry.get("time"))
            effort = row.get("effort")
            if effort is None and len(parts) == 1:
                effort = entry.get("effort")
            values = {"time": time, "effort": 2 if effort is None else effort}
        out.append((part, values))
    return out


def _seconds_of(value):
    """Seconds as a float, None for no value, or the value as it is written
    when it is no duration the file can hold."""
    if value is None:
        return None
    try:
        parsed = store.parse_duration(value)
    except (OverflowError, ValueError):
        return repr(value)
    if isinstance(parsed, dt.timedelta):
        return parsed.total_seconds()
    return repr(value)


def _shown_value(value) -> str:
    if value is None:
        return "none"
    if isinstance(value, float):
        seconds = int(value)
        return f"{seconds // 60}:{seconds % 60:02d}"
    return str(value)


def _cleaned_line(c: Cleaned) -> str:
    name = (
        f"{c.before!r} -> {c.after!r}"
        if c.before != c.after
        else f"{c.before!r} keeps its name"
    )
    return f"{c.place}: {name}" + (f": {c.clash}" if c.clash else "")


def cleaned_report(cleaned: list[Cleaned]) -> list[str]:
    """The names that lost a leading ``___``: what stops first and loud,
    then the clashes that change nothing, and the rest."""
    count = sum(c.before != c.after for c in cleaned)
    lines = [
        f"a leading ___ taken off the name: {count} name{'' if count == 1 else 's'}"
    ]
    stops = [c for c in cleaned if c.stops]
    if stops:
        lines.append(
            f"!!! {len(stops)} cleaned name(s) would change a row — nothing is "
            f"written until they are decided by hand:"
        )
        lines += [f"  !!! {_cleaned_line(c)}" for c in stops]
    lines += [f"  ! {_cleaned_line(c)}" for c in cleaned if c.outcome == "note"]
    lines += [f"  {_cleaned_line(c)}" for c in cleaned if c.outcome == "clean"]
    return lines


def clean_raw_names(raw: RawContent) -> RawContent:
    """The workbook's content with every name cleaned as the import cleans
    it, so ``--verify`` compares like with like."""

    def rows(items):
        return tuple(dataclasses.replace(r, name=clean_name(r.name)) for r in items)

    def block(b):
        return dataclasses.replace(b, rows=rows(b.rows))

    return dataclasses.replace(
        raw,
        workouts=tuple(block(b) for b in raw.workouts),
        stretch_blocks=tuple(block(b) for b in raw.stretch_blocks),
        exercise_defaults=tuple(block(b) for b in raw.exercise_defaults),
        stretch_defaults=(
            block(raw.stretch_defaults) if raw.stretch_defaults is not None else None
        ),
    )


_RUN_AGAIN = "import again with --per-week N"


def log_per_week(
    settings: Settings, now=None, run_again: str = _RUN_AGAIN
) -> tuple[float, str]:
    """``N``, the sessions a week the session log shows today, and a few
    words on where it came from. The log is only read. A log with no session
    gives 1, with a warning in the words. A log that is missing or cannot be
    read is refused: a guessed N would make every frequency too small or too
    large for good, so ``--per-week`` must give it."""
    now = now if now is not None else dt.datetime.now()
    history, problem = read_stretch_history_checked(settings.session_log_path, now)
    if problem is not None:
        raise SettingsError(
            f"{problem}, so HomeGym cannot tell how often you train — add "
            f"--per-week N, where N is how many sessions you train a week, for "
            f"example --per-week 3"
        )
    if history.counted == 0:
        what = (
            "holds no session yet"
            if history.as_of is None
            else "shows no session in the last 28 days"
        )
        return history.sessions_per_week, (
            f"since the session log {settings.session_log_path} {what} "
            f"(N is never below 1). Warning: if you train more "
            f"often than once a week, {run_again}, or every frequency is too "
            f"small"
        )
    return history.sessions_per_week, (
        "from the session log (sessions in the last 28 days, never below 1)"
    )


# --- Stretch markers become ticks ---------------------------------------------


def ticks_for_markers(
    raw: RawContent, settings: Settings
) -> tuple[RawContent, list[str]]:
    """The workbook's workouts with the stretch markers taken out of the
    names and turned into ``no_stretch_after`` ticks that do the same in a
    run, and a note for each marker a tick cannot carry."""
    notes: list[str] = []
    workouts = []
    for block in raw.workouts:
        found = [strip_all_markers(row.name, settings) for row in block.rows]
        ticked: set[int] = set()
        start = [i for i, f in enumerate(found) if f[1]]
        ticked.update(i for i, f in enumerate(found) if f[2])
        before = [i for i, f in enumerate(found) if f[3]]
        after = [i for i, f in enumerate(found) if f[4]]
        if start:
            ticked.update(range(start[0]))
            if _splits(found[start[0]][0]):
                notes.append(
                    f"{block.rows[start[0]].name_where}: the stretch-start marker "
                    f"on a row that '&&' splits also keeps the rests inside the "
                    f"row silent; only the rows above it are ticked"
                )
        if before:
            ticked.update(range(before[-1]))
        if after:
            ticked.update(range(after[0], len(block.rows)))
        rows = []
        for i, (row, (name, *_)) in enumerate(zip(block.rows, found)):
            if not name:
                notes.append(
                    f"{row.name_where}: {row.name!r} is nothing but markers; "
                    f"the name is kept as it is"
                )
                name = row.name
            rows.append(
                dataclasses.replace(row, name=name, no_stretch_after=i in ticked)
            )
        workouts.append(dataclasses.replace(block, rows=tuple(rows)))
    return (
        dataclasses.replace(raw, workouts=tuple(workouts), reads_markers=False),
        notes,
    )


def _splits(name: str) -> bool:
    """Whether a name cell can run as more than one exercise."""
    try:
        cell = parse_name_cell(name)
    except NameCellError:
        return False
    return any(len(alternative.parts) > 1 for alternative in cell.alternatives)


def to_document(raw: RawContent, mirrors: dict[str, Mirror]) -> dict:
    """The workout file for a raw model read from a workbook."""
    exercise_defaults = [
        _row_object(row, ("time", "exercise time"))
        for lookup in raw.exercise_defaults
        for row in lookup.rows
    ]
    default_rows = raw.stretch_defaults.rows if raw.stretch_defaults is not None else ()
    stretch_defaults = [_row_object(row, _STRETCH_POOL_FIELDS) for row in default_rows]
    inherited = {normalize_name(row.name): row for row in default_rows}
    stretch_sets = [
        {
            "name": block.heading,
            "rows": [_stretch_row_object(row, inherited) for row in block.rows],
        }
        for block in raw.stretch_blocks
        if block.heading not in mirrors
    ]
    stretch_set, scale = tonights_stretches(raw.stretch_pointer, mirrors)
    tonight = {"exercise_set": raw.workout_pointer, "stretch_set": stretch_set}
    if scale is not None:
        tonight["stretch_scale"] = scale
    return {
        "schema": store.SCHEMA,
        "tonight": tonight,
        "pools": {"exercises": exercise_defaults, "stretches": stretch_defaults},
        "exercise_sets": [
            _block_object(block, ("time",), ticks=True) for block in raw.workouts
        ],
        "stretch_sets": stretch_sets,
    }


def tonights_stretches(
    pointer: str, mirrors: dict[str, Mirror]
) -> tuple[str, float | None]:
    """The stretch set and scale the workbook's stretch pointer becomes: a
    mirror's source and scale, or the pointer as it is with no scale."""
    for heading, mirror in mirrors.items():
        if normalize_name(heading) == normalize_name(pointer):
            return mirror.source, mirror.scale
    return pointer, None


def _block_object(block: RawBlock, fields: tuple[str, ...], ticks=False) -> dict:
    return {
        "name": block.heading,
        "rows": [_row_object(row, fields, ticks) for row in block.rows],
    }


def _check_duration(value, where: str) -> None:
    """Refuse a time the file could not read back, at its cell: a bare
    number of seconds too large for a duration, such as 1e20."""
    try:
        store.parse_duration(value)
    except (OverflowError, ValueError) as exc:
        raise MalformedWorkbookError(
            f"{where}: {value!r} is too long to be a duration"
        ) from exc


def _row_object(row: RawRow, fields: tuple[str, ...], ticks=False) -> dict:
    obj = {"name": row.name}
    for field_name in fields:
        cell = row.fields.get(field_name)
        if cell is None or is_blank(cell.value):
            continue
        value = _json_value(cell.value, cell.where)
        if field_name in ("time", "exercise time"):
            _check_duration(value, cell.where)
        obj[field_name.replace(" ", "_")] = value
    if ticks and row.no_stretch_after:
        obj["no_stretch_after"] = True
    return obj


def _stretch_row_object(row: RawRow, defaults: dict[str, RawRow]) -> dict:
    """A row of a stretch set, with every default the pool no longer keeps
    written onto it. Only a plain name inherits: a row with ``//`` or ``&&``
    never read a part's probability or effort."""
    obj = _row_object(row, _STRETCH_ROW_FIELDS)
    default = _inherited_default(row, defaults)
    if default is None:
        return obj
    written = _row_object(default, _MOVED_FIELDS)
    del written["name"]
    ordered = {"name": obj["name"]}
    for field_name in _STRETCH_ROW_FIELDS:
        for source in (obj, written):
            if field_name in source:
                ordered[field_name] = source[field_name]
                break
    return ordered


def _inherited_default(row: RawRow, defaults: dict[str, RawRow]) -> RawRow | None:
    """The stretch default a row of a stretch set reads, if it reads one."""
    default = defaults.get(normalize_name(row.name))
    if default is None:
        return None
    try:
        plain = parse_name_cell(row.name).is_plain
    except NameCellError:
        return None  # reported when the content is built
    return default if plain else None


def _filled(row: RawRow, field_name: str) -> RawCell | None:
    cell = row.fields.get(field_name)
    return None if cell is None or is_blank(cell.value) else cell


def _dropped_defaults(raw: RawContent, mirrors: dict[str, Mirror]) -> list[str]:
    """A note for every default the stretch pool no longer keeps and no row
    of a stretch set inherited: the value is in no place in the file, and
    nothing checks it."""
    if raw.stretch_defaults is None:
        return []
    defaults = {normalize_name(row.name): row for row in raw.stretch_defaults.rows}
    used: set[tuple[int, str]] = set()
    for block in raw.stretch_blocks:
        if block.heading in mirrors:
            continue
        for row in block.rows:
            default = _inherited_default(row, defaults)
            if default is None:
                continue
            for field_name in _MOVED_FIELDS:
                if _filled(row, field_name) is None:
                    used.add((id(default), field_name))
    notes = []
    for default in raw.stretch_defaults.rows:
        for field_name in _MOVED_FIELDS:
            cell = _filled(default, field_name)
            if cell is None or (id(default), field_name) in used:
                continue
            notes.append(
                f"{cell.where}: the default {field_name} {cell.value!r} of "
                f"{default.name!r} is not carried over: the stretch pool keeps "
                f"no {field_name}, and no row of a stretch set inherited it"
            )
    return notes


def _json_value(value, where: str):
    if isinstance(value, dt.timedelta):
        try:
            return store.format_duration(value)
        except ValueError as exc:
            raise MalformedWorkbookError(f"{where}: {exc}") from exc
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return value
    raise MalformedWorkbookError(f"{where}: cannot be written to the file: {value!r}")


# --- Mirror pools ----------------------------------------------------------------


@dataclass(frozen=True)
class _BlockLayout:
    heading: str
    start: int  # 0-based column of the block's first field
    fields: dict[str, int]  # normalized field name -> 0-based column
    rows: tuple[int, ...]  # 0-based grid rows of the entries


def _layouts(values: _Grid, start_col: int = 1) -> list[_BlockLayout]:
    layouts = []
    for block in _find_blocks(values, start_col=start_col):
        name_col = block.fields["name"]
        rows = []
        r = 2
        while not is_blank(values.cell(r, name_col)):
            rows.append(r)
            r += 1
        layouts.append(
            _BlockLayout(
                heading=block.heading,
                start=min(block.fields.values()),
                fields=dict(block.fields),
                rows=tuple(rows),
            )
        )
    return layouts


def detect_mirrors(
    formulas: _Grid, values: _Grid
) -> tuple[dict[str, Mirror], list[str]]:
    """The stretch pools that mirror another pool, and a note for each pool
    that holds formulas but is copied as values."""
    layouts = _layouts(values)
    by_column = {layout.fields["name"]: layout for layout in layouts}
    mirrors: dict[str, Mirror] = {}
    notes: list[str] = []
    for layout in layouts:
        cells = [
            formulas.cell(r, c) for r in layout.rows for c in layout.fields.values()
        ]
        if not any(_is_formula(v) for v in cells):
            continue
        mirror, reason = _mirror_of(layout, formulas, values, by_column)
        if mirror is None:
            notes.append(
                f"stretch pool {layout.heading!r} holds formulas but is not a "
                f"mirror ({reason}); its values are copied as Excel last "
                f"calculated them"
            )
        else:
            mirrors[layout.heading] = mirror
    # A mirror's source must have rows of its own.
    for heading, mirror in list(mirrors.items()):
        if mirror.source in mirrors:
            del mirrors[heading]
            notes.append(
                f"stretch pool {heading!r} mirrors {mirror.source!r}, which is "
                f"itself a mirror; its values are copied instead"
            )
    return mirrors, notes


def _mirror_of(layout, formulas, values, by_column):
    if not layout.rows:
        return None, "it has no rows"
    if "probability" not in layout.fields:
        return None, "it has no Probability field"
    source = None
    scales = set()
    for r in layout.rows:
        for field_name, c in layout.fields.items():
            ref = _reference(formulas.cell(r, c), field_name)
            if ref is None:
                where = f"{column_letter(c)}{r + 1}"
                return None, f"{where} is not a copy of another pool's cell"
            column, row, scale = ref
            if row != r:
                return None, f"row {r + 1} copies row {row + 1}"
            if field_name == "name":
                source = source or by_column.get(column)
                if source is None or source.fields.get("name") != column:
                    return None, f"row {r + 1} copies no pool's Name"
            elif source is None or source.fields.get(field_name) != column:
                return None, f"row {r + 1} copies {field_name} from elsewhere"
            if scale is not None:
                scales.add(scale)
    if source is None or source.heading == layout.heading:
        return None, "it copies no other pool"
    if set(layout.fields) != set(source.fields) & _POOL_FIELDS:
        return None, f"its fields differ from {source.heading!r}"
    if source.rows != layout.rows:
        return None, f"its rows do not line up with {source.heading!r}"
    if len(scales) != 1:
        return None, "its probabilities are not scaled by one constant"
    scale = scales.pop()
    for r in layout.rows:
        reason = _differs(r, layout, source, values, scale)
        if reason:
            return None, reason
    return Mirror(source=source.heading, scale=scale), ""


def _is_formula(value) -> bool:
    return isinstance(value, str) and value.startswith("=")


def _reference(formula, field_name: str):
    """(column, row, scale) for a formula that copies one cell, scale only
    for a Probability; None for anything else."""
    if not _is_formula(formula):
        return None
    text = formula.replace(" ", "")
    if field_name == "probability":
        match = _DIVIDE.fullmatch(text)
        if match and float(match.group(3)) != 0:
            return (
                _column_index(match.group(1)),
                int(match.group(2)) - 1,
                (1 / float(match.group(3))),
            )
        match = _MULTIPLY.fullmatch(text)
        if match:
            return (
                _column_index(match.group(1)),
                int(match.group(2)) - 1,
                float(match.group(3)),
            )
        return None
    match = _COPY.fullmatch(text)
    if match:
        return _column_index(match.group(1)), int(match.group(2)) - 1, None
    match = _COPY_IF_SET.fullmatch(text)
    if match and match.group(1, 2) == match.group(3, 4):
        return _column_index(match.group(1)), int(match.group(2)) - 1, None
    return None


def _column_index(letters: str) -> int:
    index = 0
    for letter in letters.upper():
        index = index * 26 + ord(letter) - ord("A") + 1
    return index - 1


def _differs(r, layout, source, values, scale) -> str:
    """Why the mirror row does not hold what a mirror of the source row
    would, or "" when it does."""
    place = f"row {r + 1}"
    for field_name in layout.fields:
        mine = values.cell(r, layout.fields[field_name])
        theirs = values.cell(r, source.fields[field_name])
        if field_name == "probability":
            if isinstance(theirs, bool) or not isinstance(theirs, (int, float)):
                return f"{place}: the source's Probability is {theirs!r}"
            if isinstance(mine, bool) or not isinstance(mine, (int, float)):
                return f"{place}: Probability is {mine!r}"
            if not math.isclose(
                mine, theirs * scale, rel_tol=_PROBABILITY_TOLERANCE, abs_tol=1e-15
            ):
                return f"{place}: Probability {mine!r} is not {theirs!r} x {scale!r}"
            continue
        if field_name == "time":
            mine, theirs = _excel_duration(mine), _excel_duration(theirs)
            if is_blank(theirs):
                return f"{place}: the source has no Time, which Excel copies as 0"
        if is_blank(mine) and is_blank(theirs):
            continue
        if mine != theirs:
            return f"{place}: {field_name} {mine!r} is not the source's {theirs!r}"
    return ""


# --- What is left behind ------------------------------------------------------


def _skipped_cells(values, formulas, mirrors) -> list[str]:
    notes = []
    for name, grid in values.items():
        if grid.name not in _READ_SHEETS:
            count = sum(
                1 for row in formulas[name].grid for value in row if not is_blank(value)
            )
            notes.append(f"sheet {name!r} is not read ({count} cells with content)")
            continue
        covered, sheet_notes = _covered(grid, mirrors)
        notes.extend(sheet_notes)
        for r, row in enumerate(formulas[name].grid):
            for c, value in enumerate(row):
                if is_blank(value) or (r, c) in covered:
                    continue
                shown = str(value)
                if len(shown) > 60:
                    shown = shown[:57] + "..."
                notes.append(
                    f"{name}!{column_letter(c)}{r + 1} is outside every "
                    f"block: {shown!r}"
                )
    return notes


def _covered(grid: _Grid, mirrors) -> tuple[set[tuple[int, int]], list[str]]:
    """The cells the reader reads on one sheet, and notes on fields and
    blocks it skips."""
    covered: set[tuple[int, int]] = set()
    notes: list[str] = []
    if grid.name == DEFAULT_VALUES_SHEET:
        if _looks_like_legacy_default_values_table(grid):
            fields = {
                normalize_name(grid.cell(0, c)): c
                for c in range(grid.ncols)
                if not is_blank(grid.cell(0, c))
            }
            r = 1
            while not is_blank(grid.cell(r, fields["name"])):
                r += 1
            covered |= {(row, c) for row in range(r) for c in fields.values()}
            notes.append(
                f"{grid.name}: the old one-table layout becomes the exercise defaults"
            )
            notes.extend(
                _unused_fields(grid.name, "the table", fields, _EXERCISE_DEFAULT_FIELDS)
            )
            return covered, notes
        layouts = _layouts(grid, start_col=0)
    else:
        covered |= {(0, 0), (1, 0)}  # the pointer and its label
        layouts = _layouts(grid)

    for layout in layouts:
        columns = list(layout.fields.values())
        last = max(layout.rows, default=1)
        heading = normalize_name(layout.heading)
        covered |= {(r, c) for r in range(last + 1) for c in columns}
        if grid.name == DEFAULT_VALUES_SHEET and heading == DEFAULT_SETTINGS_BLOCK:
            notes.append(f"{grid.name}: block {layout.heading!r} is not read")
            continue
        if grid.name == STRETCHES_SHEET and layout.heading in mirrors:
            # The mirror's trailing formula rows copy nothing but blanks.
            covered |= {(r, c) for r in range(len(grid.grid)) for c in columns}
        allowed = _allowed_fields(grid.name, heading)
        notes.extend(
            _unused_fields(
                grid.name, f"block {layout.heading!r}", layout.fields, allowed
            )
        )
        if grid.name == EXERCISES_SHEET and heading == DEFAULT_VALUES_HEADING:
            notes.append(
                f"{grid.name}: block {layout.heading!r} becomes part of the "
                f"exercise defaults"
            )
    return covered, notes


def _allowed_fields(sheet: str, heading: str) -> set[str]:
    if sheet == EXERCISES_SHEET:
        if heading == DEFAULT_VALUES_HEADING:
            return _EXERCISE_DEFAULT_FIELDS
        return _WORKOUT_FIELDS
    if sheet == STRETCHES_SHEET:
        return _POOL_FIELDS
    if heading == DEFAULT_EXERCISES_BLOCK:
        return _EXERCISE_DEFAULT_FIELDS
    if heading == DEFAULT_STRETCHES_BLOCK:
        return _STRETCH_DEFAULT_FIELDS
    return {"name"}


def _unused_fields(sheet, what, fields, allowed) -> list[str]:
    return [
        f"{sheet}: field {field_name!r} in {what} is not read"
        for field_name in fields
        if field_name not in allowed
    ]


def _odd_names(raw: RawContent) -> list[str]:
    notes = []
    for block in raw.stretch_blocks:
        if normalize_name(block.heading) == DEFAULT_VALUES_HEADING:
            notes.append(
                f"stretch pool {block.heading!r} has the name of the defaults "
                f"sheet; it is imported as an ordinary pool"
            )
    lookups: list[RawLookup] = list(raw.exercise_defaults)
    if raw.stretch_defaults is not None:
        lookups.append(raw.stretch_defaults)
    rows = [row for block in raw.workouts + raw.stretch_blocks for row in block.rows]
    rows += [row for lookup in lookups for row in lookup.rows]
    for row in rows:
        if row.name.startswith("___"):
            notes.append(
                f"{row.name_where}: {row.name!r} starts with '___'; it is "
                f"imported as it is"
            )
    return notes


# --- The check ------------------------------------------------------------------


@dataclass
class Verification:
    content: list[str]  # differences in content
    plans: list[str]  # differences in plans
    stable: bool
    counts: dict[str, int]

    @property
    def clean(self) -> bool:
        return not self.content and not self.plans and self.stable


def verify(
    book: Path,
    workouts: Path,
    settings: Settings,
    seeds=SEEDS,
    per_week: float = 1.0,
) -> Verification:
    """Compare the workbook and the workout file: content, plans, bytes. A
    mirror X = S x k in the workbook is compared with the stretch set S
    scaled by k. The file's frequencies are read with ``per_week`` sessions a
    week and no stretch done, so they compare as the chance they give."""
    history = StretchHistory(sessions_per_week=per_week)
    formulas = _load_grids(book, data_only=False)
    values = _load_grids(book, data_only=True)
    stretches_name = next(n for n, g in values.items() if g.name == STRETCHES_SHEET)
    mirrors, _ = detect_mirrors(formulas[stretches_name], values[stretches_name])
    # The names as the import writes them: a leading ``___`` taken off.
    xlsx = clean_raw_names(read_raw_workbook(book))
    json_raw, json_scale = store.raw_sets(store.read_document(workouts))
    content: list[str] = []
    plans: list[str] = []

    book_set, book_scale = tonights_stretches(xlsx.stretch_pointer, mirrors)
    if xlsx.workout_pointer != json_raw.workout_pointer:
        content.append(
            f"tonight's exercise set: {xlsx.workout_pointer!r} in the workbook, "
            f"{json_raw.workout_pointer!r} in the file"
        )
    if book_set != json_raw.stretch_pointer:
        content.append(
            f"tonight's stretch set: {book_set!r} in the workbook, "
            f"{json_raw.stretch_pointer!r} in the file"
        )
    book_scale = 1.0 if book_scale is None else book_scale
    if not math.isclose(book_scale, json_scale, rel_tol=_PROBABILITY_TOLERANCE):
        content.append(
            f"tonight's stretch scale: {book_scale!r} in the workbook, "
            f"{json_scale!r} in the file"
        )
    pool_names = [b.heading for b in xlsx.stretch_blocks]
    set_names = [name for name in pool_names if name not in mirrors]
    if set_names != [b.heading for b in json_raw.stretch_blocks]:
        content.append("the stretch sets differ in names or order")
    workout_names = [b.heading for b in xlsx.workouts]
    if workout_names != [b.heading for b in json_raw.workouts]:
        content.append("the exercise sets differ in names or order")

    plan_count = 0
    # The content is compared with the workbook's markers as ticks; the plans
    # with the workbook as a run reads it, markers and all.
    ticked, _ = ticks_for_markers(xlsx, settings)
    shared = _shared_difference(
        _build(ticked, NO_STRETCHES), _build(json_raw, NO_STRETCHES)
    )
    if shared:
        content.append(shared)
    for pool in pool_names + [NO_STRETCHES]:
        built_xlsx = _build(xlsx, pool)
        mirror = mirrors.get(pool)
        if mirror is None:
            built_json = _build(json_raw, pool)
            label = f"stretch pool {pool!r}"
        else:
            built_json = _build(json_raw, mirror.source, mirror.scale, as_heading=pool)
            label = f"stretch pool {pool!r} (as {mirror.source!r} x {mirror.scale!r})"
        if isinstance(built_xlsx, str) or isinstance(built_json, str):
            if not (isinstance(built_xlsx, str) and isinstance(built_json, str)):
                content.append(
                    f"{label}: workbook {_outcome(built_xlsx)}, "
                    f"file {_outcome(built_json)}"
                )
            continue
        difference = _difference(
            _as_chances(built_xlsx.stretch_blocks, EMPTY),
            _as_chances(built_json.stretch_blocks, history),
            label,
        )
        if difference:
            content.append(difference)
        if shared or difference:
            continue  # plans from different content differ by nature
        for workout in workout_names:
            for seed in seeds:
                plan_count += 1
                mine = _plan_text(built_xlsx, workout, seed, settings)
                theirs = _plan_text(built_json, workout, seed, settings, history)
                if mine != theirs:
                    plans.append(f"workout {workout!r}, {label}, seed {seed}")

    text = Path(workouts).read_text(encoding="utf-8")
    try:
        stable = store.dumps(store.loads(text)) == text
    except ValueError:  # a number too large to write back, such as 1e400
        stable = False
    counts = {
        "workouts": len(workout_names),
        "stretch sets": len(set_names),
        "mirrors": len(pool_names) - len(set_names),
        "exercise defaults": sum(
            len(lookup.rows) for lookup in json_raw.exercise_defaults
        ),
        "stretch defaults": (
            len(json_raw.stretch_defaults.rows) if json_raw.stretch_defaults else 0
        ),
        "plans": plan_count,
    }
    return Verification(content=content, plans=plans, stable=stable, counts=counts)


def _build(raw: RawContent, pool: str, scale: float = 1.0, as_heading=None):
    """The content with ``pool`` chosen and scaled by ``scale``. With
    ``as_heading`` the chosen set takes that name, so a stretch set scaled as
    a mirror compares with the mirror name for name, and plans print alike."""
    chosen = store.with_stretch_scale(
        dataclasses.replace(raw, stretch_pointer=pool), scale
    )
    try:
        built = build_content(chosen)
    except MalformedWorkbookError as exc:
        return str(exc)
    if as_heading is None:
        return built
    return dataclasses.replace(
        built,
        stretch_pointer=as_heading,
        stretch_blocks=tuple(
            dataclasses.replace(block, heading=as_heading)
            for block in built.stretch_blocks
        ),
    )


def _as_chances(blocks, history: StretchHistory):
    """The stretch sets with each row's probability or frequency replaced by
    the chance it gives with ``history``: a workbook row and the file row it
    became compare equal when the conversion kept the chance."""
    return tuple(
        dataclasses.replace(
            block,
            stretches=tuple(
                dataclasses.replace(
                    row,
                    probability=chance(row, history),
                    frequency=None,
                    frequency_scale=1.0,
                )
                for row in block.stretches
            ),
        )
        for block in blocks
    )


def _shared_difference(built_xlsx, built_json) -> str:
    """The first difference in what every pool shares: the workouts and the
    exercise defaults."""
    if isinstance(built_xlsx, str) or isinstance(built_json, str):
        if isinstance(built_xlsx, str) and isinstance(built_json, str):
            return ""
        return f"workbook {_outcome(built_xlsx)}, file {_outcome(built_json)}"
    for name in ("workouts", "default_values"):
        difference = _difference(
            _effective_times(built_xlsx, name),
            _effective_times(built_json, name),
            name,
        )
        if difference:
            return difference
    return ""


def _effective_times(built, name: str):
    """The workouts with a plain row's blank time read from the exercise
    defaults, as a session reads it: a time the import left out because it
    only repeated the default compares as that default. Any other part of
    the content is returned as it is."""
    if name != "workouts":
        return getattr(built, name)
    defaults = built.default_values

    def effective(row):
        if row.interval is not None:
            return row
        try:
            cell = parse_name_cell(row.name)
        except NameCellError:
            return row
        default = (
            defaults.get(normalize_name(cell.all_parts()[0])) if cell.is_plain else None
        )
        if default is None or default.interval is None:
            return row
        return dataclasses.replace(row, interval=default.interval)

    return tuple(
        dataclasses.replace(
            workout, exercises=tuple(effective(row) for row in workout.exercises)
        )
        for workout in built.workouts
    )


def _outcome(built) -> str:
    return f"refuses it ({built})" if isinstance(built, str) else "reads it"


_PLACE_FIELDS = {"row", "place", "workout_pointer_where", "stretch_pointer_where"}


def _difference(mine, theirs, path: str) -> str:
    """The first place two pieces of content differ, or "". Places are left
    out. Probabilities may differ in the last bits: Excel divides, the file
    multiplies by the scale."""
    if dataclasses.is_dataclass(mine) and dataclasses.is_dataclass(theirs):
        if type(mine) is not type(theirs):
            return f"{path}: {type(mine).__name__} != {type(theirs).__name__}"
        for f in dataclasses.fields(mine):
            if f.name in _PLACE_FIELDS:
                continue
            found = _difference(
                getattr(mine, f.name), getattr(theirs, f.name), f"{path}, {f.name}"
            )
            if found:
                return found
        return ""
    if isinstance(mine, dict) and isinstance(theirs, dict):
        if list(mine) != list(theirs):
            return f"{path}: the names differ"
        for key in mine:
            found = _difference(mine[key], theirs[key], f"{path} {key!r}")
            if found:
                return found
        return ""
    if isinstance(mine, tuple) and isinstance(theirs, tuple):
        if len(mine) != len(theirs):
            return f"{path}: {len(mine)} items != {len(theirs)} items"
        for index, (a, b) in enumerate(zip(mine, theirs), 1):
            name = getattr(a, "heading", None) or getattr(a, "name", None)
            label = f"{path} {name!r}" if name else f"{path} #{index}"
            found = _difference(a, b, label)
            if found:
                return found
        return ""
    if isinstance(mine, float) and isinstance(theirs, float):
        if math.isclose(mine, theirs, rel_tol=_PROBABILITY_TOLERANCE, abs_tol=1e-15):
            return ""
    if mine != theirs:
        return f"{path}: {_shown(mine)} in the workbook, {_shown(theirs)} in the file"
    return ""


def _shown(value) -> str:
    if isinstance(value, dt.timedelta):
        return (
            store.format_duration(value)
            if value % dt.timedelta(seconds=1) == dt.timedelta(0)
            else str(value)
        )
    return repr(value)


def _plan_text(
    content: WorkbookContent,
    workout_heading: str,
    seed: int,
    settings: Settings,
    history: StretchHistory = EMPTY,
) -> str:
    """What ``--plan-only --seed N`` prints after its first line, for one
    workout and the pool the content was built for."""
    chosen = dataclasses.replace(content, workout_pointer=workout_heading)
    try:
        selection_rng = random.Random(seed)
        workout = selected_workout(chosen, selection_rng)
        pool = selected_stretch_block(chosen)
        resolved = resolve_workout(
            workout, chosen.default_values, settings, rng=selection_rng
        )
    except MalformedWorkbookError:
        return "error"
    calibration = probability_calibration(
        pool, resolved, settings.allow_stretches_after_last_exercise, history
    )
    plan = merge(resolved, pool, settings, random.Random(seed), history)
    heading = pool.heading if pool else None
    notes = [f"note: {note}" for note in startup_notes(resolved, heading, calibration)]
    return "\n".join(notes + [render(plan, heading)])


def format_report(
    book: Path, workouts: Path, result: Verification, imported: Imported
) -> str:
    counts = result.counts
    lines = [f"Verify: {book} against {workouts}", ""]
    lines.append(
        "1. Same content: "
        + (
            "OK - {workouts} exercise sets, {exercise defaults} exercise "
            "defaults, {stretch defaults} stretch defaults, {stretch sets} "
            "stretch sets, {mirrors} mirrors and none".format(**counts)
            if not result.content
            else f"{len(result.content)} difference(s)"
        )
    )
    lines += [f"   - {line}" for line in result.content]
    lines.append(
        "2. Same plan: "
        + (
            f"OK - {counts['plans']} plans (every exercise set x every stretch "
            f"set, every mirror and none x seeds {SEEDS.start}-{SEEDS.stop - 1})"
            if not result.plans and not result.content
            else (
                "not compared, since the content differs"
                if not result.plans
                else f"{len(result.plans)} plan(s) differ"
            )
        )
    )
    lines += [f"   - {line}" for line in result.plans]
    lines.append(
        "3. Same bytes when loaded and written again: "
        + ("OK" if result.stable else "NO")
    )
    lines.append("4. Mirrors, which become a scale you pick when you train:")
    lines += [
        f"   - {heading!r} = {mirror.source!r} x {scale_text(mirror.scale)}"
        for heading, mirror in imported.mirrors.items()
    ] or ["   - none"]
    tonight = imported.document["tonight"]
    if "stretch_scale" in tonight:
        lines.append(
            f"   Tonight: {tonight['stretch_set']!r} x "
            f"{scale_text(tonight['stretch_scale'])}"
        )
    lines.append("5. Probability became frequency (times a week):")
    lines += [
        f"   - {line}"
        for line in conversion_report(
            imported.per_week, imported.per_week_source, imported.converted
        )
    ]
    lines.append("6. Times that only repeated the default:")
    lines += [f"   - {line}" for line in blanked_report(imported.blanked)]
    lines += [
        f"   - {line}"
        for line in blanked_report(imported.blanked_stretches, "Stretches")
    ]
    lines.append("7. Names cleaned:")
    lines += [f"   - {line}" for line in cleaned_report(imported.cleaned)]
    lines.append("8. Not carried over (check that nothing here is needed):")
    lines += [f"   - {line}" for line in imported.skipped] or ["   - nothing"]
    lines += ["", "Result: " + ("clean" if result.clean else "NOT clean")]
    return "\n".join(lines)


def scale_text(scale: float) -> str:
    """A scale as a person reads it: ``1/3`` when it is one over a whole
    number, else the number."""
    if 0 < scale < 1:
        whole = round(1 / scale)
        if math.isclose(1 / whole, scale, rel_tol=_PROBABILITY_TOLERANCE):
            return f"1/{whole}"
    return repr(scale)


# --- Command line ----------------------------------------------------------------


def default_out(settings: Settings) -> Path:
    """Where the import writes when no file is named: the workout file the
    program reads (WORKOUTS_PATH), or the default one
    (:func:`.first_run.default_workouts`)."""
    if settings.workouts_path is None:
        return first_run.default_workouts()
    if settings.workouts_path.suffix.lower() != ".json":
        raise SettingsError(
            f"WORKOUTS_PATH names {settings.workouts_path}, which is not a .json "
            f"workout file — name the file to write after the workbook"
        )
    return settings.workouts_path


def check_target(book: Path, out: Path) -> None:
    """Refuse a target the import must never write or read as a workout
    file: anything but a .json file, a folder, and the workbook itself."""
    book, out = Path(book), Path(out)
    if out.suffix.lower() != ".json":
        raise SettingsError(
            f"{out} is not a .json file — the workout file is written as JSON, "
            f"and the import never writes over a workbook or any other file"
        )
    if out.is_dir():
        raise SettingsError(f"{out} is a folder — name a .json file to write")
    if out.exists() and book.exists() and os.path.samefile(book, out):
        raise SettingsError(
            f"{out} is the workbook itself — name another file to write"
        )


def _reason(exc: Exception) -> str:
    """An error as one readable line: the path and the system's words for an
    OSError, the message for everything else."""
    if isinstance(exc, OSError) and exc.strerror:
        where = f"{exc.filename}: " if exc.filename else ""
        return f"{where}{exc.strerror}"
    return str(exc)


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    parser = argparse.ArgumentParser(
        prog="python -m homegym.import_xlsx",
        description=(
            "Import an Excel workbook into a workout file, or check an import. "
            "The workbook is only read, never saved."
        ),
    )
    parser.add_argument("book", type=Path, help="the workbook to import (.xlsx)")
    parser.add_argument(
        "out",
        type=Path,
        nargs="?",
        default=None,
        help=f"the workout file to write or check (default: WORKOUTS_PATH when "
        f"it is set, else {first_run.default_name()} in the project)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace an existing workout file; the old one is kept as a backup",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="write nothing; check the workout file against the workbook",
    )
    parser.add_argument(
        "--per-week",
        type=float,
        default=None,
        metavar="N",
        help="the sessions a week to convert or check with (default: what the "
        "session log shows today, read only)",
    )
    args = parser.parse_args(argv)
    if args.per_week is not None and not (
        math.isfinite(args.per_week) and args.per_week >= 1
    ):
        parser.error("--per-week must be a number from 1")

    try:
        settings = load_settings()
        out = args.out if args.out is not None else default_out(settings)
        check_target(args.book, out)
        # N from the log of the workout file the import makes (data_files).
        # The note first: with no log there the import may stop on N.
        log_note = data_files.log_note(settings, out)
        settings = data_files.for_file(settings, out)
        if log_note is not None:
            print(f"note: {log_note}")
        imported = import_workbook(args.book, settings, args.per_week)
    except (SettingsError, MalformedWorkbookError, OSError, NameClash) as exc:
        print(f"error: {_reason(exc)}", file=sys.stderr)
        return 2
    if not args.verify:
        existed = out.exists()
        try:
            first_run.make_folder(out)
            _write(out, store.dumps(imported.document), args.overwrite)
        except FileExistsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            kept = "the file there is unchanged" if existed else "nothing was written"
            print(
                f"error: could not write {out} — {_reason(exc)}; {kept}",
                file=sys.stderr,
            )
            return 2
        print(f"Wrote {out}")
        print()
    try:
        result = verify(args.book, out, settings, per_week=imported.per_week)
    except (MalformedWorkbookError, OSError) as exc:
        print(f"error: {_reason(exc)}", file=sys.stderr)
        return 2
    print(format_report(args.book, out, result, imported))
    return 0 if result.clean else 1


def _write(path: Path, text: str, overwrite: bool) -> None:
    """Write the workout file so that a whole file is on the path at every
    moment (:func:`~.store.write_atomically`), keeping the old file as a
    backup."""
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(
            f"{path} exists already — pass --overwrite to replace it (the "
            f"old file is kept as a backup)"
        )
    backup = store.write_atomically(path, text)
    if backup is not None:
        print(f"Kept the old file as {backup}")


if __name__ == "__main__":
    sys.exit(main())
