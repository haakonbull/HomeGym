"""The installer's checks: one line for each thing, what stops it and what does
not, and that it never changes a workout file that is there. Every part of the
PC is a stand-in: no voice, no port, no Start menu."""

from __future__ import annotations

import builtins
import http.server
import shutil
import stat
import threading

import pytest

from homegym import edit_workouts, first_run, install, start_menu
from homegym.exclusive_server import ExclusiveServer
from homegym.session_lock import SessionLock
from homegym.settings import PROJECT_ROOT, Settings, SettingsError

EXAMPLE_BOOK = PROJECT_ROOT / "examples" / "example_workouts.xlsx"


class Engine:
    """Windows' voices, without a sound."""

    def __init__(self, *names, language="English (United States)"):
        self.names = names
        self.language = language

    def voices(self):
        return [(name, f"id {name}") for name in self.names]

    def set_voice(self, voice_id):
        found = [n for n in self.names if voice_id == f"id {n}"]
        self.names = (*found, *(n for n in self.names if n not in found))

    def voice_name(self):
        return self.names[0]

    def voice_language(self):
        return self.language

    def set_rate(self, rate):
        pass

    def say(self, text):
        raise AssertionError("the installer must make no sound")


ZIRA = "Microsoft Zira Desktop - English (United States)"


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Runs the installer on a PC where all is well, but for what is given."""

    def go(settings=None, engine=None, **parts):
        parts.setdefault("lock", SessionLock(tmp_path / "install.lock"))

        def load():
            if isinstance(settings, Exception):
                raise settings
            return settings or Settings()

        monkeypatch.setattr(install, "load_settings", load)
        said, icons = [], []
        engine = Engine(ZIRA) if engine is None else engine
        code = install.main(
            say=said.append,
            engine=lambda: engine,
            **{
                "session_running": lambda port: False,
                "editor_running": lambda settings: False,
                "free": lambda port: True,
                "make_icon": lambda: icons.append(1),
                **parts,
            },
        )
        return code, "\n".join(said), len(icons)

    return go


def test_a_good_first_run_makes_the_file_and_the_icon(run):
    code, said, icons = run()

    path = first_run.DEFAULT_WORKOUTS  # and not the old place, in the root
    assert (code, icons) == (0, 1)
    assert not first_run.OLD_WORKOUTS.exists()
    assert path.read_bytes() == first_run.EXAMPLE.read_bytes().replace(b"\r\n", b"\n")
    lines = said.splitlines()
    assert lines[0].startswith("OK  Python 3.")
    assert lines[1:-6] == [
        "OK  Your workout file was made from the example:",
        f"    {path}",
        "OK  The workouts and the settings can be read",
        "OK  Your workouts and your training can be saved",
        f"OK  Voice: {ZIRA}",
        f"    {install.CHANGE_VOICE}",
        "OK  The page of the session can open (port 8231)",
        "OK  The page of the editor can open (port 8232)",
        "OK  The HomeGym icon is on the Start menu",
    ]
    how = install.OPEN_THE_EDITOR.splitlines()
    assert lines[-6:] == ["", install.READY, *how, install.AGAIN]


def test_a_workout_file_that_is_there_is_never_changed(run):
    path = first_run.default_workouts()
    text = first_run.EXAMPLE.read_text("utf-8").replace("{", "{ ", 1)
    path.write_text(text, encoding="utf-8", newline="\n")

    code, said, _ = run()

    assert code == 0
    assert "Your workout file is there, and was not changed" in said
    assert path.read_text("utf-8") == text
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_a_file_in_the_old_place_stays_there(run):
    first_run.OLD_WORKOUTS.write_bytes(first_run.EXAMPLE.read_bytes())

    code, said, _ = run()

    assert code == 0
    assert str(first_run.OLD_WORKOUTS) in said
    assert not first_run.DEFAULT_WORKOUTS.exists()


def test_files_in_two_places_stop_it(run):
    for path in (first_run.OLD_WORKOUTS, first_run.DEFAULT_WORKOUTS):
        path.write_bytes(first_run.EXAMPLE.read_bytes())

    code, said, icons = run()

    assert (code, icons) == (1, 0)
    assert "XX  your own files lie in two places" in said
    assert said.endswith(install.NOT_READY)


def test_a_broken_workout_file_stops_it_and_is_left_alone(run):
    path = first_run.default_workouts()
    path.write_text("{ not json", encoding="utf-8")

    code, said, icons = run()

    assert (code, icons) == (1, 0)
    assert "XX  " in said and "workouts.json" in said
    assert path.read_text("utf-8") == "{ not json"


def test_broken_settings_stop_it(run):
    code, said, icons = run(settings=SettingsError("line 3: unknown key"))
    assert (code, icons) == (1, 0)
    assert "XX  line 3: unknown key" in said
    assert not first_run.default_workouts().exists()


def test_a_named_file_that_is_missing_stops_it(run, tmp_path):
    named = tmp_path / "elsewhere.json"
    code, said, icons = run(settings=Settings(workouts_path=named))
    assert (code, icons) == (1, 0)
    assert "elsewhere.json" in said and not named.exists()


def test_the_language_is_said_when_the_name_does_not_hold_it(run):
    _, said, _ = run(engine=Engine("Nora", language="Norwegian Bokmål (Norway)"))
    assert "OK  Voice: Nora, Norwegian Bokmål (Norway)" in said
    _, said, _ = run(engine=Engine("Nora", language=None))
    assert "OK  Voice: Nora\n" in said


def test_a_voice_that_is_not_installed_names_both(run):
    code, said, icons = run(settings=Settings(voice="Hulda"), engine=Engine(ZIRA))
    assert (code, icons) == (0, 1)
    line = next(line for line in said.splitlines() if "Hulda" in line)
    assert line.startswith("!!  ") and ZIRA in line
    assert "ready, but look at the lines marked !!" in said


@pytest.mark.parametrize("broken", [False, True])
def test_no_voice_is_not_ready_but_the_rest_is_done(run, broken):
    engine = Engine()
    if broken:
        engine.voices = lambda: 1 / 0
    code, said, icons = run(engine=engine)
    assert (code, icons) == (1, 1)
    assert "XX  " in said and "The page of the editor can open" in said
    assert "The HomeGym icon is on the Start menu" in said
    assert said.endswith(install.NOT_READY)


def test_homegym_itself_on_the_ports_is_fine(run):
    code, said, _ = run(
        session_running=lambda port: port == 8231,
        editor_running=lambda settings: True,
        free=lambda port: False,
    )
    assert code == 0 and "!!" not in said
    assert "OK  A workout is running now (port 8231)" in said
    assert "OK  The editor is open now (port 8232)" in said


@pytest.mark.parametrize("port, key", [(8231, "WEBVIEW_PORT"), (8232, "EDITOR_PORT")])
def test_another_program_on_a_port_only_warns(run, port, key):
    code, said, icons = run(free=lambda asked: asked != port)
    assert (code, icons) == (0, 1)
    assert said.count("!!  ") == 1
    assert f"!!  Another program uses port {port}" in said
    assert key in said
    # The icon opens the editor, and the editor starts no session without its
    # page, so the end promises neither when it cannot be.
    assert install.OPEN_THE_EDITOR not in said
    assert (install.NO_SESSION_PAGE in said) == (key == "WEBVIEW_PORT")
    assert (install.NO_EDITOR in said) == (key == "EDITOR_PORT")
    without = "the HomeGym icon cannot open the editor. Start workout in"
    assert (without in said) == (key == "EDITOR_PORT")


def test_with_both_ports_taken_only_the_folder_is_promised(run):
    code, said, _ = run(free=lambda port: False)
    assert code == 0 and said.count("!!  ") == 2
    assert install.NO_EDITOR in said and install.NO_SESSION_PAGE not in said


def test_another_folders_editor_is_told_and_not_promised(run):
    def another(settings):
        raise edit_workouts.AnotherEditor("http://127.0.0.1:8232/", "their file", "D")

    code, said, icons = run(editor_running=another)
    assert (code, icons) == (0, 1)
    assert "!!  The HomeGym in another folder is open:\n    D\n" in said
    assert "The editor is open now" not in said and "Another program" not in said
    assert install.NO_EDITOR in said and install.OPEN_THE_EDITOR not in said


# --- What cannot be saved -----------------------------------------------------


def test_the_check_leaves_nothing_and_changes_nothing(run):
    run()
    folder = first_run.DEFAULT_WORKOUTS.parent
    log = folder / "session_log.sqlite3"
    log.write_bytes(b"a log")
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
    code, said, _ = run()
    assert code == 0 and "Your workouts and your training can be saved" in said
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
    assert after == before


@pytest.mark.parametrize(
    "name, loss",
    [
        ("workouts.json", "no change to your workouts would be saved"),
        ("session_log.sqlite3", "no training would be recorded"),
    ],
)
def test_a_read_only_file_is_not_ready(run, name, loss):
    run()
    path = first_run.DEFAULT_WORKOUTS.with_name(name)
    path.touch()
    path.chmod(stat.S_IREAD)
    try:
        code, said, icons = run()
    finally:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
    assert (code, icons) == (1, 1)
    assert (
        f"XX  HomeGym cannot write here, so {loss}:\n    {path} (marked Read-only)\n"
        f"    Right-click the file, choose Properties and take away Read-only.\n"
    ) in said
    assert "Move the HomeGym folder" not in said
    assert said.count("XX  ") == 1 and said.endswith(install.NOT_READY)


def test_the_files_are_not_opened_to_see_it(run, monkeypatch):
    # An open file cannot be replaced on Windows: a save then would fail.
    run()
    path = first_run.DEFAULT_WORKOUTS
    real_open = builtins.open

    def opened(file, *args, **kwargs):
        assert file != path, "the workout file was opened"
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", opened)
    assert install._not_writable(path) is None


@pytest.mark.parametrize("inside", [True, False])
def test_a_folder_that_cannot_be_written_is_said_once(run, monkeypatch, inside):
    run()
    if inside:
        home = first_run.DEFAULT_WORKOUTS.parent.parent
        monkeypatch.setattr(install, "PROJECT_ROOT", home)

    def denied(folder):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(install, "_try_a_file_in", denied)
    code, said, _ = run()
    assert code == 1 and said.count("XX  ") == 1
    folder = first_run.DEFAULT_WORKOUTS.parent
    assert (
        "so no change to your workouts would be saved and no training would be "
        f"recorded:\n    {folder} (Permission denied)" in said
    )
    # Moving HomeGym helps only for what lies in it.
    assert ("Move the HomeGym folder" in said) == inside
    assert ("WORKOUTS_PATH or SESSION_LOG_PATH" in said) == (not inside)


def test_a_log_folder_that_is_not_there_yet_is_not_made(tmp_path):
    log = tmp_path / "logs" / "2026" / "log.sqlite3"
    assert install._not_writable(log) is None
    assert list(tmp_path.iterdir()) == []


# --- Two at once ----------------------------------------------------------------


def test_a_second_one_waits_for_the_first(run, tmp_path):
    first = SessionLock(tmp_path / "install.lock")
    assert first.acquire()
    let_go = threading.Timer(0.3, first.release)
    let_go.start()
    code, said, icons = run()
    let_go.join()
    assert (code, icons) == (0, 1)
    assert said.startswith(install.ANOTHER) and "!!" not in said


def test_one_that_never_ends_is_told(run, tmp_path, monkeypatch):
    monkeypatch.setattr(install, "ANOTHER_WAIT", 0.1)
    with SessionLock(tmp_path / "install.lock") as first:
        assert first.acquire()
        code, said, icons = run()
    assert (code, icons) == (1, 0)
    assert said == f"{install.ANOTHER}\n{install.STILL_ANOTHER}"
    assert run()[0] == 0  # and the lock is let go of after each


def test_with_a_workbook_no_word_is_about_the_editor(run, tmp_path):
    book = tmp_path / "book.xlsx"
    shutil.copyfile(EXAMPLE_BOOK, book)
    data = book.read_bytes()
    # The editor's port does not matter then: the icon opens the workbook.
    code, said, icons = run(
        settings=Settings(workbook_path=book, workouts_path=book),
        free=lambda port: port != 8232,
    )
    assert (code, icons) == (0, 1)
    assert f"OK  Your workbook is there, and was not changed:\n    {book}" in said
    assert "editor" not in said and "!!" not in said
    assert f"set VOICE in {first_run.SETTINGS_FILE}" in said
    assert install.OPEN_THE_WORKBOOK in said
    assert book.read_bytes() == data


def test_a_history_that_is_not_read_is_said(run, monkeypatch):
    asked = []

    def note(settings, source):
        asked.append(settings)
        return "no training history is read: the log is elsewhere"

    monkeypatch.setattr(install.data_files, "log_note", note)
    settings = Settings()
    code, said, icons = run(settings=settings)
    assert (code, icons) == (0, 1)
    assert "!!  No training history is read: the log is elsewhere" in said
    # Asked with the settings as they were read, as a session asks.
    assert asked == [settings]


@pytest.mark.parametrize("there", [True, False])
def test_an_icon_taken_from_another_folder_names_both(run, tmp_path, there):
    other = tmp_path / "Old HomeGym"
    if there:
        other.mkdir()
    code, said, _ = run(make_icon=lambda: other)
    assert code == 0
    assert str(other) in said and str(PROJECT_ROOT) in said
    # A folder that is gone was moved, and this is what to do after that.
    taken = "!!  The HomeGym icon on the Start menu was for another"
    assert (taken in said) == there and ("!!" in said) == there


@pytest.mark.parametrize("before", ["none", "this folder", "another folder"])
def test_the_other_folder_is_read_before_the_icon_is_made(
    monkeypatch, tmp_path, before
):
    other = tmp_path / "Old HomeGym"
    opens = {"none": None, "this folder": PROJECT_ROOT, "another folder": other}
    now = [opens[before]]
    monkeypatch.setattr(start_menu, "programs_folder", lambda: tmp_path)
    monkeypatch.setattr(start_menu, "folder_it_opens", lambda menu: now[0])
    monkeypatch.setattr(start_menu, "add", lambda menu: now.__setitem__(0, "new"))
    assert install._make_icon() == (other if before == "another folder" else None)
    assert now == ["new"]


def test_an_icon_that_cannot_be_made_is_not_ready(run):
    def refused():
        raise OSError("access denied")

    code, said, _ = run(make_icon=refused)
    assert code == 1
    assert "XX  The icon could not be put on the Start menu: access denied" in said


def test_a_shortcut_that_is_not_ours_is_told_in_its_own_words(run):
    def not_ours():
        raise start_menu.NotOurs("another HomeGym is there")

    code, said, _ = run(make_icon=not_ours)
    assert code == 1
    assert "XX  another HomeGym is there" in said


def test_a_port_is_free_until_someone_has_it():
    holder = ExclusiveServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    port = holder.server_address[1]
    try:
        assert install.port_free(port) is False
    finally:
        holder.server_close()
    assert install.port_free(port) is True
    assert install.port_free(port) is True  # let go of again
