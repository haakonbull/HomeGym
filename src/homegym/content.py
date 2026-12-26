"""Workout content in memory, whatever file it was read from.

The rest of the program — resolution, merge, the runner, the session view —
works on the dataclasses here and never on a file format. A reader
(:mod:`.store` for the workout file, :mod:`.workbook` for an Excel workbook)
delivers the content as it stands in the file: a :class:`RawContent` of blocks
and rows with their cell values untouched and a place string for each, so every
error still names exactly where the problem is. :func:`build_content` turns
that into :class:`WorkbookContent` and owns every rule about what the values
*mean*: durations, probability and effort, defaults and their inheritance, the
name-cell grammar of stretch rows, duplicates and the pointers. It fails loudly
on anything that cannot be trusted.

Every name is matched forgivingly — surrounding whitespace and letter case
ignored — via :func:`normalize_name`. That one rule covers block headings
against the pointers, exercise names against default values, and item names
in the collision map.
"""

import datetime as dt
import math
import random
from collections.abc import Mapping
from dataclasses import dataclass, field

from .namecell import (
    ALTERNATIVE_SEPARATOR,
    BRACKETS,
    PART_SEPARATOR,
    NameCellError,
    parse_name_cell,
    weighted_choice,
)

DEFAULT_VALUES_HEADING = "default_values"
NO_STRETCHES = "none"
RANDOM_WORKOUT = "random"


class MalformedWorkbookError(Exception):
    """The workout content cannot be trusted; the message says exactly where."""


def normalize_name(value) -> str:
    """The forgiving form of a name: whitespace and letter case ignored."""
    return " ".join(str(value).split()).lower()


def is_blank(value) -> bool:
    """An empty value: nothing at all, or only whitespace."""
    return value is None or (isinstance(value, str) and not value.strip())


def as_duration(value, where: str) -> dt.timedelta:
    """A duration, checked: a ``timedelta`` that is not negative.

    A reader converts the shapes its file stores a time in to ``timedelta``
    first. Anything else — a string, a bare number — is not a time value and
    is reported, not guessed at.
    """
    if not isinstance(value, dt.timedelta):
        raise MalformedWorkbookError(f"{where}: expected a time value, got {value!r}")
    if value < dt.timedelta(0):
        raise MalformedWorkbookError(f"{where}: negative duration {value}")
    return value


# --- The content the program runs on ---------------------------------------


@dataclass(frozen=True)
class ExerciseRow:
    name: str  # verbatim from the cell; markers still in place
    interval: dt.timedelta | None
    row: int  # Excel row number
    # No stretches in the rest period after this row, every ``&&`` part of
    # it included: the workout file's tick, as ``_x_`` in a workbook name.
    no_stretch_after: bool = False


@dataclass(frozen=True)
class DefaultValuesRow:
    name: str
    interval: dt.timedelta | None
    exercise_time: dt.timedelta | None
    row: int


@dataclass(frozen=True)
class StretchDefaultValuesRow:
    name: str
    time: dt.timedelta | None
    # As written, not yet clamped: a mirror pool scales it before the clamp,
    # exactly as it does a probability written on the row.
    probability: float | None
    effort: int | None
    row: int


@dataclass(frozen=True)
class StretchPart:
    """One scheduled entry a stretch row expands to."""

    name: str
    time: dt.timedelta


@dataclass(frozen=True)
class StretchOption:
    """One ``//`` alternative of a stretch row: its chance of being the drawn
    form, and the ``&&`` parts scheduled when it is."""

    probability: float
    parts: tuple[StretchPart, ...]


@dataclass(frozen=True)
class StretchRow:
    name: str  # the full cell text; the row's identity in the pool
    # For a row with ``//`` or ``&&`` this is the *expected* hold time across
    # its alternatives, so probability calibration stays honest; every real
    # duration lives in ``options``. For a plain row it is the one time.
    time: dt.timedelta
    # Scaled and clamped. None for a row that has a weekly ``frequency``.
    probability: float | None
    effort: int
    row: int
    # Empty for a plain row — the name/time pair above is the whole story.
    options: tuple[StretchOption, ...] = field(default=())
    # Weekly frequency: about how many times a week the row should come. When
    # set, the merge draws it by ``frequency / N`` (N, the sessions per week,
    # from the log) and tonight's scale, caps how often it comes, and
    # ``probability`` is None. A workout file's stretch set (schema 4) sets it;
    # a workbook never does. A blank frequency in the file is no frequency:
    # the row comes every session, as a blank probability always did.
    frequency: float | None = None
    # Tonight's stretch scale (``RawBlock.probability_scale``), for a
    # frequency row. A probability row has the scale in ``probability``
    # already, and keeps 1.
    frequency_scale: float = 1.0

    def resolved_options(self) -> tuple[StretchOption, ...]:
        if self.options:
            return self.options
        return (StretchOption(1.0, (StretchPart(self.name, self.time),)),)

    def draw_parts(self, rng: random.Random) -> tuple[StretchPart, ...]:
        """The parts this row schedules this session: one alternative drawn
        by the stated probabilities (a plain row never consumes randomness)."""
        return weighted_choice(
            rng,
            [(option.probability, option.parts) for option in self.resolved_options()],
        )


@dataclass(frozen=True)
class Workout:
    heading: str
    # Where the block is, for an error about one of its rows: the error adds
    # ", row N". The reader words it, e.g. "workout 'Legs'".
    place: str
    exercises: tuple[ExerciseRow, ...]
    # Whether stretch markers in the names mark rows. A workbook marks rows
    # in the name; the workout file marks them with ``no_stretch_after``
    # only, and a marker written there is a name like any other.
    reads_markers: bool = True


@dataclass(frozen=True)
class StretchBlock:
    heading: str
    place: str  # as for Workout
    stretches: tuple[StretchRow, ...]


@dataclass(frozen=True)
class WorkbookContent:
    workouts: tuple[Workout, ...]
    default_values: dict[str, DefaultValuesRow]  # keyed by normalized name
    stretch_blocks: tuple[StretchBlock, ...]
    workout_pointer: str
    stretch_pointer: str
    workout_pointer_where: str  # where tonight's workout is chosen
    stretch_pointer_where: str  # where tonight's stretch pool is chosen


# --- The raw model a reader delivers -----------------------------------------


@dataclass(frozen=True)
class RawCell:
    """One value as the file holds it, and where an error about it points.

    A time value is already a ``timedelta`` when the file has a time there;
    any other value is passed on untouched, so an error can show it."""

    value: object  # None when the cell is empty
    where: str


@dataclass(frozen=True)
class RawRow:
    name: str  # stripped, never blank: a blank name ends the block
    row: int  # the row number errors name
    name_where: str  # the place of the name cell
    # Where a missing time is reported: the Time cell, or the row itself when
    # the block has no Time field at all.
    time_where: str
    # Every field the block declares except the name, by normalized field
    # name. A field the block does not declare is absent, which means blank.
    fields: Mapping[str, RawCell]
    # The workout file's tick on an exercise set row; a workbook has none.
    no_stretch_after: bool = False


@dataclass(frozen=True)
class RawBlock:
    """A workout or a stretch pool: a heading and its rows, in order."""

    heading: str
    place: str  # the block, for errors about the block as a whole
    rows_place: str  # the block, for errors that add ", row N"
    empty_place: str  # where an empty workout is reported
    rows: tuple[RawRow, ...]
    # Every probability in the block is multiplied by this before it is
    # clamped: a mirror pool, or the workout file's tonight.stretch_scale,
    # runs the rows scaled.
    probability_scale: float = 1.0
    # A stretch set of the workout file (schema 4): each row carries a weekly
    # ``frequency`` in place of a probability. The scale above then rides
    # along to the merge as the row's ``frequency_scale``.
    frequency_rows: bool = False


@dataclass(frozen=True)
class RawLookup:
    """One place default values are kept: a list of rows, one per name."""

    place: str  # for errors about the lookup as a whole
    # The place named when one of its names is also in an earlier lookup.
    source: str
    # Whether a name with ``//``, ``&&`` or brackets is rejected here.
    rejects_expressions: bool
    rows: tuple[RawRow, ...]


@dataclass(frozen=True)
class RawContent:
    workouts: tuple[RawBlock, ...]
    # In reading order; a name may be in only one of them.
    exercise_defaults: tuple[RawLookup, ...]
    stretch_defaults: RawLookup | None
    stretch_blocks: tuple[RawBlock, ...]
    workout_pointer: str  # stripped, never blank
    stretch_pointer: str  # stripped, never blank
    workout_pointer_where: str
    stretch_pointer_where: str
    # Where stretch defaults are kept, as an error advises: "add it here or
    # in <this>".
    stretch_defaults_place: str
    # Whether stretch markers in workout names mark rows (see Workout).
    reads_markers: bool = True


def build_content(raw: RawContent) -> WorkbookContent:
    """The content the program runs on, with every value checked."""
    workouts = tuple(_workout(block, raw.reads_markers) for block in raw.workouts)
    default_values: dict[str, DefaultValuesRow] = {}
    for lookup in raw.exercise_defaults:
        default_values = _merge_default_values(
            default_values, _exercise_default_values(lookup), source=lookup.source
        )
    stretch_default_values = (
        _stretch_default_values(raw.stretch_defaults)
        if raw.stretch_defaults is not None
        else {}
    )
    stretch_blocks = _stretch_blocks(
        raw.stretch_blocks,
        stretch_default_values,
        raw.stretch_pointer,
        raw.stretch_defaults_place,
    )
    return WorkbookContent(
        workouts=workouts,
        default_values=default_values,
        stretch_blocks=stretch_blocks,
        workout_pointer=raw.workout_pointer,
        stretch_pointer=raw.stretch_pointer,
        workout_pointer_where=raw.workout_pointer_where,
        stretch_pointer_where=raw.stretch_pointer_where,
    )


def selected_workout(
    content: WorkbookContent, rng: random.Random | None = None
) -> Workout:
    """The workout to run this session.

    The pointer (tonight's exercise set, or the exercises sheet's pointer cell)
    names a workout, and that one is returned. The reserved word ``random``
    makes the program choose: one is drawn uniformly from all the workouts
    using ``rng`` (a fresh :class:`random.Random` when none is injected; a
    seeded one makes the choice reproducible). The default values live outside
    ``content.workouts``, so they can never be drawn or named. A pointer that
    names no workout is an error."""
    wanted = normalize_name(content.workout_pointer)
    if wanted == RANDOM_WORKOUT:
        if not content.workouts:
            raise MalformedWorkbookError(
                f"{content.workout_pointer_where}: {RANDOM_WORKOUT!r} asks for a "
                f"random exercise set, but there are none to choose from"
            )
        chooser = rng if rng is not None else random.Random()
        return chooser.choice(content.workouts)
    if wanted == DEFAULT_VALUES_HEADING:
        raise MalformedWorkbookError(
            f"{content.workout_pointer_where}: {DEFAULT_VALUES_HEADING!r} is kept "
            f"for the defaults and never names an exercise set — choose "
            f"another one"
        )
    for workout in content.workouts:
        if normalize_name(workout.heading) == wanted:
            return workout
    available = ", ".join(w.heading for w in content.workouts)
    raise MalformedWorkbookError(
        f"{content.workout_pointer_where}: there is no exercise set "
        f"named {content.workout_pointer!r} — available: {available}"
    )


def selected_stretch_block(content: WorkbookContent) -> StretchBlock | None:
    """The stretch pool the pointer names, or None for a session without
    stretches (the reserved word ``none``)."""
    wanted = normalize_name(content.stretch_pointer)
    if wanted == NO_STRETCHES:
        return None
    for block in content.stretch_blocks:
        if normalize_name(block.heading) == wanted:
            return block
    available = ", ".join(b.heading for b in content.stretch_blocks)
    raise MalformedWorkbookError(
        f"{content.stretch_pointer_where}: there is no stretch set "
        f"named {content.stretch_pointer!r} — available: {available}, "
        f"or {NO_STRETCHES!r} for a session without stretches"
    )


# --- Building -----------------------------------------------------------------


def _workout(block: RawBlock, reads_markers: bool = True) -> Workout:
    exercises = tuple(
        ExerciseRow(
            name=row.name,
            interval=_optional_duration(row, "time"),
            row=row.row,
            no_stretch_after=row.no_stretch_after,
        )
        for row in block.rows
    )
    if not exercises:
        raise MalformedWorkbookError(
            f"{block.empty_place}: it has no exercises, so a session with "
            f"it would end at once"
        )
    return Workout(
        heading=block.heading,
        place=block.rows_place,
        exercises=exercises,
        reads_markers=reads_markers,
    )


def _exercise_default_values(lookup: RawLookup) -> dict[str, DefaultValuesRow]:
    default_values: dict[str, DefaultValuesRow] = {}
    for row in lookup.rows:
        if lookup.rejects_expressions:
            _reject_expression_in_lookup_name(row.name, row.name_where)
        key = normalize_name(row.name)
        if key in default_values:
            raise MalformedWorkbookError(
                f"{lookup.place}: {row.name!r} appears twice (rows "
                f"{default_values[key].row} and {row.row}) — a lookup table "
                f"needs exactly one row per exercise name"
            )
        default_values[key] = DefaultValuesRow(
            name=row.name,
            interval=_optional_duration(row, "time"),
            exercise_time=_optional_duration(row, "exercise time"),
            row=row.row,
        )
    return default_values


def _stretch_default_values(lookup: RawLookup) -> dict[str, StretchDefaultValuesRow]:
    default_values: dict[str, StretchDefaultValuesRow] = {}
    for row in lookup.rows:
        if lookup.rejects_expressions:
            _reject_expression_in_lookup_name(row.name, row.name_where)
        key = normalize_name(row.name)
        if key in default_values:
            raise MalformedWorkbookError(
                f"{lookup.place}: {row.name!r} appears twice (rows "
                f"{default_values[key].row} and {row.row}) — a lookup table "
                f"needs exactly one row per stretch name"
            )
        default_values[key] = StretchDefaultValuesRow(
            name=row.name,
            time=_optional_duration(row, "time"),
            probability=_optional_probability(row),
            effort=_optional_effort(row),
            row=row.row,
        )
    return default_values


def _merge_default_values(
    earlier: dict[str, DefaultValuesRow],
    new_values: dict[str, DefaultValuesRow],
    *,
    source: str,
) -> dict[str, DefaultValuesRow]:
    merged = dict(earlier)
    for key, row in new_values.items():
        if key in merged:
            raise MalformedWorkbookError(
                f"{source}: {row.name!r} also appears in another exercise "
                f"default-values location; keep the lookup row in only one place"
            )
        merged[key] = row
    return merged


def _stretch_blocks(
    blocks: tuple[RawBlock, ...],
    default_values: dict[str, StretchDefaultValuesRow],
    selected_heading: str,
    defaults_place: str,
) -> tuple[StretchBlock, ...]:
    """Only the pool the pointer selects is read row by row; the others keep
    their heading so a pointer miss can list them."""
    wanted = normalize_name(selected_heading)
    if wanted == NO_STRETCHES:
        return ()
    selected = next(
        (block for block in blocks if normalize_name(block.heading) == wanted),
        None,
    )
    if selected is None:
        return tuple(
            StretchBlock(heading=block.heading, place=block.rows_place, stretches=())
            for block in blocks
        )
    return (_stretch_block(selected, default_values, defaults_place),)


def _stretch_block(
    block: RawBlock,
    default_values: dict[str, StretchDefaultValuesRow],
    defaults_place: str,
) -> StretchBlock:
    scale = block.probability_scale
    rows_by_name: dict[str, StretchRow] = {}
    for row in block.rows:
        name = row.name
        key = normalize_name(name)
        if key in rows_by_name:
            raise MalformedWorkbookError(
                f"{block.place}: duplicate stretch name {name!r} (rows "
                f"{rows_by_name[key].row} and {row.row}) — a stretch block is a "
                f"pool of distinct things; rename or remove one"
            )
        cell = _parsed_name_cell(row)
        row_time = _optional_duration(row, "time")
        if cell.is_plain:
            default = default_values.get(key)
            time = row_time if row_time is not None else _default_time(default)
            if time is None:
                raise MalformedWorkbookError(
                    f"{row.time_where}: stretch {name!r} has no time — add it "
                    f"here or in {defaults_place}"
                )
            frequency = _frequency(row) if block.frequency_rows else None
            probability = (
                None
                if frequency is not None
                else _probability(row, scale, None if block.frequency_rows else default)
            )
            effort = _effort(row, default)
            options: tuple[StretchOption, ...] = ()
        else:
            # The row's Time cell applies to each part; a blank one lets every
            # part resolve its own default. The Probability and Effort columns
            # belong to the whole row — parts of a pair could carry disagreeing
            # defaults, so blank cells here mean the ordinary 1 and 2, never a
            # part's lookup.
            options = _stretch_options(
                row, cell, row_time, default_values, defaults_place
            )
            time = _expected_hold_time(options)
            frequency = _frequency(row) if block.frequency_rows else None
            probability = None if frequency is not None else _probability(row, scale)
            effort = _effort(row)
        rows_by_name[key] = StretchRow(
            name=name,
            time=time,
            probability=probability,
            effort=effort,
            row=row.row,
            options=options,
            frequency=frequency,
            frequency_scale=scale if frequency is not None else 1.0,
        )
    return StretchBlock(
        heading=block.heading,
        place=block.rows_place,
        stretches=tuple(rows_by_name.values()),
    )


def _reject_expression_in_lookup_name(name: str, where: str) -> None:
    """A lookup row describes exactly one name: parts of an expression cell
    are looked up individually under their full spliced names, so operators
    or brackets in a lookup name would build a row nothing can ever match —
    a silent dead default."""
    if any(
        token in name for token in (ALTERNATIVE_SEPARATOR, PART_SEPARATOR, *BRACKETS)
    ):
        raise MalformedWorkbookError(
            f"{where}: {name!r} — '{ALTERNATIVE_SEPARATOR}', "
            f"'{PART_SEPARATOR}' and brackets have no meaning in a lookup "
            f"name; list each variant on its own row"
        )


def _parsed_name_cell(row: RawRow):
    """The cell's validated expression, with a malformed one reported by its
    place like every other cell error."""
    try:
        return parse_name_cell(row.name)
    except NameCellError as exc:
        raise MalformedWorkbookError(f"{row.name_where}: {exc}")


def _default_time(default: StretchDefaultValuesRow | None) -> dt.timedelta | None:
    return default.time if default is not None else None


def _stretch_options(
    row: RawRow,
    cell,
    row_time: dt.timedelta | None,
    default_values: dict[str, StretchDefaultValuesRow],
    defaults_place: str,
) -> tuple[StretchOption, ...]:
    """The row's alternatives with every part's time resolved: the row's Time
    cell wins for all parts, a blank one sends each part to its own default,
    and a part with neither fails at startup — never mid-plan."""
    options = []
    for alternative in cell.alternatives:
        parts = []
        for part_name in alternative.parts:
            time = row_time
            if time is None:
                time = _default_time(default_values.get(normalize_name(part_name)))
            if time is None:
                raise MalformedWorkbookError(
                    f"{row.time_where}: {part_name!r} (in {cell.text!r}) has no "
                    f"time — give the row a time or add the part to "
                    f"{defaults_place}"
                )
            parts.append(StretchPart(name=part_name, time=time))
        options.append(
            StretchOption(probability=alternative.probability, parts=tuple(parts))
        )
    return tuple(options)


def _expected_hold_time(options: tuple[StretchOption, ...]) -> dt.timedelta:
    """The mean hold time across alternatives, weighted by their draw
    probabilities — what the row asks of a session on average, which is the
    quantity probability calibration compares against the rest time."""
    expected = dt.timedelta(0)
    for option in options:
        held = sum((part.time for part in option.parts), dt.timedelta(0))
        expected += held * option.probability
    return expected


def _cell(row: RawRow, field_name: str) -> RawCell | None:
    """The field's cell on this row, or None when it is blank or the block
    does not declare the field at all."""
    cell = row.fields.get(field_name)
    if cell is None or is_blank(cell.value):
        return None
    return cell


def _optional_duration(row: RawRow, field_name: str) -> dt.timedelta | None:
    cell = _cell(row, field_name)
    if cell is None:
        return None
    return as_duration(cell.value, cell.where)


def _optional_probability(row: RawRow) -> float | None:
    cell = _cell(row, "probability")
    if cell is None:
        return None
    return _written_probability(cell.value, cell.where)


def _frequency(row: RawRow) -> float | None:
    """The row's weekly frequency, or None when it is blank (every session).
    A finite number from 0; 0 means never."""
    cell = _cell(row, "frequency")
    if cell is None:
        return None
    value = cell.value
    if finite_number(value) is None:
        raise MalformedWorkbookError(
            f"{cell.where}: frequency must be a number of times a week, got "
            f"{shown(value)}"
        )
    if value < 0:
        raise MalformedWorkbookError(
            f"{cell.where}: frequency cannot be negative, got {shown(value)}"
        )
    return float(value)


def _optional_effort(row: RawRow) -> int | None:
    cell = _cell(row, "effort")
    if cell is None:
        return None
    return _effort_value(cell.value, cell.where)


def _probability(
    row: RawRow, scale: float, default: StretchDefaultValuesRow | None = None
) -> float:
    """The row's probability, scaled for a mirror pool and then clamped."""
    cell = _cell(row, "probability")
    if cell is None:
        if default is not None and default.probability is not None:
            return _clamped(default.probability * scale)
        # A blank cell is a real value: always included.
        return _clamped(1.0 * scale)
    return _clamped(_written_probability(cell.value, cell.where) * scale)


def finite_number(value) -> float | None:
    """``value`` as a float when it is a number a float can hold, else None:
    not a bool, not NaN or infinite, and not an integer too large for a float
    (JSON allows ``1`` followed by 400 zeros)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def shown(value) -> str:
    """``value`` for an error message, cut short when it is very long."""
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def _written_probability(value, where: str) -> float:
    """A probability as written, checked: a finite number from 0 up."""
    if finite_number(value) is None:
        raise MalformedWorkbookError(
            f"{where}: probability must be a number, got {shown(value)}"
        )
    if value < 0:
        raise MalformedWorkbookError(
            f"{where}: probability cannot be negative, got {shown(value)}"
        )
    return float(value)


def _clamped(probability: float) -> float:
    """Anything above 1 means 1 — deliberately, so a source pool can hold
    e.g. 3 and a mirror scaled by 1/3 still lands on exactly 1. The scale
    applies to the value as written, before the clamp. Clamping at this
    boundary keeps every downstream reader (selection, calibration) on the
    effective value."""
    return min(probability, 1.0)


def _effort(row: RawRow, default: StretchDefaultValuesRow | None = None) -> int:
    cell = _cell(row, "effort")
    if cell is None:
        if default is not None and default.effort is not None:
            return default.effort
        return 2  # ordinary; the column is only filled in where that is wrong
    return _effort_value(cell.value, cell.where)


def _effort_value(value, where: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not value.is_integer())
    ):
        raise MalformedWorkbookError(
            f"{where}: effort must be a whole number from 1 to 4, got {value!r}"
        )
    effort = int(value)
    if not 1 <= effort <= 4:
        raise MalformedWorkbookError(
            f"{where}: effort must be between 1 and 4, got {effort}"
        )
    return effort
