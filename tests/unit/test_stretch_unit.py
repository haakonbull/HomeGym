"""The stretch unit: per week (the default) or per session, stored with the
numbers in the workout file, and the switch that converts every number
with N."""

import datetime as dt
import random

import pytest

from homegym import store
from homegym.content import MalformedWorkbookError, selected_stretch_block
from homegym.frequency import ConversionError
from homegym.merge import behind, chance
from homegym.stretch_history import EMPTY, StretchHistory
from homegym.stretch_unit import Switched, report, switch_unit


def week_doc(scale=None, **overrides):
    tonight = {"exercise_set": "Legs", "stretch_set": "Pool"}
    if scale is not None:
        tonight["stretch_scale"] = scale
    doc = {
        "schema": 4,
        "tonight": tonight,
        "pools": {"exercises": [], "stretches": [{"name": "hip", "time": "0:40"}]},
        "exercise_sets": [
            {"name": "Legs", "rows": [{"name": "squat", "time": "3:00"}]}
        ],
        "stretch_sets": [
            {
                "name": "Pool",
                "rows": [
                    {"name": "hip", "frequency": 1.625},
                    {"name": "calf", "time": "0:30"},
                    {"name": "neck", "time": "0:20", "frequency": 0, "effort": 1},
                    {"name": "rare", "time": "0:20", "frequency": 0.145884375},
                    {"name": "often", "time": "0:20", "frequency": 32.5},
                    {"name": "exact", "time": "0:20", "frequency": 3.25},
                ],
            },
            {"name": "Short", "rows": [{"name": "hip", "frequency": 6.5}]},
        ],
    }
    doc.update(overrides)
    return doc


def rows(doc, set_index=0):
    return doc["stretch_sets"][set_index]["rows"]


def stretches(doc):
    return selected_stretch_block(store.build_content(store.raw_content(doc))).stretches


class TestTheField:
    def test_absent_is_week(self):
        assert store.stretch_unit(week_doc()) == "week"
        store.raw_content(week_doc())

    @pytest.mark.parametrize("unit", ["week", "session"])
    def test_week_and_session_are_read(self, unit):
        doc = week_doc(stretch_unit=unit)
        if unit == "session":
            doc, _ = switch_unit(week_doc(), "session", 3.25)
        assert store.stretch_unit(doc) == unit
        store.raw_content(doc)

    @pytest.mark.parametrize("value", ["month", "Week", "", 1, True, ["week"]])
    def test_anything_else_is_refused(self, value):
        with pytest.raises(
            MalformedWorkbookError, match=r"^the workout file: 'stretch_unit' must be"
        ):
            store.raw_content(week_doc(stretch_unit=value))

    def test_null_is_refused(self):
        with pytest.raises(MalformedWorkbookError, match="stretch_unit"):
            store.raw_content(week_doc(stretch_unit=None))

    def test_it_is_written_after_the_schema(self):
        doc, _ = switch_unit(week_doc(), "session", 2)
        text = store.dumps(doc)
        assert (
            text.index('"schema"')
            < text.index('"stretch_unit"')
            < text.index('"tonight"')
        )
        assert store.dumps(store.loads(text)) == text

    def test_a_file_without_it_and_one_with_week_plan_alike(self):
        from homegym.merge import merge
        from homegym.resolve import resolve_workout
        from homegym.settings import Settings

        plans = []
        for doc in (week_doc(scale=0.5), week_doc(scale=0.5, stretch_unit="week")):
            content = store.build_content(store.raw_content(doc))
            settings = Settings()
            hist = StretchHistory(sessions_per_week=2.0)
            plans.append(
                [
                    merge(
                        resolve_workout(
                            content.workouts[0], content.default_values, settings
                        ),
                        selected_stretch_block(content),
                        settings,
                        random.Random(seed),
                        hist,
                    )
                    for seed in range(1, 11)
                ]
            )
        assert plans[0] == plans[1]


class TestWeekToSession:
    def test_each_frequency_becomes_f_over_n(self):
        doc, switched = switch_unit(week_doc(), "session", 3.25)
        assert doc["stretch_unit"] == "session"
        assert rows(doc) == [
            {"name": "hip", "probability": 0.5},
            {"name": "calf", "time": "0:30"},  # blank: every session
            {"name": "neck", "time": "0:20", "probability": 0, "effort": 1},
            {"name": "rare", "time": "0:20", "probability": 0.0448875},
            {"name": "often", "time": "0:20", "probability": 10},
            {"name": "exact", "time": "0:20", "probability": 1},
        ]
        assert rows(doc, 1) == [{"name": "hip", "probability": 2}]
        assert switched[0] == Switched("Pool", "hip", 1.625, 0.5)
        assert switched[1] == Switched("Pool", "calf", None, None)

    def test_nothing_else_changes_and_the_input_is_left_alone(self):
        original = week_doc(scale=0.5)
        before = store.dumps(original)
        doc, _ = switch_unit(original, "session", 3.25)
        assert store.dumps(original) == before
        for key in ("schema", "tonight", "pools", "exercise_sets"):
            assert doc[key] == original[key]
        assert [s["name"] for s in doc["stretch_sets"]] == ["Pool", "Short"]

    @pytest.mark.parametrize("scale", [None, 1 / 3, 0.1, 2])
    @pytest.mark.parametrize("per_week", [1, 3.25, 7])
    def test_on_the_day_every_chance_is_kept(self, scale, per_week):
        week = week_doc(scale=scale)
        session, _ = switch_unit(week, "session", per_week)
        history = StretchHistory(sessions_per_week=per_week)
        before = [chance(row, history) for row in stretches(week)]
        # The session file reads no history: the empty one.
        after = [chance(row, EMPTY) for row in stretches(session)]
        assert after == pytest.approx(before, rel=1e-12, abs=1e-15)

    def test_a_session_row_has_no_cap_and_is_never_behind(self):
        session, _ = switch_unit(week_doc(), "session", 3.25)
        hip = stretches(session)[0]
        assert (hip.frequency, hip.probability) == (None, 0.5)
        done = StretchHistory(
            sessions_per_week=3.25,
            done={"hip": tuple(dt.datetime(2026, 12, d, 18) for d in (19, 20, 21))},
            as_of=dt.datetime(2026, 12, 22, 18),
        )
        assert behind(hip, done) == 0.0
        assert chance(hip, done) == 0.5


class TestSessionToWeek:
    def session(self, per_week=3.25):
        return switch_unit(week_doc(), "session", per_week)[0]

    def test_each_chance_becomes_p_times_n_and_1_becomes_blank(self):
        doc, _ = switch_unit(self.session(), "week", 3.25)
        assert "stretch_unit" not in doc  # per week is said by leaving it out
        assert [row.get("frequency") for row in rows(doc)] == pytest.approx(
            [1.625, None, 0, 0.145884375, 32.5, None]
        )

    def test_there_and_back_with_the_same_n_gives_the_same_file_but_f_equal_n(self):
        back, _ = switch_unit(self.session(), "week", 3.25)
        expected = week_doc()
        del expected["stretch_sets"][0]["rows"][5]["frequency"]  # exact: 3.25 = N
        assert store.dumps(back) == store.dumps(expected)

    # N as people write it, and N as the log gives it: counted / span, any
    # float from 1 to 50 (4.281666... once made 4.139 come back as
    # 4.13900000000004).
    LOG_LIKE = [9 / (24.53 / 7), 4.281666666666666] + [
        random.Random(seed).uniform(1, 50) for seed in range(12)
    ]

    @pytest.mark.parametrize("per_week", [1, 2, 3, 3.25, 4.75, 7, 13.5] + LOG_LIKE)
    def test_there_and_back_gives_every_written_number_exactly(self, per_week):
        # Numbers as a person or the import writes them, with up to 12
        # significant digits: a switch must not add float noise (1.906, and
        # 0.1 at N = 4.75).
        rng = random.Random(per_week)
        written = [1.906, 0.1, 0.145884375, 0.0448875, 2, 0, 30, 300, 0.855]
        written += [
            float(f"{rng.uniform(0.001, 40):.{rng.randint(1, 12)}g}")
            for _ in range(400)
        ]
        # f = N comes back blank; a whole number is written as one (5, not 5.0)
        written = [
            int(w) if w.is_integer() else w
            for w in map(float, written)
            if w != per_week
        ]
        week = week_doc()
        week["stretch_sets"] = [
            {
                "name": "Many",
                "rows": [
                    {"name": f"r{i}", "frequency": f} for i, f in enumerate(written)
                ],
            }
        ]
        session, _ = switch_unit(week, "session", per_week)
        back, _ = switch_unit(session, "week", per_week)
        assert store.dumps(back) == store.dumps(week)
        chances = [r.get("probability") for r in rows(session)]
        again, _ = switch_unit(back, "session", per_week)
        assert [r.get("probability") for r in rows(again)] == chances

    @pytest.mark.parametrize("per_week", [1, 3.25, 4.75, 7] + LOG_LIKE)
    def test_a_written_chance_comes_back_exactly(self, per_week):
        rng = random.Random(per_week)
        written = [0.1, 0.3, 0.5, 0.25, 0.0448875, 0.9, 2, 0]
        written += [
            float(f"{rng.uniform(0.001, 0.999):.{rng.randint(1, 12)}g}")
            for _ in range(400)
        ]
        # 1 comes back blank: every session, either way.
        written = [
            int(w) if w.is_integer() else w for w in map(float, written) if w != 1
        ]
        session = switch_unit(week_doc(), "session", 2)[0]
        session["stretch_sets"] = [
            {
                "name": "Many",
                "rows": [
                    {"name": f"r{i}", "probability": p} for i, p in enumerate(written)
                ],
            }
        ]
        week, _ = switch_unit(session, "week", per_week)
        back, _ = switch_unit(week, "session", per_week)
        assert store.dumps(back) == store.dumps(session)

    def test_the_report_names_each_row_whose_1_became_blank(self):
        session = self.session()
        session["stretch_sets"][1]["rows"].append({"name": "calf", "probability": 1})
        _, switched = switch_unit(session, "week", 3.25)
        lines = report("week", 3.25, "as given", switched)
        assert lines[0] == "N = 3.25 sessions a week, as given."
        assert "chance 0.5 a session -> frequency 1.62 a week: 1 row" in lines
        assert "chance 1 a session -> no frequency (every session): 2 rows" in lines
        assert (
            "no chance written (every session) -> no frequency (every session): 1 row"
            in lines
        )
        i = lines.index(
            "A chance of 1 became no frequency: every session, with no cap. A row "
            "that had a frequency before an earlier switch has no cap now:"
        )
        assert lines[i + 1 :] == ["  'Pool': exact", "  'Short': calf"]

    def test_the_report_to_session(self):
        _, switched = switch_unit(week_doc(), "session", 3.25)
        lines = report("session", 3.25, "from the session log", switched)
        assert "frequency 1.62 a week -> chance 0.5 a session: 1 row" in lines
        assert "frequency 3.25 a week -> chance 1 a session: 1 row" in lines
        assert (
            "no frequency (every session) -> no chance written (every session): 1 row"
            in lines
        )
        assert not any("no cap" in line for line in lines)


class TestRefusals:
    def test_the_same_unit_is_refused(self):
        with pytest.raises(ConversionError, match="per week already"):
            switch_unit(week_doc(), "week", 2)

    @pytest.mark.parametrize("unit", ["month", "", None])
    def test_an_unknown_unit_is_refused(self, unit):
        with pytest.raises(ConversionError, match="the unit must be"):
            switch_unit(week_doc(), unit, 2)

    @pytest.mark.parametrize(
        "per_week",
        [0, 0.5, -1, float("nan"), float("inf"), "2", True, 50.5, 51, 10**400],
    )
    def test_n_must_be_a_number_from_1_to_50(self, per_week):
        with pytest.raises(
            ConversionError,
            match="^N, your sessions a week, must be a number from 1 to 50",
        ):
            switch_unit(week_doc(), "session", per_week)

    @pytest.mark.parametrize("per_week", [1, 50, 3.25])
    def test_n_from_1_to_50_is_taken(self, per_week):
        switch_unit(week_doc(), "session", per_week)

    @pytest.mark.parametrize("value", ["often", -1, True, float("nan")])
    def test_a_number_that_is_no_number_from_0_is_refused_by_its_row(self, value):
        doc = week_doc()
        rows(doc)[0]["frequency"] = value
        with pytest.raises(
            ConversionError, match=r"^stretch set 'Pool', row 1 \('hip'\): frequency"
        ):
            switch_unit(doc, "session", 2)

    def test_a_number_too_large_is_refused(self):
        session = switch_unit(week_doc(), "session", 2)[0]
        rows(session)[0]["probability"] = 1e308
        with pytest.raises(ConversionError, match="too large to convert"):
            switch_unit(session, "week", 3.25)

    @pytest.mark.parametrize(
        "bad, message",
        [
            ({"probability": 1}, "row 1: a row is an object with a name"),
            ("hip", "row 1: a row is an object with a name, got 'hip'"),
        ],
    )
    def test_a_malformed_row_is_refused(self, bad, message):
        doc = week_doc()
        doc["stretch_sets"][0]["rows"] = [bad]
        with pytest.raises(ConversionError, match=message):
            switch_unit(doc, "session", 2)


class TestASessionFile:
    def test_a_frequency_in_a_session_file_is_refused_with_a_hint(self):
        session = switch_unit(week_doc(), "session", 2)[0]
        rows(session)[0] = {"name": "hip", "frequency": 2}
        with pytest.raises(
            MalformedWorkbookError,
            match=r"^stretch set 'Pool', row 1: this file's stretch_unit is "
            r"'session', so a row's number is 'probability', not 'frequency'",
        ):
            store.raw_content(session)

    def test_a_probability_in_a_week_file_gets_the_hint(self):
        doc = week_doc()
        rows(doc)[0] = {"name": "hip", "probability": 0.5}
        with pytest.raises(
            MalformedWorkbookError,
            match="this file's stretch_unit is 'week', so a row's number is "
            "'frequency', not 'probability' — write 'frequency', or switch",
        ):
            store.raw_content(doc)

    def test_an_exercise_row_still_takes_no_probability(self):
        doc = week_doc()
        doc["exercise_sets"][0]["rows"][0]["probability"] = 0.5
        with pytest.raises(MalformedWorkbookError, match="unknown field 'probability'"):
            store.raw_content(doc)

    @pytest.mark.parametrize("value", ["often", -0.5])
    def test_a_bad_chance_is_refused_by_the_reader(self, value):
        session = switch_unit(week_doc(), "session", 2)[0]
        rows(session)[0]["probability"] = value
        with pytest.raises(MalformedWorkbookError, match="stretch set 'Pool'"):
            stretches(session)
