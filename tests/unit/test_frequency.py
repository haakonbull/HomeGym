"""Probability becomes frequency (workout file schema 4): f = p x N."""

import math

import pytest

from homegym import store
from homegym.content import selected_stretch_block
from homegym.frequency import (
    convert_stretch_sets,
    report,
    short,
    to_frequency,
)
from homegym.merge import chance
from homegym.stretch_history import StretchHistory


@pytest.mark.parametrize(
    "p, per_week, f",
    [
        (0.5, 3.25, 1.625),
        (0.0448875, 3.25, 0.0448875 * 3.25),
        (0, 3.25, 0),
        (1, 3.25, None),
        (1.0, 3.25, None),
        (10, 3.25, 32.5),
        (0.5, 2, 1),  # whole numbers are written as ints
        ("often", 3.25, "often"),  # left for the reader to refuse
        (-1, 3.25, -1),
    ],
)
def test_to_frequency(p, per_week, f):
    result = to_frequency(p, per_week)
    assert result == f
    if isinstance(f, int) and not isinstance(f, bool):
        assert type(result) is int


@pytest.mark.parametrize(
    "number, text",
    [
        (0.145884375, "0.146"),
        (32.5, "32.5"),
        (325.0, "325"),
        (1.625, "1.62"),
        (0.0123, "0.0123"),
        (0, "0"),
        (3.0, "3"),
    ],
)
def test_short(number, text):
    assert short(number) == text


def test_rows_keep_their_order_and_fields():
    sets, converted = convert_stretch_sets(
        [
            {
                "name": "S",
                "rows": [
                    {"name": "a", "time": "0:30", "probability": 0.5, "effort": 3},
                    {"name": "b"},
                ],
            }
        ],
        2,
    )
    assert sets == [
        {
            "name": "S",
            "rows": [
                {"name": "a", "time": "0:30", "frequency": 1, "effort": 3},
                {"name": "b"},
            ],
        }
    ]
    assert [(c.row, c.probability, c.frequency) for c in converted] == [
        ("a", 0.5, 1),
        ("b", None, None),
    ]
    assert report(2, "as given", converted) == [
        "N = 2 sessions a week, as given.",
        "probability 0.5 -> frequency 1 a week: 1 row",
        "no probability -> no frequency (every session): 1 row",
    ]


@pytest.mark.parametrize("scale", [1, 1 / 3, 0.1, 2])
@pytest.mark.parametrize("p", [0, 0.0448875, 0.5, 1, 1.14, 10, 100, None])
def test_on_the_conversion_day_every_chance_is_kept(p, scale):
    per_week = 3.25
    row = {"name": "s", "time": "0:30"}
    if p is not None:
        row["probability"] = p
    sets, _ = convert_stretch_sets([{"name": "S", "rows": [row]}], per_week)
    document = {
        "schema": 4,
        "tonight": {"exercise_set": "E", "stretch_set": "S", "stretch_scale": scale},
        "exercise_sets": [{"name": "E", "rows": [{"name": "x", "time": "1:00"}]}],
        "stretch_sets": sets,
    }
    (stretch,) = selected_stretch_block(
        store.build_content(store.raw_content(document))
    ).stretches
    old = min(1.0, (1.0 if p is None else p) * scale)
    assert chance(stretch, StretchHistory(sessions_per_week=per_week)) == (
        pytest.approx(old, rel=1e-12, abs=1e-15)
    )


def test_a_frequency_row_carries_tonights_scale_and_an_expression_row_reads_one():
    document = {
        "schema": 4,
        "tonight": {"exercise_set": "E", "stretch_set": "S", "stretch_scale": 0.5},
        "exercise_sets": [{"name": "E", "rows": [{"name": "x", "time": "1:00"}]}],
        "stretch_sets": [
            {
                "name": "S",
                "rows": [
                    {"name": "a", "time": "0:30", "frequency": 2},
                    {"name": "b // c", "time": "0:30", "frequency": 0.5},
                    {"name": "d", "time": "0:30"},
                ],
            }
        ],
    }
    a, bc, d = selected_stretch_block(
        store.build_content(store.raw_content(document))
    ).stretches
    assert (a.frequency, a.frequency_scale, a.probability) == (2.0, 0.5, None)
    assert (bc.frequency, bc.probability) == (0.5, None)
    assert (d.frequency, d.probability) == (None, 0.5)  # every session, scaled


def test_a_frequency_too_large_is_refused_by_its_place():
    from homegym.content import MalformedWorkbookError

    with pytest.raises(MalformedWorkbookError, match=r"row 2 \('b'\).*too large"):
        convert_stretch_sets(
            [
                {
                    "name": "S",
                    "rows": [{"name": "a"}, {"name": "b", "probability": 1e308}],
                }
            ],
            3.25,
        )


def test_dumps_never_writes_a_number_it_could_not_read_back():
    with pytest.raises(ValueError):
        store.dumps(
            {"schema": 4, "stretch_sets": [{"rows": [{"frequency": math.inf}]}]}
        )
