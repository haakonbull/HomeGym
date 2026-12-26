"""The end of a session, and «Stop HomeGym» in the editor.

A session that ends or is stopped saves first, then sees to it that the
editor answers, then sends its page there, and ends whatever comes of it. The
editor's X ends the editor, and a session that runs. Every server here binds
port 0, no real editor or session is started, no browser opens and nothing
speaks."""

from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import json
import re
import socket
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

import homegym.main as main_module
from homegym import edit, first_run, session_lock, session_message, store
from homegym.edit_workouts import AnotherEditor, EditorNotStarted
from homegym.runner import RealClock
from homegym.settings import Settings
from homegym.webview import (
    EDITOR_FAILED,
    EDITOR_OPENING,
    EDITOR_READY,
    NEXT_TIME_TOKEN_HEADER,
    Ending,
    SessionServer,
    compute_view,
    render_page,
)
from tests.unit.test_main_next_time import FakeSpeaker, FastClock, document
from tests.unit.test_webview_next_time import plan

START = dt.datetime(2026, 12, 23, 18, 0)
# The box itself, from before the tests' guard: only with a fake Windows under it.
REAL_BOX = main_module._show_error_box
EDITOR = "http://127.0.0.1:1/"  # never asked: every look for it is a fake


def ask(url, method="GET", path="/", headers=None, body=None):
    host = url.removeprefix("http://").strip("/")
    conn = http.client.HTTPConnection(host, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read().decode("utf-8"), response.headers
    finally:
        conn.close()


class Page(threading.Thread):
    """Stands in for the open page: asks /state as it does, until there is
    nothing more to wait for, and may do something first."""

    def __init__(self, url, first=None):
        super().__init__(daemon=True)
        self.url, self.first, self.states = url, first, []

    def poll(self):
        if not self.states:  # the page is loaded, and knows its run
            page = ask(self.url)[1]
            self.run_id = re.search(r'const RUN_ID = "([^"]+)";', page)[1]
        path = f"/state?page={self.run_id}"
        self.states.append(json.loads(ask(self.url, path=path)[1]))
        return self.states[-1]["ending"]

    def run(self):
        try:
            if self.first is not None:
                self.first(self.url)
            while not ((over := self.poll()) and over["settled"]):
                time.sleep(0.02)
        except OSError:
            pass  # the session is gone


@pytest.fixture
def session(tmp_path, monkeypatch):
    """Runs one session with the real view on a free port. Returns what
    happened, in order, and the page."""
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8")

    def run(
        *,
        clock=FastClock,
        first=None,
        page_open=True,
        running=lambda settings: False,
        starts=lambda settings, timeout: EDITOR,
        source=path,
        speaker=FakeSpeaker,
        window=False,
        port=0,
    ):
        events, pages = [], []
        run.boxes = []
        settings = Settings(
            **{
                "workouts_path" if source.suffix == ".json" else "workbook_path": source
            },
            session_log_path=tmp_path / "log.sqlite3",
            webview_port=port,
        )

        def look(asked):
            events.append("look")
            return running(asked)

        def start(asked, timeout):
            events.append("start")
            return starts(asked, timeout)

        def opened(url):
            if page_open:
                page = Page(url, first)
                page.poll()
                pages.append(page)
                page.start()

        real_save, real_stop = main_module._save_next_times, SessionServer.stop
        real_finish = main_module.SessionLog.finish

        def save(*args, **kwargs):
            real_save(*args, **kwargs)
            events.append("saved")

        def finish(log, at):
            real_finish(log, at)
            events.append("logged")

        def stop(server):
            events.append("closed")
            real_stop(server)

        monkeypatch.setattr(main_module, "load_settings", lambda: settings)
        monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker())
        monkeypatch.setattr(main_module, "_show_error_box", run.boxes.append)
        monkeypatch.setattr(main_module, "_console_is_visible", lambda: window)
        monkeypatch.setattr(main_module, "RealClock", clock)
        monkeypatch.setattr(main_module, "open_in_browser", opened)
        monkeypatch.setattr(main_module, "editor_running", look)
        monkeypatch.setattr(main_module, "start_editor", start)
        monkeypatch.setattr(main_module, "_save_next_times", save)
        monkeypatch.setattr(main_module.SessionLog, "finish", finish)
        monkeypatch.setattr(SessionServer, "stop", stop)
        monkeypatch.setattr(main_module, "PAGE_WAIT", 2.0)
        try:
            code = main_module.main(["--seed", "1"])
        except KeyboardInterrupt:
            code = "interrupted"
        for page in pages:
            page.join(5)
        return code, events, pages[0] if pages else None

    return run


def press_stop(url):
    assert ask(url, "POST", "/stop")[0] == 303


# --- The end of a session --------------------------------------------------------


def test_a_session_that_ends_saves_first_and_then_opens_the_editor(session):
    code, events, page = session()
    assert code == 0
    assert events == ["logged", "saved", "look", "start", "closed"]
    last = page.states[-1]
    assert last["finished"] is True
    assert last["ending"] == Ending(False, EDITOR_READY, EDITOR).to_dict()
    assert last["ending"]["heading"] == "Session finished"


def test_a_stop_goes_the_same_way_and_is_not_logged_as_finished(session):
    code, events, page = session(clock=RealClock, first=press_stop)
    assert code == 0
    assert events == ["saved", "look", "start", "closed"]
    last = page.states[-1]["ending"]
    assert last["heading"] == "Workout cancelled"
    # No exercise was finished, so none is said to be saved.
    assert last["text"] == "Opening the editor…"
    assert last["url"] == EDITOR


SAVED = "The exercises you finished are saved."


def cancel_after(name):
    """A speaker that presses «cancel workout» as it says ``name``."""

    opened, urls = threading.Event(), []

    class Voice(FakeSpeaker):
        def say(self, said):
            if said == name:
                assert opened.wait(10)
                press_stop(urls[0])

    def first(url):
        urls.append(url)
        opened.set()

    return Voice, first


def cancelled_at(session, name, **how):
    speaker, first = cancel_after(name)
    return session(clock=StoppableClock, speaker=speaker, first=first, **how)


def test_a_cancelled_workout_says_what_is_saved(session, tmp_path):
    _, events, page = cancelled_at(session, "squat")
    assert "logged" not in events
    assert rows(tmp_path, "SELECT name FROM completed_exercises") == [("prepare",)]
    last = page.states[-1]["ending"]
    assert last["heading"] == "Workout cancelled"
    assert last["text"] == f"{SAVED} Opening the editor…"
    # Never before the log is written to its end.
    for state in page.states:
        ending = state["ending"]
        if ending and SAVED in ending["text"]:
            assert state["next_time"]["closed"] is True


def test_with_a_workbook_the_cancelled_workout_says_so_too(session, workbook_path):
    speaker, first = cancel_after("deadlift")
    _, _, page = session(
        clock=StoppableClock, speaker=speaker, first=first, source=workbook_path
    )
    last = page.states[-1]["ending"]
    assert last["heading"] == "Workout cancelled"
    assert last["text"].endswith("You can close this tab.")


def test_exercises_a_log_did_not_take_are_not_said_to_be_saved(session, monkeypatch):
    real = main_module.SessionLog._write

    def locked(log, op, **how):
        if op.__qualname__.startswith("SessionLog.record_exercise"):
            how_it_fails = sqlite3.OperationalError("database is locked")

            def op(conn):
                raise how_it_fails

        real(log, op, **how)

    monkeypatch.setattr(main_module.SessionLog, "_write", locked)
    _, _, page = cancelled_at(session, "squat")
    last = page.states[-1]["ending"]
    assert last["heading"] == "Workout cancelled" and SAVED not in last["text"]


def test_a_workout_that_came_to_its_end_is_not_cancelled_by_a_late_click(
    session, monkeypatch
):
    seen = []

    def late(settings):
        assert opened.wait(10)
        # The log and the times are written, and the page looks for an editor.
        press_stop(url[0])
        seen.append(json.loads(ask(url[0], path="/state")[1])["ending"])
        return True

    opened, url = threading.Event(), []

    def first(address):
        url.append(address)
        opened.set()

    _, events, page = session(first=first, running=late)
    assert events[0] == "logged"
    for ending in (*seen, page.states[-1]["ending"]):
        assert ending["heading"] == "Session finished" and SAVED not in ending["text"]


def test_only_the_button_cancels():
    assert Ending(True).heading == "Session stopped"  # Ctrl+C, or an error
    lost = Ending(True, EDITOR_READY, EDITOR, why="No voice.", cancelled=True)
    assert (lost.heading, lost.text) == ("Session stopped", "No voice.")
    both = Ending(True, quit=True, cancelled=True, saved=True)
    assert (both.heading, both.text) == (
        "HomeGym is stopped",
        "You can close this tab.",
    )


def test_an_editor_that_is_there_is_used_as_it_is(session):
    _, events, page = session(running=lambda settings: True)
    assert "start" not in events
    assert page.states[-1]["ending"]["url"] == "http://127.0.0.1:8232/"


def test_the_editor_gets_fifteen_seconds(session):
    waits = []

    def start(settings, timeout):
        waits.append(timeout)
        return EDITOR

    session(starts=start)
    assert waits == [15.0]


def test_an_editor_that_does_not_start_costs_nothing(session, capsys):
    def fails(settings, timeout):
        raise EditorNotStarted("no such thing")

    code, events, page = session(starts=fails)
    assert code == 0
    assert events == ["logged", "saved", "look", "start", "closed"]
    assert page.states[-1]["ending"] == Ending(False, EDITOR_FAILED).to_dict()
    assert "Double-click Edit workouts" in page.states[-1]["ending"]["text"]
    assert "the editor was not opened: no such thing" in capsys.readouterr().out


def test_another_folders_editor_is_named_and_not_gone_to(session):
    def another(settings):
        raise AnotherEditor(EDITOR, "their file", "C:\\Old <HomeGym>")

    code, events, page = session(running=another)
    assert code == 0
    assert "start" not in events
    said = page.states[-1]["ending"]
    assert (said["editor"], said["url"]) == (EDITOR_FAILED, None)
    assert "in another folder is open, C:\\Old <HomeGym>. Stop that one" in said["text"]
    ending = Ending(False, EDITOR_FAILED, failed=said["text"])
    shown = render_page(view(), ending=ending)
    assert "C:\\Old &lt;HomeGym&gt;" in shown and "<HomeGym>" not in shown


def test_the_link_of_a_session_that_died_promises_no_folder():
    page = render_page(view(), editor_url=EDITOR)
    lost = page[page.index("function showLost") : page.index("const stopForm")]
    assert "the editor that is open may be another one's" in lost
    assert '"Go to the editor that is open"' in lost


def test_an_editor_that_hangs_does_not_keep_the_session(session, monkeypatch):
    monkeypatch.setattr(main_module, "EDITOR_WAIT", 0.2)
    monkeypatch.setattr(main_module, "EDITOR_GRACE", 0.2)
    held = threading.Event()
    try:
        code, events, page = session(running=lambda settings: held.wait(30))
    finally:
        held.set()
    assert code == 0
    assert events[:2] == ["logged", "saved"] and events[-1] == "closed"
    assert page.states[-1]["ending"]["editor"] == EDITOR_FAILED


def test_with_no_page_open_no_editor_is_started(session):
    code, events, _ = session(page_open=False)
    assert code == 0
    assert events == ["logged", "saved", "closed"]


def test_ctrl_c_opens_nothing_and_still_saves(session, monkeypatch):
    class Interrupted(FastClock):
        def sleep(self, seconds, wake=None):
            raise KeyboardInterrupt

    # The page asks while the times are written: it says stopped, and that is
    # all there is to wait for.
    seen = []
    real_save = main_module._save_next_times

    def save(*args, **kwargs):
        port = servers[0]._bound_address()[1]
        seen.append(
            json.loads(ask(f"http://127.0.0.1:{port}/", path="/state")[1])["ending"]
        )
        real_save(*args, **kwargs)

    servers = []
    real_start = SessionServer.start

    def start(server):
        servers.append(server)
        return real_start(server)

    monkeypatch.setattr(SessionServer, "start", start)
    monkeypatch.setattr(main_module, "_save_next_times", save)
    code, events, _ = session(clock=Interrupted)
    assert code == "interrupted"
    assert events == ["saved", "closed"]
    assert seen == [Ending(True).to_dict()]


def test_a_stop_shows_at_once_while_the_voice_still_speaks(session):
    started, speaking, seen = threading.Event(), threading.Event(), {}

    class Slow(FakeSpeaker):
        def say(self, name):
            started.set()
            assert speaking.wait(10)

    def stop(url):
        assert started.wait(10)  # a stop before the first word ends at once
        press_stop(url)
        port = int(url.rstrip("/").rsplit(":", 1)[1])
        seen["running"] = edit.session_running(port)
        seen["ending"] = edit.session_ending(port)
        seen["state"] = json.loads(ask(url, path="/state")[1])
        speaking.set()

    session(clock=RealClock, first=stop, speaker=Slow)
    assert seen["running"] is False and seen["ending"] is True
    assert seen["state"]["ending"]["editor"] == EDITOR_OPENING


def test_a_session_on_a_workbook_has_no_editor(session, workbook_path):
    _, events, page = session(source=workbook_path)
    assert "look" not in events and "start" not in events
    assert page.states[-1]["ending"]["text"] == "You can close this tab."
    assert page.states[-1]["ending"]["url"] is None


@pytest.fixture
def workbook_path(tmp_path):
    from tests.conftest import build_workbook

    return build_workbook(tmp_path / "book.xlsx") or tmp_path / "book.xlsx"


def test_a_new_session_waits_for_one_that_is_ending(session, monkeypatch, tmp_path):
    lock = session_lock.SessionLock(
        session_lock.lock_path(
            main_module.data_files.lock_log(
                Settings(session_log_path=tmp_path / "log.sqlite3")
            )
        )
    )
    assert lock.acquire()
    monkeypatch.setattr(main_module, "START_LOCK_WAIT", 0.05)
    asked = []

    def ending(port):
        asked.append(port)
        threading.Timer(0.3, lock.release).start()
        return True

    monkeypatch.setattr(main_module, "session_ending", ending)
    code, events, _ = session()
    assert code == 0 and asked == [0]
    assert "logged" in events


def test_a_new_session_does_not_wait_for_one_that_runs(session, monkeypatch, tmp_path):
    lock = session_lock.SessionLock(
        session_lock.lock_path(
            main_module.data_files.lock_log(
                Settings(session_log_path=tmp_path / "log.sqlite3")
            )
        )
    )
    assert lock.acquire()
    monkeypatch.setattr(main_module, "START_LOCK_WAIT", 0.05)
    monkeypatch.setattr(main_module, "session_ending", lambda port: False)
    try:
        code, events, _ = session()
    finally:
        lock.release()
    assert (code, events) == (1, [])


# --- The page ----------------------------------------------------------------------


def view():
    return compute_view(plan(), START, START)


def test_the_page_shows_the_end_and_asks_again_without_scripts():
    page = render_page(view(), ending=Ending(True, EDITOR_OPENING, cancelled=True))
    assert '<body class="over">' in page
    assert '<div id="current">Workout cancelled</div>' in page
    assert '<span id="ending-text">Opening the editor…</span>' in page
    assert '<noscript><meta http-equiv="refresh" content="1"></noscript>' in page
    # A stop leaves the plan where it was: the lines ahead are not done.
    assert 'class="plan-row done"' not in page


def test_a_running_page_shows_no_end():
    page = render_page(view(), editor_url=EDITOR)
    assert "<body>" in page
    assert '<div id="ending" hidden>' in page
    assert "http-equiv" not in page
    assert f'const EDITOR_URL = "{EDITOR}";' in page


def test_without_scripts_the_page_is_sent_on_when_the_editor_is_ready():
    server = SessionServer(
        view, port=0, ending=lambda: Ending(True, EDITOR_READY, EDITOR)
    )
    url = server.start()
    try:
        status, _, headers = ask(url)
        assert (status, headers["Location"]) == (303, EDITOR)
        assert server.wait_until_told(2)  # noted just after the answer is sent
    finally:
        server.stop()


def test_only_the_page_counts_as_told_and_as_open():
    ending = [None]
    server = SessionServer(view, port=0, ending=lambda: ending[0])
    url = server.start()
    try:
        ending[0] = Ending(True, EDITOR_READY, EDITOR)
        ask(url, path="/state")  # as the editor and the icon ask
        assert not server.page_is_open() and not server.wait_until_told(0)
        ending[0] = Ending(True, EDITOR_OPENING)
        ask(url, path="/state?page=an-earlier-session")
        ask(url, path="/?quit")  # as quit_session reads the token
        assert not server.page_is_open() and not server.wait_until_told(0)
        ask(url, path=f"/state?page={server.run_id}")
        assert server.page_is_open() and not server.wait_until_told(0)
        ending[0] = Ending(True, EDITOR_READY, EDITOR)
        ask(url, path="/state?page=an-earlier-session")
        ask(url, path="/?quit")
        assert not server.wait_until_told(0)
        ask(url, path=f"/state?page={server.run_id}")
        assert server.wait_until_told(2)  # noted just after the answer is sent
    finally:
        server.stop()


@pytest.mark.parametrize("key", ["workouts_path", "workbook_path"])
def test_configure_workouts_opens_the_workbook_the_session_reads(
    monkeypatch, tmp_path, key
):
    book, opened, made = tmp_path / "mine.xlsx", [], {}
    book.write_bytes(b"")

    class Server:
        def __init__(self, view_provider, **kwargs):
            made.update(kwargs)

        def start(self):
            return EDITOR

    monkeypatch.setattr(main_module, "SessionServer", Server)
    monkeypatch.setattr(main_module, "open_in_browser", lambda url: None)
    monkeypatch.setattr(
        "homegym.open_workbook.default_opener", lambda: lambda path: opened.append(path)
    )
    live = main_module._LiveSession(plan=plan(), started=START, display_started=START)
    main_module._start_session_view(
        live, Settings(**{key: book}), dt.datetime.now, main_module.Control()
    )
    assert made["open_workbook"]() == 0
    assert opened == [book]


# --- A voice that fails --------------------------------------------------------------

DEVICE = "The voice could not be played: no sound device."


def voice(fails=(), heard=None):
    """A speaker that cannot say what is in ``fails``; "all" is everything."""

    class Voice(FakeSpeaker):
        def say(self, name):
            if fails == "all" or name in fails:
                raise OSError(5, "no sound device.")
            if heard is not None:
                heard.append(name)

    return Voice


class StoppableClock(FastClock):
    """No wait takes time, and a stop ends one as it does with the real clock."""

    def sleep(self, seconds, wake=None):
        return super().sleep(seconds, wake) or bool(wake and wake.is_set())


def rows(tmp_path, query):
    with contextlib.closing(sqlite3.connect(tmp_path / "log.sqlite3")) as db:
        return db.execute(query).fetchall()


@pytest.mark.parametrize("window", [True, False])
def test_a_voice_that_cannot_be_opened_is_told_and_nothing_starts(
    session, tmp_path, capsys, window
):
    def no_voice():
        raise OSError(5, "no sound device.")

    code, events, page = session(speaker=no_voice, window=window)
    assert (code, events, page) == (1, [], None)
    assert session.boxes == ([] if window else [f"error: {DEVICE}"])
    assert f"error: {DEVICE}" in capsys.readouterr().err
    assert not (tmp_path / "log.sqlite3").exists()


def test_the_lock_is_let_go_before_the_box(session, monkeypatch, tmp_path):
    free = []
    lock = session_lock.lock_path(tmp_path / "log.sqlite3")
    real_report = main_module._report_startup_error

    def report(message):
        free.append(session_lock.is_free(lock))
        real_report(message)

    monkeypatch.setattr(main_module, "_report_startup_error", report)
    session(speaker=voice("all"))
    assert free == [True]


@pytest.mark.parametrize("window", [True, False])
def test_a_voice_that_is_lost_stops_the_session_as_a_stop_does(
    session, tmp_path, window
):
    # «prepare» is said, and then the voice is gone, also for the stand-in.
    fails = {"squat", main_module.STAND_IN}
    code, events, page = session(
        clock=StoppableClock, speaker=voice(fails), window=window
    )
    assert code == 1
    assert events == ["saved", "look", "start", "closed"]
    why = f"{DEVICE} {main_module.STOPPED_FOR_THE_VOICE}"
    assert session.boxes == ([] if window else [f"error: {why}"])
    # What was done is in the log, and the session is not finished there.
    assert rows(tmp_path, "SELECT ended_at FROM sessions") == [(None,)]
    assert rows(tmp_path, "SELECT name FROM completed_exercises") == [("prepare",)]
    # The page stays and says so, with the way to the editor.
    last = page.states[-1]["ending"]
    assert last["heading"] == "Session stopped"
    assert last["text"] == why
    assert last["url"] == EDITOR and last["stay"] is True


def test_one_name_the_voice_cannot_say_does_not_end_the_session(
    session, tmp_path, capsys
):
    heard = []
    code, events, page = session(speaker=voice({"prepare"}, heard))
    assert code == 0 and session.boxes == []
    assert heard[:2] == [main_module.STAND_IN, "squat"]
    assert events[0] == "logged"
    assert rows(tmp_path, "SELECT name FROM completed_exercises")[0] == ("prepare",)
    assert page.states[-1]["ending"]["stay"] is False
    assert f"«prepare» was not spoken. {DEVICE}" in capsys.readouterr().out


def test_a_voice_lost_at_the_finish_leaves_the_session_whole(session, tmp_path):
    fails = {main_module.FINISH_ANNOUNCEMENT, main_module.STAND_IN}
    code, events, page = session(speaker=voice(fails))
    assert code == 1 and events[0] == "logged"
    assert session.boxes == [f"error: {DEVICE}"]
    assert rows(tmp_path, "SELECT ended_at FROM sessions") != [(None,)]
    assert page.states[-1]["ending"]["heading"] == "Session finished"


def test_a_page_loaded_after_the_fault_stays_too():
    why = Ending(True, EDITOR_READY, EDITOR, why=DEVICE)
    server = SessionServer(view, port=0, ending=lambda: why)
    url = server.start()
    try:
        status, page, _ = ask(url)
    finally:
        server.stop()
    assert status == 200 and DEVICE in page
    assert f'<a id="ending-link" href="{EDITOR}">' in page
    assert Ending(True, EDITOR_FAILED, why=DEVICE).text.startswith(f"{DEVICE} The ed")


# --- A training log that cannot be written -------------------------------------------


@pytest.fixture
def no_log(tmp_path):
    """The log's path is a folder, so nothing can be recorded there."""
    (tmp_path / "log.sqlite3").mkdir()


def left_for(tmp_path):
    return session_message.read(tmp_path / "workouts.json")


NOT_RECORDED = "This training was not recorded: unable to open database file."


@pytest.mark.parametrize("window", [True, False])
def test_a_training_that_is_not_recorded_is_told_in_the_editor(
    session, no_log, tmp_path, window
):
    code, events, _ = session(window=window)
    assert code == 0 and session.boxes == []
    said = left_for(tmp_path)
    assert said["log"].startswith(NOT_RECORDED)
    assert str(tmp_path / "log.sqlite3") in said["log"]
    assert "Close any program" in said["log"]
    assert said["changed"] == said["not_saved"] == [] and said["failure"] is None


@pytest.mark.parametrize("window", [True, False])
@pytest.mark.parametrize("how", ["no page", "no editor", "no message"])
def test_with_no_editor_to_say_it_the_session_does(
    session, no_log, tmp_path, monkeypatch, capsys, window, how
):
    def fails(*args, **kwargs):
        raise OSError("no such thing")

    if how == "no message":
        monkeypatch.setattr(session_message, "leave", fails)
    given = {"no page": {"page_open": False}, "no editor": {"starts": fails}}
    code, _, _ = session(window=window, **given.get(how, {}))
    # 1 keeps the black window open, so the text there can be read.
    assert code == 1
    assert NOT_RECORDED in capsys.readouterr().err
    assert len(session.boxes) == (0 if window else 1)
    assert all(NOT_RECORDED in box for box in session.boxes)
    # The next editor says it too, when the message could be left.
    assert (left_for(tmp_path) is None) is (how == "no message")


def test_the_times_are_saved_also_when_the_training_is_not(session, no_log, tmp_path):
    def plus(url):
        page = ask(url)[1]
        token = re.search(r'const NEXT_TIME_TOKEN = "([^"]+)";', page)[1]
        lines = json.loads(ask(url, path="/state")[1])["next_time"]["lines"]
        line = next(i for i, x in enumerate(lines) if x is not None)
        body = json.dumps({"line": line, "delta": 15, "version": 0})
        headers = {
            "Origin": url.rstrip("/"),
            NEXT_TIME_TOKEN_HEADER: token,
            "Content-Type": "application/json",
        }
        assert ask(url, "POST", "/next-time", headers, body)[0] == 200
        press_stop(url)

    code, _, _ = session(clock=RealClock, first=plus)
    assert code == 0
    said = left_for(tmp_path)
    assert said["log"].startswith(NOT_RECORDED)
    assert len(said["changed"]) == 1 and said["failure"] is None


def test_a_workbooks_session_tells_it_itself(session, no_log, workbook_path):
    code, _, _ = session(source=workbook_path)
    assert code == 1 and NOT_RECORDED in session.boxes[0]
    assert not session_message.MESSAGE_FILE.exists()


@pytest.mark.parametrize("window", [True, False])
@pytest.mark.parametrize("page_open", [True, False])
def test_a_lost_voice_and_a_lost_log_are_both_told(
    session, no_log, capsys, page_open, window
):
    # Also with the page open: it stays, so it shows no message of the editor's.
    code, _, _ = session(speaker=voice("all"), page_open=page_open, window=window)
    assert code == 1
    said = capsys.readouterr().err if window else session.boxes[0]
    assert DEVICE in said and NOT_RECORDED in said


@pytest.mark.parametrize("window", [True, False])
def test_a_page_that_never_heard_of_the_end_has_told_nobody(
    session, no_log, monkeypatch, capsys, window
):
    # A tab in the background: open, but it asks only once a minute.
    gone = threading.Event()

    def asks_no_more(url):
        gone.set()
        raise OSError

    monkeypatch.setattr(SessionServer, "page_is_open", lambda server: gone.wait(5))
    monkeypatch.setattr(SessionServer, "wait_until_told", lambda server, wait: False)
    code, _, _ = session(first=asks_no_more, window=window)
    assert code == 1
    said = capsys.readouterr().err if window else session.boxes[0]
    assert NOT_RECORDED in said


def test_the_box_opens_in_front_of_the_browser(monkeypatch):
    import ctypes

    shown = []
    user32 = SimpleNamespace(MessageBoxW=lambda *how: shown.append(how))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32))
    REAL_BOX("why")
    # The error icon, set in the foreground, on top of the others.
    assert shown == [(None, "why", "HomeGym", 0x10 | 0x10000 | 0x40000)]


def test_a_preview_records_nothing_and_says_nothing_of_it(tmp_path):
    assert main_module._PreviewLog().trouble is None


# --- Another program on the session's port -------------------------------------------


@pytest.fixture
def taken_port():
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        yield other.getsockname()[1]


def test_a_session_with_no_window_does_not_start_without_its_page(
    session, tmp_path, taken_port
):
    heard = []
    code, events, _ = session(speaker=voice(heard=heard), port=taken_port)
    assert (code, events, heard) == (1, [], [])
    assert session.boxes == [f"error: {first_run.session_port_taken(taken_port)}"]
    assert f"port {taken_port}" in session.boxes[0]
    assert not (tmp_path / "log.sqlite3").exists()


def test_a_session_in_a_window_goes_on_without_its_page(session, taken_port, capsys):
    code, events, _ = session(port=taken_port, window=True)
    assert code == 0 and events == ["logged", "saved"]
    assert "the session still runs" in capsys.readouterr().out


@pytest.mark.parametrize(
    "handle, name, shown, visible",
    [
        (0, "", False, False),  # no console at all
        (7, "ConsoleWindowClass", False, False),  # the silent launcher
        (7, "ConsoleWindowClass", True, True),
        (7, "PseudoConsoleWindow", False, True),  # Windows Terminal
    ],
)
def test_a_terminal_that_draws_the_console_itself_is_a_window(
    monkeypatch, handle, name, shown, visible
):
    import ctypes

    def class_name(hwnd, buffer, size):
        buffer.value = name

    user32 = SimpleNamespace(
        GetClassNameW=class_name, IsWindowVisible=lambda hwnd: shown
    )
    kernel32 = SimpleNamespace(GetConsoleWindow=lambda: handle)
    monkeypatch.setattr(
        ctypes, "windll", SimpleNamespace(user32=user32, kernel32=kernel32)
    )
    assert main_module._console_is_visible() is visible


# --- «Stop HomeGym» in the editor ----------------------------------------------------


@pytest.fixture
def workouts(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8")
    return path


@pytest.fixture
def editor(workouts, tmp_path):
    servers = []

    def make(session_port, **kwargs):
        kwargs.setdefault("main_editor", True)
        settings = Settings(
            workouts_path=workouts, session_log_path=tmp_path / "log.sqlite3"
        )
        server = edit.EditServer(
            workouts,
            settings,
            port=0,
            session_port=session_port,
            session_settings=lambda: settings,
            end_wait=kwargs.pop("end_wait", 0.3),
            **kwargs,
        )
        server.start()
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.stop()


def press_x(server, **headers):
    sent = {"Origin": server.url.rstrip("/"), "X-Edit-Token": server.token}
    sent.update(headers)
    sent = {k: v for k, v in sent.items() if v is not None}
    status, body, _ = ask(server.url, "POST", "/api/quit", sent)
    return status, json.loads(body)


@pytest.fixture
def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def running_session():
    """A session's view that runs until it is told to stop."""
    told = []
    server = SessionServer(
        view,
        port=0,
        stop=lambda: told.append("stop"),
        ending=lambda: Ending(True, quit=True) if told else None,
        quit_all=lambda: told.append("quit"),
    )
    server.start()
    yield server, told
    server.stop()


def test_x_ends_the_editor(editor, free_port):
    server = editor(free_port)
    assert press_x(server) == (200, {"stopped": True, "all": True})
    assert server.quit_asked.wait(2)


def test_x_ends_a_running_session_too(editor, running_session):
    session, told = running_session
    port = session._bound_address()[1]
    server = editor(port)
    assert press_x(server)[0] == 200
    assert told == ["quit"]
    assert not edit.session_running(port)
    assert server.quit_asked.wait(2)


def test_a_session_stopped_from_the_editor_saves_and_opens_no_editor(session):
    def quit_from_the_editor(url):
        assert edit.quit_session(int(url.rstrip("/").rsplit(":", 1)[1]))

    code, events, page = session(clock=RealClock, first=quit_from_the_editor)
    assert code == 0
    assert events == ["saved", "closed"]
    over = page.states[-1]["ending"]
    assert (over["heading"], over["text"]) == (
        "HomeGym is stopped",
        "You can close this tab.",
    )


def test_x_ends_the_editor_also_when_its_answer_is_lost(
    editor, running_session, monkeypatch
):
    session, told = running_session
    server = editor(session._bound_address()[1])

    def lost(handler, status, body):
        raise ConnectionResetError("the page is gone")

    monkeypatch.setattr(server._httpd.RequestHandlerClass, "_json", lost)
    with pytest.raises((OSError, http.client.HTTPException)):
        press_x(server)
    assert told == ["quit"]
    assert server.quit_asked.wait(2)


def test_x_does_not_wait_for_the_voice_check(editor, free_port):
    speaking, done = threading.Event(), threading.Event()

    def play(settings):
        speaking.set()
        done.wait(10)
        return "a voice", True

    server = editor(free_port, voice_player=play)
    check = threading.Thread(target=server.check_voice, args=({},))
    check.start()
    try:
        assert speaking.wait(5)
        assert press_x(server)[0] == 200
        assert server.quit_asked.wait(1) and check.is_alive()
    finally:
        done.set()
        check.join(5)


def test_an_editor_beside_the_main_one_stops_only_itself(editor, running_session):
    session, told = running_session
    server = editor(session._bound_address()[1], main_editor=None)
    assert press_x(server) == (200, {"stopped": True, "all": False})
    assert told == []
    assert server.quit_asked.wait(2)


def test_a_session_that_cannot_be_told_stops_nothing(
    editor, running_session, monkeypatch
):
    session, told = running_session
    monkeypatch.setattr(edit, "quit_session", lambda port: False)
    server = editor(session._bound_address()[1])
    status, body = press_x(server)
    assert status == 502 and "could not be stopped" in body["error"]
    assert not server.quit_asked.is_set() and told == []


def test_a_session_on_its_way_in_is_not_left_behind(editor, free_port):
    class Starting:
        def poll(self):
            return None

    server = editor(free_port, starter=lambda command: Starting())
    server._started = Starting()
    status, body = press_x(server)
    assert status == 409 and "is starting" in body["error"]
    assert "press OK in it" in body["error"]  # it may wait in its message box
    assert not server.quit_asked.is_set()


def hold_the_lock(server):
    log = main_module.data_files.lock_log(server._session_settings())
    lock = session_lock.SessionLock(session_lock.lock_path(log))
    assert lock.acquire()
    return lock


def test_a_launchers_session_with_only_the_lock_is_not_left_behind(editor, free_port):
    # It holds the lock and has no port yet, and this editor did not start it.
    server = editor(free_port)
    lock = hold_the_lock(server)
    try:
        status, body = press_x(server)
    finally:
        lock.release()
    assert status == 409 and "is starting" in body["error"]
    # Or it runs in its window without a page: how it is stopped there.
    assert "If it runs in a black window" in body["error"]
    assert "press Ctrl+C there" in body["error"]
    assert not server.quit_asked.is_set()
    # Nothing was stopped, so Start is on again.
    assert server._quitting is False


def test_x_while_a_start_from_the_editor_is_on_its_way_in(editor, free_port):
    # It holds the lock and has no window: it is starting, and the advice for
    # a black window is only for one that has it.
    class Starting:
        def poll(self):
            return None

    server = editor(free_port)
    server._started = Starting()
    lock = hold_the_lock(server)
    try:
        status, body = press_x(server)
    finally:
        lock.release()
    assert status == 409
    assert body["error"].startswith(
        "A workout is starting or ending. Try again in a moment. If it runs in a "
    )
    assert not server.quit_asked.is_set()


def test_a_session_that_comes_up_while_x_waits_is_told(editor, free_port):
    told = []
    session = SessionServer(
        view,
        port=free_port,
        ending=lambda: None,
        quit_all=lambda: told.append("quit"),
    )
    server = editor(free_port, end_wait=5)
    lock = hold_the_lock(server)
    threading.Timer(0.4, session.start).start()
    try:
        assert press_x(server)[0] == 200
    finally:
        lock.release()
        session.stop()
    assert told == ["quit"]


@pytest.mark.parametrize("x_first", [True, False])
def test_start_and_x_at_once_leave_no_session_untold(editor, free_port, x_first):
    # The start is held in the moment before its process is known. X comes
    # then: it waits for the start, sees the session and says so. When X was
    # first, the start starts nothing.
    starting, go_on = threading.Event(), threading.Event()
    started, answers = [], {}

    class Process:
        def poll(self):
            return None

    def starter(command):
        starting.set()
        assert go_on.wait(5)
        started.append(command)
        return Process()

    server = editor(free_port, starter=starter)
    if x_first:
        server._quitting = True
        with pytest.raises(edit._Refused):
            server.start_session()
        assert started == []
        return
    start = threading.Thread(target=server.start_session)
    start.start()
    assert starting.wait(5)
    x = threading.Thread(target=lambda: answers.update(x=press_x(server)))
    x.start()
    time.sleep(0.2)
    assert not answers  # it waits: a session is being started
    go_on.set()
    start.join(5)
    x.join(5)
    assert started and answers["x"][0] == 409
    assert not server.quit_asked.is_set()


def test_x_after_stop_reaches_the_session_that_is_opening_an_editor(editor):
    # «cancel workout», and then X while the session still looks for an editor.
    told = []
    session = SessionServer(
        view,
        port=0,
        ending=lambda: Ending(True, quit=True) if told else Ending(True, "opening"),
        quit_all=lambda: told.append("quit"),
    )
    session.start()
    try:
        assert press_x(editor(session._bound_address()[1]))[0] == 200
    finally:
        session.stop()
    assert told == ["quit"]


@pytest.mark.parametrize("found", [True, False])
def test_x_during_the_look_for_the_editor_brings_none_back(session, found):
    # Found: X lands just after the editor answered. Not found: it is gone
    # because of X. Either way none is started, and the page is told.
    urls = []

    def looks(settings):
        assert edit.quit_session(int(urls[0].rstrip("/").rsplit(":", 1)[1]))
        return found

    def stop(url):
        urls.append(url)
        press_stop(url)

    code, events, page = session(clock=RealClock, first=stop, running=looks)
    assert code == 0
    assert events == ["saved", "look", "closed"]
    assert page.states[-1]["ending"]["heading"] == "HomeGym is stopped"
    assert page.states[-1]["ending"]["url"] is None


@pytest.mark.parametrize(
    "headers, status",
    [
        ({}, 303),  # a browser that leaves the Origin out
        ({"Origin": "own"}, 303),  # the page's own form, with no script
        ({"Origin": "http://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Host": "evil.example"}, 403),
    ],
)
def test_another_site_cannot_stop_the_session(headers, status):
    stops = []
    server = SessionServer(view, port=0, stop=lambda: stops.append("stop"))
    url = server.start()
    if headers.get("Origin") == "own":
        headers = {"Origin": url.rstrip("/")}
    try:
        assert ask(url, "POST", "/stop", headers)[0] == status
    finally:
        server.stop()
    assert stops == (["stop"] if status == 303 else [])


@pytest.mark.parametrize(
    "wrong",
    [
        {"X-Edit-Token": None},
        {"X-Edit-Token": "wrong"},
        {"Origin": None},
        {"Origin": "http://evil.example"},
        {"Host": "evil.example"},
    ],
)
def test_x_is_guarded(editor, running_session, wrong):
    session, told = running_session
    server = editor(session._bound_address()[1])
    assert press_x(server, **wrong) == (403, {"error": "forbidden"})
    assert not server.quit_asked.is_set() and told == []


@pytest.mark.parametrize("wrong", ["token", "origin", "host"])
def test_the_sessions_own_quit_is_guarded(running_session, wrong):
    server, told = running_session
    url = server.url
    headers = {
        "Origin": url.rstrip("/"),
        NEXT_TIME_TOKEN_HEADER: server.next_time_token,
    }
    if wrong == "token":
        del headers[NEXT_TIME_TOKEN_HEADER]
    elif wrong == "origin":
        headers["Origin"] = "http://evil.example"
    else:
        headers["Host"] = "evil.example"
    assert ask(url, "POST", "/quit", headers)[0] == 403
    assert told == []


def test_start_waits_for_a_session_that_is_ending(editor, running_session):
    session, _ = running_session
    ask(session.url, "POST", "/stop")
    threading.Timer(0.3, session.stop).start()
    started = []
    server = editor(session._bound_address()[1], end_wait=5, starter=started.append)
    assert server.start_session() == {"started": True}
    assert started == [edit.SESSION_COMMAND]


def test_the_editors_program_ends_when_x_is_pressed(workouts, monkeypatch, capsys):
    settings = Settings(workouts_path=workouts)
    monkeypatch.setattr(edit, "load_settings", lambda: settings)
    made = []
    real_start = edit.EditServer.start

    def start(server):
        url = real_start(server)
        made.append(server)
        threading.Thread(target=press_x, args=(server,), daemon=True).start()
        return url

    monkeypatch.setattr(edit.EditServer, "start", start)
    assert edit.main(["--port", "0", "--no-browser"]) == 0
    assert "Stopped from the page." in capsys.readouterr().out
    with pytest.raises(OSError):
        ask(made[0].url)


# --- A body nobody asked for ----------------------------------------------------------


@pytest.mark.parametrize("method", ["DELETE", "PATCH", "OPTIONS"])
def test_the_editor_reads_the_body_before_it_answers(editor, free_port, method):
    server = editor(free_port)
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as client:
        head = f"{method} / HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n"
        client.sendall(f"{head}Content-Length: 2\r\n\r\nx".encode("ascii"))
        client.settimeout(0.3)
        with pytest.raises(TimeoutError):
            client.recv(1)
        client.settimeout(5)
        client.sendall(b"x")
        assert client.recv(4096).split()[1] == b"501"


def test_the_editor_answers_a_line_that_makes_no_sense(editor, free_port):
    server = editor(free_port)
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as client:
        client.sendall(b"what is this now\r\n\r\n")
        assert b"400" in client.recv(4096)


def test_a_body_that_drips_is_given_up_after_a_time_in_total():
    from homegym.exclusive_server import read_in_time

    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def drip():
        while not stop.wait(0.05):
            theirs.sendall(b"x")

    class Handler:
        connection = ours
        rfile = ours.makefile("rb")

    dripping = threading.Thread(target=drip)
    dripping.start()
    try:
        before = time.monotonic()
        with pytest.raises(TimeoutError):
            read_in_time(Handler, 1000, 0.4)
        assert time.monotonic() - before < 2
    finally:
        stop.set()
        dripping.join()
        Handler.rfile.close()
        ours.close()
        theirs.close()
