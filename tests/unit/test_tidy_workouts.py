"""The one-time tidy of a schema 4 workout file: what it changes, the
backups it keeps, and that nothing is written on any error. Every file is in
tmp_path."""

from __future__ import annotations

import datetime as dt
import json
import os

import pytest

from homegym import import_xlsx, store, tidy_workouts
from homegym.settings import Settings
from homegym.tidy_workouts import TidyError, tidy_file

from tests.conftest import build_workbook


def _document(**changes) -> dict:
    document = {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "Hips"},
        "pools": {
            "exercises": [{"name": "deadlift", "time": "6:00"}],
            "stretches": [{"name": "hip", "time": "1:20", "effort": 3}],
        },
        "exercise_sets": [
            {
                "name": "Legs",
                "rows": [
                    {"name": "deadlift", "time": "6:00"},  # = default: blanked
                    {"name": "___lunges", "time": "2:00"},  # cleaned
                    {"name": "squats", "time": "3:00", "no_stretch_after": True},
                ],
            }
        ],
        "stretch_sets": [
            {
                "name": "Hips",
                "rows": [
                    {"name": "hip", "time": "1:20", "frequency": 2},  # blanked
                    {"name": "neck", "time": "0:40"},
                ],
            }
        ],
    }
    document.update(changes)
    return document


@pytest.fixture
def workouts(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(_document()), encoding="utf-8", newline="\n")
    return path


def _stamped(path):
    return sorted(path.parent.glob("workouts.backup-*.json"))


def test_it_tidies_and_keeps_the_old_file(workouts, capsys):
    before = workouts.read_bytes()
    assert tidy_workouts.main([str(workouts)]) == 0
    out = capsys.readouterr().out
    document = json.loads(workouts.read_text(encoding="utf-8"))
    assert document["exercise_sets"][0]["rows"] == [
        {"name": "deadlift"},
        {"name": "lunges", "time": "2:00"},
        {"name": "squats", "time": "3:00", "no_stretch_after": True},
    ]
    assert document["stretch_sets"][0]["rows"] == [
        {"name": "hip", "frequency": 2},
        {"name": "neck", "time": "0:40"},
    ]
    # Everything else as it was.
    assert {
        k: v for k, v in document.items() if k not in ("exercise_sets", "stretch_sets")
    } == {
        k: v
        for k, v in _document().items()
        if k not in ("exercise_sets", "stretch_sets")
    }
    backup = workouts.with_name("workouts.json.before-tidy.bak")
    assert backup.read_bytes() == before
    assert [p.read_bytes() for p in _stamped(workouts)] == [before]
    assert f"Kept the file as it was in {backup}" in out
    assert "'Legs': deadlift (6:00)" in out
    assert "'Hips': hip (1:20)" in out
    assert "exercise set 'Legs': '___lunges' -> 'lunges'" in out
    assert out.rstrip().endswith(f"Wrote {workouts}")


def test_a_tidy_file_is_left_alone(workouts, capsys):
    assert tidy_workouts.main([str(workouts)]) == 0
    tidied = workouts.read_bytes()
    capsys.readouterr()
    assert tidy_workouts.main([str(workouts)]) == 0
    assert (
        capsys.readouterr().out
        == f"Nothing to tidy in {workouts}: nothing is written.\n"
    )
    assert workouts.read_bytes() == tidied
    assert len(_stamped(workouts)) == 1


def test_it_refuses_when_its_backup_is_there_already(workouts):
    backup = workouts.with_name("workouts.json.before-tidy.bak")
    backup.write_bytes(b"an earlier tidy")
    before = workouts.read_bytes()
    with pytest.raises(TidyError, match="tidied from here before"):
        tidy_file(workouts)
    assert workouts.read_bytes() == before
    assert backup.read_bytes() == b"an earlier tidy"
    assert _stamped(workouts) == []


def test_a_file_changed_meanwhile_is_not_written_and_its_backups_go(
    workouts, monkeypatch
):
    real = store.write_atomically

    def someone_saves_first(path, text, expected=None):
        path.write_text(store.dumps(_document()) + " ", encoding="utf-8")
        return real(path, text, expected=expected)

    monkeypatch.setattr(store, "write_atomically", someone_saves_first)
    with pytest.raises(TidyError, match="changed while it was tidied"):
        tidy_file(workouts)
    assert not workouts.with_name("workouts.json.before-tidy.bak").exists()
    assert _stamped(workouts) == []


def test_a_replace_that_fails_takes_its_backups_back(workouts, monkeypatch):
    before = workouts.read_bytes()
    real_replace = os.replace

    def locked(src, dst, *args, **kwargs):
        if str(dst) == str(workouts):
            raise PermissionError(13, "the file is open in another program")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(TidyError, match="cannot be replaced"):
        tidy_file(workouts)
    assert workouts.read_bytes() == before
    assert not workouts.with_name("workouts.json.before-tidy.bak").exists()
    assert _stamped(workouts) == []
    assert sorted(p.name for p in workouts.parent.iterdir()) == ["workouts.json"]


@pytest.mark.parametrize(
    "text, message",
    [
        ('{"schema": 3}', "only a schema 4 file"),
        ("{nope", None),
        ("", None),
    ],
)
def test_what_is_no_schema_4_file_is_refused(tmp_path, text, message):
    path = tmp_path / "workouts.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises((TidyError, import_xlsx.MalformedWorkbookError)) as caught:
        tidy_file(path)
    if message:
        assert message in str(caught.value)
    assert path.read_text(encoding="utf-8") == text
    assert sorted(p.name for p in tmp_path.iterdir()) == ["workouts.json"]


@pytest.mark.parametrize("where", ["scale", "frequency"])
def test_a_number_too_large_to_be_finite_is_refused(tmp_path, where):
    text = store.dumps(_document())
    if where == "scale":
        text = text.replace(
            '"stretch_set": "Hips"', '"stretch_set": "Hips", "stretch_scale": 1e999'
        )
    else:
        text = text.replace('"frequency": 2', '"frequency": 1e999')
    path = tmp_path / "workouts.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises((TidyError, import_xlsx.MalformedWorkbookError)):
        tidy_file(path)
    assert path.read_text(encoding="utf-8") == text
    assert sorted(p.name for p in tmp_path.iterdir()) == ["workouts.json"]


def test_a_clash_that_would_change_a_row_writes_nothing(tmp_path):
    # '___deadlift' has no time: cleaned, it would read the pool's 6:00.
    document = _document()
    document["exercise_sets"][0]["rows"].append({"name": "___deadlift"})
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(TidyError, match="time 5:00 -> 6:00"):
        tidy_file(path)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["workouts.json"]


def test_a_clash_that_changes_nothing_is_tidied_with_a_note(tmp_path, capsys):
    document = _document()
    document["exercise_sets"][0]["rows"].append({"name": "___deadlift", "time": "4:00"})
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document), encoding="utf-8")
    assert tidy_workouts.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert (
        "! exercise set 'Legs': '___deadlift' -> 'deadlift': same name as row 1 in "
        "exercise set 'Legs'; now shares its spoken name" in out
    )
    assert "its values stay as they were" in out
    rows = json.loads(path.read_text(encoding="utf-8"))["exercise_sets"][0]["rows"]
    assert rows[-1] == {"name": "deadlift", "time": "4:00"}


def test_the_file_defaults_to_workouts_path(workouts, monkeypatch, capsys):
    monkeypatch.setattr(
        tidy_workouts, "load_settings", lambda: Settings(workouts_path=workouts)
    )
    assert tidy_workouts.main([]) == 0
    assert capsys.readouterr().out.rstrip().endswith(f"Wrote {workouts}")


def test_no_file_and_no_workouts_path_tidies_the_default(capsys):
    # The default workouts.json (for every test a missing one in a temporary
    # folder, tests/conftest.py): tidy names it, and makes nothing.
    from homegym import first_run

    assert tidy_workouts.main([]) == 2
    assert str(first_run.default_workouts()) in capsys.readouterr().err
    assert not first_run.default_workouts().exists()


def test_a_tidied_old_import_equals_a_fresh_import(tmp_path, monkeypatch):
    # A workbook with a ___ name, an exercise time and a stretch time equal
    # to their defaults: imported the old way (no cleaning, stretch times
    # kept), then tidied, it is byte for byte a fresh import.
    book = build_workbook(
        tmp_path / "book.xlsx",
        exercises=(
            "Monday",
            [
                (
                    "Monday",
                    ["Name", "Time"],
                    [
                        ("prepare", None),
                        ("deadlift", dt.time(0, 6, 0)),
                        ("___ lunges", dt.time(0, 2, 0)),
                    ],
                )
            ],
        ),
    )
    fresh = store.dumps(import_xlsx.import_workbook(book, per_week=3.25).document)

    with monkeypatch.context() as old:
        old.setattr(
            import_xlsx, "clean_names", lambda document, settings=None: (document, [])
        )

        def exercise_times_only(document):
            document = dict(document)
            document["exercise_sets"], blanked = import_xlsx.blank_default_times(
                document["exercise_sets"], document["pools"]["exercises"]
            )
            return document, blanked, []

        old.setattr(import_xlsx, "blank_all_default_times", exercise_times_only)
        dated = store.dumps(import_xlsx.import_workbook(book, per_week=3.25).document)
    assert "___ lunges" in dated and dated != fresh

    path = tmp_path / "workouts.json"
    path.write_text(dated, encoding="utf-8", newline="\n")
    result = tidy_file(path)
    assert result.changed
    assert path.read_text(encoding="utf-8") == fresh


def test_a_stop_after_the_replace_keeps_both_backups(workouts, monkeypatch, capsys):
    # Ctrl+C right after os.replace: the file is tidied, and the backups
    # are the only copy of what it was.
    before = workouts.read_bytes()
    real = store.write_atomically

    def stopped_after(path, text, expected=None):
        real(path, text, expected=expected)
        raise KeyboardInterrupt

    monkeypatch.setattr(store, "write_atomically", stopped_after)
    with pytest.raises(KeyboardInterrupt):
        tidy_file(workouts)
    backup = workouts.with_name("workouts.json.before-tidy.bak")
    assert backup.read_bytes() == before
    assert [p.read_bytes() for p in _stamped(workouts)] == [before]
    assert workouts.read_bytes() != before
    error = capsys.readouterr().err
    assert f"may be tidied already, so the file as it was is kept in {backup}" in error


def test_a_stop_before_the_replace_takes_the_backups_back(workouts, monkeypatch):
    before = workouts.read_bytes()

    def stopped_before(path, text, expected=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(store, "write_atomically", stopped_before)
    with pytest.raises(KeyboardInterrupt):
        tidy_file(workouts)
    assert workouts.read_bytes() == before
    assert sorted(p.name for p in workouts.parent.iterdir()) == ["workouts.json"]


def test_a_backup_that_cannot_be_removed_is_named(workouts, monkeypatch):
    backup = workouts.with_name("workouts.json.before-tidy.bak")
    real_unlink = type(backup).unlink

    def refuse(self, missing_ok=False):
        if self == backup:
            raise PermissionError(13, "in use")
        return real_unlink(self, missing_ok=missing_ok)

    def fails(path, text, expected=None):
        raise PermissionError(13, "the file is open in another program")

    monkeypatch.setattr(store, "write_atomically", fails)
    monkeypatch.setattr(type(backup), "unlink", refuse)
    with pytest.raises(TidyError) as caught:
        tidy_file(workouts)
    assert (
        f"Also: the backup {backup} could not be removed (in use); it holds the "
        f"file as it was" in str(caught.value)
    )


def test_an_error_after_the_replace_says_one_true_thing(workouts, monkeypatch):
    before = workouts.read_bytes()
    real = store.write_atomically

    def fails_after(path, text, expected=None):
        real(path, text, expected=expected)
        raise PermissionError(13, "the disk went away")

    monkeypatch.setattr(store, "write_atomically", fails_after)
    with pytest.raises(TidyError) as caught:
        tidy_file(workouts)
    message = str(caught.value)
    backup = workouts.with_name("workouts.json.before-tidy.bak")
    assert message.startswith(f"the tidy of {workouts} stopped — the disk went away.")
    assert (
        f"may be tidied already, so the file as it was is kept in {backup}" in message
    )
    assert "nothing is written" not in message
    assert backup.read_bytes() == before
