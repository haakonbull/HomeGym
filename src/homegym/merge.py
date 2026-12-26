"""Merges a stretch pool into a workout's rest periods.

Pure logic: no Excel, no speech, no clock. Randomness is injected as a
``random.Random`` so tests can seed it.

Probability decides who takes part; effort decides where they go:

1. **Selection** — every stretch gets a random draw in ``[0, 1)`` and takes part
   when that draw is less than or equal to its probability. The selected set is
   packed greedily against the total stretchable rest time. If
   ``ALLOW_STRETCHES_AFTER_LAST_EXERCISE`` is enabled, the final exercise adds an
   open-ended stretch tail, so every stretch that passes its probability roll can
   be placed even when the ordinary rest periods are too short. See
   :func:`realized_score` for the scoring function.
2. **Placement** — the rest periods are walked first to last, each taking
   the heaviest remaining selected stretch that fits and does not collide,
   so the demanding mobility work lands early and the session winds down.

**Weekly frequency.** A row with a ``frequency`` f instead of a probability
rolls against ``min(1, f / N × scale)``, the scale being tonight's, N being the
sessions per week from the log. It is out while it was done c = ⌈f⌉ times in
the last 7·c/f days, and the rows furthest behind (done / c) are packed first;
rows with a probability are 0 behind, so they pack as they always did. The
history is a seam: :data:`~.stretch_history.EMPTY` by default (N = 1, nothing
done), so a merge without one never reads the log.

An expression row (a name with ``//`` or ``&&``) rolls once for the whole row:
when selected, it draws which ``//`` alternative it takes this session and its
``&&`` parts enter placement as individual stretches — so a left/right pair is
selected together, and a restart's replan draws the form afresh.
"""

import datetime as dt
import math
import random
from dataclasses import dataclass

from .content import StretchBlock, StretchRow, normalize_name
from .resolve import ResolvedWorkout
from .stretch_history import EMPTY, StretchHistory
from .settings import Settings

ZERO = dt.timedelta(0)


@dataclass(frozen=True)
class PlannedStretch:
    name: str
    time: dt.timedelta
    effort: int
    # The stretch-set row it was drawn from, as its cell is written: the row's
    # identity in the session log. For a row with ``//`` or ``&&`` it is
    # the whole cell, while ``name`` is the part spoken. None means the same
    # as ``name``. Not ``StretchRow.row`` in content.py, which is the sheet
    # row number (an int).
    row: str | None = None


@dataclass(frozen=True)
class PlannedExercise:
    name: str
    interval: dt.timedelta
    exercise_time: dt.timedelta
    stretches: tuple[PlannedStretch, ...]
    # Silence left in this exercise's window after the exercise time. The runner
    # waits it before any placed stretches, so stretches are never silently
    # extended beyond their spoken hold time.
    # Zero for the last exercise: its rest period is cut short, because an
    # interval exists to get the user ready for the next exercise and after
    # the last one there is no next.
    silent_rest: dt.timedelta

    @property
    def span(self) -> dt.timedelta:
        """How long this exercise lasts in the session: its whole interval,
        but for the last one only its exercise time and any stretches after."""
        return (
            self.exercise_time
            + self.silent_rest
            + sum((stretch.time for stretch in self.stretches), ZERO)
        )


@dataclass(frozen=True)
class SessionPlan:
    workout_heading: str
    exercises: tuple[PlannedExercise, ...]

    @property
    def total_duration(self) -> dt.timedelta:
        """Announcement of the first exercise to the finish announcement.

        Ordinary exercises consume their whole interval because their silent
        rest and placed stretches fill exactly that span. The last exercise
        normally consumes only its exercise time, but when post-workout
        stretching is enabled it may also carry stretches after that exercise.
        """
        return sum((e.span for e in self.exercises), ZERO)


def merge(
    resolved: ResolvedWorkout,
    pool: StretchBlock | None,
    settings: Settings,
    rng: random.Random,
    history: StretchHistory = EMPTY,
) -> SessionPlan:
    exercises = resolved.exercises
    allow_tail = settings.allow_stretches_after_last_exercise
    gaps = _stretchable_gaps(resolved, include_last=allow_tail)
    capacity = _capacity(resolved, gaps)

    stretches = pool.stretches if pool is not None else ()
    selected = _select(stretches, capacity, rng, history)
    placed_by_gap = _place(selected, resolved, gaps, settings.collisions, allow_tail)

    planned = []
    last = len(exercises) - 1
    for i, exercise in enumerate(exercises):
        placed = placed_by_gap.get(i, ())
        held = sum((s.time for s in placed), ZERO)
        silent_rest = ZERO if i == last else exercise.rest_period - held
        planned.append(
            PlannedExercise(
                name=exercise.name,
                interval=exercise.interval,
                exercise_time=exercise.exercise_time,
                stretches=placed,
                silent_rest=silent_rest,
            )
        )
    return SessionPlan(workout_heading=resolved.heading, exercises=tuple(planned))


def realized_score(probability: float, rng: random.Random) -> float | None:
    draw = rng.random()
    if draw > probability:
        return None
    return draw


def probability_calibration(
    pool: StretchBlock | None,
    resolved: ResolvedWorkout,
    allow_stretches_after_last_exercise: bool = False,
    history: StretchHistory = EMPTY,
) -> float | None:
    """The factor the pool's probabilities should be scaled by so that the
    stretch time they ask for on average matches the rest time this workout
    offers. None when there is nothing to compare, or when stretches may go on
    after the last exercise, so that all of them fit. The caller speaks
    up only when the factor is below 0.8."""
    if pool is None:
        return None
    gaps = _stretchable_gaps(resolved, include_last=allow_stretches_after_last_exercise)
    capacity = _capacity(resolved, gaps)
    if capacity is None:
        return None
    # A row at its cap asks for nothing tonight.
    demand = sum(
        (
            s.time * chance(s, history)
            for s in pool.stretches
            if behind(s, history) is not None
        ),
        ZERO,
    )
    if demand == ZERO:
        return None
    return capacity / demand


def chance(stretch: StretchRow, history: StretchHistory = EMPTY) -> float:
    """The chance ``stretch`` takes part tonight, before its cap: its
    probability, or for a frequency row ``min(1, f / N × scale)``, the scale
    being tonight's stretch scale. A frequency that is not a finite number
    above 0 has no chance (the reader must refuse NaN and infinity)."""
    f = stretch.frequency
    if f is None:
        return stretch.probability
    if not _valid_frequency(f):
        return 0.0
    # Tonight's factor multiplies inside the clamp, as it does a probability,
    # so a row written above 1 stays certain under a factor below 1.
    return min(1.0, f / history.sessions_per_week * stretch.frequency_scale)


def behind(stretch: StretchRow, history: StretchHistory = EMPTY) -> float | None:
    """How far behind a frequency row is, done / c with c = ⌈f⌉ over the last
    7·c/f days; None when it reached its cap there, or when f is not a finite
    number above 0. A probability row is never behind: 0."""
    f = stretch.frequency
    if f is None:
        return 0.0
    if not _valid_frequency(f):
        return None
    cap = math.ceil(f)
    days = 7 * (cap / f)  # cap / f first: 7 * cap can be too big for a float
    if days > _LONGEST_WINDOW_DAYS:
        # A tiny f gives a window longer than any log, or than a datetime can
        # reach back: every session in the log is inside it.
        done = history.done_since(stretch.name, dt.datetime.min)
    else:
        done = history.done_within(stretch.name, dt.timedelta(days=days))
    return None if done >= cap else done / cap


# Longer than any session log will be (about 100 years), and short enough
# that ``as_of - window`` never leaves the range of a datetime.
_LONGEST_WINDOW_DAYS = 36_500


def _valid_frequency(f: float) -> bool:
    """0, a negative number, NaN and infinity are no frequency to draw by:
    such a row never comes. The step that reads ``frequency`` from a file
    must refuse NaN and infinity with an error; this only keeps the merge
    from raising on them."""
    return math.isfinite(f) and f > 0


def _stretchable_gaps(
    resolved: ResolvedWorkout, include_last: bool = False
) -> list[int]:
    """Indices of the exercises whose rest periods may take stretches: from
    where the marker says stretching starts, up to but not including the
    last exercise unless the settings allow a post-workout stretch tail."""
    stop = len(resolved.exercises) if include_last else len(resolved.exercises) - 1
    return [
        i
        for i in range(resolved.stretching_starts_at, stop)
        if resolved.exercises[i].allows_stretches
    ]


def _capacity(resolved: ResolvedWorkout, gaps: list[int]) -> dt.timedelta | None:
    """The time ``gaps`` (from :func:`_stretchable_gaps`) have for stretches.
    None when there is no limit: the last exercise is among them, and what
    comes after it has no next exercise to wait for."""
    if gaps and gaps[-1] == len(resolved.exercises) - 1:
        return None
    return sum((resolved.exercises[i].rest_period for i in gaps), ZERO)


@dataclass(frozen=True)
class _Selected:
    name: str
    time: dt.timedelta
    effort: int
    score: float
    row: str
    behind: float = 0.0


def _select(
    stretches: tuple[StretchRow, ...],
    capacity: dt.timedelta | None,
    rng: random.Random,
    history: StretchHistory = EMPTY,
) -> list[_Selected]:
    """Probability-roll, then pack against the total stretchable time.

    One roll decides whether a row takes part, then a selected expression row
    draws which alternative it takes this session; the drawn parts enter the
    ranking as individual stretches sharing the row's score and effort, so a
    pair is selected together but placed — and, when time runs out, dropped —
    one part at a time. Plain rows consume exactly the randomness they always
    did.

    A frequency row rolls the same way against :func:`chance`, is left out at
    its cap, and the rows furthest behind pack first (:func:`behind`)."""
    scored = []
    for stretch in stretches:
        score = realized_score(chance(stretch, history), rng)
        if score is None:
            continue
        standing = behind(stretch, history)
        if standing is None:
            continue
        for part in stretch.draw_parts(rng):
            scored.append(
                _Selected(
                    name=part.name,
                    time=part.time,
                    effort=stretch.effort,
                    score=score,
                    row=stretch.name,
                    behind=standing,
                )
            )
    scored.sort(key=lambda s: s.score, reverse=True)
    # Stable: rows equally behind keep the score order above. Every
    # probability row is 0 behind, so a pool of them keeps it unchanged.
    scored.sort(key=lambda s: s.behind)
    if capacity is None:
        return scored

    selected = []
    remaining = capacity
    for candidate in scored:
        if candidate.time <= remaining:
            selected.append(candidate)
            remaining -= candidate.time
    return selected


def _place(
    selected: list[_Selected],
    resolved: ResolvedWorkout,
    gaps: list[int],
    collisions: dict[str, tuple[str, ...]],
    allow_tail: bool = False,
) -> dict[int, tuple[PlannedStretch, ...]]:
    """Effort decides where the selected set goes: rest periods first to
    last, each repeatedly taking the heaviest remaining stretch that fits
    the time left and collides with nothing it would sit next to. Heavy-
    first is a goal, not a constraint — the only reasons to pass over a
    stretch are that it does not fit or that it collides. A selected
    stretch that never finds a slot is dropped."""
    pairs = _collision_pairs(collisions)
    exercises = resolved.exercises
    # Heaviest first; the realized score breaks ties so the draw, not the
    # workbook row order, decides between equals.
    remaining = sorted(selected, key=lambda s: (s.effort, s.score), reverse=True)

    placed_by_gap: dict[int, tuple[PlannedStretch, ...]] = {}
    for i in gaps:
        time_left = (
            sum((candidate.time for candidate in remaining), ZERO)
            if allow_tail and i == len(exercises) - 1
            else exercises[i].rest_period
        )
        previous_item = exercises[i].name
        next_exercise = exercises[i + 1].name if i + 1 < len(exercises) else None
        placed = []
        while True:
            pick = None
            for candidate in remaining:
                if candidate.time > time_left:
                    continue
                if _collides(pairs, candidate.name, previous_item):
                    continue
                # Only the *last* stretch in a gap sits against the coming
                # exercise, so a collision with it forbids only that final
                # position — not every appearance in the gap. A candidate that
                # collides with the next exercise may still take this slot as
                # long as a shield is available: another selected stretch that
                # can follow it and safely end the gap. Without a shield it
                # would have to be last, so it stays ineligible here.
                if (
                    next_exercise is not None
                    and _collides(pairs, candidate.name, next_exercise)
                    and not _has_shield(
                        candidate, remaining, time_left, pairs, next_exercise
                    )
                ):
                    continue
                pick = candidate
                break
            if pick is None:
                break
            remaining.remove(pick)
            placed.append(
                PlannedStretch(
                    name=pick.name, time=pick.time, effort=pick.effort, row=pick.row
                )
            )
            time_left -= pick.time
            previous_item = pick.name
        if placed:
            placed_by_gap[i] = tuple(placed)
    return placed_by_gap


def _has_shield(
    candidate: _Selected,
    remaining: list[_Selected],
    time_left: dt.timedelta,
    pairs: set[frozenset[str]],
    next_exercise: str,
) -> bool:
    """Whether ``candidate`` — which collides with the coming exercise — can be
    placed without ending the gap. True when some other still-unplaced stretch
    fits in the time left after ``candidate``, does not collide with it (so it
    can follow immediately), and does not itself collide with the next exercise
    (so it can safely be last). That follower shields ``candidate`` from the
    announcement, so only actual adjacent pairs stay forbidden."""
    budget = time_left - candidate.time
    for shield in remaining:
        if shield is candidate:
            continue
        if shield.time > budget:
            continue
        if _collides(pairs, shield.name, candidate.name):
            continue
        if _collides(pairs, shield.name, next_exercise):
            continue
        return True
    return False


def _collision_pairs(collisions: dict[str, tuple[str, ...]]) -> set[frozenset[str]]:
    """Each declared pair, symmetric, under forgiving names: declaring that
    A collides with B also prevents B from preceding A."""
    pairs = set()
    for name, others in collisions.items():
        for other in others:
            pairs.add(frozenset((normalize_name(name), normalize_name(other))))
    return pairs


def _collides(pairs: set[frozenset[str]], a: str, b: str) -> bool:
    return frozenset((normalize_name(a), normalize_name(b))) in pairs
