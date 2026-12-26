"""Rendering the planned session as text.

The full sequence is printable before a session starts, so the user can see
what the merge decided without sitting through it. Speech and the browser
session view are separate concerns; this module only formats.
"""

from __future__ import annotations

import datetime as dt

from .merge import SessionPlan
from .resolve import ResolvedWorkout

# Below this, a set asks for so much more than the pauses hold that it is said.
# Room left over is no fault, and nothing is left out: that is never said.
QUIET_LOW = 0.8


def clock(td: dt.timedelta) -> str:
    """A duration as mm:ss, or h:mm:ss once it passes an hour."""
    total = int(td.total_seconds())
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def startup_notes(
    resolved: ResolvedWorkout,
    pool_heading: str | None,
    calibration: float | None,
    in_editor: bool = True,
) -> list[str]:
    """The lines the program says before it starts, all of them reports
    rather than refusals: none of these stop a session. ``in_editor`` is
    whether the editor can change these sets; a workbook's it cannot."""
    notes: list[str] = []
    if resolved.fallback_names:
        for name in resolved.fallback_names:
            notes.append(f"{name}: no default, using the fallback interval")
    for name in resolved.suspected_marker_typos:
        notes.append(f"{name}: looks like a mistyped stretch marker")
    if calibration is not None and calibration < QUIET_LOW:
        notes.append(_room_note(pool_heading, calibration, in_editor))
    return notes


def _room_note(pool_heading: str | None, factor: float, in_editor: bool) -> str:
    """That a set asks for more stretching than the pauses hold, in plain words."""
    where = "open Stretch sets in the editor and " if in_editor else ""
    if factor == 0:
        return (
            "the pauses in this workout have no room for stretching, so nothing "
            f"from the stretch set {pool_heading!r} comes"
        )
    return (
        f"the stretch set {pool_heading!r} asks for more stretching than the "
        f"pauses have room for: about {max(1, round(factor * 100))} % of it fits, "
        f"and the rest is left out. To change that, {where}let some of its "
        "stretches come less often"
    )


def render(plan: SessionPlan, pool_heading: str | None) -> str:
    """The whole planned session as a block of text."""
    pool = pool_heading or "none (silent rest)"
    lines = [
        f"Workout:  {plan.workout_heading}",
        f"Stretches: {pool}",
        f"Length:   {clock(plan.total_duration)}",
        "",
    ]
    width = max(
        [len(e.name) for e in plan.exercises]
        + [len(s.name) + 4 for e in plan.exercises for s in e.stretches]
        + [12],
    )
    for exercise in plan.exercises:
        # What it lasts tonight: the last exercise does not get its whole time.
        rest = exercise.span - exercise.exercise_time
        cut = (
            exercise is plan.exercises[-1]
            and not exercise.stretches
            and exercise.span < exercise.interval
        )
        lines.append(
            f"  {exercise.name:<{width}}  {clock(exercise.span):>7}"
            f"   rest {clock(rest):>6}"
            + ("   (the last one: no rest after it)" if cut else "")
        )
        if exercise.stretches and exercise.silent_rest:
            label = "  - (silent rest)"
            lines.append(f"  {label:<{width}}  {clock(exercise.silent_rest):>7}")
        for stretch in exercise.stretches:
            label = f"  - {stretch.name}"
            lines.append(
                f"  {label:<{width}}  {clock(stretch.time):>7}"
                f"   effort {stretch.effort}"
            )
    return "\n".join(lines)
