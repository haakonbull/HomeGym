"""The content module builds what the program runs on from a raw model alone,
with no file format behind it."""

import datetime as dt
import re
from pathlib import Path

import pytest

from homegym.content import (
    MalformedWorkbookError,
    RawBlock,
    RawCell,
    RawContent,
    RawLookup,
    RawRow,
    build_content,
    selected_stretch_block,
    selected_workout,
)

SECOND = dt.timedelta(seconds=1)
SRC = Path(__file__).resolve().parents[2] / "src" / "homegym"


def row(name, number, **fields):
    return RawRow(
        name=name,
        row=number,
        name_where=f"here, row {number}",
        time_where=f"time here, row {number}",
        fields={
            field_name.replace("_", " "): RawCell(value, f"{field_name}, row {number}")
            for field_name, value in fields.items()
        },
    )


def block(heading, *rows):
    return RawBlock(
        heading=heading,
        place=f"block {heading!r}",
        rows_place=f"rows of {heading!r}",
        empty_place=f"empty {heading!r}",
        rows=rows,
    )


def lookup(*rows, source="defaults"):
    return RawLookup(
        place="defaults", source=source, rejects_expressions=True, rows=rows
    )


def raw(**overrides):
    values = dict(
        workouts=(block("Monday", row("squat", 3, time=90 * SECOND), row("rest", 4)),),
        exercise_defaults=(lookup(row("rest", 3, time=30 * SECOND)),),
        stretch_defaults=lookup(
            row("hip", 3, time=40 * SECOND, effort=3),
            row("calf left", 4, time=20 * SECOND),
            row("calf right", 5, time=25 * SECOND),
        ),
        stretch_blocks=(
            block("Pool", row("hip", 3), row("calf [left && right]", 4)),
            block("Other"),
        ),
        workout_pointer="monday",
        stretch_pointer="pool",
        workout_pointer_where="tonight, workout",
        stretch_pointer_where="tonight, stretches",
        stretch_defaults_place="the stretch defaults",
    )
    values.update(overrides)
    return RawContent(**values)


def test_builds_workouts_defaults_and_the_selected_pool():
    content = build_content(raw())

    workout = selected_workout(content)
    assert [(e.name, e.interval) for e in workout.exercises] == [
        ("squat", 90 * SECOND),
        ("rest", None),
    ]
    assert content.default_values["rest"].interval == 30 * SECOND
    pool = selected_stretch_block(content)
    hip, calf = pool.stretches
    assert (hip.time, hip.effort, hip.probability) == (40 * SECOND, 3, 1.0)
    assert calf.time == 45 * SECOND
    assert [p.name for p in calf.options[0].parts] == ["calf left", "calf right"]


def test_errors_name_the_place_the_reader_gave():
    bad = raw(
        stretch_blocks=(block("Pool", row("hip", 3, probability="often")),),
    )
    with pytest.raises(MalformedWorkbookError, match=r"^probability, row 3: "):
        build_content(bad)


def test_a_name_in_two_lookups_is_an_error():
    twice = raw(
        exercise_defaults=(
            lookup(row("rest", 3, time=30 * SECOND), source="first"),
            lookup(row("Rest ", 7, time=20 * SECOND), source="second"),
        )
    )
    with pytest.raises(MalformedWorkbookError, match=r"^second: 'Rest ' also"):
        build_content(twice)


def test_only_the_workbook_reader_imports_openpyxl():
    importers = sorted(
        path.name
        for path in SRC.glob("*.py")
        if re.search(r"^\s*(import|from)\s+openpyxl", path.read_text("utf-8"), re.M)
    )
    assert importers == ["workbook.py"]


def test_a_pointer_miss_names_the_place_the_reader_gave():
    content = build_content(raw(workout_pointer="sunday"))
    with pytest.raises(
        MalformedWorkbookError, match=r"^tonight, workout: there is no exercise set"
    ):
        selected_workout(content)


def test_a_missing_stretch_time_points_to_the_readers_defaults():
    no_time = raw(stretch_defaults=None)
    with pytest.raises(
        MalformedWorkbookError,
        match=r"^time here, row 3: .* add it here or in the stretch defaults$",
    ):
        build_content(no_time)


def test_a_pools_scale_applies_before_the_clamp():
    scaled = RawBlock(
        heading="Pool",
        place="block 'Pool'",
        rows_place="rows of 'Pool'",
        empty_place="empty 'Pool'",
        rows=(
            row("always", 3, time=SECOND, probability=3),
            row("often", 4, time=SECOND, probability=0.6),
            row("hip", 5),
            row("plain", 6, time=SECOND),
        ),
        probability_scale=1 / 3,
    )
    defaults = lookup(row("hip", 3, time=SECOND, probability=0.9))
    content = build_content(raw(stretch_blocks=(scaled,), stretch_defaults=defaults))

    probabilities = [s.probability for s in content.stretch_blocks[0].stretches]
    assert probabilities == pytest.approx([1.0, 0.2, 0.3, 1 / 3])
