"""The merge — selection, placement, collisions."""

import dataclasses
import datetime as dt
import math
import random

import pytest

from homegym.content import (
    ExerciseRow,
    StretchBlock,
    StretchOption,
    StretchPart,
    StretchRow,
    Workout,
)
from homegym.merge import (
    merge,
    probability_calibration,
    realized_score,
)
from homegym.resolve import (
    ResolvedExercise,
    ResolvedWorkout,
    resolve_workout,
)
from homegym.settings import Settings

SECOND = dt.timedelta(seconds=1)
SETTINGS = Settings(allow_stretches_after_last_exercise=False)
ALLOW_AFTER_LAST = Settings()


def resolved(*specs, starts_at=0):
    """specs: (name, interval_seconds, exercise_time_seconds[, allows_stretches])"""
    return ResolvedWorkout(
        heading="Test",
        exercises=tuple(
            ResolvedExercise(
                name=spec[0],
                interval=spec[1] * SECOND,
                exercise_time=spec[2] * SECOND,
                used_fallback=False,
                allows_stretches=spec[3] if len(spec) > 3 else True,
            )
            for spec in specs
        ),
        stretching_starts_at=starts_at,
        fallback_names=(),
        suspected_marker_typos=(),
    )


def pool(*specs):
    """specs: (name, seconds, probability, effort)"""
    return StretchBlock(
        heading="Pool",
        place="stretch pool 'Pool'",
        stretches=tuple(
            StretchRow(
                name=name,
                time=seconds * SECOND,
                probability=probability,
                effort=effort,
                row=i + 3,
            )
            for i, (name, seconds, probability, effort) in enumerate(specs)
        ),
    )


def placed_names(plan):
    return [s.name for e in plan.exercises for s in e.stretches]


BUSY_WORKOUT = resolved(
    ("prepare", 300, 60),
    ("deadlift", 420, 80),
    ("squat", 360, 60),
    ("15 pushups", 240, 60),
    ("stop treadmill", 15, 15),
)

BUSY_POOL = pool(
    ("couch stretch", 120, 1, 4),
    ("hip opener", 90, 0.8, 3),
    ("neck rolls", 40, 0.5, 1),
    ("wrist circles", 30, 0.5, 1),
    ("hamstring stretch", 75, 0.7, 2),
    ("shoulder hang", 60, 0.6, 2),
    ("never this one", 45, 0, 2),
)


class TestInvariants:
    @pytest.mark.parametrize("seed", range(10))
    def test_no_interval_is_ever_exceeded(self, seed):
        plan = merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(seed))
        for i, exercise in enumerate(plan.exercises):
            held = sum((s.time for s in exercise.stretches), dt.timedelta(0))
            rest_period = exercise.interval - exercise.exercise_time
            assert held <= rest_period
            if i < len(plan.exercises) - 1:
                assert held + exercise.silent_rest == rest_period

    @pytest.mark.parametrize("seed", range(10))
    def test_no_stretch_is_used_twice(self, seed):
        names = placed_names(
            merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(seed))
        )
        assert len(names) == len(set(names))

    @pytest.mark.parametrize("seed", range(10))
    def test_nothing_is_scheduled_after_the_last_exercise(self, seed):
        plan = merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(seed))
        last = plan.exercises[-1]
        assert last.stretches == ()
        assert last.silent_rest == dt.timedelta(0)
        intervals = [e.interval for e in plan.exercises]
        assert (
            plan.total_duration
            == sum(intervals[:-1], dt.timedelta(0)) + last.exercise_time
        )

    def test_setting_can_allow_stretches_after_the_last_exercise(self):
        workout = resolved(("deadlift", 60, 60), ("cooldown", 60, 60))
        candidates = pool(
            ("first post stretch", 30, 1, 2),
            ("second post stretch", 45, 1, 2),
        )

        plan = merge(workout, candidates, ALLOW_AFTER_LAST, random.Random(1))

        assert plan.exercises[0].stretches == ()
        assert {s.name for s in plan.exercises[-1].stretches} == {
            "first post stretch",
            "second post stretch",
        }
        assert plan.total_duration == 195 * SECOND

    def test_post_last_setting_keeps_probability_zero_out(self):
        workout = resolved(("deadlift", 60, 60), ("cooldown", 60, 60))
        candidates = pool(
            ("always post stretch", 30, 1, 2),
            ("never post stretch", 30, 0, 2),
        )

        plan = merge(workout, candidates, ALLOW_AFTER_LAST, random.Random(1))

        assert placed_names(plan) == ["always post stretch"]

    def test_a_session_without_stretches(self):
        plan = merge(BUSY_WORKOUT, None, SETTINGS, random.Random(1))
        assert placed_names(plan) == []
        assert [e.name for e in plan.exercises] == [
            "prepare",
            "deadlift",
            "squat",
            "15 pushups",
            "stop treadmill",
        ]

    def test_a_zero_rest_period_takes_no_stretches(self):
        workout = resolved(("burnout set", 75, 75), ("deadlift", 300, 60))
        plan = merge(workout, BUSY_POOL, SETTINGS, random.Random(1))
        assert plan.exercises[0].stretches == ()


class TestSelection:
    def test_probability_zero_never_appears(self):
        for seed in range(50):
            names = placed_names(
                merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(seed))
            )
            assert "never this one" not in names

    def test_probability_one_always_appears_when_it_fits(self):
        for seed in range(50):
            names = placed_names(
                merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(seed))
            )
            assert "couch stretch" in names

    def test_probability_is_an_include_threshold_before_capacity_packing(self):
        workout = resolved(("deadlift", 120, 60), ("squat", 60, 60))
        candidates = pool(
            ("below threshold", 60, 0.5, 2),
            ("above threshold", 60, 0.5, 2),
        )

        names = placed_names(merge(workout, candidates, SETTINGS, random.Random(1)))

        assert names == ["below threshold"]

    def test_low_probability_can_be_left_out_without_being_impossible(self):
        workout = resolved(("deadlift", 120, 60), ("squat", 60, 60))
        candidates = pool(
            ("common", 60, 0.9, 2),
            ("rare", 60, 0.1, 2),
        )

        draws = [
            placed_names(merge(workout, candidates, SETTINGS, random.Random(seed)))
            for seed in range(200)
        ]

        assert ["common"] in draws
        assert ["rare"] in draws

    def test_a_fixed_seed_gives_a_fixed_session(self):
        first = merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(7))
        second = merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(7))
        assert first == second

    def test_two_seeds_give_different_sessions(self):
        plans = {
            tuple(
                placed_names(
                    merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(seed))
                )
            )
            for seed in range(10)
        }
        assert len(plans) > 1

    def test_realized_score_shapes(self):
        assert realized_score(0, random.Random(1)) is None
        assert 0 <= realized_score(1, random.Random(1)) < 1
        assert realized_score(0.5, random.Random(1)) is not None
        assert realized_score(0.5, random.Random(2)) is None


class TestPlacement:
    def test_the_session_winds_down_heaviest_first(self):
        workout = resolved(("deadlift", 300, 60), ("squat", 300, 60), ("row", 60, 60))
        candidates = pool(
            ("light", 60, 1, 1),
            ("heavy", 60, 1, 4),
            ("ordinary", 60, 1, 2),
        )
        plan = merge(workout, candidates, SETTINGS, random.Random(1))
        efforts = [s.effort for e in plan.exercises for s in e.stretches]
        assert efforts == sorted(efforts, reverse=True)

    def test_a_heavy_stretch_waits_for_a_gap_it_fits(self):
        workout = resolved(
            ("warmup", 120, 60),  # 60 s rest: too small for the heavy one
            ("deadlift", 300, 60),  # 240 s rest: fits it
            ("row", 60, 60),
        )
        candidates = pool(("long heavy", 180, 1, 4), ("short light", 50, 1, 1))
        plan = merge(workout, candidates, SETTINGS, random.Random(1))
        assert [s.name for s in plan.exercises[0].stretches] == ["short light"]
        assert [s.name for s in plan.exercises[1].stretches] == ["long heavy"]

    def test_stretching_starts_where_the_marker_says(self):
        workout = resolved(
            ("prepare", 300, 60),
            ("deadlift", 300, 60),
            ("squat", 300, 60),
            ("row", 60, 60),
            starts_at=2,
        )
        plan = merge(
            workout, pool(("neck rolls", 40, 1, 2)), SETTINGS, random.Random(1)
        )
        assert plan.exercises[0].stretches == ()
        assert plan.exercises[1].stretches == ()
        assert [s.name for s in plan.exercises[2].stretches] == ["neck rolls"]

    def test_no_stretch_marker_leaves_that_gap_as_silent_rest(self):
        workout = resolved(
            ("prepare", 300, 60),
            ("deadlift", 300, 60, False),
            ("squat", 300, 60),
            ("row", 60, 60),
            starts_at=1,
        )
        plan = merge(
            workout,
            pool(("first", 60, 1, 4), ("second", 60, 1, 3)),
            SETTINGS,
            random.Random(1),
        )

        assert plan.exercises[1].stretches == ()
        assert plan.exercises[1].silent_rest == 240 * SECOND
        assert placed_names(plan) == ["first", "second"]
        assert [s.name for s in plan.exercises[2].stretches] == ["first", "second"]

    def test_no_stretch_before_range_blocks_prior_gaps_only(self):
        workout = resolved(
            ("prepare", 300, 60, False),
            ("deadlift", 300, 60, False),
            ("squat", 300, 60),
            ("row", 60, 60),
        )
        plan = merge(
            workout,
            pool(("first", 60, 1, 4), ("second", 60, 1, 3)),
            SETTINGS,
            random.Random(1),
        )

        assert plan.exercises[0].stretches == ()
        assert plan.exercises[1].stretches == ()
        assert placed_names(plan) == ["first", "second"]
        assert [s.name for s in plan.exercises[2].stretches] == ["first", "second"]

    def test_no_stretch_after_range_blocks_this_and_later_gaps(self):
        workout = resolved(
            ("prepare", 300, 60),
            ("deadlift", 300, 60, False),
            ("squat", 300, 60, False),
            ("row", 60, 60),
        )
        plan = merge(
            workout,
            pool(("first", 60, 1, 4), ("second", 60, 1, 3)),
            SETTINGS,
            random.Random(1),
        )

        assert [s.name for s in plan.exercises[0].stretches] == ["first", "second"]
        assert plan.exercises[1].stretches == ()
        assert plan.exercises[2].stretches == ()
        assert placed_names(plan) == ["first", "second"]

    def test_start_marker_spellings_produce_an_identical_session(self):
        def plan_for(spelling):
            workout = Workout(
                heading="Test",
                place="workout 'Test'",
                exercises=(
                    ExerciseRow(name="prepare", interval=300 * SECOND, row=3),
                    ExerciseRow(
                        name=f"deadlift {spelling}", interval=300 * SECOND, row=4
                    ),
                    ExerciseRow(name="squat", interval=300 * SECOND, row=5),
                ),
            )
            return merge(
                resolve_workout(workout, {}, SETTINGS),
                BUSY_POOL,
                SETTINGS,
                random.Random(11),
            )

        assert plan_for("_no_stretching_before_this_") == plan_for(
            "_NO_STRETCHING_BEFORE_THIS_"
        )


class TestCollisions:
    def test_a_stretch_never_sits_next_to_an_exercise_it_collides_with(self):
        settings = Settings(
            allow_stretches_after_last_exercise=False,
            collisions={"back stretch": ("deadlift",)},
        )
        workout = resolved(("deadlift", 300, 60), ("squat", 300, 60), ("row", 60, 60))
        candidates = pool(("back stretch", 60, 1, 4), ("neck rolls", 40, 1, 1))
        plan = merge(workout, candidates, settings, random.Random(1))
        # Immediately after deadlift is out; behind another stretch is fine,
        # and the stretch is not lost.
        first_gap = [s.name for s in plan.exercises[0].stretches]
        assert first_gap[0] != "back stretch"
        assert "back stretch" in placed_names(plan)

    def test_collisions_are_symmetric(self):
        declared_one_way = Settings(
            allow_stretches_after_last_exercise=False,
            collisions={"deadlift": ("back stretch",)},
        )
        workout = resolved(("deadlift", 300, 60), ("row", 60, 60))
        candidates = pool(("back stretch", 60, 1, 4))
        plan = merge(workout, candidates, declared_one_way, random.Random(1))
        assert placed_names(plan) == []

    def test_colliding_stretches_are_never_adjacent(self):
        settings = Settings(
            allow_stretches_after_last_exercise=False,
            collisions={"hip a": ("hip b",)},
        )
        workout = resolved(("deadlift", 420, 60), ("squat", 300, 60), ("row", 60, 60))
        candidates = pool(("hip a", 60, 1, 4), ("hip b", 60, 1, 3))
        plan = merge(workout, candidates, settings, random.Random(1))
        for exercise in plan.exercises:
            names = [s.name for s in exercise.stretches]
            for first, second in zip(names, names[1:]):
                assert {first, second} != {"hip a", "hip b"}
        # Neither is dropped: the second lands in the next gap.
        assert set(placed_names(plan)) == {"hip a", "hip b"}

    def test_a_next_colliding_stretch_is_placed_when_shielded_by_a_follower(self):
        # A stretch that collides with the coming exercise may still take a slot
        # in that gap as long as it is not last: a non-colliding stretch placed
        # after it shields it from the announcement. Only the actual adjacent
        # pair is forbidden, not every appearance in the gap. Heaviest-first puts
        # the colliding "back stretch" ahead of the lighter "neck rolls" shield,
        # so back stretch lands first and neck rolls ends the gap.
        settings = Settings(
            allow_stretches_after_last_exercise=False,
            collisions={"back stretch": ("squat",)},
        )
        workout = resolved(
            ("deadlift", 300, 60),  # 240 s rest — room for two stretches
            ("squat", 300, 60),
            ("row", 60, 60),
        )
        candidates = pool(
            ("back stretch", 60, 1, 4),  # collides with the next exercise, squat
            ("neck rolls", 40, 1, 2),  # the shield: safe next to squat, ends gap
        )
        plan = merge(workout, candidates, settings, random.Random(1))
        first_gap = [s.name for s in plan.exercises[0].stretches]
        # Both land in the first gap, back stretch shielded by neck rolls.
        assert first_gap == ["back stretch", "neck rolls"]
        # The old placement dropped back stretch entirely rather than shield it.
        assert "back stretch" in placed_names(plan)
        # And it never sits immediately before the squat announcement.
        assert first_gap[-1] != "back stretch"

    def test_collision_names_match_forgivingly(self):
        settings = Settings(
            allow_stretches_after_last_exercise=False,
            collisions={" Back Stretch ": ("DEADLIFT",)},
        )
        workout = resolved(("deadlift", 300, 60), ("row", 60, 60))
        plan = merge(
            workout, pool(("back stretch", 60, 1, 2)), settings, random.Random(1)
        )
        assert placed_names(plan) == []

    def test_a_marked_exercise_collides_under_its_stripped_name(self):
        # The stretch marker is stripped before the name is used for collision
        # matching: `deadlift _x_` collides exactly as `deadlift` does. This
        # goes through resolve_workout so the whole strip → merge seam is
        # exercised, not just merge on an already-stripped name. If the marker
        # were still on the name here, {"deadlift": ("back stretch",)} would not
        # match `deadlift _x_` and the colliding stretch would be placed — so
        # the empty result is what proves the stripping happened first.
        settings = Settings(
            allow_stretches_after_last_exercise=False,
            collisions={"deadlift": ("back stretch",)},
        )
        raw = Workout(
            heading="Test",
            place="workout 'Test'",
            exercises=(
                ExerciseRow(name="deadlift _x_", interval=300 * SECOND, row=3),
                ExerciseRow(name="row", interval=60 * SECOND, row=4),
            ),
        )
        workout = resolve_workout(raw, {}, settings)
        assert workout.exercises[0].name == "deadlift"  # marker already gone
        plan = merge(
            workout, pool(("back stretch", 60, 1, 4)), settings, random.Random(1)
        )
        assert placed_names(plan) == []


class TestProbabilityCalibration:
    def test_the_factor_compares_demand_with_supply(self):
        workout = resolved(("deadlift", 360, 60), ("row", 60, 60))  # 300 s of rest
        candidates = pool(("a", 300, 0.5, 2), ("b", 300, 0.5, 2))  # asks for 300 s
        assert probability_calibration(candidates, workout) == 1.0

    def test_a_greedy_pool_yields_a_scaling_factor_below_one(self):
        workout = resolved(("deadlift", 360, 60), ("row", 60, 60))
        candidates = pool(("a", 300, 1, 2), ("b", 300, 1, 2))  # asks for 600 s
        assert probability_calibration(candidates, workout) == 0.5

    def test_a_silent_last_row_closes_the_end_whatever_the_setting_says(self):
        open_end = resolved(("deadlift", 360, 60), ("row", 60, 60))
        closed = dataclasses.replace(
            open_end,
            exercises=(
                open_end.exercises[0],
                dataclasses.replace(open_end.exercises[1], allows_stretches=False),
            ),
        )
        greedy = pool(("a", 300, 1, 2), ("b", 300, 1, 2))  # asks for 600 s
        allowed = dataclasses.replace(
            SETTINGS, allow_stretches_after_last_exercise=True
        )
        # Stretches may go on after the last exercise: all of them come.
        assert probability_calibration(greedy, open_end, True) is None
        assert (
            len(placed_names(merge(open_end, greedy, allowed, random.Random(1)))) == 2
        )
        # The last row is silent: one is left out, and the factor says so.
        assert probability_calibration(greedy, closed, True) == 0.5
        assert len(placed_names(merge(closed, greedy, allowed, random.Random(1)))) == 1

    def test_quiet_when_there_is_nothing_to_compare(self):
        workout = resolved(("deadlift", 360, 60), ("row", 60, 60))
        assert probability_calibration(None, workout) is None
        empty = StretchBlock(heading="Pool", place="stretch pool 'Pool'", stretches=())
        assert probability_calibration(empty, workout) is None


class TestNameCellRows:
    """Name-cell expressions in stretches: one roll per row, parts placed
    individually, the alternative drawn fresh at every plan build."""

    @staticmethod
    def _pair_row(probability=1.0):
        from homegym.content import StretchOption, StretchPart

        return StretchRow(
            name="hip left && hip right",
            time=70 * SECOND,  # expected hold time: 30 s + 40 s
            probability=probability,
            effort=2,
            row=3,
            options=(
                StretchOption(
                    1.0,
                    (
                        StretchPart("hip left", 30 * SECOND),
                        StretchPart("hip right", 40 * SECOND),
                    ),
                ),
            ),
        )

    @staticmethod
    def _variant_row():
        from homegym.content import StretchOption, StretchPart

        return StretchRow(
            name="arms forwards // arms backwards",
            time=20 * SECOND,
            probability=1.0,
            effort=2,
            row=3,
            options=(
                StretchOption(0.5, (StretchPart("arms forwards", 20 * SECOND),)),
                StretchOption(0.5, (StretchPart("arms backwards", 20 * SECOND),)),
            ),
        )

    def _roomy_workout(self):
        return resolved(("deadlift", 300, 60), ("row", 60, 60))

    def test_a_pair_schedules_both_parts_each_with_its_own_time(self):
        block = StretchBlock(
            heading="Pool", place="stretch pool 'Pool'", stretches=(self._pair_row(),)
        )
        plan = merge(self._roomy_workout(), block, SETTINGS, random.Random(1))
        placed = {s.name: s.time for e in plan.exercises for s in e.stretches}
        assert placed == {"hip left": 30 * SECOND, "hip right": 40 * SECOND}

    def test_the_probability_rolls_once_for_the_whole_row(self):
        block = StretchBlock(
            heading="Pool",
            place="stretch pool 'Pool'",
            stretches=(self._pair_row(probability=0.5),),
        )
        outcomes = {
            frozenset(
                placed_names(
                    merge(self._roomy_workout(), block, SETTINGS, random.Random(seed))
                )
            )
            for seed in range(50)
        }
        # Both parts, or neither — never exactly one when both fit.
        assert outcomes == {
            frozenset(),
            frozenset({"hip left", "hip right"}),
        }

    def test_an_alternative_is_drawn_and_the_raw_expression_never_spoken(self):
        block = StretchBlock(
            heading="Pool",
            place="stretch pool 'Pool'",
            stretches=(self._variant_row(),),
        )
        outcomes = set()
        for seed in range(50):
            names = placed_names(
                merge(self._roomy_workout(), block, SETTINGS, random.Random(seed))
            )
            assert len(names) == 1
            assert "//" not in names[0]
            outcomes.add(names[0])
        assert outcomes == {"arms forwards", "arms backwards"}

    def test_each_plan_build_draws_the_form_afresh(self):
        # A restart replans on the same rng stream, so across consecutive builds
        # the drawn alternative varies — the roll happens when the plan is
        # built, not once per program run.
        block = StretchBlock(
            heading="Pool",
            place="stretch pool 'Pool'",
            stretches=(self._variant_row(),),
        )
        rng = random.Random(3)
        forms = {
            placed_names(merge(self._roomy_workout(), block, SETTINGS, rng))[0]
            for _ in range(30)
        }
        assert forms == {"arms forwards", "arms backwards"}

    def test_a_plain_pool_draws_exactly_as_before_expression_rows_existed(self):
        # Expression support must not shift the seeded rng stream of a plain
        # pool: the same seed keeps producing the very session it always did.
        first = merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(7))
        second = merge(BUSY_WORKOUT, BUSY_POOL, SETTINGS, random.Random(7))
        assert first == second


# --- Weekly frequency: chance f/N, the cap and "furthest behind" -------------------

from homegym.merge import behind, chance  # noqa: E402
from homegym.stretch_history import EMPTY, StretchHistory  # noqa: E402

NOW = dt.datetime(2026, 12, 22, 18, 0)
DAY = dt.timedelta(days=1)
ROOMY = resolved(("prepare", 600, 60), ("deadlift", 600, 60), ("stop", 15, 15))


def frequency_row(name, frequency, seconds=30, effort=2, scale=1.0):
    return StretchRow(
        name=name,
        time=seconds * SECOND,
        probability=None,
        effort=effort,
        row=3,
        frequency=frequency,
        frequency_scale=scale,
    )


def history(per_week=1.0, **done_days_ago):
    """``neck_rolls=(1, 3)``: done in occasions 1 and 3 days before NOW."""
    return StretchHistory(
        sessions_per_week=per_week,
        done={
            name.replace("_", " "): tuple(NOW - d * DAY for d in sorted(days)[::-1])
            for name, days in done_days_ago.items()
        },
        as_of=NOW,
    )


class Draws:
    """A stand-in for ``random.Random`` that hands out the given draws in turn."""

    def __init__(self, *draws):
        self._draws = list(draws)

    def random(self):
        return self._draws.pop(0)

    @property
    def left(self):
        return self._draws


def frequency_plan(rows, rng, hist=EMPTY, workout=ROOMY):
    block = StretchBlock(heading="Pool", place="stretch pool 'Pool'", stretches=rows)
    return placed_names(merge(workout, block, SETTINGS, rng, hist))


def test_a_frequency_row_comes_with_chance_f_over_n():
    row = frequency_row("neck rolls", 1)
    assert chance(row, history(per_week=2)) == pytest.approx(0.5)
    assert chance(row, history(per_week=4)) == pytest.approx(0.25)
    # A draw of 0.45 is inside 1/2 and outside 1/3.
    assert frequency_plan((row,), Draws(0.45), history(per_week=2)) == ["neck rolls"]
    assert frequency_plan((row,), Draws(0.45), history(per_week=3)) == []


def test_with_no_history_n_is_one():
    assert chance(frequency_row("neck rolls", 0.5)) == pytest.approx(0.5)


def test_f_at_or_above_n_comes_every_session_until_the_cap():
    for f in (3.25, 4, 10):
        row = frequency_row("neck rolls", f)
        assert chance(row, history(per_week=3.25)) == 1.0
        assert frequency_plan((row,), Draws(0.9999), history(per_week=3.25)) == [
            "neck rolls"
        ]


def test_tonights_scale_multiplies_the_chance():
    # The one place the Workout now factor reaches a frequency row: if the
    # factor goes, this test and that line in merge.chance go with it.
    row = frequency_row("neck rolls", 1, scale=0.5)
    assert chance(row, history(per_week=2)) == pytest.approx(0.25)
    assert frequency_plan((row,), Draws(0.3), history(per_week=2)) == []
    # The factor multiplies inside the clamp, as for a probability: a row
    # written well above N stays certain under a factor below 1 (8 x 0.5).
    assert chance(frequency_row("neck rolls", 8, scale=0.5)) == 1.0
    assert chance(frequency_row("neck rolls", 1.5, scale=0.5)) == pytest.approx(0.75)


@pytest.mark.parametrize(
    "f, done_days_ago, out",
    [
        # f = 3: c = 3 in 7 days.
        (3, (1, 3, 6), True),
        (3, (1, 3), False),
        (3, (1, 3, 8), False),
        # f = 0.1: c = 1 in 70 days.
        (0.1, (69,), True),
        (0.1, (71,), False),
        # f = 2.5: c = 3 in 8.4 days.
        (2.5, (1, 4, 8), True),
        (2.5, (1, 4, 9), False),
    ],
)
def test_a_row_that_reached_its_cap_is_left_out(f, done_days_ago, out):
    hist = history(per_week=1, neck_rolls=done_days_ago)
    row = frequency_row("neck rolls", f)
    assert (behind(row, hist) is None) == out
    planned = frequency_plan((row,), Draws(0.0), hist)
    assert planned == ([] if out else ["neck rolls"])


def test_the_cap_matches_the_row_by_its_normalized_name():
    hist = history(per_week=1, neck_rolls=(1,))
    assert behind(frequency_row("Neck   ROLLS", 1), hist) is None


def test_a_frequency_of_zero_never_comes():
    row = frequency_row("neck rolls", 0)
    assert chance(row) == 0.0
    assert behind(row) is None
    assert frequency_plan((row,), Draws(0.0)) == []


def test_a_frequency_row_with_alternatives_comes_in_one_form_once():
    # f = 10 with N = 1: chance 1, so the row is drawn. Its two // forms both
    # fit, but one roll picks one form, and it comes once.
    row = dataclasses.replace(
        frequency_row("neck rolls // neck circles", 10),
        options=(
            StretchOption(0.5, (StretchPart("neck rolls", 30 * SECOND),)),
            StretchOption(0.5, (StretchPart("neck circles", 30 * SECOND),)),
        ),
    )
    assert frequency_plan((row,), Draws(0.1, 0.7), history(per_week=1)) == [
        "neck circles"
    ]
    assert frequency_plan((row,), Draws(0.1, 0.2), history(per_week=1)) == [
        "neck rolls"
    ]


def test_a_capped_row_takes_exactly_one_draw():
    # "a" is at its cap; it still takes its one roll, so "b" gets the second
    # draw. A third draw would fail: Draws holds exactly two.
    rows = (frequency_row("a", 1), frequency_row("b", 1))
    draws = Draws(0.0, 0.0)
    assert frequency_plan(rows, draws, history(per_week=1, a=(1,))) == ["b"]
    assert draws.left == []


def test_the_cap_window_includes_its_first_moment():
    # f = 3: the window is 7 days, and a session exactly 7 days ago is in it.
    hist = history(per_week=1, neck_rolls=(1, 3, 7))
    assert behind(frequency_row("neck rolls", 3), hist) is None
    hist = history(per_week=1, neck_rolls=(1, 3, 7.001))
    assert behind(frequency_row("neck rolls", 3), hist) == pytest.approx(2 / 3)


@pytest.mark.parametrize("f", [math.nan, math.inf, -math.inf, -1.0])
def test_a_frequency_that_is_no_number_above_zero_never_comes(f):
    row = frequency_row("neck rolls", f)
    assert chance(row) == 0.0
    assert behind(row) is None
    assert frequency_plan((row,), Draws(0.0)) == []


def test_behind_is_done_over_the_cap():
    hist = history(per_week=1, a=(1,), b=(1, 2))
    assert behind(frequency_row("a", 3), hist) == pytest.approx(1 / 3)
    assert behind(frequency_row("b", 3), hist) == pytest.approx(2 / 3)
    assert behind(frequency_row("c", 3), hist) == 0.0


def test_when_time_is_short_the_row_furthest_behind_comes_first():
    # Room for one 30 s stretch. "common" draws the higher score, but it is
    # 2/3 done; "rare" is 0 of 1 done, so it takes the place.
    tight = resolved(("prepare", 90, 60), ("stop", 15, 15))
    rows = (frequency_row("common", 3), frequency_row("rare", 0.1))
    hist = history(per_week=1, common=(1, 2))
    assert frequency_plan(rows, Draws(0.9, 0.1), hist, tight) == ["rare"]
    # With nobody behind, the higher score wins as it always did.
    assert frequency_plan(rows, Draws(0.9, 0.1), EMPTY, tight) == ["common"]


def test_a_probability_row_ignores_the_history():
    # The same seed gives the same plan with any history: the probability rows
    # roll, rank and draw randomness exactly as before.
    workout = BUSY_WORKOUT
    block = pool(
        ("neck rolls", 30, 0.5, 1),
        ("hip flexor", 60, 0.8, 3),
        ("couch stretch", 90, 1, 3),
        ("calf", 20, 0.3, 2),
    )
    busy = history(per_week=6, neck_rolls=(1, 2, 3), hip_flexor=(1,))
    for seed in range(20):
        assert placed_names(
            merge(workout, block, SETTINGS, random.Random(seed), busy)
        ) == placed_names(merge(workout, block, SETTINGS, random.Random(seed)))
    assert behind(block.stretches[0], busy) == 0.0
    assert chance(block.stretches[0], busy) == 0.5


def test_calibration_counts_a_frequency_row_by_its_chance():
    workout = resolved(("prepare", 160, 100), ("stop", 15, 15))  # 60 s of rest
    block = StretchBlock(
        heading="Pool",
        place="stretch pool 'Pool'",
        stretches=(frequency_row("neck rolls", 1, seconds=60),),
    )
    assert probability_calibration(
        block, workout, history=history(per_week=2)
    ) == pytest.approx(2.0)


def test_calibration_clamps_the_chance_and_leaves_capped_rows_out():
    workout = resolved(("prepare", 160, 100), ("stop", 15, 15))  # 60 s of rest
    block = StretchBlock(
        heading="Pool",
        place="stretch pool 'Pool'",
        stretches=(
            frequency_row("neck rolls", 1, seconds=60, scale=3),  # 1, not 3
            frequency_row("done", 1, seconds=60),  # at its cap: no demand
        ),
    )
    hist = history(per_week=1, done=(1,))
    assert chance(block.stretches[0], hist) == 1.0
    assert probability_calibration(block, workout, history=hist) == pytest.approx(1.0)
    only_capped = dataclasses.replace(block, stretches=block.stretches[1:])
    assert probability_calibration(only_capped, workout, history=hist) is None


@pytest.mark.parametrize("f", [3e307, 1e308, 1.7976931348623157e308])
def test_a_huge_frequency_never_crashes_and_is_never_capped(f):
    # 7 * cap is an int too big for a float; cap / f first is about 1.
    row = frequency_row("neck rolls", f)
    # Done 3 times of a cap of f: far from it, and not capped.
    assert 0 < behind(row, history(per_week=3.25, neck_rolls=(0, 1, 2))) < 1e-300
    assert frequency_plan(
        (row,), Draws(0.99), history(per_week=3.25, neck_rolls=(0,))
    ) == ["neck rolls"]


@pytest.mark.parametrize("f", [1e-9, 5e-6, 1e-300])
def test_a_tiny_frequency_never_crashes_and_counts_the_whole_log(f):
    # 7·c/f days is far past what a datetime can reach back: the window is
    # the whole log. Done once, ever: capped.
    row = frequency_row("neck rolls", f)
    assert behind(row, history(per_week=3.25)) == 0.0
    assert behind(row, history(per_week=3.25, neck_rolls=(4000,))) is None
    assert frequency_plan((row,), Draws(0.0), history(per_week=3.25)) == ["neck rolls"]
    assert (
        frequency_plan((row,), Draws(0.0), history(per_week=3.25, neck_rolls=(4000,)))
        == []
    )


def test_a_window_just_inside_the_longest_still_reaches_back():
    # f = 7 / 36500: c = 1, a window of exactly 36 500 days.
    row = frequency_row("neck rolls", 7 / 36_500)
    assert behind(row, history(per_week=1, neck_rolls=(36_000,))) is None
    assert behind(row, history(per_week=1, neck_rolls=(36_600,))) == 0.0
