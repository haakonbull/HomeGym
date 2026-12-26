"""The example workout file stands on its own: it reads clean, a load and a
write give the same bytes, every exercise set with every stretch set (and
none), with and without a stretch scale, plans for seeds 1-10, and it shows
each form of schema 4 the editor has to show.

The example workbook, ``examples/example_workouts.xlsx``, holds the same
workouts. That, and the workbook's own import, is checked in
``test_example_workbook.py``.

The editor's tests read ``tests/data/editor_workouts.json`` instead, so the
example can change without them. That file must show the same forms.
"""

import dataclasses
import json
import random

import pytest

from homegym import main as main_module
from homegym import store
from homegym.content import selected_stretch_block, selected_workout
from homegym.merge import merge
from homegym.resolve import resolve_workout
from homegym.settings import PROJECT_ROOT, Settings

EXAMPLE_FILE = PROJECT_ROOT / "examples" / "example_workouts.json"
EDITOR_FILE = PROJECT_ROOT / "tests" / "data" / "editor_workouts.json"
DOCUMENT = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
EDITOR_DOCUMENT = json.loads(EDITOR_FILE.read_text(encoding="utf-8"))
EXERCISE_SETS = [s["name"] for s in DOCUMENT["exercise_sets"]]
STRETCH_SETS = [s["name"] for s in DOCUMENT["stretch_sets"]] + ["none"]


@pytest.fixture(autouse=True)
def no_error_box(monkeypatch):
    """A startup error fails the test at once: under pytest the console can
    read as hidden, and a real message box would wait for an OK nobody
    clicks."""

    def fail(message):
        raise AssertionError(f"startup error: {message}")

    monkeypatch.setattr(main_module, "_show_error_box", fail)


def test_reads_clean():
    content = store.read_workouts(EXAMPLE_FILE)
    assert [w.heading for w in content.workouts] == EXERCISE_SETS


def test_a_load_and_a_write_give_the_same_bytes():
    text = EXAMPLE_FILE.read_text(encoding="utf-8")
    assert store.dumps(store.loads(text)) == text


@pytest.mark.parametrize("scale", [None, 1 / 3])
@pytest.mark.parametrize("pool", STRETCH_SETS)
@pytest.mark.parametrize("workout", EXERCISE_SETS)
def test_every_set_with_and_without_a_scale_plans_for_seeds_1_to_10(
    monkeypatch, capsys, tmp_path, workout, pool, scale
):
    document = json.loads(json.dumps(DOCUMENT))
    document["tonight"] = {"exercise_set": workout, "stretch_set": pool}
    if scale is not None:
        document["tonight"]["stretch_scale"] = scale
    source = tmp_path / "workouts.json"
    source.write_text(store.dumps(document), encoding="utf-8")
    settings = Settings(workouts_path=source, session_log_path=tmp_path / "log")
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    for seed in range(1, 11):
        assert main_module.main(["--plan-only", "--seed", str(seed)]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert f"Workout:  {workout}" in lines
        shown = "none (silent rest)" if pool == "none" else pool
        assert f"Stretches: {shown}" in lines


def test_each_set_lasts_15_to_20_minutes(monkeypatch, capsys, tmp_path):
    for workout in EXERCISE_SETS:
        document = json.loads(json.dumps(DOCUMENT))
        document["tonight"]["exercise_set"] = workout
        source = tmp_path / "workouts.json"
        source.write_text(store.dumps(document), encoding="utf-8")
        settings = Settings(workouts_path=source, session_log_path=tmp_path / "log")
        monkeypatch.setattr(main_module, "load_settings", lambda: settings)
        assert main_module.main(["--plan-only", "--seed", "1"]) == 0
        out = capsys.readouterr().out.splitlines()
        (length,) = [line for line in out if line.startswith("Length:")]
        minutes, seconds = map(int, length.split()[1].split(":"))
        assert 15 * 60 <= minutes * 60 + seconds <= 20 * 60, (workout, length)


def test_each_set_starts_with_getting_ready_and_no_stretches():
    # Its whole time is its own, so it is the same in a set of the user's own.
    name = "Change into training clothes and put on training music"
    (default,) = [d for d in DOCUMENT["pools"]["exercises"] if d["name"] == name]
    assert default["time"] == default["exercise_time"] == "4:00"
    for exercise_set in DOCUMENT["exercise_sets"]:
        assert exercise_set["rows"][0] == {"name": name, "no_stretch_after": True}


def test_no_name_says_a_number_of_times():
    # The voice keeps the time, so there is nothing to count.
    names = [d["name"] for pool in DOCUMENT["pools"].values() for d in pool]
    for one_set in DOCUMENT["exercise_sets"] + DOCUMENT["stretch_sets"]:
        names += [row["name"] for row in one_set["rows"]]
    assert [name for name in names if any(c.isdigit() for c in name)] == []


def test_the_voice_says_when_20_seconds_of_work_are_over():
    # It speaks only when a row starts, so such a row takes all its time and
    # the row after it says stop; after the last one it says finished.
    pool = {d["name"]: d for d in DOCUMENT["pools"]["exercises"]}
    for exercise_set in DOCUMENT["exercise_sets"]:
        names = [row["name"] for row in exercise_set["rows"]]
        for name in names:
            if name != "Pause":
                assert pool[name]["time"] == pool[name]["exercise_time"], name
        assert names[-1] != "Pause"
        assert exercise_set["rows"][-1]["no_stretch_after"] is True


@pytest.mark.parametrize("workout", EXERCISE_SETS)
def test_most_pauses_get_a_stretch_in_a_first_session(workout):
    content = dataclasses.replace(
        store.read_workouts(EXAMPLE_FILE), workout_pointer=workout
    )
    chosen = selected_workout(content, random.Random(1))
    resolved = resolve_workout(chosen, content.default_values, Settings())
    pool = selected_stretch_block(content)
    for seed in range(1, 11):
        plan = merge(resolved, pool, Settings(), random.Random(seed))
        # The short pause in the warm-up has no room for one.
        pauses = [e for e in plan.exercises if e.name == "Pause"][1:]
        assert len(pauses) == 8
        assert sum(bool(e.stretches) for e in pauses) >= 7
        # The knees and the shoulders are the warm-up: they come first.
        assert {s.row for s in pauses[0].stretches} == {
            "Rotate knees [clockwise && anti-clockwise]",
            "Rotate [left && right] shoulder",
        }
        # Left and right come in the same pause.
        for pause in pauses:
            rows = [s.row for s in pause.stretches if "&&" in s.row]
            assert all(rows.count(row) == 2 for row in rows)


def test_the_editor_tests_file_has_sets_of_clearly_different_lengths():
    sizes = [len(s["rows"]) for s in EDITOR_DOCUMENT["exercise_sets"]]
    assert max(sizes) >= 2 * min(sizes)


@pytest.mark.parametrize(
    "document", [DOCUMENT, EDITOR_DOCUMENT], ids=["example", "editor tests"]
)
def test_shows_each_form_the_editor_has_to_show(document):
    rows = [row for s in document["exercise_sets"] for row in s["rows"]]
    stretch_rows = [row for s in document["stretch_sets"] for row in s["rows"]]
    defaults = document["pools"]
    exercise_defaults = {d["name"].strip().lower() for d in defaults["exercises"]}
    stretch_defaults = {
        d["name"].strip().lower(): d for d in defaults["stretches"] if "time" in d
    }

    # Several exercise sets, and rows that take their time from the exercise
    # pool, and rows with a time of their own.
    assert len(document["exercise_sets"]) >= 3
    assert any("time" in row for row in rows)
    assert any(
        "time" not in row and row["name"].strip().lower() in exercise_defaults
        for row in rows
    )
    assert any("exercise_time" in d for d in defaults["exercises"])
    # A stretch that takes its time from the stretch pool.
    assert any(
        "time" not in row and row["name"].strip().lower() in stretch_defaults
        for row in stretch_rows
    )
    # A row ticked for no stretches after it.
    assert any(row.get("no_stretch_after") is True for row in rows)
    # More than one stretch set to pick from.
    assert len(document["stretch_sets"]) >= 2
    # Variants: alternatives (one is drawn) and a pair.
    assert any("//" in row["name"] for row in stretch_rows)
    assert any("&&" in row["name"] for row in stretch_rows)
    # Frequency and effort written on rows, a frequency above the sessions a
    # week (every session until the cap) among them.
    assert any("frequency" in row for row in stretch_rows)
    assert any(row.get("frequency", 0) > 3 for row in stretch_rows)
    assert any("effort" in row for row in stretch_rows)
