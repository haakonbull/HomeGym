"""The guard in tests/user_files_guard.py, which every test runs under.

Shown on files in tmp_path: the same write goes through without the guard
and is refused with it. And under the conftest guard, the project's own
workout file is refused before anything is touched.
"""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

from homegym import edit, import_xlsx, main, settings, store
from homegym.settings import PROJECT_ROOT
from tests.user_files_guard import UserFiles, UserFileTouched, guard_user_files


@pytest.fixture
def home(tmp_path):
    """A stand-in project: a workout file, a backup and a settings file
    that names the workout file."""
    folder = tmp_path / "project"
    folder.mkdir()
    workouts = folder / "workouts.json"
    workouts.write_text("{}", encoding="utf-8")
    (folder / "workouts.backup-20261222-130000.json").write_text("{}", "utf-8")
    env = folder / "settings-file"
    env.write_text(f"WORKOUTS_PATH={workouts}\n", encoding="utf-8")
    return folder, workouts, env


def _touch_everything(folder: Path, workouts: Path) -> list[str]:
    """Every way a test could change the user's files; what got through."""
    done = []
    attempts = {
        "write_text": lambda: workouts.write_text("x", encoding="utf-8"),
        "open a": lambda: open(workouts, "a").close(),
        "write_atomically": lambda: store.write_atomically(workouts, "{}"),
        "replace": lambda: os.replace(folder / "other.json", workouts),
        "rename backup": lambda: os.rename(
            folder / "workouts.backup-20261222-130000.json", folder / "moved.json"
        ),
        "new schema3 backup": lambda: open(
            folder / "workouts.json.schema3.bak", "xb"
        ).close(),
        "new tidy backup": lambda: open(
            folder / "workouts.json.before-tidy.bak", "xb"
        ).close(),
        "unlink": lambda: workouts.unlink(),
        "shutil.copy2": lambda: shutil.copy2(folder / "other.json", workouts),
        "shutil.copyfile": lambda: shutil.copyfile(folder / "other.json", workouts),
        "shutil.move": lambda: shutil.move(folder / "other.json", workouts),
        "io.FileIO w": lambda: io.FileIO(workouts, "w").close(),
        "os.truncate": lambda: os.truncate(workouts, 0),
        "touch a backup": lambda: (
            folder / "workouts.backup-20990101-000000.json"
        ).touch(),
        "touch the file": lambda: workouts.touch(),
        "os.link": lambda: os.link(
            folder / "other.json", folder / "workouts.json.before-tidy.bak"
        ),
        "mkstemp": lambda: os.close(
            tempfile.mkstemp(dir=folder, prefix="workouts.json.", suffix=".tmp")[0]
        ),
        "os.open write": lambda: os.close(os.open(workouts, os.O_WRONLY)),
        "sqlite3": lambda: sqlite3.connect(workouts).close(),
    }
    for what, attempt in attempts.items():
        made = folder / "workouts.json.before-tidy.bak"
        if made.exists():  # only without the guard
            made.unlink()
        (folder / "other.json").write_text("{}", encoding="utf-8")
        if not (folder / "workouts.backup-20261222-130000.json").exists():
            (folder / "moved.json").rename(
                folder / "workouts.backup-20261222-130000.json"
            )
        if not workouts.exists():
            workouts.write_text("{}", encoding="utf-8")
        try:
            attempt()
        except UserFileTouched:
            continue
        done.append(what)
    return done


ALL = [
    "write_text",
    "open a",
    "write_atomically",
    "replace",
    "rename backup",
    "new schema3 backup",
    "new tidy backup",
    "unlink",
    "shutil.copy2",
    "shutil.copyfile",
    "shutil.move",
    "io.FileIO w",
    "os.truncate",
    "touch a backup",
    "touch the file",
    "os.link",
    "mkstemp",
    "os.open write",
    "sqlite3",
]


def test_without_the_guard_every_write_goes_through(home, monkeypatch):
    # The conftest guard covers only the project's files, not this folder.
    folder, workouts, env = home
    assert _touch_everything(folder, workouts) == ALL
    assert settings.load_settings(env).workouts_path == workouts


def test_with_the_guard_every_write_is_refused(home, monkeypatch, tmp_path):
    folder, workouts, env = home
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    guard_user_files(monkeypatch, [workouts], tmp_path / "none")
    assert _touch_everything(folder, workouts) == []
    # Only the helper's own scratch file changed, nothing guarded did.
    after = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert {k: v for k, v in after.items() if k != "other.json"} == {
        k: v for k, v in before.items() if k != "other.json"
    }
    # A file beside it that is not the user's is written as usual.
    (folder / "notes.json").write_text("ok", encoding="utf-8")


def test_with_the_guard_no_module_reads_the_settings_file(home, monkeypatch, tmp_path):
    folder, workouts, env = home
    # Without the guard a settings file that names the workout file is read:
    # the guard points every load_settings at one that does not exist.
    monkeypatch.setattr(settings, "PROJECT_ROOT", folder)
    real = settings.load_settings
    guard_user_files(monkeypatch, [workouts], tmp_path / "none")
    for module in (settings, edit, import_xlsx, main):
        assert module.load_settings is not real
        assert module.load_settings().workouts_path is None
    # A test that names its own settings file still reads it.
    assert settings.load_settings(env).workouts_path == workouts


@pytest.mark.parametrize("place", ["user", "."])
def test_what_lies_beside_the_projects_own_file_is_guarded_too(tmp_path, place):
    # The log with its lock and SQLite's own files, and the settings with
    # their backups. As below, only attempts that would change nothing.
    folder = PROJECT_ROOT / place
    missing = tmp_path / "missing"
    for name in (
        "session_log.sqlite3",
        "session_log.sqlite3-journal",
        "settings.json",
        "settings.backup-20000101-000000.json",
        "settings.json.test-only.tmp",
    ):
        with pytest.raises(UserFileTouched):
            os.replace(missing, folder / name)
    log = folder / "session_log.sqlite3"
    with pytest.raises(UserFileTouched):
        sqlite3.connect(f"{log.resolve().as_uri()}?mode=ro", uri=True)


@pytest.mark.parametrize("place", ["user", "."])
def test_the_projects_own_workout_file_is_guarded_in_every_test(tmp_path, place):
    # Only attempts that would change nothing even if the guard were gone:
    # an append that writes nothing, a replace from a file that does not
    # exist, a new or removed backup that does not exist.
    # Each would fail on its own and create nothing: no O_CREAT, a source
    # that does not exist, a read-only database that does not exist.
    folder = (PROJECT_ROOT / place).resolve()
    own = folder / "workouts.json"
    stamp = folder / "workouts.backup-20000101-000000.json"
    tidy = folder / "workouts.json.before-tidy-test-only.bak"
    missing = tmp_path / "missing.json"
    assert not stamp.exists() and not tidy.exists()
    for attempt in (
        lambda: os.open(own, os.O_WRONLY | os.O_APPEND),  # writes nothing
        lambda: os.replace(missing, own),
        lambda: os.unlink(stamp),
        lambda: os.open(stamp, os.O_WRONLY),
        lambda: os.replace(missing, tidy),
        lambda: sqlite3.connect(f"{stamp.as_uri()}?mode=ro", uri=True),
    ):
        with pytest.raises(UserFileTouched):
            attempt()
    assert not stamp.exists() and not tidy.exists()
    for module in (settings, edit, import_xlsx, main):
        assert module.load_settings().workouts_path is None


def test_a_refusal_never_names_the_file_from_the_settings_file(
    home, monkeypatch, tmp_path
):
    folder, workouts, env = home
    user_files = UserFiles((workouts,), from_settings=(workouts,))
    guard_user_files(monkeypatch, user_files, tmp_path / "none")
    for attempt in (
        lambda: workouts.write_text("x", encoding="utf-8"),
        lambda: os.unlink(folder / "workouts.backup-20261222-130000.json"),
    ):
        with pytest.raises(UserFileTouched) as caught:
            attempt()
        message = str(caught.value)
        assert "the user's workout file (from the settings file)" in message
        assert str(folder) not in message and "workouts.json" not in message


def test_an_unreadable_settings_file_closes_the_guard(monkeypatch, tmp_path):
    # A folder outside the temp folder that does not exist: a write the
    # guard lets through fails there with FileNotFoundError, so nothing is
    # ever made, guard or not.
    outside = PROJECT_ROOT / ".no-such-folder-guard-check"
    assert not outside.exists()
    guard_user_files(
        monkeypatch,
        UserFiles((PROJECT_ROOT / "workouts.json",), fail_closed=True),
        tmp_path / "none",
    )
    # Any name: the WORKOUTS_PATH it could not read may be called anything.
    for name in ("mine.json", "mine.json.before-tidy.bak", "my-training", "a.txt"):
        with pytest.raises(UserFileTouched) as caught:
            open(outside / name, "x").close()
        message = str(caught.value)
        assert "the guard is closed" in message
        assert name not in message and str(outside) not in message
    with pytest.raises(UserFileTouched):
        sqlite3.connect(f"{(outside / 'log.db').as_uri()}?mode=ro", uri=True)
    # In tmp a test writes as usual, and opens a file: URI on a tmp file too.
    (tmp_path / "mine.json").write_text("{}", encoding="utf-8")
    sqlite3.connect(f"{(tmp_path / 'log.db').as_uri()}", uri=True).close()
    open(outside.parent / "pyproject.toml", encoding="utf-8").close()  # a read
    assert not outside.exists()


@pytest.mark.parametrize(
    "uri",
    [
        "{uri}",
        "{uri}?mode=ro",
        "{percent}",
        "file://localhost/{posix}",
        "FILE://localhost/{posix}?mode=ro",
    ],
)
def test_every_sqlite_uri_form_of_a_guarded_file_is_refused(
    home, monkeypatch, tmp_path, uri
):
    folder, workouts, env = home
    guard_user_files(monkeypatch, [workouts], tmp_path / "none")
    plain = workouts.as_uri()
    text = uri.format(
        uri=plain,
        percent=plain.replace("workouts.json", "workouts%2Ejson"),
        posix=workouts.as_posix(),
    )
    with pytest.raises(UserFileTouched):
        sqlite3.connect(text, uri=True)


def test_user_workout_files_fails_closed_on_an_unreadable_settings_file(monkeypatch):
    from homegym import settings as settings_module
    from tests import user_files_guard

    def broken():
        raise settings_module.SettingsError("WORKOUTS_PATH: no such thing")

    monkeypatch.setattr(settings_module, "load_settings", broken)
    user_files = user_files_guard.user_workout_files()
    assert user_files.fail_closed and user_files.from_settings == ()
    assert user_files.files == (
        PROJECT_ROOT / "user" / "workouts.json",
        PROJECT_ROOT / "workouts.json",
    )
