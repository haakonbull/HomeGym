"""The launchers in the project root, one double-click each.

``Start workout`` runs a session, ``Edit workouts`` opens what a session reads
(the workout file in the editor, or a workbook in Excel), ``Edit example sets``
opens the example file, and ``Install HomeGym`` sets it all up. The tests read the
files and start nothing: each launcher must exist, run its own entry point, and
leave an error where it can be read.
"""

from __future__ import annotations

import pytest

from homegym.settings import PROJECT_ROOT

LAUNCHERS = {
    "Install HomeGym.bat": "run python -m homegym.install",
    "Start workout.bat": "run python -m homegym",
    "Edit workouts.bat": "run python -m homegym.edit_workouts",
    # The example file, on a port of its own (never the editor's own port).
    "Edit example sets.bat": (
        r"run python -m homegym.edit " r"--path examples\example_workouts.json --port 0"
    ),
}

SILENT_LAUNCHERS = {
    "Start workout silent.ps1": "run python -m homegym",
    "Start workout silent.vbs": "Start workout silent.ps1",
}


@pytest.mark.parametrize("name, command", sorted(LAUNCHERS.items()))
def test_launcher_exists_at_repo_root_and_runs_its_entry_point(name, command):
    launcher = PROJECT_ROOT / name
    assert launcher.is_file(), f"{name} must sit at the repo root for a double-click"
    body = launcher.read_text(encoding="utf-8")
    # The command is what the double-click actually runs — reverting it (or
    # renaming the module it targets) would break the launcher silently.
    assert command in body


@pytest.mark.parametrize("name", sorted(LAUNCHERS))
def test_launcher_says_what_to_do_when_uv_is_missing(name):
    # Checked before uv is run, and the window stays open on the message.
    body = (PROJECT_ROOT / name).read_text(encoding="utf-8")
    before_the_run = body[: body.index("uv run ")]
    assert "where uv" in before_the_run
    assert "step 1 in README.md" in before_the_run
    assert "sign out of Windows" in before_the_run
    assert before_the_run.index("README.md") < before_the_run.index("pause")
    assert "exit /b 1" in before_the_run


# The installer's window always stays open: it has a test of its own below.
@pytest.mark.parametrize("name", sorted(LAUNCHERS.keys() - {"Install HomeGym.bat"}))
def test_launcher_keeps_window_open_on_failure(name):
    # A failed run must not flash and vanish: the launcher pauses when `uv run`
    # exits non-zero, so the error stays on screen.
    body = (PROJECT_ROOT / name).read_text(encoding="utf-8").lower()
    body = body[body.index("uv run ") :]
    assert "errorlevel 1" in body
    assert "pause" in body


def test_start_runs_the_module_and_edit_opens_the_editor():
    # The two launchers drive different entry points: Start runs the app, Edit
    # opens what a session reads. Guard against them collapsing to one command.
    start = (PROJECT_ROOT / "Start workout.bat").read_text(encoding="utf-8")
    edit = (PROJECT_ROOT / "Edit workouts.bat").read_text(encoding="utf-8")
    assert "edit_workouts" not in start
    assert "edit_workouts" in edit


@pytest.mark.parametrize("name, command", sorted(SILENT_LAUNCHERS.items()))
def test_silent_launcher_exists_and_starts_workout_hidden(name, command):
    launcher = PROJECT_ROOT / name
    assert launcher.is_file()
    body = launcher.read_text(encoding="utf-8")
    assert command in body


def test_silent_vbs_hides_the_powershell_window():
    body = (PROJECT_ROOT / "Start workout silent.vbs").read_text(encoding="utf-8")
    assert "powershell.exe" in body
    assert ", 0, False" in body


def test_silent_powershell_logs_output_and_survives_a_line_on_stderr():
    body = (PROJECT_ROOT / "Start workout silent.ps1").read_text(encoding="utf-8")
    run = [line for line in body.splitlines() if "uv run" in line]
    assert len(run) == 1
    # cmd does the redirect. With PowerShell's own, Windows PowerShell stops
    # the script at the first line the program writes to stderr.
    assert run[0].startswith('cmd /c "uv run ')
    assert run[0].endswith('> last_silent_workout.log 2>&1"')


def test_silent_powershell_says_what_to_do_when_uv_is_missing():
    # No window is open, so the message must come in a box.
    body = (PROJECT_ROOT / "Start workout silent.ps1").read_text(encoding="utf-8")
    before_the_run = body[: body.index("uv run ")]
    assert "Get-Command uv" in before_the_run
    assert "step 1 in README.md" in before_the_run
    assert "sign out of Windows" in before_the_run
    assert ".Popup(" in before_the_run


def test_the_example_launcher_names_a_tracked_file_and_not_the_users_own():
    body = (PROJECT_ROOT / "Edit example sets.bat").read_text(encoding="utf-8")
    assert (PROJECT_ROOT / "examples" / "example_workouts.json").is_file()
    run = [line for line in body.splitlines() if "homegym" in line]
    assert len(run) == 1
    # Its own file and port are given, so nothing is read from WORKOUTS_PATH,
    # and it is never the editor «Edit workouts» looks for on EDITOR_PORT.
    assert "edit_workouts" not in run[0]
    assert " workouts.json" not in run[0]


def test_the_installer_fetches_first_stays_open_and_passes_the_result_on():
    body = (PROJECT_ROOT / "Install HomeGym.bat").read_text(encoding="utf-8")
    lines = body.splitlines()
    # The word about the download comes before uv is silent for a while.
    assert body.index("may take a minute") < body.index("\nuv sync\n")
    assert body.index("\nuv sync\n") < body.index("uv run python")
    run = lines.index("uv run python -m homegym.install")
    # Read at once: any command after it would set another result.
    assert lines[run + 1] == "set result=%errorlevel%"
    assert lines[-2:] == ["pause", "exit /b %result%"]
