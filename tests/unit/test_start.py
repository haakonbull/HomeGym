"""What the icon on the Start menu does, and that nothing goes wrong unseen.

No page, no box, no editor and no session: each of them is a stand-in."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from homegym import edit_workouts, start
from homegym.settings import PROJECT_ROOT, Settings
from homegym.session_lock import SessionLock, lock_path

SESSION = "http://127.0.0.1:50127/"
EDITOR = "http://127.0.0.1:50128/"


class Desk:
    """The PC as the icon meets it. ``sessions`` and ``locks`` are what each
    look sees; the last one stays."""

    def __init__(self, sessions=(False,), locks=(True,), editor=False, browser=True):
        self.sessions, self.locks = list(sessions), list(locks)
        self.editor, self.browser_works = editor, browser
        self.pages, self.starts, self.books = [], [], []
        self.now = 0.0

    @staticmethod
    def _next(values):
        return values.pop(0) if len(values) > 1 else values[0]

    def session(self, port):
        assert port == 50127
        return self._next(self.sessions)

    def sleep(self, seconds):
        self.now += seconds

    def browser(self, url):
        self.pages.append(url)
        return self.browser_works

    def start(self, settings):
        self.starts.append(settings)
        return EDITOR

    def workbook(self, settings):
        self.books.append(settings.workbook_path)
        return 0

    def click(self, **changes):
        edit_workouts.open_homegym(
            Settings(webview_port=50127, editor_port=50128, **changes),
            browser=self.browser,
            session=self.session,
            lock_free=lambda settings: self._next(self.locks),
            running=lambda settings: self.editor,
            start=self.start,
            workbook=self.workbook,
            sleep=self.sleep,
            clock=lambda: self.now,
        )


class TestTheIcon:
    def test_a_running_session_gets_its_page(self):
        desk = Desk(sessions=[True], locks=[False], editor=True)
        desk.click()
        assert desk.pages == [SESSION]
        assert desk.starts == []

    def test_else_a_running_editor_gets_its_page(self):
        desk = Desk(editor=True)
        desk.click()
        assert desk.pages == [EDITOR]
        assert desk.starts == []

    def test_else_the_editor_is_started_and_its_page_opened_once(self):
        desk = Desk()
        desk.click()
        assert len(desk.starts) == 1
        assert desk.pages == [EDITOR]

    def test_a_session_that_is_closing_is_waited_for(self):
        # Its page is gone, but it still writes the log and the new times.
        desk = Desk(locks=[False, False, True])
        desk.click()
        assert desk.now > 0
        assert len(desk.starts) == 1

    def test_a_session_that_is_starting_gets_its_page_once_it_is_up(self):
        desk = Desk(sessions=[False, False, True], locks=[False])
        desk.click()
        assert desk.pages == [SESSION]
        assert desk.starts == []

    def test_it_does_not_wait_for_ever(self):
        desk = Desk(locks=[False])
        with pytest.raises(
            edit_workouts.NotOpened, match="running, starting or closing"
        ):
            desk.click()
        assert desk.now >= edit_workouts.SESSION_WAIT
        assert desk.pages == desk.starts == []

    def test_the_lock_it_waits_for_is_the_sessions(self, tmp_path):
        settings = Settings(session_log_path=tmp_path / "log.sqlite3")
        with SessionLock(lock_path(settings.session_log_path)) as lock:
            assert lock.acquire() and lock.held
            assert not edit_workouts._no_session_holds_the_lock(settings)
        assert edit_workouts._no_session_holds_the_lock(settings)

    def test_a_workbook_is_opened_as_the_launcher_does(self, tmp_path):
        desk = Desk()
        desk.click(workouts_path=tmp_path / "mine.xlsx")
        assert desk.books == [tmp_path / "mine.xlsx"]
        assert desk.pages == desk.starts == []

    def test_a_workbook_that_does_not_open_says_why(self, tmp_path):
        desk = Desk()

        def fails(settings):
            print("error: workbook not found", file=sys.stderr)
            return 1

        desk.workbook = fails
        with pytest.raises(edit_workouts.NotOpened, match="workbook not found"):
            desk.click(workouts_path=tmp_path / "mine.xlsx")

    def test_no_browser_is_an_error_with_the_address(self):
        with pytest.raises(edit_workouts.NotOpened, match=EDITOR):
            Desk(editor=True, browser=False).click()


def test_the_icon_opens_homegym_with_the_users_settings(monkeypatch):
    # The real way from the icon, with only its two ends replaced.
    settings, opened = Settings(editor_port=50128), []
    monkeypatch.setattr("homegym.settings.load_settings", lambda: settings)
    monkeypatch.setattr(edit_workouts, "open_homegym", opened.append)
    shown = []
    assert start.main(box=shown.append) == 0
    assert opened == [settings]
    assert shown == []


class TestNothingGoesWrongUnseen:
    def run(self, exc):
        shown = []

        def opens():
            raise exc

        assert start.main(opens=opens, box=shown.append) == 1
        [message] = shown
        return message

    def test_all_well_shows_no_box(self):
        shown = []
        assert start.main(opens=lambda: None, box=shown.append) == 0
        assert shown == []

    def test_an_error_is_shown_with_its_reason(self):
        message = self.run(edit_workouts.EditorNotStarted("The port is taken."))
        assert "could not be opened" in message
        assert "The port is taken." in message

    def test_an_error_without_words_still_says_something(self):
        assert "KeyError" in self.run(KeyError())

    def test_a_package_that_is_missing_says_how_to_get_it(self):
        message = self.run(ModuleNotFoundError("No module named 'new'"))
        assert "Install HomeGym" in message
        assert "No module named 'new'" in message
        assert (PROJECT_ROOT / "Install HomeGym.bat").is_file()

    def test_it_loads_nothing_that_can_be_missing_before_it_can_say_so(self):
        source = Path(start.__file__).read_text(encoding="utf-8")
        top = [
            line
            for line in source.splitlines()
            if line.startswith(("import ", "from "))
        ]
        assert top == [
            "from __future__ import annotations",
            "from typing import Callable",
        ]
