"""The user's own files in ``user/``, and in the project root where they lay
before: which place holds, the refusal when they lie in both, and that a
workout file anywhere else has a log and settings of its own.

Both places are the temporary ones tests/conftest.py puts in place of the
project's own; the user's files are never named. The workouts are made up
here. No sound, no error box, no real clock."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

import homegym.main as main_module
from homegym import (
    convert_schema4,
    data_files,
    edit,
    first_run,
    import_xlsx,
    session_lock,
    store,
    tidy_workouts,
)
from homegym.log import SessionLog
from homegym.settings import PROJECT_ROOT, Settings, SettingsError

PARTS = ["workouts.json", "session_log.sqlite3", "settings.json"]


def document():
    return {
        "schema": 4,
        "tonight": {"exercise_set": "Made up", "stretch_set": "none"},
        "pools": {"exercises": [{"name": "hop", "time": "0:10"}]},
        "exercise_sets": [{"name": "Made up", "rows": [{"name": "hop"}]}],
        "stretch_sets": [],
    }


@pytest.fixture
def user():
    return first_run.DEFAULT_WORKOUTS.parent


@pytest.fixture
def root():
    return first_run.OLD_WORKOUTS.parent


def put(folder: Path, *names: str) -> None:
    for name in names:
        path = folder / name
        if name == "workouts.json":
            path.write_text(store.dumps(document()), encoding="utf-8")
        elif name == "settings.json":
            path.write_text("{}", encoding="utf-8")
        else:
            train(path, 8)


def train(log: Path, sessions: int) -> None:
    """``sessions`` sessions in the last 28 days in the log at ``log``, and one
    before them: a log younger than 28 days is divided by its own age."""
    now = dt.datetime.now()
    for days in (40, *range(sessions, 0, -1)):
        writer = SessionLog(log)
        writer.start("Made up", now - dt.timedelta(days=days, hours=1))
        writer.record_exercise("hop", now - dt.timedelta(days=days))
        writer.finish(now - dt.timedelta(days=days))


def everything(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file()
    }


# --- Which place holds ------------------------------------------------------------


def test_nothing_anywhere_is_the_user_folder(user):
    assert first_run.default_workouts() == user / "workouts.json"
    assert first_run.default_name() == "user/workouts.json"


@pytest.mark.parametrize("part", PARTS)
def test_one_file_in_the_root_keeps_the_root(root, part):
    # Also a log alone: someone who trains from a workbook has only that.
    put(root, part)
    assert first_run.default_workouts() == root / "workouts.json"
    assert first_run.default_name() == "workouts.json"
    assert first_run.workouts_line() == "WORKOUTS_PATH=workouts.json"
    assert first_run.import_command().endswith(" BOOK.xlsx workouts.json")


@pytest.mark.parametrize("part", PARTS)
def test_one_file_in_the_user_folder_is_enough_for_it(user, root, part):
    put(user, part)
    assert first_run.default_workouts() == user / "workouts.json"


def test_a_start_lock_or_a_backup_in_the_root_does_not_count(user, root):
    # The lock stays in the root for good, also after a move.
    (root / "session_log.sqlite3.lock").touch()
    (root / "workouts.backup-20261223-101500.json").touch()
    assert first_run.default_workouts() == user / "workouts.json"


# --- The log and the settings, by the workout file ----------------------------------


@pytest.mark.parametrize("place", ["user", "."])
def test_the_projects_own_file_has_exactly_these_paths(place):
    # Names only: nothing is opened. In the root, what it always was.
    source = PROJECT_ROOT / place / "workouts.json"
    folder = PROJECT_ROOT / place
    assert data_files.log_file(source) == folder / "session_log.sqlite3"
    assert data_files.settings_file(source) == folder / "settings.json"
    if place == ".":
        assert data_files.log_file(source) == Settings().session_log_path


@pytest.mark.parametrize("holds", ["user", "root"])
def test_a_run_on_the_default_file_has_the_log_beside_it(user, root, holds):
    folder = user if holds == "user" else root
    put(folder, *PARTS)
    settings = Settings()
    bound = data_files.for_file(settings, first_run.source(settings))
    assert bound.session_log_path == folder / "session_log.sqlite3"
    # Bound twice, as the editor's settings may be, it is the same.
    assert data_files.for_file(bound, folder / "workouts.json") == bound


def test_a_workbook_session_has_the_default_files_log(user, root, tmp_path):
    book = tmp_path / "mine.xlsx"
    settings = Settings(workbook_path=book)
    log = data_files.for_file(settings, book).session_log_path
    assert log == user / "session_log.sqlite3"
    # The log it has kept until now goes on where it lies.
    put(root, "session_log.sqlite3")
    log = data_files.for_file(settings, book).session_log_path
    assert log == root / "session_log.sqlite3"


def named_log(log: Path, **fields) -> Settings:
    return Settings(
        session_log_path=log, env_keys=frozenset({"SESSION_LOG_PATH"}), **fields
    )


def test_a_named_log_holds_for_the_machines_own_file_only(user, tmp_path):
    log = tmp_path / "elsewhere" / "training.sqlite3"
    settings = named_log(log)
    book = tmp_path / "mine.xlsx"
    other = tmp_path / "test.json"
    assert data_files.session_log_for(settings, user / "workouts.json") == log
    assert data_files.session_log_for(settings, book) == log
    assert data_files.session_log_for(settings, other) == (
        tmp_path / "test.session_log.sqlite3"
    )
    # The file WORKOUTS_PATH names is then the machine's own.
    mine = named_log(log, workouts_path=other)
    assert data_files.session_log_for(mine, other) == log
    assert data_files.session_log_for(mine, tmp_path / "workouts.json") == (
        tmp_path / "session_log.sqlite3"
    )


def test_a_file_elsewhere_is_never_refused(user, root, tmp_path):
    put(user, *PARTS)
    put(root, *PARTS)
    for name in ("workouts.json", "test.json"):
        source = tmp_path / name
        settings = Settings(workouts_path=source)
        assert data_files.for_file(settings, source).session_log_path == (
            data_files.log_file(source)
        )
    # A test file in the root itself is not one of the user's files either.
    first_run.check_places(Settings(), root / "test.json")


# --- Files in both places ----------------------------------------------------------


def refused(settings: Settings, source: Path) -> str:
    with pytest.raises(SettingsError) as raised:
        data_files.for_file(settings, source)
    return str(raised.value)


@pytest.mark.parametrize("named", ["nothing", "the root", "user"])
@pytest.mark.parametrize("moved", PARTS)
def test_a_move_that_stopped_halfway_is_refused(user, root, named, moved):
    # One file has been moved, the others not, whatever WORKOUTS_PATH says.
    put(user, moved)
    put(root, *(part for part in PARTS if part != moved))
    source = {
        "nothing": first_run.default_workouts(),
        "the root": root / "workouts.json",
        "user": user / "workouts.json",
    }[named]
    settings = Settings(workouts_path=None if named == "nothing" else source)
    message = refused(settings, source)
    assert "your own files lie in two places" in message
    assert str(user / moved) in message
    for part in PARTS:
        if part != moved:
            assert str(root / part) in message


def test_a_journal_left_behind_is_refused(user, root):
    # A write that was cut off: the log is not whole without its journal.
    put(user, *PARTS)
    (root / "session_log.sqlite3-journal").write_bytes(b"made up")
    message = refused(Settings(), first_run.default_workouts())
    assert str(root / "session_log.sqlite3-journal") in message
    # Beside its log it is one of the files there, and nothing is refused.
    (root / "session_log.sqlite3-journal").rename(user / "session_log.sqlite3-journal")
    data_files.for_file(Settings(), first_run.default_workouts())


def test_the_same_file_in_both_places_is_refused(user, root):
    put(user, "workouts.json")
    put(root, "workouts.json")
    message = refused(Settings(), first_run.default_workouts())
    assert "your own files lie in two places" in message


def test_a_workbook_session_is_refused_too(user, root, tmp_path):
    put(user, "session_log.sqlite3")
    put(root, "session_log.sqlite3")
    book = tmp_path / "mine.xlsx"
    assert "two places" in refused(Settings(workbook_path=book), book)
    # With the log named there is no doubt about which one.
    settings = named_log(tmp_path / "log.sqlite3", workbook_path=book)
    assert data_files.for_file(settings, book) == settings


def test_workouts_path_that_still_names_the_old_place_says_what_to_do(user, root):
    put(user, *PARTS)
    source = root / "workouts.json"
    message = refused(Settings(workouts_path=source), source)
    assert f"{source} is not there" in message
    # Never «remove the line»: with WORKBOOK_PATH set too, sessions would go
    # back to the workbook.
    assert "change the line to WORKOUTS_PATH=user/workouts.json" in message
    assert "remove" not in message


def test_workouts_path_that_names_the_new_place_too_early(user, root):
    put(root, *PARTS)
    source = user / "workouts.json"
    message = refused(Settings(workouts_path=source), source)
    assert "change the line to WORKOUTS_PATH=workouts.json" in message


def test_the_empty_place_named_on_the_command_line_is_refused(user, root):
    # An import to user/ would leave the log behind in the root.
    put(root, "session_log.sqlite3")
    message = refused(Settings(), user / "workouts.json")
    assert "name nothing, or the file in that folder" in message
    assert "WORKOUTS_PATH" not in message


def test_a_named_log_may_lie_in_the_other_place(user, root):
    put(user, "workouts.json")
    put(root, "session_log.sqlite3")
    settings = named_log(root / "session_log.sqlite3")
    assert data_files.for_file(settings, user / "workouts.json") == settings


def test_a_named_log_that_was_moved_is_refused(user, root):
    # Else the session would start a new, empty log on the old path.
    put(user, *PARTS)
    settings = named_log(root / "session_log.sqlite3")
    message = refused(settings, user / "workouts.json")
    assert str(user / "session_log.sqlite3") in message
    assert "change the line to SESSION_LOG_PATH=user/session_log.sqlite3" in message


def test_a_named_log_that_was_moved_is_refused_for_a_file_elsewhere_too(user, tmp_path):
    # The log is then that file's own, and would start empty.
    put(user, *PARTS)
    mine = tmp_path / "mine.json"
    old = first_run.OLD_WORKOUTS.with_name("session_log.sqlite3")
    assert "SESSION_LOG_PATH" in refused(named_log(old, workouts_path=mine), mine)
    # Another file than the machine's own has the log beside it, as ever.
    test = tmp_path / "test.json"
    data_files.for_file(named_log(old, workouts_path=mine), test)


# --- A file somewhere else that shared the default's log until now -------------------


@pytest.mark.parametrize("holds", ["user", "root"])
def test_a_file_elsewhere_with_no_log_names_the_one_with_the_history(
    user, root, tmp_path, holds
):
    folder = user if holds == "user" else root
    put(folder, "session_log.sqlite3")
    mine = tmp_path / "mine.json"
    settings = Settings(workouts_path=mine)
    note = data_files.log_note(settings, mine)
    assert str(tmp_path / "mine.session_log.sqlite3") in note
    assert str(folder / "session_log.sqlite3") in note
    line = "user/session_log.sqlite3" if holds == "user" else "session_log.sqlite3"
    assert note.endswith(f"SESSION_LOG_PATH={line}")
    # Said, not refused, and the file has its own log.
    assert data_files.for_file(settings, mine).session_log_path == (
        tmp_path / "mine.session_log.sqlite3"
    )


def test_the_note_is_not_said_when_there_is_nothing_to_say(user, tmp_path):
    mine = tmp_path / "mine.json"
    settings = Settings(workouts_path=mine)
    # No log anywhere.
    assert data_files.log_note(settings, mine) is None
    put(user, "session_log.sqlite3")
    # A file named with --path, a workbook, and the default itself.
    assert data_files.log_note(Settings(), mine) is None
    book = tmp_path / "mine.xlsx"
    assert data_files.log_note(Settings(workouts_path=book), book) is None
    own = user / "workouts.json"
    assert data_files.log_note(Settings(workouts_path=own), own) is None
    # The log is named already.
    named = named_log(user / "session_log.sqlite3", workouts_path=mine)
    assert data_files.log_note(named, mine) is None
    # The file has a log of its own: a session has nothing to say.
    train(tmp_path / "mine.session_log.sqlite3", 1)
    assert data_files.log_note(settings, mine) is None


def test_the_editor_says_it_for_as_long_as_there_are_two_logs(user, tmp_path):
    # After the first session the file has a log of its own, and the history
    # from before would be left out without a word.
    put(user, "session_log.sqlite3")
    mine = tmp_path / "mine.json"
    settings = Settings(workouts_path=mine)
    before = data_files.two_logs_note(settings, mine)
    assert before == data_files.log_note(settings, mine) is not None
    own = tmp_path / "mine.session_log.sqlite3"
    train(own, 1)
    note = data_files.two_logs_note(settings, mine)
    assert f"{own}, is counted" in note
    assert str(user / "session_log.sqlite3") in note
    assert note.endswith("SESSION_LOG_PATH=user/session_log.sqlite3")
    # The line is there, or the file is opened with --path: nothing.
    named = named_log(user / "session_log.sqlite3", workouts_path=mine)
    assert data_files.two_logs_note(named, mine) is None
    assert data_files.two_logs_note(Settings(), mine) is None
    # The other log is gone: nothing.
    (user / "session_log.sqlite3").unlink()
    assert data_files.two_logs_note(settings, mine) is None


def test_the_first_session_shows_the_note_in_its_view_and_the_next_does_not(
    user, tmp_path, monkeypatch, capsys
):
    # A normal start has no console to read it in.
    put(user, "session_log.sqlite3")
    mine = tmp_path / "mine.json"
    mine.write_text(store.dumps(document()), encoding="utf-8")
    settings = Settings(workouts_path=mine)
    note = data_files.log_note(settings, mine)
    lives = real_session(monkeypatch, settings)
    assert main_module.main(["--seed", "1"]) == 0
    assert main_module.main(["--seed", "1"]) == 0
    assert note is not None
    assert [live.history_note for live in lives] == [note, None]


def test_the_session_and_the_commands_say_the_note(
    user, tmp_path, workbook_path, monkeypatch, capsys
):
    put(user, "session_log.sqlite3")
    mine = tmp_path / "mine.json"
    mine.write_text(store.dumps(document()), encoding="utf-8")
    settings = Settings(workouts_path=mine)
    said = f"note: {data_files.log_note(settings, mine)}"
    for module in (main_module, import_xlsx, convert_schema4):
        monkeypatch.setattr(module, "load_settings", lambda: settings)
    # No box on the screen, also when this fails.
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)

    assert main_module.main(["--plan-only", "--seed", "1"]) == 0
    assert said in capsys.readouterr().out.splitlines()
    # Without --per-week the import stops on N, and the note says why.
    assert import_xlsx.main([str(workbook_path), "--overwrite"]) == 2
    assert said in capsys.readouterr().out.splitlines()
    convert_schema4.main([])  # refuses: the file is schema 4 already
    assert said in capsys.readouterr().out.splitlines()

    server = edit.EditServer(mine, settings, port=0)
    assert server._read_settings is settings
    assert f"note: {data_files.two_logs_note(server._read_settings, mine)}" == said


# --- Every way in: refused, and nothing changed ---------------------------------------


class _Silent:
    def say(self, name: str) -> None:
        pass


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("argv", [["--seed", "1"], ["--plan-only", "--seed", "1"]])
def test_a_session_refuses(root, monkeypatch, capsys, argv, named):
    put(root / "user", "session_log.sqlite3")
    put(root, "workouts.json", "settings.json")
    settings = Settings(workouts_path=root / "workouts.json" if named else None)
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: _Silent())
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)
    before = everything(root)
    assert main_module.main(argv) == 1
    assert "your own files lie in two places" in capsys.readouterr().err
    assert everything(root) == before


def test_the_editor_refuses_before_it_makes_a_file(user, root, monkeypatch, capsys):
    # Only the log is moved and nothing is named: the default is user/, where
    # there is no workout file, and the example must not land there.
    put(user, "session_log.sqlite3")
    put(root, "workouts.json")
    monkeypatch.setattr(edit, "load_settings", lambda: Settings())
    before = everything(root)
    assert edit.main(["--no-browser", "--port", "0"]) == 2
    assert "your own files lie in two places" in capsys.readouterr().err
    assert everything(root) == before


def open_editor(root, started, named=False):
    """An editor opened on the file in the root, before anything is moved."""
    put(root, "workouts.json")
    source = root / "workouts.json"
    settings = Settings(workouts_path=source if named else None)
    return edit.EditServer(
        source,
        settings,
        port=0,
        session_port=0,
        starter=started.append,
        session_settings=lambda: settings,
    )


@pytest.mark.parametrize("named", [False, True])
def test_start_in_the_editor_says_it_when_the_files_were_moved_meanwhile(
    user, root, named
):
    # Not named: the default is user/ by now, and the advice must not be to
    # set WORKOUTS_PATH to the old file.
    started = []
    server = open_editor(root, started, named)
    put(user, "session_log.sqlite3")
    with pytest.raises(edit._Refused) as raised:
        server.start_session()
    assert raised.value.status == 409
    assert "your own files lie in two places" in raised.value.body["error"]
    assert "WORKOUTS_PATH" not in raised.value.body["error"]
    assert started == []


def test_start_in_an_editor_left_open_over_the_whole_move(user, root):
    started = []
    server = open_editor(root, started)
    (root / "workouts.json").rename(user / "workouts.json")
    with pytest.raises(edit._Refused) as raised:
        server.start_session()
    assert f"your own files lie in {user}" in raised.value.body["error"]
    assert "WORKOUTS_PATH" not in raised.value.body["error"]
    assert started == []


@pytest.mark.parametrize("moved", ["session_log.sqlite3", "workouts.json"])
def test_an_editor_left_open_makes_no_settings_in_the_old_place(user, root, moved):
    # The page read that there was no settings file, so its save would make
    # one: left behind in the root, it would have every start refused.
    server = open_editor(root, [])
    if moved == "workouts.json":
        (root / moved).rename(user / moved)
    else:
        put(user, moved)
    with pytest.raises(edit._Refused) as raised:
        server.save_settings(None, {"speech_rate": 200})
    assert raised.value.status == 409
    assert str(user) in raised.value.body["error"]
    assert not (root / "settings.json").exists()


def test_no_settings_are_made_beside_a_file_that_is_gone(tmp_path):
    # Also for a file anywhere else.
    source = tmp_path / "mine.json"
    source.write_text(store.dumps(document()), encoding="utf-8")
    server = edit.EditServer(source, Settings(), port=0)
    source.unlink()
    with pytest.raises(edit._Refused) as raised:
        server.save_settings(None, {"speech_rate": 200})
    assert "is gone, so no settings are saved" in raised.value.body["error"]
    assert list(tmp_path.glob("*settings*")) == []


def test_a_log_moved_under_a_running_session_is_not_made_again(user, root):
    writer = SessionLog(root / "session_log.sqlite3")
    now = dt.datetime.now()
    writer.start("Made up", now)
    (root / "session_log.sqlite3").rename(user / "session_log.sqlite3")
    writer.record_stretch("hip", "hip", now)
    writer.record_exercise("hop", now)
    writer.finish(now)
    assert "is gone" in writer.failure
    assert not (root / "session_log.sqlite3").exists()


class _FastClock:
    """Sleeping only moves the time. ``at_first`` runs at the first wait."""

    at_first = None

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake=None) -> bool:
        todo, type(self).at_first = type(self).at_first, None
        if todo is not None:
            todo()
            return True
        self.now += max(seconds, 0)
        return False


def real_session(monkeypatch, settings, at_first=None) -> list:
    """Sessions of the real main with no sound, no waiting, no window and no
    view: the list gets what each view would have shown."""
    lives = []
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: _Silent())
    monkeypatch.setattr(
        main_module, "_start_session_view", lambda live, *a: lives.append(live)
    )
    monkeypatch.setattr(_FastClock, "at_first", at_first)
    monkeypatch.setattr(main_module, "RealClock", _FastClock)
    return lives


@pytest.mark.parametrize("was_there", [True, False])
def test_a_restart_after_the_log_was_moved_makes_no_new_log(
    user, root, monkeypatch, capsys, was_there
):
    # The log was there before the session, or the session made it.
    put(root, "workouts.json")
    if was_there:
        put(root, "session_log.sqlite3")
    controls = []
    real_control = main_module.Control

    def control():
        controls.append(real_control())
        return controls[-1]

    def move_and_restart():
        (root / "session_log.sqlite3").rename(user / "session_log.sqlite3")
        controls[-1].restart()

    monkeypatch.setattr(main_module, "Control", control)
    lives = real_session(monkeypatch, Settings(), at_first=move_and_restart)
    # 1: no page is open, so the session itself says what was not recorded.
    assert main_module.main(["--seed", "1"]) == 1

    assert lives[0].version == 1  # it did start over, and ran to its end
    assert not (root / "session_log.sqlite3").exists()
    assert (user / "session_log.sqlite3").exists()
    out, err = capsys.readouterr()
    assert "training not recorded" in out and "is gone" in out
    assert "error: This training was not recorded: " in err and "is gone" in err


@pytest.mark.parametrize("command", [tidy_workouts, convert_schema4])
def test_tidy_and_convert_refuse(root, monkeypatch, capsys, command):
    put(root / "user", "session_log.sqlite3")
    put(root, "workouts.json")
    monkeypatch.setattr(command, "load_settings", lambda: Settings())
    before = everything(root)
    assert command.main([]) == 2
    assert "your own files lie in two places" in capsys.readouterr().err
    assert everything(root) == before


def test_the_import_refuses(root, workbook_path, monkeypatch, capsys):
    put(root / "user", "session_log.sqlite3")
    put(root, "workouts.json")
    monkeypatch.setattr(import_xlsx, "load_settings", lambda: Settings())
    before = everything(root)
    assert import_xlsx.main([str(workbook_path), "--overwrite"]) == 2
    assert "your own files lie in two places" in capsys.readouterr().err
    assert everything(root) == before


# --- Each file its own log and settings, read and written ----------------------------


def test_the_editor_has_the_log_and_the_settings_beside_its_own_file(tmp_path):
    # The user's own file, and a test file in the same folder.
    put(tmp_path, *PARTS)
    test_file = tmp_path / "test.json"
    test_file.write_text(store.dumps(document()), encoding="utf-8")
    train(tmp_path / "test.session_log.sqlite3", 16)
    before = everything(tmp_path)

    mine = edit.EditServer(tmp_path / "workouts.json", Settings(), port=0)
    test = edit.EditServer(test_file, Settings(), port=0)
    assert mine.settings.session_log_path == tmp_path / "session_log.sqlite3"
    assert test.settings.session_log_path == tmp_path / "test.session_log.sqlite3"
    assert mine.settings_path == tmp_path / "settings.json"
    assert test.settings_path == tmp_path / "test.settings.json"
    assert everything(tmp_path) == before


@pytest.mark.parametrize("name", ["workouts.json", "test.json"])
def test_the_import_takes_n_from_the_log_beside_its_target(
    tmp_path, workbook_path, monkeypatch, capsys, name
):
    folder = tmp_path / "files"
    folder.mkdir()
    train(folder / "session_log.sqlite3", 8)  # N = 2
    train(folder / "test.session_log.sqlite3", 16)  # N = 4
    monkeypatch.setattr(import_xlsx, "load_settings", lambda: Settings())
    assert import_xlsx.main([str(workbook_path), str(folder / name)]) == 0
    expected = {"workouts.json": "N = 2 ", "test.json": "N = 4 "}[name]
    assert expected in capsys.readouterr().out
    assert json.loads((folder / name).read_text(encoding="utf-8"))["schema"] == 4


def test_the_lock_is_one_for_the_logs_in_both_places(user, root, tmp_path):
    lock = Settings().session_log_path  # beside this path, in the project root
    assert data_files.lock_log(Settings()) == lock
    for folder in (user, root):
        settings = named_log(folder / "session_log.sqlite3")
        assert data_files.lock_log(settings) == lock
    # A log somewhere else keeps the lock beside itself.
    log = tmp_path / "elsewhere" / "log.sqlite3"
    assert data_files.lock_log(named_log(log)) == log


def test_the_lock_is_the_same_whatever_file_a_session_reads(
    tmp_path, monkeypatch, capsys
):
    # Two files, two logs, one lock: the second session is refused.
    settings = Settings()
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)
    monkeypatch.setattr(main_module, "START_LOCK_WAIT", 0.0)
    path = main_module.lock_path(settings.session_log_path)
    for name in ("workouts.json", "test.json"):
        source = tmp_path / name
        source.write_text(store.dumps(document()), encoding="utf-8")
        monkeypatch.setattr(
            main_module, "load_settings", lambda s=source: Settings(workouts_path=s)
        )
        with session_lock.SessionLock(path) as other:
            assert other.acquire()
            assert main_module.main(["--seed", "1"]) == 1
        assert session_lock.ALREADY in capsys.readouterr().err
        assert not data_files.log_file(source).exists()
