"""The workout file, read into the same content as a workbook,
with places named as exercise set, stretch set or pool and row."""

import copy
import datetime as dt
import json
import random

import pytest

from homegym import store
from homegym.content import (
    MalformedWorkbookError,
    selected_stretch_block,
    selected_workout,
)
from homegym.merge import chance
from homegym.resolve import resolve_workout
from homegym.settings import Settings

SECOND = dt.timedelta(seconds=1)


def document(**overrides):
    doc = {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "Pool"},
        "pools": {
            "exercises": [
                {"name": "squat", "time": "3:00", "exercise_time": "1:00"},
            ],
            "stretches": [
                {"name": "hip", "time": "0:40", "effort": 3},
            ],
        },
        "exercise_sets": [
            {"name": "Legs", "rows": [{"name": "prepare", "time": "4:00"}]},
            {"name": "Arms", "rows": [{"name": "squat"}]},
        ],
        "stretch_sets": [
            {
                "name": "Pool",
                "rows": [
                    {"name": "hip", "frequency": 0.9},
                    {"name": "calf", "time": 30},
                ],
            },
        ],
    }
    doc.update(overrides)
    return doc


def write(tmp_path, doc):
    path = tmp_path / "workouts.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def read(tmp_path, doc):
    return store.read_workouts(write(tmp_path, doc))


class TestReading:
    def test_reads_workouts_defaults_and_tonights_pool(self, tmp_path):
        content = read(tmp_path, document())

        workout = selected_workout(content)
        assert workout.heading == "Legs"
        assert workout.exercises[0].interval == 240 * SECOND
        assert content.default_values["squat"].exercise_time == 60 * SECOND
        pool = selected_stretch_block(content)
        hip, calf = pool.stretches
        assert (hip.time, chance(hip), hip.effort) == (40 * SECOND, 0.9, 3)
        assert (calf.time, chance(calf), calf.effort) == (30 * SECOND, 1.0, 2)

    def test_an_absent_time_inherits_the_default(self, tmp_path):
        content = read(
            tmp_path, document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        )

        assert selected_workout(content).exercises[0].interval is None
        assert selected_stretch_block(content) is None

    def test_tonights_choice_matches_forgivingly(self, tmp_path):
        content = read(
            tmp_path,
            document(tonight={"exercise_set": "  legs ", "stretch_set": "POOL"}),
        )
        assert selected_workout(content).heading == "Legs"
        assert selected_stretch_block(content).heading == "Pool"

    def test_a_random_choice_draws_a_workout(self, tmp_path):
        content = read(
            tmp_path,
            document(tonight={"exercise_set": "random", "stretch_set": "none"}),
        )
        assert selected_workout(content, random.Random(1)).heading in {"Legs", "Arms"}


class TestDurations:
    @pytest.mark.parametrize(
        "written, seconds",
        [("1:30", 90), ("0:05", 5), ("75:00", 4500), ("1:02:03", 3723), (45, 45)],
    )
    def test_every_accepted_spelling(self, tmp_path, written, seconds):
        doc = document()
        doc["exercise_sets"][0]["rows"][0]["time"] = written
        assert selected_workout(read(tmp_path, doc)).exercises[0].interval == (
            seconds * SECOND
        )

    @pytest.mark.parametrize("written", ["1:7", "90", "1:60", 1.5, True, "soon"])
    def test_anything_else_names_the_row(self, tmp_path, written):
        doc = document()
        doc["exercise_sets"][0]["rows"][0]["time"] = written
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^exercise set 'Legs', row 1, time: expected a time value",
        ):
            read(tmp_path, doc)

    def test_written_back_the_way_a_person_reads_it(self):
        assert store.format_duration(90 * SECOND) == "1:30"
        assert store.format_duration(3723 * SECOND) == "1:02:03"
        assert store.parse_duration("1:02:03") == 3723 * SECOND


class TestStretchScale:
    def scaled(self, scale=None, stretch_set="Pool"):
        doc = document(tonight={"exercise_set": "Legs", "stretch_set": stretch_set})
        if scale is not None:
            doc["tonight"]["stretch_scale"] = scale
        doc["stretch_sets"] = [
            {
                "name": "Pool",
                "rows": [
                    {"name": "always", "time": "0:10", "frequency": 3},
                    {"name": "often", "time": "0:10", "frequency": 0.6},
                    {"name": "hip", "frequency": 0.9},
                    {"name": "plain", "time": "0:10", "effort": 4},
                ],
            },
            {
                "name": "Other",
                "rows": [{"name": "calf", "time": "0:10", "frequency": 0.6}],
            },
        ]
        return doc

    def probabilities(self, tmp_path, doc):
        pool = selected_stretch_block(read(tmp_path, doc))
        return [chance(s) for s in pool.stretches]

    def test_without_a_scale_the_set_runs_as_written(self, tmp_path):
        assert self.probabilities(tmp_path, self.scaled()) == [1.0, 0.6, 0.9, 1.0]

    def test_a_scale_of_1_is_the_same_as_none(self, tmp_path):
        assert self.probabilities(tmp_path, self.scaled(1)) == [1.0, 0.6, 0.9, 1.0]

    def test_scales_tonights_set_then_clamps(self, tmp_path):
        pool = selected_stretch_block(read(tmp_path, self.scaled(1 / 3)))

        assert pool.heading == "Pool"
        assert [s.name for s in pool.stretches] == ["always", "often", "hip", "plain"]
        # Written 3 → 1 (scaled before the clamp), 0.6 → 0.2, 0.9 → 0.3,
        # an empty cell (1) → 1/3.
        assert [chance(s) for s in pool.stretches] == pytest.approx(
            [1.0, 0.2, 0.3, 1 / 3]
        )
        assert pool.stretches[2].time == 40 * SECOND
        assert pool.stretches[3].effort == 4

    def test_a_row_without_a_frequency_comes_every_session_also_for_a_name_in_the_pool(
        self, tmp_path
    ):
        # The stretch pool gives a time and nothing about how often.
        doc = self.scaled()
        del doc["stretch_sets"][0]["rows"][2]["frequency"]
        hip = selected_stretch_block(read(tmp_path, doc)).stretches[2]
        assert (hip.name, hip.time) == ("hip", 40 * SECOND)
        assert chance(hip) == 1.0

    def test_the_scale_is_on_the_set_tonight_names_only(self, tmp_path):
        raw = store.raw_content(self.scaled(0.5))
        assert [b.probability_scale for b in raw.stretch_blocks] == [0.5, 1.0]

    def test_the_set_is_matched_forgivingly(self, tmp_path):
        doc = self.scaled(0.5, stretch_set=" other ")
        assert self.probabilities(tmp_path, doc) == pytest.approx([0.3])

    def test_a_scale_of_0_never_draws_a_stretch(self, tmp_path):
        assert self.probabilities(tmp_path, self.scaled(0)) == [0, 0, 0, 0]

    def test_with_none_the_scale_does_nothing_and_is_kept(self, tmp_path):
        doc = self.scaled(0.5, stretch_set="none")
        content = read(tmp_path, doc)
        assert selected_stretch_block(content) is None
        raw = store.raw_content(doc)
        assert [b.probability_scale for b in raw.stretch_blocks] == [1.0, 1.0]
        assert json.loads(store.dumps(doc))["tonight"]["stretch_scale"] == 0.5

    def test_a_set_tonight_does_not_name_still_reports_the_miss(self, tmp_path):
        content = read(tmp_path, self.scaled(0.5, stretch_set="Nowhere"))
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^tonight, stretch_set: there is no stretch set named 'Nowhere'",
        ):
            selected_stretch_block(content)

    def test_raw_sets_keeps_the_scale_apart(self):
        raw, scale = store.raw_sets(self.scaled(0.25))
        assert scale == 0.25
        assert [b.probability_scale for b in raw.stretch_blocks] == [1.0, 1.0]

    @pytest.mark.parametrize(
        "scale, pattern",
        [
            (-0.5, r"cannot be negative, got -0\.5"),
            ("half", r"expected a number, got 'half'"),
            (True, r"expected a number, got True"),
            ([1], r"expected a number, got \[1\]"),
        ],
    )
    def test_the_scale_is_a_number_from_zero(self, tmp_path, scale, pattern):
        with pytest.raises(
            MalformedWorkbookError, match=rf"^tonight, stretch_scale: {pattern}$"
        ):
            read(tmp_path, self.scaled(scale))

    def test_a_null_scale_is_refused(self, tmp_path):
        doc = self.scaled()
        doc["tonight"]["stretch_scale"] = None
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^tonight: 'stretch_scale' is null — leave the field out",
        ):
            read(tmp_path, doc)

    def test_written_after_the_two_choices(self):
        doc = self.scaled(0.5)
        doc["tonight"] = {
            "stretch_scale": 0.5,
            "stretch_set": "Pool",
            "exercise_set": "Legs",
        }
        assert list(json.loads(store.dumps(doc))["tonight"]) == [
            "exercise_set",
            "stretch_set",
            "stretch_scale",
        ]


class TestNoStretchAfter:
    def with_tick(self, value):
        doc = document()
        doc["exercise_sets"][0]["rows"] = [
            {"name": "prepare", "time": "4:00", "no_stretch_after": value},
            {"name": "squat", "time": "3:00"},
        ]
        return doc

    def test_a_tick_reaches_the_row(self, tmp_path):
        rows = selected_workout(read(tmp_path, self.with_tick(True))).exercises
        assert [(r.name, r.no_stretch_after) for r in rows] == [
            ("prepare", True),
            ("squat", False),
        ]

    def test_false_is_the_same_as_leaving_it_out(self, tmp_path):
        rows = selected_workout(read(tmp_path, self.with_tick(False))).exercises
        assert [r.no_stretch_after for r in rows] == [False, False]

    def test_the_file_reads_no_markers(self, tmp_path):
        assert selected_workout(read(tmp_path, document())).reads_markers is False

    def test_the_tick_is_not_a_field_of_the_content(self):
        row = store.raw_content(self.with_tick(True)).workouts[0].rows[0]
        assert row.no_stretch_after is True
        assert "no stretch after" not in row.fields

    @pytest.mark.parametrize("value", ["yes", 1, 0, "true", [True]])
    def test_only_true_or_false(self, tmp_path, value):
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^exercise set 'Legs', row 1, no_stretch_after: expected true "
            r"or false, got ",
        ):
            read(tmp_path, self.with_tick(value))

    def test_null_is_refused(self, tmp_path):
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^exercise set 'Legs', row 1: 'no_stretch_after' is null",
        ):
            read(tmp_path, self.with_tick(None))

    def test_a_stretch_set_row_has_no_tick(self, tmp_path):
        doc = document()
        doc["stretch_sets"][0]["rows"][0]["no_stretch_after"] = True
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^stretch set 'Pool', row 1: unknown field 'no_stretch_after'",
        ):
            read(tmp_path, doc)

    def test_written_after_the_time(self):
        doc = self.with_tick(True)
        doc["exercise_sets"][0]["rows"][0] = {
            "no_stretch_after": True,
            "time": "4:00",
            "name": "prepare",
        }
        row = json.loads(store.dumps(doc))["exercise_sets"][0]["rows"][0]
        assert list(row) == ["name", "time", "no_stretch_after"]


class TestMalformed:
    def check(self, tmp_path, doc, pattern):
        with pytest.raises(MalformedWorkbookError, match=pattern):
            read(tmp_path, doc)

    def test_two_workouts_with_one_name(self, tmp_path):
        doc = document()
        doc["exercise_sets"][1]["name"] = " legs"
        self.check(
            tmp_path,
            doc,
            r"^exercise_sets: two exercise sets share the name 'legs' "
            r"\(exercise sets 1 and 2\)",
        )

    def test_two_pools_with_one_name(self, tmp_path):
        doc = document()
        doc["stretch_sets"].append({"name": "POOL", "rows": [{"name": "x", "time": 5}]})
        self.check(
            tmp_path, doc, r"^stretch_sets: two stretch sets share the name 'POOL'"
        )

    def test_a_missing_choice_for_tonight(self, tmp_path):
        self.check(
            tmp_path,
            document(tonight={"exercise_set": "Legs"}),
            r"^tonight, stretch_set: the choice is missing",
        )

    def test_a_blank_choice_for_tonight(self, tmp_path):
        self.check(
            tmp_path,
            document(tonight={"exercise_set": " ", "stretch_set": "none"}),
            r"^tonight, exercise_set: expected a name",
        )

    def test_an_unknown_choice_for_tonight(self, tmp_path):
        content = read(
            tmp_path,
            document(tonight={"exercise_set": "Sunday", "stretch_set": "none"}),
        )
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^tonight, exercise_set: there is no exercise set named",
        ):
            selected_workout(content)

    def test_a_stretch_with_no_time(self, tmp_path):
        doc = document()
        doc["stretch_sets"][0]["rows"].append({"name": "neck"})
        self.check(
            tmp_path,
            doc,
            r"^stretch set 'Pool', row 3: stretch 'neck' has no time — add it "
            r"here or in the stretch pool$",
        )

    def test_a_value_of_the_wrong_type(self, tmp_path):
        doc = document()
        doc["stretch_sets"][0]["rows"][1]["frequency"] = "often"
        self.check(
            tmp_path,
            doc,
            r"^stretch set 'Pool', row 2, frequency: frequency must be a number of times "
            r"a week",
        )

    def test_an_empty_workout(self, tmp_path):
        doc = document()
        doc["exercise_sets"][1]["rows"] = []
        self.check(tmp_path, doc, r"^exercise set 'Arms': it has no exercises")

    def test_a_malformed_name_cell_names_the_row(self, tmp_path):
        doc = document()
        doc["exercise_sets"][0]["rows"].append({"name": "squat // "})
        content = read(tmp_path, doc)
        with pytest.raises(
            MalformedWorkbookError, match=r"^exercise set 'Legs', row 2: "
        ):
            resolve_workout(
                selected_workout(content), content.default_values, Settings()
            )

    @pytest.mark.parametrize("field", ["frequency", "probability"])
    def test_the_stretch_pool_takes_no_frequency(self, tmp_path, field):
        doc = document()
        doc["pools"]["stretches"][0][field] = 0.9
        self.check(tmp_path, doc, rf"^stretch pool, row 1: unknown field '{field}'")

    def test_a_stretch_set_row_takes_no_probability(self, tmp_path):
        doc = document()
        doc["stretch_sets"][0]["rows"][0] = {"name": "hip", "probability": 0.9}
        self.check(
            tmp_path,
            doc,
            r"^stretch set 'Pool', row 1: this file's stretch_unit is 'week', so "
            r"a row's number is 'frequency', not 'probability' — write 'frequency', "
            r"or switch the unit",
        )

    @pytest.mark.parametrize("frequency", [-1, -0.5])
    def test_a_frequency_cannot_be_negative(self, tmp_path, frequency):
        doc = document()
        doc["stretch_sets"][0]["rows"][0]["frequency"] = frequency
        self.check(
            tmp_path,
            doc,
            r"^stretch set 'Pool', row 1, frequency: frequency cannot be negative",
        )

    @pytest.mark.parametrize("frequency", [True, "2", [1]])
    def test_a_frequency_is_a_number(self, tmp_path, frequency):
        doc = document()
        doc["stretch_sets"][0]["rows"][0]["frequency"] = frequency
        self.check(
            tmp_path,
            doc,
            r"^stretch set 'Pool', row 1, frequency: frequency must be a number of "
            r"times a week",
        )

    def test_an_unknown_field_is_refused(self, tmp_path):
        doc = document()
        doc["stretch_sets"][0]["rows"][0]["probabilty"] = 0.5
        self.check(
            tmp_path, doc, r"^stretch set 'Pool', row 1: unknown field 'probabilty'"
        )

    def test_null_is_refused(self, tmp_path):
        doc = document()
        doc["exercise_sets"][0]["rows"][0]["time"] = None
        self.check(tmp_path, doc, r"^exercise set 'Legs', row 1: 'time' is null")

    @pytest.mark.parametrize("schema", [None, 5, "4", True])
    def test_the_schema_must_be_4(self, tmp_path, schema):
        doc = document(schema=schema)
        if schema is None:
            del doc["schema"]
        self.check(tmp_path, doc, r"'schema' must be 4")

    def test_a_schema_1_file_is_refused_with_a_hint_to_import_again(self, tmp_path):
        old = {
            "schema": 1,
            "tonight": {"workout": "Legs", "stretches": "none"},
            "defaults": {},
            "workouts": [{"name": "Legs", "rows": [{"name": "a", "time": 5}]}],
            "stretch_pools": [],
        }
        self.check(
            tmp_path,
            old,
            r"^the workout file: schema 1 is an old form, and this program reads "
            r"schema 4 — nothing is lost, the workouts are in the workbook\. To get "
            r"a schema 4 file, import the workbook again, in PowerShell in the "
            r"HomeGym folder, with the path of your workbook for BOOK\.xlsx "
            r"\(in quotes when it has a space\): uv run "
            r"python -m homegym\.import_xlsx BOOK\.xlsx --overwrite \(it writes your "
            r"usual workout file; for another one, put that file's path after the "
            r"workbook's\)$",
        )

    def test_a_schema_3_file_is_refused_with_a_next_step(self, tmp_path):
        old = document(schema=3)
        old["stretch_sets"][0]["rows"][0] = {"name": "hip", "probability": 0.9}
        self.check(
            tmp_path,
            old,
            r"^the workout file: schema 3 is an old form \(a probability on each "
            r"stretch set row\), and this program reads schema 4 \(a frequency a "
            r"week\) — convert it once to schema 4, which keeps the old file as "
            r"FILE\.schema3\.bak\. In PowerShell in the HomeGym folder: uv run "
            r"python -m homegym\.convert_schema4 \(it converts your usual "
            r"workout file; for another one, put that file's path after it, in "
            r"quotes when it has a space\) — or import the workbook "
            r"again, in PowerShell in the HomeGym folder, with the path of your "
            r"workbook for BOOK\.xlsx \(in quotes when it has a space\): uv run "
            r"python -m homegym\.import_xlsx BOOK\.xlsx --overwrite \(it writes your "
            r"usual workout file; for another one, put that file's path after the "
            r"workbook's\)$",
        )

    def test_a_schema_2_file_is_refused_with_the_same_hint(self, tmp_path):
        # Schema 2 had a default probability in the stretch pool.
        old = document(schema=2)
        old["pools"]["stretches"][0]["frequency"] = 0.9
        self.check(
            tmp_path,
            old,
            r"^the workout file: schema 2 is an old form, and this program reads "
            r"schema 4 — nothing is lost, the workouts are in the workbook\. To get "
            r"a schema 4 file, import the workbook again, in PowerShell in the "
            r"HomeGym folder, with the path of your workbook for BOOK\.xlsx "
            r"\(in quotes when it has a space\): uv run "
            r"python -m homegym\.import_xlsx BOOK\.xlsx --overwrite \(it writes your "
            r"usual workout file; for another one, put that file's path after the "
            r"workbook's\)$",
        )

    @pytest.mark.parametrize("key", ["defaults", "workouts", "stretch_pools"])
    def test_a_schema_1_key_in_a_schema_3_file_is_unknown(self, tmp_path, key):
        doc = document()
        doc[key] = []
        self.check(tmp_path, doc, rf"^the workout file: unknown field '{key}'")

    @pytest.mark.parametrize("key", ["workout", "stretches"])
    def test_a_schema_1_choice_in_tonight_is_unknown(self, tmp_path, key):
        doc = document()
        doc["tonight"][key] = "Legs"
        self.check(tmp_path, doc, rf"^tonight: unknown field '{key}'")

    def test_not_json(self, tmp_path):
        path = tmp_path / "workouts.json"
        path.write_text('{\n  "schema": 4,\n}', encoding="utf-8")
        with pytest.raises(
            MalformedWorkbookError,
            match=r"workouts.json, line 2, column 14: not valid JSON",
        ):
            store.read_workouts(path)

    def test_a_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            store.read_workouts(tmp_path / "none.json")


class TestWriting:
    def test_keys_come_in_one_fixed_order(self):
        doc = document(stretch_unit="week")
        shuffled = {key: doc[key] for key in reversed(list(doc))}
        shuffled["exercise_sets"] = [
            {"rows": [{"time": "1:00", "name": "a"}], "name": "W"}
        ]

        text = store.dumps(shuffled)

        assert list(json.loads(text)) == list(store._DOCUMENT_KEYS)
        assert text.index('"name": "W"') < text.index('"rows"')
        assert text.index('"name": "a"') < text.index('"time": "1:00"')

    def test_loading_and_writing_again_gives_the_same_bytes(self):
        text = store.dumps(document())
        assert store.dumps(json.loads(text)) == text

    def test_sets_keep_their_order_through_a_load_and_a_write(self, tmp_path):
        # The order in the file is the order the user sees and drags; nothing
        # sorts the sets by name.
        doc = document(tonight={"exercise_set": "Legs", "stretch_set": "none"})
        doc["exercise_sets"] = [
            {"name": name, "rows": [{"name": "a", "time": 5}]}
            for name in ("Zebra", "alpha", "Mid", "Beta")
        ]
        doc["stretch_sets"] = [
            {"name": name, "rows": [{"name": "b", "time": 5}]}
            for name in ("Z", "a", "M")
        ]
        text = store.dumps(doc)
        path = tmp_path / "workouts.json"
        path.write_text(text, encoding="utf-8")

        again = store.loads(path.read_text(encoding="utf-8"))
        assert store.dumps(again) == text
        assert [s["name"] for s in again["exercise_sets"]] == [
            "Zebra",
            "alpha",
            "Mid",
            "Beta",
        ]
        assert [s["name"] for s in again["stretch_sets"]] == ["Z", "a", "M"]
        raw = store.read_raw_workouts(path)
        assert [b.heading for b in raw.workouts] == ["Zebra", "alpha", "Mid", "Beta"]
        assert [b.heading for b in raw.stretch_blocks] == ["Z", "a", "M"]

    def test_letters_stay_as_they_are(self):
        doc = copy.deepcopy(document())
        doc["exercise_sets"][0]["name"] = "Bein og rygg, æøå"
        assert "æøå" in store.dumps(doc)


class TestStrictJson:
    def raw_text(self, tmp_path, text):
        path = tmp_path / "workouts.json"
        path.write_text(text, encoding="utf-8")
        return path

    @pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
    def test_nan_and_infinity_are_refused(self, tmp_path, constant):
        text = json.dumps(document()).replace(
            '"frequency": 0.9', f'"frequency": {constant}'
        )
        path = self.raw_text(tmp_path, text)
        with pytest.raises(
            MalformedWorkbookError,
            match=rf"^workouts.json: {constant} is not a number a workout file may hold",
        ):
            store.read_workouts(path)

    def test_a_key_twice_in_one_object_is_refused(self, tmp_path):
        text = json.dumps(document()).replace(
            '{"name": "calf", "time": 30}', '{"name": "calf", "time": 30, "time": 45}'
        )
        path = self.raw_text(tmp_path, text)
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^workouts.json: the field 'time' appears twice in the object "
            r"named 'calf'",
        ):
            store.read_workouts(path)

    def test_a_top_level_key_twice_is_refused(self, tmp_path):
        path = self.raw_text(tmp_path, '{"schema": 4, "schema": 4}')
        with pytest.raises(MalformedWorkbookError, match=r"'schema' appears twice —"):
            store.read_workouts(path)

    @pytest.mark.parametrize("scale", [float("nan"), float("inf")])
    def test_a_scale_must_be_finite(self, scale):
        doc = document()
        doc["tonight"]["stretch_scale"] = scale
        with pytest.raises(
            MalformedWorkbookError, match=r"^tonight, stretch_scale: expected a number"
        ):
            store.raw_content(doc)

    @pytest.mark.parametrize("probability", [float("nan"), float("inf")])
    def test_a_frequency_must_be_finite(self, probability):
        doc = document()
        doc["stretch_sets"][0]["rows"][1]["frequency"] = probability
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^stretch set 'Pool', row 2, frequency: frequency must be a number of times "
            r"a week",
        ):
            store.build_content(store.raw_content(doc))


class TestUnreadable:
    @pytest.mark.parametrize(
        "seconds", [10**15, "99999999999999:00", "9" * 5000 + ":00"]
    )
    def test_a_duration_too_long_names_the_row(self, tmp_path, seconds):
        doc = document()
        doc["exercise_sets"][0]["rows"][0]["time"] = seconds
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^exercise set 'Legs', row 1, time: .* is too long to be a duration",
        ):
            read(tmp_path, doc)

    def test_a_file_that_is_not_utf8(self, tmp_path):
        path = tmp_path / "workouts.json"
        path.write_bytes('{"name": "Bein og rygg æøå"}'.encode("latin-1"))
        with pytest.raises(MalformedWorkbookError, match=r"not UTF-8 text"):
            store.read_workouts(path)

    def test_a_byte_order_mark_is_read_past(self, tmp_path):
        path = tmp_path / "workouts.json"
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps(document()).encode("utf-8"))
        assert selected_workout(store.read_workouts(path)).heading == "Legs"

    def test_a_folder_is_not_a_workout_file(self, tmp_path):
        folder = tmp_path / "workouts.json"
        folder.mkdir()
        with pytest.raises(MalformedWorkbookError, match=r"cannot be read"):
            store.read_workouts(folder)

    def test_schema_4_point_0_is_refused(self, tmp_path):
        with pytest.raises(
            MalformedWorkbookError, match=r"'schema' must be 4, got 4.0"
        ):
            read(tmp_path, document(schema=4.0))


def test_default_values_never_names_tonights_workout(tmp_path):
    content = read(
        tmp_path,
        document(tonight={"exercise_set": "default_values", "stretch_set": "none"}),
    )
    with pytest.raises(
        MalformedWorkbookError,
        match=r"^tonight, exercise_set: 'default_values' is kept for the defaults and "
        r"never names an exercise set",
    ):
        selected_workout(content)


class TestNumbersTooLarge:
    HUGE = 10**400  # a whole number JSON allows and a float cannot hold

    def test_a_huge_frequency_on_a_row(self, tmp_path):
        doc = document()
        doc["stretch_sets"][0]["rows"][1]["frequency"] = self.HUGE
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^stretch set 'Pool', row 2, frequency: frequency must be a number "
            r"of times a week, got 1000.*\.\.\.$",
        ):
            read(tmp_path, doc)

    def test_a_huge_scale(self, tmp_path):
        doc = document()
        doc["tonight"]["stretch_scale"] = self.HUGE
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^tonight, stretch_scale: expected a number",
        ):
            read(tmp_path, doc)

    def test_more_digits_than_python_parses(self, tmp_path):
        path = tmp_path / "workouts.json"
        text = json.dumps(document()).replace(
            '"frequency": 0.9', '"frequency": ' + "9" * 5000
        )
        path.write_text(text, encoding="utf-8")
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^workouts.json: cannot be read as a workout file — ",
        ):
            store.read_workouts(path)
