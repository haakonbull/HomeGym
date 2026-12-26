"""Shared fixtures: small workbooks built the way a hand-edited one really is."""

import datetime as dt
from pathlib import Path

import openpyxl
import pytest


def write_sheet(worksheet, pointer_label, pointer_value, blocks):
    """Lay blocks side by side the way the reader expects them: fields in row
    1, heading in row 2, one entry per row from row 3, one blank column between
    blocks.

    ``blocks`` is a list of (heading, field_names, rows) where each row is a
    tuple of cell values aligned with field_names; None leaves a cell blank.
    """
    worksheet["A1"] = pointer_label
    worksheet["A2"] = pointer_value
    col = 2
    for heading, field_names, rows in blocks:
        for i, field_name in enumerate(field_names):
            worksheet.cell(1, col + i).value = field_name
        worksheet.cell(2, col).value = heading
        for r, row in enumerate(rows, start=3):
            for i, value in enumerate(row):
                if value is not None:
                    worksheet.cell(r, col + i).value = value
        col += len(field_names) + 1


def write_default_values_sheet(worksheet, exercise_rows=(), stretch_rows=()):
    blocks = [
        ("exercises", ["Name", "Time", "Exercise time"], exercise_rows),
        ("stretches", ["Name", "Time", "Probability", "Effort"], stretch_rows),
    ]
    col = 1
    for heading, field_names, rows in blocks:
        if not rows:
            continue
        for i, field_name in enumerate(field_names):
            worksheet.cell(1, col + i).value = field_name
        worksheet.cell(2, col).value = heading
        for r, row in enumerate(rows, start=3):
            for i, value in enumerate(row):
                if value is not None:
                    worksheet.cell(r, col + i).value = value
        col += len(field_names) + 1


def build_workbook(
    path,
    exercises=None,
    stretches=None,
    default_values="default",
    stretch_default_values="default",
    extra_sheets=(),
):
    """A complete workbook. ``exercises`` and ``stretches`` are
    (pointer_value, blocks), and ``default_values``/``stretch_default_values``
    are rows for the matching blocks on the default_values sheet. Sensible
    defaults let a test state only what it is about."""
    if exercises is None:
        exercises = ("Monday", default_exercise_blocks())
    if stretches is None:
        stretches = ("Stretch1", default_stretch_blocks())
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "exercises"
    write_sheet(ws, "Next workout:", exercises[0], exercises[1])
    ws = wb.create_sheet("stretches")
    write_sheet(ws, "Stretch pool:", stretches[0], stretches[1])
    if default_values == "default":
        default_values = default_value_rows()
    if stretch_default_values == "default":
        stretch_default_values = (
            default_stretch_value_rows() if default_values is not None else None
        )
    if default_values is not None or stretch_default_values is not None:
        ws = wb.create_sheet("default_values")
        write_default_values_sheet(
            ws,
            exercise_rows=default_values or (),
            stretch_rows=stretch_default_values or (),
        )
    for name in extra_sheets:
        wb.create_sheet(name)
    wb.save(path)
    return path


def default_exercise_blocks():
    return [
        (
            "Monday",
            ["Name", "Time"],
            [
                ("prepare", None),
                ("deadlift", None),
                ("15 pushups", dt.time(0, 0, 45)),
            ],
        ),
        (
            "Tuesday",
            ["Name"],
            [("deadlift",), ("unknown movement",)],
        ),
    ]


def default_value_rows():
    return [
        ("deadlift", dt.time(0, 6, 0), dt.time(0, 1, 20)),
        ("prepare", dt.time(0, 5, 1), None),
        ("15 pushups", dt.time(0, 0, 31), None),
    ]


def default_stretch_value_rows():
    return [
        ("stretch left hip", dt.time(0, 1, 20), None, None),
        ("neck rolls", dt.time(0, 0, 40), 0.5, 1),
        ("couch stretch", dt.time(0, 2, 0), 1, 4),
    ]


def default_stretch_blocks():
    return [
        (
            "Stretch1",
            ["Name", "Time", "Probability", "Effort"],
            [
                ("stretch left hip", dt.time(0, 1, 20), None, None),
                ("neck rolls", dt.time(0, 0, 40), 0.5, 1),
                ("couch stretch", dt.time(0, 2, 0), 1, 4),
            ],
        ),
        (
            "default_values",
            ["Name", "Time", "Probability", "Effort"],
            [("wrist circles", dt.time(0, 0, 30), None, None)],
        ),
    ]


@pytest.fixture
def workbook_path(tmp_path):
    return build_workbook(tmp_path / "workbook.xlsx")


@pytest.fixture(autouse=True)
def _never_the_real_session_log(monkeypatch, _user_workout_files):
    """No test reads the user's session log. Every module that reads the
    stretch history (the editor for how often you train, the import for N,
    a session for its plan) gets a guard: the log the default settings name,
    and any session log in a folder of the user's (user/, the project root,
    the folder of the file the settings name), reads as no log at all without
    being opened (N = 1); any other path, a test's tmp_path log, is read as
    usual."""
    from homegym import edit, import_xlsx, main, stretch_history
    from homegym.settings import Settings

    real_read = stretch_history.read_stretch_history
    real_log = Settings().session_log_path.resolve()
    folders = _user_folders(_user_workout_files)

    def is_the_users(path) -> bool:
        path = Path(path).resolve()
        return path == real_log or (
            path.parent in folders and path.name.lower().endswith("session_log.sqlite3")
        )

    def guarded(path, now):
        if is_the_users(path):
            return stretch_history.EMPTY
        return real_read(path, now)

    real_checked = stretch_history.read_stretch_history_checked

    def guarded_checked(path, now):
        # The import's read: the project's log reads as one with no session.
        if is_the_users(path):
            return stretch_history.EMPTY, None
        return real_checked(path, now)

    for module in (edit, main):
        monkeypatch.setattr(module, "read_stretch_history", guarded)
    for module in (edit, import_xlsx):
        monkeypatch.setattr(module, "read_stretch_history_checked", guarded_checked)


def _user_folders(user_files) -> set[Path]:
    """The folders of the user's own workout files: the project root,
    user/, and that of the file the settings name."""
    from homegym.settings import PROJECT_ROOT

    files = (*user_files.files, *user_files.from_settings)
    return {PROJECT_ROOT.resolve(), *(Path(f).resolve().parent for f in files)}


@pytest.fixture(autouse=True)
def _never_the_real_settings_json(
    monkeypatch, _user_workout_files, _never_the_user_workout_files
):
    """No test reads or writes a settings.json (or an X.settings.json) beside
    one of the user's own workout files: user/, the project's own folder, and
    the folder of the file the settings name (tests/user_files_guard.py finds
    them). A workout file there has, for every test, no settings file beside
    it: nothing is read, and the editor refuses to save any. On top of that, no
    write of a settings file, a backup of one or a temporary file for one may
    land in such a folder, whoever asks. Everywhere else, a test's tmp_path,
    all is as usual. It asks for the workout files' guard, so that one is in
    place first and this one, with its own message, is the outer of the two."""
    from homegym import settings_json, store

    roots = _user_folders(_user_workout_files)
    real_beside = settings_json.beside
    real_write = store.write_atomically

    def in_root(path) -> bool:
        return Path(path).resolve().parent in roots

    def guarded_beside(source):
        found = real_beside(source)
        return None if found is not None and in_root(found) else found

    def guarded_write(path, text, *args, **kwargs):
        name = Path(path).name.lower()
        if in_root(path) and (name.startswith("settings.") or ".settings." in name):
            raise AssertionError("a test must never write the user's settings.json")
        return real_write(path, text, *args, **kwargs)

    monkeypatch.setattr(settings_json, "beside", guarded_beside)
    monkeypatch.setattr(store, "write_atomically", guarded_write)


@pytest.fixture(autouse=True)
def _never_the_real_voices(monkeypatch):
    """No test asks Windows for its voices: the editor's list of them then
    cannot be read, as on a PC without them. A test that needs a list gives
    the editor its own."""
    from homegym import installed_voices

    monkeypatch.setattr(installed_voices, "installed_voice_names", lambda: None)


@pytest.fixture(autouse=True)
def _never_real_speech(monkeypatch):
    """No test speaks out loud: the engine with Windows' own voice cannot be
    made, and neither can Windows' voice itself, for a test or a module that
    holds the engine from before or goes past it. A test that tries fails, at
    its end: the program may catch what is raised, and then the raise alone
    would go unseen. The list of tries is the fixture's value, for the test
    of this guard. A program a test starts as a process of its own is not
    covered."""
    from homegym import speech

    reached = []

    def refuse(what):
        reached.append(what)
        raise AssertionError("a test must never speak out loud")

    class NoSound:
        def __init__(self):
            refuse("the real voice")

    monkeypatch.setattr(speech, "SapiEngine", NoSound)
    try:
        import win32com.client
    except ImportError:
        pass  # not Windows: no voice to reach
    else:
        for name in ("Dispatch", "DispatchEx"):
            real = getattr(win32com.client, name)

            def dispatch(program, *args, _real=real, **kwargs):
                if str(program).casefold().startswith("sapi."):
                    refuse(f"Windows' {program}")
                return _real(program, *args, **kwargs)

            monkeypatch.setattr(win32com.client, name, dispatch)
    yield reached
    if reached:
        pytest.fail("a test reached " + ", ".join(reached))


@pytest.fixture(autouse=True)
def _never_the_real_start_lock(monkeypatch, tmp_path_factory):
    """No test takes or probes the user's start lock: the lock beside the
    project's own session log is, for every test, a lock in a temporary
    folder instead. A running session of the user's is never refused by a
    test, and a test never waits on it."""
    from homegym import edit, edit_workouts, main, session_lock
    from homegym.settings import Settings

    real_log = Settings().session_log_path.resolve()
    stand_in = tmp_path_factory.getbasetemp() / "start-lock" / "session_log.sqlite3"
    stand_in.parent.mkdir(exist_ok=True)

    def guarded(session_log_path):
        if Path(session_log_path).resolve() == real_log:
            return session_lock.lock_path(stand_in)
        return session_lock.lock_path(session_log_path)

    for module in (edit, edit_workouts, main):
        monkeypatch.setattr(module, "lock_path", guarded)


@pytest.fixture(autouse=True)
def _never_a_window(monkeypatch):
    """No test puts the session's error box or a browser page on the screen.
    A test that reaches one without a stand-in of its own fails, at its end:
    the program catches what a browser raises, so raising alone would go
    unseen. A test about either patches it again with its own recorder. A
    program a test starts as a process of its own is not covered."""
    import webbrowser

    from homegym import edit_workouts, main, start

    reached = []

    def no_box(message):
        reached.append(f"the error box: {message}")

    def no_browser(url, *args, **kwargs):
        reached.append(f"the browser: {url}")
        return True

    # These two took webbrowser.open as a default when they were imported, so
    # a new webbrowser.open does not reach them.
    for function in (
        edit_workouts.main,
        edit_workouts.open_homegym,
    ):
        defaults = function.__defaults__
        assert webbrowser.open in defaults, function
        monkeypatch.setattr(
            function,
            "__defaults__",
            tuple(no_browser if d is webbrowser.open else d for d in defaults),
        )
    monkeypatch.setattr(webbrowser, "open", no_browser)
    monkeypatch.setattr(main, "_show_error_box", no_box)
    monkeypatch.setattr(start, "show_box", no_box)
    yield
    if reached:
        pytest.fail("a test reached a window on the screen: " + "; ".join(reached))


@pytest.fixture(autouse=True)
def _never_the_real_start_menu(monkeypatch):
    """No test makes or removes a shortcut on the user's own Start menu: asking
    Windows for that folder raises, and a test gives a folder of its own."""
    from homegym import start_menu

    def no_folder():
        raise AssertionError("a test must never touch the user's Start menu")

    monkeypatch.setattr(start_menu, "programs_folder", no_folder)
    monkeypatch.setattr(start_menu.main, "__defaults__", (None, no_folder))


@pytest.fixture(scope="session")
def _user_workout_files():
    from tests.user_files_guard import user_workout_files

    return user_workout_files()


@pytest.fixture(autouse=True)
def _never_the_user_workout_files(monkeypatch, tmp_path_factory, _user_workout_files):
    """No test reads WORKOUTS_PATH from the settings file, or writes,
    replaces or removes the project's own workouts.json, in user/ or in the
    root (or the file the settings name), and the backups, the log and the
    settings beside it: every load_settings reads a settings file that does
    not exist, and a write to one of those files raises
    (tests/user_files_guard.py)."""
    from tests.user_files_guard import guard_user_files

    no_settings = tmp_path_factory.getbasetemp() / "no-settings" / "settings"
    guard_user_files(monkeypatch, _user_workout_files, no_settings)


@pytest.fixture(autouse=True)
def _never_the_real_session_message(monkeypatch, tmp_path_factory):
    """No test writes, shows or removes the message the user's own last session
    left for the editor: for every test it is in a temporary folder of its
    own, and there is none to begin with."""
    from homegym import session_message

    folder = tmp_path_factory.mktemp("session-message")
    monkeypatch.setattr(session_message, "MESSAGE_FILE", folder / "last_session.json")


@pytest.fixture(autouse=True)
def _never_the_default_workout_file(monkeypatch, tmp_path_factory):
    """No test reads or makes the project's own workouts.json through the
    default: with WORKOUTS_PATH not set, a session, the editor, the import,
    tidy and convert use first_run.default_workouts(), and for every test
    its two places, user/ and the project root, are two empty folders in a
    temporary folder of its own. The example it is made from is the
    project's, read only."""
    from homegym import first_run

    project = tmp_path_factory.mktemp("default-workouts")
    (project / "user").mkdir()
    monkeypatch.setattr(
        first_run, "DEFAULT_WORKOUTS", project / "user" / "workouts.json"
    )
    monkeypatch.setattr(first_run, "OLD_WORKOUTS", project / "workouts.json")
