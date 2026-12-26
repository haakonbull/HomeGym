"""Block layout, forgiving matching, pointers, validation."""

import dataclasses
import datetime as dt
import random

import pytest

from homegym.content import (
    MalformedWorkbookError,
    normalize_name,
    selected_stretch_block,
    selected_workout,
)
from homegym.workbook import as_duration, read_workbook

from tests.conftest import (
    build_workbook,
    default_exercise_blocks,
    default_stretch_blocks,
)

MINUTE = dt.timedelta(minutes=1)


class TestBlockLayout:
    def test_reads_workouts_with_entries_in_order(self, workbook_path):
        content = read_workbook(workbook_path)
        monday = selected_workout(content)
        assert monday.heading == "Monday"
        assert [e.name for e in monday.exercises] == [
            "prepare",
            "deadlift",
            "15 pushups",
        ]
        assert [e.interval for e in monday.exercises] == [
            None,
            None,
            dt.timedelta(seconds=45),
        ]

    def test_default_values_is_a_lookup_not_a_workout(self, workbook_path):
        content = read_workbook(workbook_path)
        assert [w.heading for w in content.workouts] == ["Monday", "Tuesday"]
        assert content.default_values["deadlift"].interval == 6 * MINUTE
        assert content.default_values["deadlift"].exercise_time == dt.timedelta(
            seconds=80
        )
        assert content.default_values["prepare"].exercise_time is None

    def test_a_block_may_declare_only_a_name_field(self, workbook_path):
        content = read_workbook(workbook_path)
        tuesday = content.workouts[1]
        assert all(e.interval is None for e in tuesday.exercises)

    def test_entries_end_at_first_empty_name_cell_per_block(self, tmp_path):
        blocks = [
            ("Long", ["Name"], [(f"exercise {i}",) for i in range(8)]),
            ("Short", ["Name"], [("only one",)]),
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", exercises=("Short", blocks))
        )
        assert len(content.workouts[0].exercises) == 8
        assert len(content.workouts[1].exercises) == 1

    def test_a_block_gaining_a_field_does_not_swallow_its_neighbour(self, tmp_path):
        blocks = [
            ("Wide", ["Name", "Time", "Comment"], [("deadlift", None, "heavy")]),
            ("Neighbour", ["Name"], [("squat",)]),
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", exercises=("Wide", blocks))
        )
        assert [w.heading for w in content.workouts] == ["Wide", "Neighbour"]
        assert [e.name for e in content.workouts[1].exercises] == ["squat"]

    def test_heading_without_field_names_uses_name_and_time_columns(self, tmp_path):
        import openpyxl

        path = build_workbook(tmp_path / "wb.xlsx")
        wb = openpyxl.load_workbook(path)
        ws = wb["exercises"]
        ws["A2"] = "Simple"
        ws.cell(2, 20).value = "Simple"
        ws.cell(3, 20).value = "deadlift"
        ws.cell(3, 21).value = dt.time(0, 6, 0)
        wb.save(path)
        wb.close()

        workout = selected_workout(read_workbook(path))

        assert workout.heading == "Simple"
        assert [e.name for e in workout.exercises] == ["deadlift"]
        assert workout.exercises[0].interval == 6 * MINUTE

    def test_empty_fields_without_heading_are_ignored_as_a_draft(self, tmp_path):
        import openpyxl

        path = build_workbook(tmp_path / "wb.xlsx")
        wb = openpyxl.load_workbook(path)
        ws = wb["exercises"]
        ws.cell(1, 20).value = "Name"
        ws.cell(1, 21).value = "Time"
        wb.save(path)
        wb.close()

        content = read_workbook(path)

        assert [w.heading for w in content.workouts] == ["Monday", "Tuesday"]

    def test_fields_with_entries_but_no_heading_are_an_error(self, tmp_path):
        import openpyxl

        path = build_workbook(tmp_path / "wb.xlsx")
        wb = openpyxl.load_workbook(path)
        ws = wb["exercises"]
        ws.cell(1, 20).value = "Name"
        ws.cell(3, 20).value = "deadlift"
        wb.save(path)
        wb.close()

        with pytest.raises(MalformedWorkbookError, match="no heading"):
            read_workbook(path)

    def test_duplicate_block_headings_name_both_columns(self, tmp_path):
        blocks = [
            ("Monday", ["Name"], [("a",)]),
            ("monday ", ["Name"], [("b",)]),
        ]
        path = build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        with pytest.raises(MalformedWorkbookError, match=r"columns B and D"):
            read_workbook(path)

    def test_an_empty_workout_block_is_rejected(self, tmp_path):
        # A workout heading with a Name field but no entry rows below it must not
        # slip through as a session with zero exercises — that would run straight
        # to Done the instant it is selected. The error names sheet, block and
        # column so the hand-editing user can find the empty block.
        blocks = [
            ("Monday", ["Name"], [("deadlift",)]),
            ("Empty", ["Name"], []),  # heading and field, but no exercise rows
        ]
        path = build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        with pytest.raises(
            MalformedWorkbookError, match=r"exercises, block 'Empty' \(column D\)"
        ):
            read_workbook(path)

    def test_missing_sheet_is_an_error_and_extra_sheets_are_ignored(self, tmp_path):
        # An unrecognised sheet is ignored, not rejected: the two recognised
        # sheets still read exactly as they would without it, so a stray scratch
        # tab is harmless.
        import openpyxl

        path = build_workbook(tmp_path / "wb.xlsx", extra_sheets=("scratch",))
        content = read_workbook(path)  # the extra sheet changes nothing
        assert [w.heading for w in content.workouts] == ["Monday", "Tuesday"]
        assert content.stretch_blocks  # the stretches sheet still read normally
        # But a *missing* recognised sheet is still a loud error.
        wb = openpyxl.load_workbook(path)
        del wb["stretches"]
        wb.save(path)
        with pytest.raises(MalformedWorkbookError, match="stretches"):
            read_workbook(path)


class TestForgivingMatching:
    def test_field_names_survive_case_and_stray_whitespace(self, tmp_path):
        blocks = [
            (
                "Monday",
                ["  name", "TIME "],
                [("deadlift", dt.time(0, 6, 0))],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        )
        assert content.workouts[0].exercises[0].interval == 6 * MINUTE

    def test_pointer_matches_heading_forgivingly(self, tmp_path):
        blocks = default_exercise_blocks()
        path = build_workbook(tmp_path / "wb.xlsx", exercises=(" MONDAY ", blocks))
        workout = selected_workout(read_workbook(path))
        assert workout.heading == "Monday"

    def test_normalize_name_is_one_rule(self):
        assert normalize_name("  Deadlift ") == normalize_name("deadlift")
        assert normalize_name("Time ") == normalize_name("time")


class TestDurations:
    def test_the_three_shapes_excel_stores(self, tmp_path):
        blocks = [
            (
                "Forms",
                ["Name", "Time"],
                [
                    ("as time", dt.time(0, 5, 1)),
                    ("as timedelta", dt.timedelta(hours=25)),
                    ("as datetime", dt.datetime(1900, 1, 1, 1, 0)),
                ],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", exercises=("Forms", blocks))
        )
        intervals = [e.interval for e in content.workouts[0].exercises]
        assert intervals == [
            dt.timedelta(minutes=5, seconds=1),
            dt.timedelta(hours=25),
            dt.timedelta(hours=25),
        ]

    def test_a_string_in_a_time_cell_names_sheet_block_column_row(self, tmp_path):
        blocks = [("Monday", ["Name", "Time"], [("deadlift", "6:00")])]
        path = build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        with pytest.raises(
            MalformedWorkbookError,
            match=r"exercises, block 'Monday', column C, row 3",
        ):
            read_workbook(path)

    def test_a_bare_number_is_not_a_time_value(self):
        with pytest.raises(MalformedWorkbookError, match="expected a time value"):
            as_duration(300, "somewhere")


class TestPointers:
    def test_blank_pointer_is_an_error(self, tmp_path):
        path = build_workbook(
            tmp_path / "wb.xlsx", stretches=("  ", default_stretch_blocks())
        )
        with pytest.raises(MalformedWorkbookError, match="stretches, cell A2"):
            read_workbook(path)

    def test_pointer_naming_no_block_fails_loudly(self, workbook_path):
        content = read_workbook(workbook_path)
        content = dataclasses.replace(content, workout_pointer="Friday")
        with pytest.raises(MalformedWorkbookError, match="Friday"):
            selected_workout(content)

    def test_pointer_may_not_select_default_values(self, workbook_path):
        content = read_workbook(workbook_path)
        content = dataclasses.replace(content, workout_pointer="Default_values")
        with pytest.raises(MalformedWorkbookError, match="never names an exercise set"):
            selected_workout(content)

    def test_none_selects_no_stretch_block(self, tmp_path):
        path = build_workbook(
            tmp_path / "wb.xlsx", stretches=(" NONE ", default_stretch_blocks())
        )
        assert selected_stretch_block(read_workbook(path)) is None

    def test_default_values_is_an_ordinary_stretch_pool(self, tmp_path):
        path = build_workbook(
            tmp_path / "wb.xlsx",
            stretches=("default_values", default_stretch_blocks()),
        )
        block = selected_stretch_block(read_workbook(path))
        assert [s.name for s in block.stretches] == ["wrist circles"]

    def test_unselected_stretch_block_is_not_validated(self, tmp_path):
        blocks = [
            (
                "Chosen",
                ["Name", "Time"],
                [("neck rolls", dt.time(0, 0, 40))],
            ),
            (
                "Draft with duplicate",
                ["Name", "Time"],
                [
                    ("draft stretch", dt.time(0, 0, 30)),
                    (" Draft Stretch ", dt.time(0, 0, 45)),
                ],
            ),
        ]

        path = build_workbook(tmp_path / "wb.xlsx", stretches=("Chosen", blocks))
        block = selected_stretch_block(read_workbook(path))

        assert block.heading == "Chosen"
        assert [s.name for s in block.stretches] == ["neck rolls"]


class TestRandomWorkout:
    """The reserved pointer word ``random`` makes the program pick a workout
    without the user naming one."""

    def _random_workbook(self, tmp_path, pointer="random"):
        return build_workbook(
            tmp_path / "wb.xlsx", exercises=(pointer, default_exercise_blocks())
        )

    def test_a_fixed_seed_picks_a_fixed_workout(self, tmp_path):
        content = read_workbook(self._random_workbook(tmp_path))
        # Same seed, same choice — reproducible, and stable run to run.
        first = selected_workout(content, random.Random(7))
        again = selected_workout(content, random.Random(7))
        assert first.heading == again.heading
        assert first.heading in {"Monday", "Tuesday"}

    def test_different_seeds_can_pick_different_workouts(self, tmp_path):
        content = read_workbook(self._random_workbook(tmp_path))
        picks = {selected_workout(content, random.Random(s)).heading for s in range(20)}
        # Both real workouts are reachable across seeds — it is a draw, not a
        # fixed rule that always yields the same block.
        assert picks == {"Monday", "Tuesday"}

    def test_default_values_is_never_selected_at_random(self, tmp_path):
        content = read_workbook(self._random_workbook(tmp_path))
        # The lookup table lives outside content.workouts, so no draw can reach it.
        for seed in range(50):
            assert (
                normalize_name(selected_workout(content, random.Random(seed)).heading)
                != "default_values"
            )

    def test_random_pointer_is_matched_forgivingly(self, tmp_path):
        content = read_workbook(self._random_workbook(tmp_path, pointer="  RANDOM "))
        assert selected_workout(content, random.Random(0)).heading in {
            "Monday",
            "Tuesday",
        }

    def test_random_without_any_workout_block_fails_loudly(self, tmp_path):
        blocks = [
            (
                "default_values",
                ["Name", "Time"],
                [("deadlift", dt.time(0, 6, 0))],
            )
        ]
        path = build_workbook(
            tmp_path / "wb.xlsx", exercises=("random", blocks), default_values=None
        )
        with pytest.raises(MalformedWorkbookError, match="random"):
            selected_workout(read_workbook(path), random.Random(0))


class TestStretchRows:
    def test_blank_probability_is_one_and_blank_effort_is_two(self, workbook_path):
        content = read_workbook(workbook_path)
        stretch = content.stretch_blocks[0].stretches[0]
        assert stretch.probability == 1.0
        assert stretch.effort == 2

    def test_filled_probability_and_effort_are_kept(self, workbook_path):
        content = read_workbook(workbook_path)
        neck = content.stretch_blocks[0].stretches[1]
        assert neck.probability == 0.5
        assert neck.effort == 1

    def test_missing_time_names_sheet_block_column_row(self, tmp_path):
        blocks = [
            (
                "Stretch1",
                ["Name", "Time", "Probability", "Effort"],
                [("floaty stretch", None, None, None)],
            )
        ]
        path = build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        with pytest.raises(
            MalformedWorkbookError,
            match=r"stretches, block 'Stretch1', column C, row 3",
        ):
            read_workbook(path)

    def test_a_probability_above_one_means_one(self, tmp_path):
        # Deliberate: a source column may hold e.g. 3 so that a mirror block
        # computing =D/3 lands on exactly 1; the source itself clamps to "always
        # included". Only negative values are errors.
        blocks = [
            (
                "Stretch1",
                ["Name", "Time", "Probability"],
                [("neck rolls", dt.time(0, 0, 40), 3)],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        assert content.stretch_blocks[0].stretches[0].probability == 1.0

    def test_duplicate_stretch_names_name_both_rows(self, tmp_path):
        blocks = [
            (
                "Stretch1",
                ["Name", "Time"],
                [
                    ("neck rolls", dt.time(0, 0, 40)),
                    ("other", dt.time(0, 0, 30)),
                    (" Neck Rolls ", dt.time(0, 1, 0)),
                ],
            )
        ]
        path = build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        with pytest.raises(MalformedWorkbookError, match=r"rows 3 and 5"):
            read_workbook(path)

    def test_duplicate_exercise_names_are_normal(self, tmp_path):
        blocks = [
            (
                "Monday",
                ["Name"],
                [("treadmill",), ("squat",), ("treadmill",)],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        )
        assert [e.name for e in content.workouts[0].exercises] == [
            "treadmill",
            "squat",
            "treadmill",
        ]

    @pytest.mark.parametrize(
        "probability, effort, complaint",
        [
            (-0.2, None, "probability"),
            ("often", None, "probability"),
            (None, 5, "effort"),
            (None, 2.5, "effort"),
            (None, "hard", "effort"),
        ],
    )
    def test_out_of_range_values_are_reported(
        self, tmp_path, probability, effort, complaint
    ):
        blocks = [
            (
                "Stretch1",
                ["Name", "Time", "Probability", "Effort"],
                [("neck rolls", dt.time(0, 0, 40), probability, effort)],
            )
        ]
        path = build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        with pytest.raises(MalformedWorkbookError, match=complaint):
            read_workbook(path)


class TestDefaultValuesBlock:
    def test_duplicate_names_in_the_lookup_are_an_error(self, tmp_path):
        blocks = [
            (
                "default_values",
                ["Name", "Time"],
                [
                    ("deadlift", dt.time(0, 6, 0)),
                    ("Deadlift", dt.time(0, 5, 0)),
                ],
            ),
            ("Monday", ["Name"], [("deadlift",)]),
        ]
        path = build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        with pytest.raises(MalformedWorkbookError, match="appears twice"):
            read_workbook(path)

    def test_default_values_can_live_on_their_own_sheet(self, workbook_path):
        content = read_workbook(workbook_path)
        assert [w.heading for w in content.workouts] == ["Monday", "Tuesday"]
        assert content.default_values["deadlift"].interval == 6 * MINUTE
        assert content.default_values["deadlift"].exercise_time == dt.timedelta(
            seconds=80
        )

    def test_stretches_can_use_defaults_from_the_default_values_sheet(self, tmp_path):
        blocks = [
            (
                "Stretch1",
                ["Name"],
                [("neck rolls",)],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        stretch = content.stretch_blocks[0].stretches[0]
        assert stretch.time == dt.timedelta(seconds=40)
        assert stretch.probability == 0.5
        assert stretch.effort == 1

    def test_stretch_rows_override_default_values(self, tmp_path):
        blocks = [
            (
                "Stretch1",
                ["Name", "Time", "Probability", "Effort"],
                [("neck rolls", dt.time(0, 1, 5), 1, 4)],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        stretch = content.stretch_blocks[0].stretches[0]
        assert stretch.time == dt.timedelta(seconds=65)
        assert stretch.probability == 1
        assert stretch.effort == 4

    def test_duplicate_names_on_the_default_values_sheet_are_an_error(self, tmp_path):
        path = build_workbook(
            tmp_path / "wb.xlsx",
            default_values=[
                ("deadlift", dt.time(0, 6, 0), None),
                ("Deadlift", dt.time(0, 5, 0), None),
            ],
        )
        with pytest.raises(MalformedWorkbookError, match="appears twice"):
            read_workbook(path)

    def test_legacy_and_sheet_default_values_may_not_overlap(self, tmp_path):
        blocks = [
            ("default_values", ["Name", "Time"], [("deadlift", dt.time(0, 6, 0))]),
            ("Monday", ["Name"], [("deadlift",)]),
        ]
        path = build_workbook(tmp_path / "wb.xlsx", exercises=("Monday", blocks))
        with pytest.raises(MalformedWorkbookError, match="only one place"):
            read_workbook(path)

    def test_default_values_sheet_requires_a_name_field(self, tmp_path):
        path = build_workbook(tmp_path / "wb.xlsx", default_values=None)
        import openpyxl

        wb = openpyxl.load_workbook(path)
        ws = wb.create_sheet("default_values")
        ws["A1"] = "Time"
        ws["A2"] = dt.time(0, 6, 0)
        wb.save(path)
        with pytest.raises(MalformedWorkbookError, match="no 'Name' field"):
            read_workbook(path)

    def test_default_values_sheet_may_have_a_reserved_settings_block(self, tmp_path):
        path = build_workbook(tmp_path / "wb.xlsx")
        import openpyxl

        wb = openpyxl.load_workbook(path)
        ws = wb["default_values"]
        ws["J1"] = "Name"
        ws["K1"] = "Value"
        ws["J2"] = "settings"
        ws["J3"] = "future option"
        ws["K3"] = "not wired yet"
        wb.save(path)

        content = read_workbook(path)
        assert content.default_values["deadlift"].interval == 6 * MINUTE

    def test_a_workbook_without_default_values_still_reads(self, tmp_path):
        blocks = [("Monday", ["Name"], [("deadlift",)])]
        content = read_workbook(
            build_workbook(
                tmp_path / "wb.xlsx", exercises=("Monday", blocks), default_values=None
            )
        )
        assert content.default_values == {}


class TestNameCellGrammar:
    """Name-cell expressions in a workbook: validation and per-part times."""

    def test_a_pair_with_a_blank_time_resolves_each_part_from_its_own_default(
        self, tmp_path
    ):
        blocks = [("Stretch1", ["Name"], [("stretch left hip && neck rolls",)])]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        row = content.stretch_blocks[0].stretches[0]
        (option,) = row.options
        assert [(p.name, p.time) for p in option.parts] == [
            ("stretch left hip", dt.timedelta(seconds=80)),
            ("neck rolls", dt.timedelta(seconds=40)),
        ]
        # The whole-row fields never borrow one part's defaults: blank cells
        # on an expression row mean the ordinary 1 and 2 (neck rolls' own
        # defaults say 0.5 and 1, and must not leak onto the pair).
        assert row.probability == 1.0
        assert row.effort == 2
        # The row's headline time is the expected hold time across the draw.
        assert row.time == dt.timedelta(seconds=120)

    def test_a_filled_time_cell_applies_to_each_part(self, tmp_path):
        blocks = [
            (
                "Stretch1",
                ["Name", "Time"],
                [("hip left && hip right", dt.time(0, 1, 30))],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        (option,) = content.stretch_blocks[0].stretches[0].options
        assert [p.time for p in option.parts] == [
            dt.timedelta(seconds=90),
            dt.timedelta(seconds=90),
        ]

    def test_alternatives_carry_their_probabilities_and_the_expected_time(
        self, tmp_path
    ):
        blocks = [("Stretch1", ["Name"], [("neck rolls 0.5 // couch stretch",)])]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        row = content.stretch_blocks[0].stretches[0]
        assert [o.probability for o in row.options] == [0.5, 0.5]
        # 0.5 × 40 s + 0.5 × 120 s
        assert row.time == dt.timedelta(seconds=80)

    def test_a_malformed_expression_names_sheet_block_column_row(self, tmp_path):
        blocks = [("Stretch1", ["Name"], [("neck rolls //",)])]
        path = build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        with pytest.raises(
            MalformedWorkbookError,
            match=r"stretches, block 'Stretch1', column B, row 3",
        ):
            read_workbook(path)

    def test_a_part_with_no_time_anywhere_fails_at_startup_naming_the_part(
        self, tmp_path
    ):
        blocks = [("Stretch1", ["Name"], [("mystery move && neck rolls",)])]
        path = build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        with pytest.raises(MalformedWorkbookError, match="'mystery move'"):
            read_workbook(path)

    def test_operators_in_a_stretch_lookup_name_are_rejected(self, tmp_path):
        path = build_workbook(
            tmp_path / "wb.xlsx",
            stretch_default_values=[
                ("hip left // hip right", dt.time(0, 0, 40), None, None)
            ],
        )
        with pytest.raises(MalformedWorkbookError, match="lookup name"):
            read_workbook(path)

    def test_operators_in_an_exercise_lookup_name_are_rejected(self, tmp_path):
        path = build_workbook(
            tmp_path / "wb.xlsx",
            default_values=[("deadlift && squat", dt.time(0, 6, 0), None)],
        )
        with pytest.raises(MalformedWorkbookError, match="lookup name"):
            read_workbook(path)

    def test_two_rows_may_share_a_variant_without_being_duplicates(self, tmp_path):
        blocks = [
            (
                "Stretch1",
                ["Name", "Time"],
                [
                    ("neck rolls // couch stretch", dt.time(0, 0, 40)),
                    ("neck rolls", dt.time(0, 1, 0)),
                ],
            )
        ]
        content = read_workbook(
            build_workbook(tmp_path / "wb.xlsx", stretches=("Stretch1", blocks))
        )
        assert [s.name for s in content.stretch_blocks[0].stretches] == [
            "neck rolls // couch stretch",
            "neck rolls",
        ]
