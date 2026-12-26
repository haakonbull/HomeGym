"""first_run.ensure_workout_file: the example becomes the user's workout file
on the first start, at the default path only, and never over a file. Every
path here is in tmp_path: the project's own workouts.json is never named."""

import os
from pathlib import Path

import pytest

from homegym import first_run, store
from homegym.first_run import WorkoutFileMissing, ensure_workout_file
from homegym.settings import Settings
from homegym.store import read_workouts

EXAMPLE = Path(first_run.__file__).resolve().parents[2] / "examples"


@pytest.fixture
def root(tmp_path):
    """A project root of its own: the example under examples/, no
    workouts.json and no settings file."""
    (tmp_path / "examples").mkdir()
    example = tmp_path / "examples" / "example_workouts.json"
    example.write_bytes((EXAMPLE / "example_workouts.json").read_bytes())
    return tmp_path


def make(root, path=None, **kwargs):
    default = root / "workouts.json"
    settings = Settings(
        workouts_path=default if path is None else path,
        session_log_path=root / "log.sqlite3",
    )
    return ensure_workout_file(
        settings,
        default=default,
        example=root / "examples" / "example_workouts.json",
        **kwargs,
    )


def leftovers(folder):
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


def test_the_first_start_copies_the_example(root):
    line = make(root)
    made = root / "workouts.json"
    assert line == (
        f"Made your workout file {made} from the example; it is yours to "
        f"change with Edit workouts."
    )
    example = root / "examples" / "example_workouts.json"
    assert store.loads(made.read_text("utf-8")) == store.loads(
        example.read_text("utf-8")
    )
    # A workout file the session reads as it is, and the example is left.
    read_workouts(made)
    assert example.read_bytes() == (EXAMPLE / "example_workouts.json").read_bytes()
    assert leftovers(root) == []


def test_the_second_start_changes_nothing(root):
    make(root)
    made = root / "workouts.json"
    made.write_text(made.read_text("utf-8").replace("Legs", "My legs"), "utf-8")
    before = made.read_bytes()
    assert make(root) is None
    assert made.read_bytes() == before


def test_a_file_there_is_never_written_over(root):
    made = root / "workouts.json"
    made.write_bytes(b"my own, not even valid")
    assert make(root) is None
    assert made.read_bytes() == b"my own, not even valid"


def test_a_file_made_by_another_start_meanwhile_stands(root, monkeypatch):
    # Another start puts its file on the path between the check and the copy.
    made = root / "workouts.json"
    real_rename, real_link = os.rename, os.link

    def first_theirs(source, target, *args, **kwargs):
        if Path(target) == made and not made.exists():
            made.write_bytes(b"theirs")
        place = real_rename if os.name == "nt" else real_link
        return place(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "rename" if os.name == "nt" else "link", first_theirs)
    assert make(root) is None
    assert made.read_bytes() == b"theirs"
    assert leftovers(root) == []


def test_a_missing_file_named_elsewhere_is_an_error(root):
    elsewhere = root / "Dropbox" / "workouts.json"
    (root / "Dropbox").mkdir()
    with pytest.raises(WorkoutFileMissing) as raised:
        make(root, path=elsewhere)
    assert str(raised.value).startswith(
        f"workout file not found: {elsewhere} — WORKOUTS_PATH names it, so no "
        f"example is copied there"
    )
    # FileNotFoundError, so the session's startup reports it as before.
    assert isinstance(raised.value, FileNotFoundError)
    assert list((root / "Dropbox").iterdir()) == []
    assert not (root / "workouts.json").exists()


def test_a_file_named_elsewhere_that_is_there_is_left_alone(root):
    elsewhere = root / "mine.json"
    elsewhere.write_bytes(b"mine")
    assert make(root, path=elsewhere) is None
    assert elsewhere.read_bytes() == b"mine"
    assert not (root / "workouts.json").exists()


def test_the_default_path_written_out_is_the_default(root):
    # WORKOUTS_PATH=workouts.json names the same file the default does.
    assert make(root, path=root / "." / "workouts.json") is not None
    assert (root / "workouts.json").exists()


def test_no_workout_file_read_makes_nothing(root):
    settings = Settings(workouts_path=None, session_log_path=root / "log.sqlite3")
    assert (
        ensure_workout_file(
            settings,
            default=root / "workouts.json",
            example=root / "examples" / "example_workouts.json",
        )
        is None
    )
    assert not (root / "workouts.json").exists()


def test_a_missing_example_is_named_and_nothing_is_made(root):
    (root / "examples" / "example_workouts.json").unlink()
    with pytest.raises(FileNotFoundError, match="the example workout file is missing"):
        make(root)
    assert not (root / "workouts.json").exists()
    assert leftovers(root) == []


def test_a_failed_write_leaves_no_file(root, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        make(root)
    assert not (root / "workouts.json").exists()
    assert leftovers(root) == []


def test_the_first_start_makes_the_folder(root):
    made = root / "user" / "workouts.json"
    settings = Settings(workouts_path=made)
    example = root / "examples" / "example_workouts.json"
    assert ensure_workout_file(settings, default=made, example=example) is not None
    assert store.loads(made.read_text("utf-8")) == store.loads(
        example.read_text("utf-8")
    )
    assert [p.name for p in made.parent.iterdir()] == ["workouts.json"]


def test_the_defaults_are_the_user_folder_the_root_and_the_example():
    root = Path(first_run.__file__).resolve().parents[2]
    assert first_run.PROJECT_WORKOUTS == root / "user" / "workouts.json"
    assert first_run.ROOT_WORKOUTS == root / "workouts.json"
    assert first_run.EXAMPLE == root / "examples" / "example_workouts.json"
    assert first_run.EXAMPLE.is_file()


def test_no_test_gets_the_project_workout_file_as_the_default():
    # tests/conftest.py: both places are in a temporary folder.
    assert first_run.DEFAULT_WORKOUTS != first_run.PROJECT_WORKOUTS
    assert first_run.OLD_WORKOUTS != first_run.ROOT_WORKOUTS
    assert first_run.default_workouts() == first_run.DEFAULT_WORKOUTS
    assert not first_run.default_workouts().exists()
