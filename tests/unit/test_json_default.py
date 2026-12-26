"""The workout file is the default source, and the first start makes it from
the example.

Every default workout file here is the temporary one tests/conftest.py puts
in place of the project's own workouts.json; the user's files are never
named. No sound, no error box, no real clock."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

import homegym.main as main_module
from homegym import edit, first_run, store
from homegym.main import main
from homegym.settings import PROJECT_ROOT, Settings

EXAMPLE_BOOK = PROJECT_ROOT / "examples" / "example_workouts.xlsx"
SWITCH_LINE = (
    f"note: to read the workout file instead, add this line to "
    f"{first_run.SETTINGS_FILE} in the project folder: WORKOUTS_PATH=user/workouts.json"
)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: _Silent())
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "RealClock", _FastClock)


class _Silent:
    def say(self, name: str) -> None:
        pass


class _FastClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake=None) -> bool:
        if seconds > 0:
            self.now += seconds
        return False


def settings_are(monkeypatch, settings):
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)


@pytest.fixture
def log(tmp_path):
    return tmp_path / "log.sqlite3"


def default():
    return first_run.default_workouts()


def same_as_the_example(path: Path) -> bool:
    return store.loads(path.read_text("utf-8")) == store.loads(
        first_run.EXAMPLE.read_text("utf-8")
    )


# --- Which file a session reads ------------------------------------------------


class TestTheSource:
    def test_nothing_set_is_the_workout_file(self):
        assert main_module.workouts_source(Settings()) == default()

    def test_workbook_path_alone_keeps_the_workbook(self, tmp_path):
        book = tmp_path / "mine.xlsx"
        assert main_module.workouts_source(Settings(workbook_path=book)) == book

    def test_workbook_path_set_to_the_example_still_counts(self):
        settings = Settings(env_keys=frozenset({"WORKBOOK_PATH"}))
        assert main_module.workouts_source(settings) == EXAMPLE_BOOK

    def test_workouts_path_always_wins(self, tmp_path):
        mine = tmp_path / "mine.json"
        settings = Settings(
            workouts_path=mine,
            workbook_path=tmp_path / "mine.xlsx",
            env_keys=frozenset({"WORKBOOK_PATH", "WORKOUTS_PATH"}),
        )
        assert main_module.workouts_source(settings) == mine


class TestTheStartupLines:
    def test_workbook_path_alone_says_the_exact_line_to_add(self, tmp_path):
        book = tmp_path / "mine.xlsx"
        lines = main_module._source_lines(Settings(workbook_path=book), book)
        assert lines[0] == f"Workbook: {book}"
        assert lines[1] == (
            "note: WORKBOOK_PATH is set, so this session reads the workbook, "
            "not the workout file"
        )
        assert lines[2] == SWITCH_LINE
        # No workout file yet: how to make it from this very workbook.
        assert lines[3] == (
            "note: make the workout file from your workbook first: uv run "
            f'python -m homegym.import_xlsx "{book}" user/workouts.json'
        )
        assert len(lines) == 4

    def test_with_the_workout_file_there_no_import_line(self, tmp_path):
        default().write_bytes(first_run.EXAMPLE.read_bytes())
        book = tmp_path / "mine.xlsx"
        lines = main_module._source_lines(Settings(workbook_path=book), book)
        assert lines[-1] == SWITCH_LINE

    def test_the_workout_file_says_nothing_more(self):
        assert main_module._source_lines(Settings(), default()) == [
            f"Workouts: {default()}"
        ]


# --- The first start ------------------------------------------------------------


class TestTheFirstSession:
    def test_a_plan_reads_the_example_and_writes_nothing(
        self, monkeypatch, log, capsys
    ):
        settings_are(monkeypatch, Settings(session_log_path=log))
        folder = sorted(default().parent.iterdir())
        assert main(["--plan-only", "--seed", "1"]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == (
            f"note: {default()} is not there yet, so this plan is from the "
            f"example; the first session makes your workout file from it"
        )
        assert out[1] == f"Workouts: {first_run.EXAMPLE}"
        assert sorted(default().parent.iterdir()) == folder
        assert not log.exists()

    def test_a_preview_writes_nothing(self, monkeypatch, log):
        settings_are(monkeypatch, Settings(session_log_path=log))
        assert main(["--seed", "1", "--speed", "1000"]) == 0
        assert not default().exists()

    def test_the_first_session_makes_the_workout_file(self, monkeypatch, log, capsys):
        settings_are(monkeypatch, Settings(session_log_path=log))
        assert main(["--seed", "1"]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == (
            f"Made your workout file {default()} from the example; it is yours "
            f"to change with Edit workouts."
        )
        assert out[1] == f"Workouts: {default()}"
        assert same_as_the_example(default())

        # The next one reads it and makes nothing.
        default().write_text(
            default().read_text("utf-8").replace("Upper body", "My set"),
            "utf-8",
        )
        before = default().read_bytes()
        assert main(["--plan-only", "--seed", "1"]) == 0
        out = capsys.readouterr().out
        assert "Made your workout file" not in out
        assert f"Workouts: {default()}" in out
        assert default().read_bytes() == before

    def test_a_missing_workout_file_named_elsewhere_is_an_error(
        self, monkeypatch, log, tmp_path, capsys
    ):
        elsewhere = tmp_path / "Dropbox" / "workouts.json"
        elsewhere.parent.mkdir()
        settings_are(
            monkeypatch,
            Settings(workouts_path=elsewhere, session_log_path=log),
        )
        assert main(["--seed", "1"]) == 1
        assert f"error: workout file not found: {elsewhere}" in capsys.readouterr().err
        assert list(elsewhere.parent.iterdir()) == []
        assert not default().exists()

    def test_workbook_path_alone_reads_the_workbook_and_makes_nothing(
        self, monkeypatch, log, capsys
    ):
        settings_are(
            monkeypatch,
            Settings(session_log_path=log, env_keys=frozenset({"WORKBOOK_PATH"})),
        )
        assert main(["--plan-only", "--seed", "1"]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == f"Workbook: {EXAMPLE_BOOK}"
        assert out[2] == SWITCH_LINE
        assert not default().exists()


# --- The editor -------------------------------------------------------------------


class TestTheEditor:
    def test_it_makes_the_default_file_from_the_example(self):
        path, made = edit.first_workout_file(None, Settings())
        assert path == default()
        assert made.startswith(f"Made your workout file {default()}")
        assert same_as_the_example(default())
        assert edit.workout_file(path, Settings()) == default().resolve()
        # The second start makes nothing.
        assert edit.first_workout_file(None, Settings()) == (default(), None)

    def test_a_missing_file_named_elsewhere_is_refused(self, tmp_path):
        elsewhere = tmp_path / "mine.json"
        path, made = edit.first_workout_file(elsewhere, Settings())
        assert (path, made) == (elsewhere, None)
        with pytest.raises(edit.SettingsError, match="does not exist"):
            edit.workout_file(path, Settings())
        assert not elsewhere.exists()
        assert not default().exists()

    def test_start_names_the_line_when_sessions_read_the_workbook(self):
        edit.first_workout_file(None, Settings())

        class Starter:
            commands: list = []

            def __call__(self, command):
                self.commands.append(command)

        server = edit.EditServer(
            default(),
            Settings(),
            port=0,
            session_port=_closed_port(),
            starter=Starter(),
            session_settings=lambda: Settings(env_keys=frozenset({"WORKBOOK_PATH"})),
        )
        with pytest.raises(edit._Refused) as refused:
            server.start_session()
        assert refused.value.status == 409
        assert refused.value.body["error"] == (
            f"A session reads {EXAMPLE_BOOK}, not {default().resolve()}; add this "
            f"line to {first_run.SETTINGS_FILE} in the project folder: "
            f"WORKOUTS_PATH=user/workouts.json to start it from here"
        )
        assert Starter.commands == []


def _closed_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port not in (8231, 8232)
    return port


class TestWorkbookPathAloneInTheEditor:
    """With WORKBOOK_PATH alone the editor makes no example file, which
    would hide the import hint and stand in the way of the import."""

    def test_nothing_is_made_and_the_import_is_named(self, tmp_path):
        book = tmp_path / "mine.xlsx"
        settings = Settings(workbook_path=book, env_keys=frozenset({"WORKBOOK_PATH"}))
        assert edit.first_workout_file(None, settings) == (default(), None)
        assert edit.first_workout_file(default(), settings) == (default(), None)
        with pytest.raises(edit.SettingsError) as refused:
            edit.workout_file(default(), settings)
        assert str(refused.value) == (
            f"{default()} does not exist. Your sessions read the workbook "
            f"{book}; make the workout file from it with: uv run python -m "
            f'homegym.import_xlsx "{book}" user/workouts.json'
        )
        assert not default().exists()
        # The session's startup lines still name the import.
        lines = main_module._source_lines(settings, book)
        assert lines[-1].startswith("note: make the workout file from your workbook")

    def test_with_workouts_path_set_too_the_editor_makes_it(self, tmp_path):
        settings = Settings(
            workouts_path=default(),
            workbook_path=tmp_path / "mine.xlsx",
            env_keys=frozenset({"WORKBOOK_PATH", "WORKOUTS_PATH"}),
        )
        path, made = edit.first_workout_file(None, settings)
        assert made is not None and same_as_the_example(default())


@pytest.mark.skipif(
    __import__("sys").platform != "win32", reason="Windows ignores case in paths"
)
class TestCaseInPaths:
    def test_another_case_is_still_the_default(self):
        other = default().with_name("Workouts.JSON")
        assert first_run.is_default(other)
        made = first_run.ensure_workout_file(Settings(workouts_path=other))
        assert made is not None
        assert same_as_the_example(default())

    def test_start_workout_takes_another_case_as_the_same_file(self):
        edit.first_workout_file(None, Settings())
        server = edit.EditServer(
            default(),
            Settings(),
            port=0,
            session_port=_closed_port(),
            starter=lambda command: None,
            session_settings=lambda: Settings(
                workouts_path=default().with_name("WORKOUTS.json")
            ),
        )
        # Not refused for naming another file: it gets past the source check.
        try:
            server.start_session()
        except edit._Refused as refused:
            assert "A session reads" not in refused.body["error"]
