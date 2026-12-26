"""Turns raw workout rows into resolved exercises the merge can pack.

Resolution answers four questions per exercise: what its name is once
stretch markers are stripped, how long its interval is (workout row, then
the default values, then the global fallback), how long its exercise time is
(the default values, then the global default, clamped to the interval), and
where in the workout stretching is allowed to begin.

A row may also hold a name-cell expression (:mod:`.namecell`): ``//``
alternatives are rolled here — once per program run, so a restart keeps the
same workout — and ``&&`` parts expand into consecutive exercises, each
resolving its own interval and exercise time under its own name. Markers mark
the row, whichever alternative wins.

A row from the workout file carries no markers: its ``no_stretch_after``
tick does what ``_x_`` does in a workbook name, and a marker written in its
name is left in place, so the startup report names it.
"""

import datetime as dt
import random
import re
from dataclasses import dataclass, field, replace

from .content import (
    DefaultValuesRow,
    MalformedWorkbookError,
    Workout,
    normalize_name,
)
from .namecell import NameCellError, parse_name_cell
from .settings import Settings


@dataclass(frozen=True)
class ResolvedExercise:
    name: str  # marker-free; spoken, displayed, looked up and logged as this
    interval: dt.timedelta
    exercise_time: dt.timedelta  # clamped: never exceeds the interval
    used_fallback: bool  # neither the row nor default_values had a time
    allows_stretches: bool = True
    # Where it came from: the row number in its set (counted from 1 in a
    # workout file, the sheet row in a workbook), and whether that row's
    # name cell is one plain name, with no ``//`` and no ``&&``. Only such a
    # row can take a time for next time (next_time.py). Not part of what the
    # exercise *is*, so two exercises from different rows still compare equal.
    source_row: int | None = field(default=None, compare=False)
    plain_row: bool = field(default=False, compare=False)

    @property
    def rest_period(self) -> dt.timedelta:
        """What remains of the interval once the exercise time is over —
        the only part stretches are packed into. Never negative, because
        the exercise time is clamped."""
        return self.interval - self.exercise_time


@dataclass(frozen=True)
class ResolvedWorkout:
    heading: str
    exercises: tuple[ResolvedExercise, ...]
    # Index of the first exercise whose rest period may take stretches. A
    # marked exercise is the last one before stretching begins, so its own
    # rest period is the first that is fair game. No marker means 0.
    stretching_starts_at: int
    # Startup reports: both are named before the session starts, and neither
    # stops it.
    fallback_names: tuple[str, ...]
    suspected_marker_typos: tuple[str, ...]


def resolve_workout(
    workout: Workout,
    default_values: dict[str, DefaultValuesRow],
    settings: Settings,
    rng: random.Random | None = None,
) -> ResolvedWorkout:
    rng = rng if rng is not None else random.Random()
    exercises: list[ResolvedExercise] = []
    stretching_starts_at = 0
    marker_seen = False
    fallback_names = []
    suspected_typos = []
    no_stretch_before_indexes: list[int] = []
    no_stretch_after_indexes: list[int] = []
    current_no_stretch_indexes: set[int] = set()

    for row in workout.exercises:
        (
            cell_text,
            carried_marker,
            carried_no_stretch_marker,
            carried_no_stretch_before_marker,
            carried_no_stretch_after_marker,
        ) = (
            strip_all_markers(row.name, settings)
            if workout.reads_markers
            else (row.name, False, False, False, False)
        )

        # Markers are stripped from the whole cell before the expression is
        # read, so a marker marks the row whichever alternative wins. The roll
        # happens here — once per program run — and each drawn part becomes its
        # own exercise under its own name.
        try:
            cell = parse_name_cell(cell_text)
        except NameCellError as exc:
            raise MalformedWorkbookError(f"{workout.place}, row {row.row}: {exc}")
        first_index = len(exercises)

        for name in cell.roll(rng):
            suspected_typos.extend(_underscore_fenced_tokens(name))

            default = default_values.get(normalize_name(name))
            interval = row.interval
            if interval is None and default is not None:
                interval = default.interval
            used_fallback = interval is None
            if used_fallback:
                interval = settings.fallback_interval
                fallback_names.append(name)

            exercise_time = settings.default_exercise_time
            if default is not None and default.exercise_time is not None:
                exercise_time = default.exercise_time
            exercise_time = min(exercise_time, interval)

            exercises.append(
                ResolvedExercise(
                    name=name,
                    interval=interval,
                    exercise_time=exercise_time,
                    used_fallback=used_fallback,
                    allows_stretches=True,
                    source_row=row.row,
                    plain_row=cell.is_plain,
                )
            )

        last_index = len(exercises) - 1
        if carried_marker and not marker_seen:
            # The marked row is the last thing before stretching begins, so
            # for an expanded pair that is its final part's rest period.
            marker_seen = True
            stretching_starts_at = last_index
        if carried_no_stretch_marker or row.no_stretch_after:
            current_no_stretch_indexes.update(range(first_index, last_index + 1))
        if carried_no_stretch_before_marker:
            no_stretch_before_indexes.append(first_index)
        if carried_no_stretch_after_marker:
            no_stretch_after_indexes.append(first_index)

    if (
        no_stretch_before_indexes
        or no_stretch_after_indexes
        or current_no_stretch_indexes
    ):
        before_cutoff = max(no_stretch_before_indexes, default=0)
        after_cutoff = min(no_stretch_after_indexes, default=len(exercises))
        exercises = [
            (
                exercise
                if (
                    before_cutoff <= index < after_cutoff
                    and index not in current_no_stretch_indexes
                )
                else replace(exercise, allows_stretches=False)
            )
            for index, exercise in enumerate(exercises)
        ]

    return ResolvedWorkout(
        heading=workout.heading,
        exercises=tuple(exercises),
        stretching_starts_at=stretching_starts_at,
        fallback_names=tuple(fallback_names),
        suspected_marker_typos=tuple(suspected_typos),
    )


def strip_all_markers(
    name: str, settings: Settings
) -> tuple[str, bool, bool, bool, bool]:
    """The name with every kind of marker removed, in the order they are
    read, and whether it carried each: the stretch-start marker, the
    no-stretch marker, the nothing-before marker and the nothing-after
    marker."""
    name, start = strip_markers(name, settings.stretch_markers)
    name, no_stretch = strip_markers(name, settings.no_stretch_markers)
    name, before = strip_markers(name, settings.no_stretch_before_markers)
    name, after = strip_markers(name, settings.no_stretch_after_markers)
    return name, start, no_stretch, before, after


def strip_markers(name: str, markers: tuple[str, ...]) -> tuple[str, bool]:
    """The name with every stretch marker removed, and whether one was there.

    The marker decides where stretching starts and nothing else, so it is
    stripped before the name is used for anything at all — speech, display,
    the ``default_values`` lookup, the collision map, and the session log.
    Matching is as forgiving as everything else: letter case ignored.
    """
    stripped = name
    found = False
    for marker in sorted(markers, key=len, reverse=True):
        pattern = re.compile(re.escape(marker), re.IGNORECASE)
        stripped, hits = pattern.subn(" ", stripped)
        found = found or hits > 0
    return " ".join(stripped.split()), found


def _underscore_fenced_tokens(marker_free_name: str) -> list[str]:
    """Leftover ``_like_this_`` tokens after stripping. No real exercise or
    stretch name contains an underscore, so these are almost certainly
    misspelled markers — reported at startup instead of being read out loud
    mid-session."""
    return [
        token
        for token in marker_free_name.split()
        if len(token) > 2 and token.startswith("_") and token.endswith("_")
    ]
