"""Duration hierarchies, the clamp, stretch markers."""

import datetime as dt

import pytest

from homegym.content import (
    DefaultValuesRow,
    ExerciseRow,
    MalformedWorkbookError,
    Workout,
)
from homegym.resolve import resolve_workout, strip_markers
from homegym.settings import Settings

SETTINGS = Settings()
SECOND = dt.timedelta(seconds=1)


def workout(*rows):
    return Workout(
        heading="Test",
        place="exercises, block 'Test' (column E)",
        exercises=tuple(
            ExerciseRow(name=name, interval=interval, row=i + 3)
            for i, (name, interval) in enumerate(rows)
        ),
    )


def defaults(**by_name):
    return {
        name: DefaultValuesRow(
            name=name, interval=interval, exercise_time=exercise_time, row=3
        )
        for name, (interval, exercise_time) in by_name.items()
    }


class TestIntervalResolution:
    def test_the_three_levels(self):
        resolved = resolve_workout(
            workout(
                ("deadlift", 7 * 60 * SECOND),  # the row wins when filled
                ("deadlift", None),  # default_values next
                ("mystery move", None),  # the 5-minute fallback last
            ),
            defaults(deadlift=(6 * 60 * SECOND, None)),
            SETTINGS,
        )
        assert [e.interval for e in resolved.exercises] == [
            7 * 60 * SECOND,
            6 * 60 * SECOND,
            5 * 60 * SECOND,
        ]
        assert [e.used_fallback for e in resolved.exercises] == [False, False, True]

    def test_fallback_names_are_collected_for_the_startup_report(self):
        resolved = resolve_workout(
            workout(("shoudlers, lean forward", None), ("deadlift", None)),
            defaults(deadlift=(6 * 60 * SECOND, None)),
            SETTINGS,
        )
        assert resolved.fallback_names == ("shoudlers, lean forward",)

    def test_default_lookup_is_forgiving(self):
        resolved = resolve_workout(
            workout((" Deadlift ", None)),
            defaults(deadlift=(6 * 60 * SECOND, None)),
            SETTINGS,
        )
        assert resolved.exercises[0].interval == 6 * 60 * SECOND


class TestExerciseTime:
    def test_two_levels_and_no_per_workout_level(self):
        resolved = resolve_workout(
            workout(("shoulder flies light weight", None), ("deadlift", None)),
            defaults(
                **{
                    "shoulder flies light weight": (7 * 60 * SECOND, 80 * SECOND),
                    "deadlift": (6 * 60 * SECOND, None),
                }
            ),
            SETTINGS,
        )
        flies, deadlift = resolved.exercises
        assert flies.exercise_time == 80 * SECOND
        assert deadlift.exercise_time == 60 * SECOND  # the global default

    def test_exercise_time_is_clamped_to_the_interval(self):
        resolved = resolve_workout(
            workout(("stop treadmill", 15 * SECOND)),
            {},
            SETTINGS,
        )
        item = resolved.exercises[0]
        assert item.exercise_time == 15 * SECOND
        assert item.rest_period == dt.timedelta(0)  # zero, never negative

    def test_rest_period_is_what_remains(self):
        resolved = resolve_workout(
            workout(("deadlift", 7 * 60 * SECOND)),
            defaults(deadlift=(None, 80 * SECOND)),
            SETTINGS,
        )
        assert resolved.exercises[0].rest_period == 7 * 60 * SECOND - 80 * SECOND


class TestStretchMarkers:
    @pytest.mark.parametrize(
        "spelling", ["_no_stretching_before_this_", "_NO_STRETCHING_BEFORE_THIS_"]
    )
    def test_every_accepted_spelling_lands_on_the_same_cell(self, spelling):
        resolved = resolve_workout(
            workout(
                ("prepare", None),
                (f"15 pushups {spelling}", None),
                ("deadlift", None),
            ),
            {},
            SETTINGS,
        )
        assert resolved.stretching_starts_at == 1
        assert resolved.exercises[1].name == "15 pushups"

    def test_no_marker_means_stretching_from_the_start(self):
        resolved = resolve_workout(workout(("deadlift", None)), {}, SETTINGS)
        assert resolved.stretching_starts_at == 0

    def test_with_several_markers_the_first_decides(self):
        resolved = resolve_workout(
            workout(
                ("prepare", None),
                ("squat _no_stretching_before_this_", None),
                ("deadlift _no_stretching_before_this_", None),
            ),
            {},
            SETTINGS,
        )
        assert resolved.stretching_starts_at == 1

    def test_marked_name_still_finds_its_default_interval(self):
        resolved = resolve_workout(
            workout(("deadlift _x_", None)),
            defaults(deadlift=(6 * 60 * SECOND, 80 * SECOND)),
            SETTINGS,
        )
        item = resolved.exercises[0]
        assert item.name == "deadlift"
        assert item.interval == 6 * 60 * SECOND
        assert item.exercise_time == 80 * SECOND
        assert not item.used_fallback

    def test_no_stretch_marker_blocks_only_this_exercises_rest_period(self):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                ("deadlift _x_", 7 * 60 * SECOND),
                ("squat", 6 * 60 * SECOND),
            ),
            defaults(deadlift=(None, 80 * SECOND)),
            SETTINGS,
        )

        assert resolved.stretching_starts_at == 0
        assert [e.name for e in resolved.exercises] == ["prepare", "deadlift", "squat"]
        assert resolved.exercises[0].allows_stretches is True
        assert resolved.exercises[1].allows_stretches is False
        assert resolved.exercises[2].allows_stretches is True
        assert resolved.exercises[1].exercise_time == 80 * SECOND

    def test_no_stretch_marker_is_configurable_and_case_insensitive(self):
        settings = Settings(no_stretch_markers=("_rest_only_",))
        resolved = resolve_workout(
            workout(("deadlift _REST_ONLY_", None)),
            defaults(deadlift=(6 * 60 * SECOND, 80 * SECOND)),
            settings,
        )

        assert resolved.exercises[0].name == "deadlift"
        assert resolved.exercises[0].allows_stretches is False
        assert resolved.exercises[0].used_fallback is False

    def test_no_stretch_before_marker_blocks_all_prior_rest_periods(self):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                ("deadlift", 7 * 60 * SECOND),
                ("squat _no_stretches_before_this_", 6 * 60 * SECOND),
                ("row", 5 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == [
            "prepare",
            "deadlift",
            "squat",
            "row",
        ]
        assert [e.allows_stretches for e in resolved.exercises] == [
            False,
            False,
            True,
            True,
        ]

    def test_nopri_postfix_blocks_prior_rest_but_allows_this_exercise(self):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                ("deadlift", 7 * 60 * SECOND),
                ("15 pushups_nopri_", 6 * 60 * SECOND),
                ("row", 5 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == [
            "prepare",
            "deadlift",
            "15 pushups",
            "row",
        ]
        assert [e.allows_stretches for e in resolved.exercises] == [
            False,
            False,
            True,
            True,
        ]
        assert resolved.suspected_marker_typos == ()

    @pytest.mark.parametrize(
        "raw_name",
        [
            "15 pushups_nopri_",
            "_nopri_15 pushups",
            "  _nopri_ 15 pushups  ",
            "  15 pushups _nopri_  ",
        ],
    )
    def test_range_markers_work_as_prefix_or_postfix_and_trim_whitespace(
        self, raw_name
    ):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                (raw_name, 6 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == ["prepare", "15 pushups"]
        assert [e.allows_stretches for e in resolved.exercises] == [False, True]

    def test_no_stretch_after_marker_blocks_this_and_later_rest_periods(self):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                ("deadlift _no_stretches_after_this_", 7 * 60 * SECOND),
                ("squat", 6 * 60 * SECOND),
                ("row", 5 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == [
            "prepare",
            "deadlift",
            "squat",
            "row",
        ]
        assert [e.allows_stretches for e in resolved.exercises] == [
            True,
            False,
            False,
            False,
        ]

    def test_user_requested_no_stretch_range_spellings_are_supported(self):
        resolved = resolve_workout(
            workout(
                ("prepare _noprior_", 5 * 60 * SECOND),
                ("deadlift", 7 * 60 * SECOND),
                ("squat _noafter_", 6 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == ["prepare", "deadlift", "squat"]
        assert [e.allows_stretches for e in resolved.exercises] == [
            True,
            True,
            False,
        ]

    @pytest.mark.parametrize(
        "before_marker",
        ["_nostretchprior_", "_no_stretch_prior_", "__no_stretch_prior__"],
    )
    def test_extra_prior_spellings_are_supported(self, before_marker):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                (f"deadlift {before_marker}", 7 * 60 * SECOND),
                ("squat", 6 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == ["prepare", "deadlift", "squat"]
        assert [e.allows_stretches for e in resolved.exercises] == [
            False,
            True,
            True,
        ]

    @pytest.mark.parametrize(
        "after_marker",
        ["_nostretchafter_", "_no_stretch_after_"],
    )
    def test_extra_after_spellings_are_supported(self, after_marker):
        resolved = resolve_workout(
            workout(
                ("prepare", 5 * 60 * SECOND),
                (f"deadlift {after_marker}", 7 * 60 * SECOND),
                ("squat", 6 * 60 * SECOND),
            ),
            {},
            SETTINGS,
        )

        assert [e.name for e in resolved.exercises] == ["prepare", "deadlift", "squat"]
        assert [e.allows_stretches for e in resolved.exercises] == [
            True,
            False,
            False,
        ]

    def test_range_markers_are_stripped_before_default_lookup(self):
        resolved = resolve_workout(
            workout(("deadlift _no_stretches_after_this_", None)),
            defaults(deadlift=(6 * 60 * SECOND, 80 * SECOND)),
            SETTINGS,
        )

        item = resolved.exercises[0]
        assert item.name == "deadlift"
        assert item.interval == 6 * 60 * SECOND
        assert item.exercise_time == 80 * SECOND
        assert item.allows_stretches is False
        assert item.used_fallback is False

    def test_misspelled_marker_is_reported_not_obeyed(self):
        resolved = resolve_workout(
            workout(("15 pushups _no_streching_before_this_", None)),
            {},
            SETTINGS,
        )
        assert resolved.stretching_starts_at == 0
        assert resolved.suspected_marker_typos == ("_no_streching_before_this_",)

    def test_clean_names_raise_no_suspicion(self):
        resolved = resolve_workout(
            workout(("deadlift _x_", None), ("15 pushups", None)),
            {},
            SETTINGS,
        )
        assert resolved.suspected_marker_typos == ()

    def test_strip_markers_removes_every_occurrence(self):
        name, found = strip_markers(
            "row _no_stretching_before_this_ machine _no_stretching_before_this_",
            Settings().stretch_markers,
        )
        assert name == "row machine"
        assert found

    def test_markers_are_configuration(self):
        settings = Settings(
            stretch_markers=("_stretch_from_now_",),
            no_stretch_markers=("_nostretch_",),
        )
        resolved = resolve_workout(
            workout(("squat _stretch_from_now_", None), ("deadlift _x_", None)),
            {},
            settings,
        )
        assert resolved.stretching_starts_at == 0
        assert resolved.exercises[0].name == "squat"
        # _x_ is not in this configuration's list, so it is a suspected typo
        assert resolved.exercises[1].name == "deadlift _x_"
        assert resolved.suspected_marker_typos == ("_x_",)


class TestNameCellExpansion:
    """Name-cell expressions in exercises: `//` rolls here, `&&` expands here."""

    def test_a_pair_expands_to_consecutive_exercises_with_the_row_time_each(self):
        resolved = resolve_workout(
            workout(("hip left && hip right", 90 * SECOND)),
            {},
            SETTINGS,
        )
        assert [e.name for e in resolved.exercises] == ["hip left", "hip right"]
        assert [e.interval for e in resolved.exercises] == [90 * SECOND, 90 * SECOND]

    def test_each_part_of_a_pair_resolves_its_own_default_and_fallback(self):
        resolved = resolve_workout(
            workout(("deadlift && mystery move", None)),
            defaults(deadlift=(6 * 60 * SECOND, 80 * SECOND)),
            SETTINGS,
        )
        deadlift, mystery = resolved.exercises
        assert deadlift.interval == 6 * 60 * SECOND
        assert deadlift.exercise_time == 80 * SECOND
        assert mystery.interval == 5 * 60 * SECOND  # the global fallback
        assert resolved.fallback_names == ("mystery move",)

    def test_a_seeded_roll_is_reproducible_and_every_alternative_reachable(self):
        import random

        def names(seed):
            return tuple(
                e.name
                for e in resolve_workout(
                    workout(("morning form // evening form", 60 * SECOND)),
                    {},
                    SETTINGS,
                    rng=random.Random(seed),
                ).exercises
            )

        assert names(7) == names(7)
        assert {names(seed) for seed in range(30)} == {
            ("morning form",),
            ("evening form",),
        }

    def test_the_raw_expression_is_never_an_exercise_name(self):
        import random

        for seed in range(10):
            resolved = resolve_workout(
                workout(("A && B // C", 60 * SECOND)),
                {},
                SETTINGS,
                rng=random.Random(seed),
            )
            for exercise in resolved.exercises:
                assert "//" not in exercise.name
                assert "&&" not in exercise.name

    def test_a_marker_marks_the_row_so_stretching_starts_after_its_last_part(self):
        resolved = resolve_workout(
            workout(
                ("prepare", None),
                ("hip left && hip right _no_stretching_before_this_", 60 * SECOND),
                ("deadlift", None),
            ),
            {},
            SETTINGS,
        )
        assert [e.name for e in resolved.exercises] == [
            "prepare",
            "hip left",
            "hip right",
            "deadlift",
        ]
        # The marked row is the last thing before stretching begins, so the
        # first fair-game rest period is its final part's.
        assert resolved.stretching_starts_at == 2

    def test_a_no_stretch_marker_covers_every_part_of_the_row(self):
        resolved = resolve_workout(
            workout(
                ("prepare", None),
                ("hip left && hip right _nostretch_", 60 * SECOND),
                ("deadlift", None),
            ),
            {},
            SETTINGS,
        )
        assert [e.allows_stretches for e in resolved.exercises] == [
            True,
            False,
            False,
            True,
        ]

    def test_a_malformed_expression_names_the_block_and_row(self):
        with pytest.raises(MalformedWorkbookError, match=r"block 'Test'.*row 3"):
            resolve_workout(workout(("deadlift //", None)), {}, SETTINGS)


class TestTheNoStretchAfterTick:
    """The workout file's tick: what ``_x_`` does in a workbook name."""

    def ticked(self, *rows, reads_markers=False):
        return Workout(
            heading="Test",
            place="exercise set 'Test'",
            exercises=tuple(
                ExerciseRow(name=name, interval=None, row=i + 1, no_stretch_after=tick)
                for i, (name, tick) in enumerate(rows)
            ),
            reads_markers=reads_markers,
        )

    def test_a_tick_does_what_the_marker_does(self):
        marked = resolve_workout(
            workout(("prepare", None), ("deadlift _x_", None), ("squat", None)),
            {},
            SETTINGS,
        )
        ticked = resolve_workout(
            self.ticked(("prepare", False), ("deadlift", True), ("squat", False)),
            {},
            SETTINGS,
        )
        assert ticked == marked
        assert [e.allows_stretches for e in ticked.exercises] == [True, False, True]

    def test_a_tick_covers_every_part_of_the_row(self):
        resolved = resolve_workout(
            self.ticked(
                ("prepare", False), ("hip left && hip right", True), ("deadlift", False)
            ),
            {},
            SETTINGS,
        )
        assert [e.allows_stretches for e in resolved.exercises] == [
            True,
            False,
            False,
            True,
        ]

    def test_markers_are_not_read_from_the_workout_file(self):
        resolved = resolve_workout(
            self.ticked(
                ("squat _no_stretching_before_this_", False),
                ("deadlift _x_", False),
                ("row _nopri_", False),
            ),
            {},
            SETTINGS,
        )
        # Left in the name, so the startup report names them.
        assert [e.name for e in resolved.exercises] == [
            "squat _no_stretching_before_this_",
            "deadlift _x_",
            "row _nopri_",
        ]
        assert resolved.suspected_marker_typos == (
            "_no_stretching_before_this_",
            "_x_",
            "_nopri_",
        )
        assert resolved.stretching_starts_at == 0
        assert all(e.allows_stretches for e in resolved.exercises)

    def test_a_workbook_reads_both_the_marker_and_a_tick(self):
        resolved = resolve_workout(
            self.ticked(
                ("a _x_", False), ("b", True), ("c", False), reads_markers=True
            ),
            {},
            SETTINGS,
        )
        assert [e.name for e in resolved.exercises] == ["a", "b", "c"]
        assert [e.allows_stretches for e in resolved.exercises] == [False, False, True]
