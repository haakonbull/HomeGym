"""The printable session plan."""

import datetime as dt

import pytest

from homegym.merge import PlannedExercise, PlannedStretch, SessionPlan
from homegym.plan_report import clock, render, startup_notes
from homegym.resolve import ResolvedExercise, ResolvedWorkout

MINUTE = dt.timedelta(minutes=1)


def exercise(name, interval_min, exercise_time_s=60, stretches=(), silent=None):
    interval = dt.timedelta(minutes=interval_min)
    doing = dt.timedelta(seconds=exercise_time_s)
    held = sum((s.time for s in stretches), dt.timedelta())
    return PlannedExercise(
        name=name,
        interval=interval,
        exercise_time=doing,
        stretches=tuple(stretches),
        silent_rest=interval - doing - held if silent is None else silent,
    )


def resolved(fallback=(), typos=()):
    return ResolvedWorkout(
        heading="Monday",
        exercises=(
            ResolvedExercise(
                name="dips",
                interval=6 * MINUTE,
                exercise_time=MINUTE,
                used_fallback=bool(fallback),
            ),
        ),
        stretching_starts_at=0,
        fallback_names=tuple(fallback),
        suspected_marker_typos=tuple(typos),
    )


@pytest.mark.parametrize(
    "seconds, expected",
    [(0, "0:00"), (5, "0:05"), (90, "1:30"), (600, "10:00"), (3661, "1:01:01")],
)
def test_clock_grows_a_field_only_once_it_needs_one(seconds, expected):
    assert clock(dt.timedelta(seconds=seconds)) == expected


def test_render_shows_every_item_its_duration_and_the_total():
    plan = SessionPlan(
        workout_heading="Monday",
        exercises=(
            exercise(
                "dips",
                6,
                stretches=[
                    PlannedStretch("stretch left hip", 90 * dt.timedelta(seconds=1), 2)
                ],
            ),
            exercise("deadlift", 7, silent=dt.timedelta()),
        ),
    )
    out = render(plan, "Stretch1")

    assert "Workout:  Monday" in out
    assert "Stretches: Stretch1" in out
    assert "dips" in out and "deadlift" in out
    assert "stretch left hip" in out
    assert "effort 2" in out
    # 6 minutes in full, then the last exercise stops at its exercise time.
    assert "Length:   7:00" in out


def test_render_names_a_stretchless_session_rather_than_leaving_it_blank():
    plan = SessionPlan("Monday", (exercise("dips", 6),))
    assert "none (silent rest)" in render(plan, None)


def test_render_is_printable_on_a_stock_windows_console():
    """cp1252 is still the default console encoding on Windows, so a plan
    that cannot be encoded there cannot be shown to the user at all."""
    plan = SessionPlan(
        workout_heading="Monday",
        exercises=(
            exercise(
                "dips",
                6,
                stretches=[
                    PlannedStretch("stretch left hip", 90 * dt.timedelta(seconds=1), 2)
                ],
            ),
        ),
    )
    render(plan, None).encode("cp1252")


def test_startup_notes_are_silent_when_there_is_nothing_to_report():
    assert startup_notes(resolved(), "Stretch1", 1.0) == []


def test_startup_notes_name_exercises_that_reached_the_fallback():
    notes = startup_notes(
        resolved(fallback=["shoudlers, lean forward"]), "Stretch1", 1.0
    )
    assert any("shoudlers, lean forward" in n for n in notes)


def test_startup_notes_flag_a_suspected_marker_typo():
    notes = startup_notes(resolved(typos=["15 pushups _xx_"]), "Stretch1", 1.0)
    assert any("15 pushups _xx_" in n for n in notes)


@pytest.mark.parametrize("factor", [0.8, 1.0, 1.2, 3.46])
def test_calibration_stays_quiet_when_the_stretching_fits(factor):
    assert startup_notes(resolved(), "Stretch1", factor) == []


@pytest.mark.parametrize(
    "factor, says",
    [
        (0.79, "more stretching than the pauses have room for: about 79 % of it fits"),
        (0.001, "about 1 % of it fits"),
        (0, "no room for stretching, so nothing from the stretch set 'Stretch1' comes"),
    ],
)
def test_calibration_speaks_up_when_the_set_asks_for_too_much(factor, says):
    (note,) = startup_notes(resolved(), "Stretch1", factor)
    assert says in note
    assert "'Stretch1'" in note


def test_the_note_names_the_editor_only_when_it_can_change_the_set():
    (note,) = startup_notes(resolved(), "Stretch1", 0.5)
    assert ", open Stretch sets in the editor and let " in note
    (note,) = startup_notes(resolved(), "Stretch1", 0.5, in_editor=False)
    assert "editor" not in note


def test_no_calibration_to_report_is_not_a_note():
    assert startup_notes(resolved(), None, None) == []
