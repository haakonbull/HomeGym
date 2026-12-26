"""«Edit workouts» follows the source as a session does: a workbook in Excel,
else the editor, or its page when it runs.

No browser, no Excel, no window: every opener here is a recorder. Ports are
0 (the system picks one), never 8231 or 8232."""

from __future__ import annotations

import http.server
import threading
import types
from pathlib import Path

import pytest

from homegym import edit, edit_workouts, first_run
from homegym.settings import PROJECT_ROOT, Settings

EXAMPLE_BOOK = PROJECT_ROOT / "examples" / "example_workouts.xlsx"
WORKBOOK_ALONE = frozenset({"WORKBOOK_PATH"})


def settings_are(monkeypatch, settings):
    monkeypatch.setattr(edit_workouts, "load_settings", lambda: settings)


def never(*args, **kwargs):
    raise AssertionError("not expected")


class TestTheLauncher:
    def test_a_workbook_source_opens_the_workbook(self, monkeypatch, capsys):
        opened = []
        monkeypatch.setattr(
            edit_workouts,
            "open_configured_workbook",
            lambda settings: opened.append(settings.workbook_path) or 0,
        )
        monkeypatch.setattr(edit, "main", never)
        settings_are(monkeypatch, Settings(env_keys=WORKBOOK_ALONE))
        assert edit_workouts.main(running=never, browser=never) == 0
        assert opened == [EXAMPLE_BOOK]
        assert f"reads the workbook {EXAMPLE_BOOK}" in capsys.readouterr().out

    def test_workouts_path_naming_a_workbook_opens_that_one(
        self, monkeypatch, tmp_path
    ):
        book = tmp_path / "mine.xlsx"
        opened = []
        monkeypatch.setattr(
            edit_workouts,
            "open_configured_workbook",
            lambda settings: opened.append(settings.workbook_path) or 0,
        )
        settings_are(monkeypatch, Settings(workouts_path=book))
        assert edit_workouts.main(running=never, browser=never) == 0
        assert opened == [book]

    def test_a_workout_file_starts_the_editor(self, monkeypatch):
        started = []
        monkeypatch.setattr(edit, "main", lambda argv: started.append(argv) or 0)
        monkeypatch.setattr(edit_workouts, "open_configured_workbook", never)
        settings_are(monkeypatch, Settings())
        assert edit_workouts.main(running=lambda s: False, browser=never) == 0
        assert started == [[]]

    def test_a_running_editor_gets_its_page_opened(self, monkeypatch, capsys):
        opened = []
        monkeypatch.setattr(edit, "main", never)
        settings_are(monkeypatch, Settings(editor_port=50123))
        assert edit_workouts.main(running=lambda s: True, browser=opened.append) == 0
        assert opened == ["http://127.0.0.1:50123/"]
        assert "open already" in capsys.readouterr().out

    def test_unreadable_settings_are_an_error(self, monkeypatch, capsys):
        def broken():
            raise edit_workouts.SettingsError("WEBVIEW_PORT: not a port")

        monkeypatch.setattr(edit_workouts, "load_settings", broken)
        assert edit_workouts.main(running=never, browser=never) == 1
        assert "error: WEBVIEW_PORT: not a port" in capsys.readouterr().err


class TestIsTheEditorRunning:
    def test_a_real_editor_is(self, tmp_path):
        workouts = tmp_path / "workouts.json"
        workouts.write_bytes(first_run.EXAMPLE.read_bytes())
        server = edit.EditServer(workouts, Settings(), port=0)
        server.start()
        try:
            assert server.port not in (8231, 8232)
            ours = Settings(editor_port=server.port, workouts_path=workouts)
            assert edit_workouts.editor_running(ours)
        finally:
            server.stop()

    def test_another_program_on_the_port_is_not(self):
        class Other(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"<html>something else</html>"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        httpd = http.server.HTTPServer(("127.0.0.1", 0), Other)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            assert port not in (8231, 8232)
            assert not edit_workouts.editor_running(Settings(editor_port=port))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_closed_port_is_not(self):
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        assert port not in (8231, 8232)
        assert not edit_workouts.editor_running(Settings(editor_port=port), timeout=0.5)


def test_the_folders_own_editor_is_its_own(monkeypatch, capsys):
    """The plain case, with nothing set: the editor makes and opens the usual
    workout file, and the icon and the launcher go to its page."""
    chosen, _ = edit.first_workout_file(None, Settings())
    server = edit.EditServer(edit.workout_file(chosen, Settings()), Settings(), port=0)
    url = server.start()
    assert server.port not in (8231, 8232)
    try:
        settings = Settings(editor_port=server.port)
        assert settings.workouts_path is None
        assert edit_workouts.editor_running(settings) is True
        pages = []
        edit_workouts.open_homegym(
            settings,
            browser=lambda page: pages.append(page) or True,
            session=lambda port: False,
            lock_free=lambda settings: True,
            start=never,
            workbook=never,
        )
        settings_are(monkeypatch, settings)
        monkeypatch.setattr(edit, "main", never)
        assert edit_workouts.main(browser=pages.append) == 0
        assert pages == [url, url]
        assert "open already" in capsys.readouterr().out
    finally:
        server.stop()


class TestAnotherFoldersEditor:
    """Two HomeGym folders have two workout files and one port."""

    @pytest.fixture
    def theirs(self, tmp_path):
        """The settings of a folder that finds an editor with ``file`` open."""
        file = tmp_path / "Sål & \u0141 'x'" / "workouts.json"
        file.parent.mkdir()
        file.write_bytes(first_run.EXAMPLE.read_bytes())
        server = edit.EditServer(file, Settings(), port=0)
        server.start()
        assert server.port not in (8231, 8232)
        yield Settings(editor_port=server.port), file
        server.stop()

    def test_its_page_is_not_ours(self, theirs, monkeypatch, tmp_path):
        settings, file = theirs
        # This side runs from another folder than the editor's.
        monkeypatch.setattr(edit_workouts, "PROJECT_ROOT", tmp_path / "B")
        with pytest.raises(edit_workouts.AnotherEditor) as another:
            edit_workouts.editor_running(settings)
        said = str(another.value)
        assert said.startswith("The HomeGym in another folder is open:")
        assert f"\n{PROJECT_ROOT}\n" in said and str(file.resolve()) in said
        assert "Stop it first, with the \u2715" in said
        assert "A workout that is running is cancelled too" in said

    def test_the_same_folder_with_another_file_is_said_so(self, theirs):
        settings, file = theirs
        with pytest.raises(edit_workouts.AnotherEditor) as another:
            edit_workouts.editor_running(settings)
        assert "open with another workout file" in str(another.value)
        assert str(file.resolve()) in str(another.value)

    def test_the_same_file_is_ours_however_it_is_written(self, theirs):
        settings, file = theirs
        written = file.parent / ".." / file.parent.name / file.name
        for path in (file, written):
            ours = Settings(editor_port=settings.editor_port, workouts_path=path)
            assert edit_workouts.editor_running(ours)

    def test_an_editor_that_does_not_say_is_not_taken_for_ours(self, monkeypatch):
        body = b'<meta name="edit-token" content="x"><title>Workouts</title>'

        class Old(_Quiet):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        old = _serve(Old)
        try:
            settings = Settings(editor_port=old.server_address[1])
            with pytest.raises(
                edit_workouts.AnotherEditor, match="an older version"
            ) as old_one:
                edit_workouts.editor_running(settings)
            assert "It may be this one, from before an update" in str(old_one.value)
            assert "or by closing its window" in str(old_one.value)
        finally:
            old.shutdown()
            old.server_close()

    @staticmethod
    def another(settings):
        raise edit_workouts.AnotherEditor("http://127.0.0.1:50129/", "F", "D")

    def test_nobody_opens_it_or_starts_one_beside_it(self, monkeypatch, capsys):
        with pytest.raises(edit_workouts.AnotherEditor):
            edit_workouts.open_homegym(
                Settings(),
                browser=never,
                session=lambda port: False,
                lock_free=lambda settings: True,
                running=self.another,
                start=never,
                workbook=never,
            )
        monkeypatch.setattr(edit, "main", never)
        settings_are(monkeypatch, Settings())
        assert edit_workouts.main(running=self.another, browser=never) == 1
        assert "The HomeGym in another folder is open:\nD\n" in capsys.readouterr().err

    def test_one_that_got_the_port_first_ends_the_wait(self):
        with pytest.raises(edit_workouts.AnotherEditor):
            edit_workouts.start_editor(
                Settings(),
                starter=lambda command, output: _Process(),
                running=self.another,
                sleep=never,
            )

    def test_a_session_that_ends_does_not_send_its_page_there(
        self, monkeypatch, capsys
    ):
        from homegym import main as main_module

        monkeypatch.setattr(main_module, "editor_running", self.another)
        monkeypatch.setattr(main_module, "start_editor", never)
        live = types.SimpleNamespace(quit=False)
        url, said = main_module._editor_page(live, Settings())
        assert url is None
        assert "the HomeGym in another folder is open, D. Stop that one" in said
        assert "The HomeGym in another folder is open" in capsys.readouterr().out


def _serve(handler_class):
    httpd = http.server.HTTPServer(("127.0.0.1", 0), handler_class)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    assert httpd.server_address[1] not in (8231, 8232)
    return httpd


class _Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass


class TestTheCheckStaysLocal:
    def test_a_redirect_is_not_followed(self):
        # Even to a real editor: a redirect on the port is no editor.
        class Editor(_Quiet):
            def do_GET(self):
                body = b'<meta name="edit-token" content="x">'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        editor = _serve(Editor)
        followed = []

        class Redirect(_Quiet):
            def do_GET(self):
                followed.append(self.path)
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{editor.server_address[1]}/"
                )
                self.send_header("Content-Length", "0")
                self.end_headers()

        redirect = _serve(Redirect)
        try:
            port = redirect.server_address[1]
            assert not edit_workouts.editor_running(Settings(editor_port=port))
            assert followed == ["/"]
        finally:
            for httpd in (redirect, editor):
                httpd.shutdown()
                httpd.server_close()

    def test_no_proxy_is_used(self, monkeypatch, tmp_path):
        # A proxy from the system's settings would get the request instead.
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        workouts = tmp_path / "workouts.json"
        workouts.write_bytes(first_run.EXAMPLE.read_bytes())
        server = edit.EditServer(workouts, Settings(), port=0)
        server.start()
        try:
            ours = Settings(editor_port=server.port, workouts_path=workouts)
            assert edit_workouts.editor_running(ours)
        finally:
            server.stop()


class _Process:
    """A stand-in for the started editor: running until told it ended."""

    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


class TestStartingAnEditorAndWaiting:
    """start_editor, with stand-ins for the start, the answer and the clock:
    nothing here starts a process."""

    URL = "http://127.0.0.1:50126/"

    def start(self, answers, codes=(), timeout=120.0):
        """Run start_editor. ``answers`` are what the port says at each look,
        ``codes`` what the process does; the last of each stays."""
        self.started, self.slept = [], []
        looks, polls = list(answers), list(codes) or [None]
        now = [0.0]

        class Process:
            def poll(self):
                return polls.pop(0) if len(polls) > 1 else polls[0]

        def starter(command, output):
            self.started.append((command, output))
            return Process()

        def sleep(seconds):
            self.slept.append(seconds)
            now[0] += seconds

        return edit_workouts.start_editor(
            Settings(editor_port=50126),
            timeout=timeout,
            starter=starter,
            running=lambda s: looks.pop(0) if len(looks) > 1 else looks[0],
            sleep=sleep,
            clock=lambda: now[0],
        )

    def test_it_returns_the_address_once_the_editor_answers(self):
        assert self.start([False, False, True]) == self.URL
        assert len(self.started) == 1
        assert len(self.slept) == 2
        assert self.started[0][1] == edit_workouts.EDITOR_OUTPUT

    def test_an_editor_that_ends_is_an_error_with_what_it_printed(
        self, monkeypatch, tmp_path
    ):
        output = tmp_path / "editor.log"
        output.write_bytes("first\nerror: the file — is broken\n".encode("cp1252"))
        monkeypatch.setattr(edit_workouts, "EDITOR_OUTPUT", output)
        monkeypatch.setattr(
            edit_workouts.locale, "getpreferredencoding", lambda _: "cp1252"
        )
        with pytest.raises(edit_workouts.EditorNotStarted) as failed:
            self.start([False], codes=[None, 2])
        assert "error: the file — is broken" in str(failed.value)

    def test_only_the_end_of_a_long_output_is_shown(self, monkeypatch, tmp_path):
        output = tmp_path / "editor.log"
        output.write_text("\n".join(f"line {n}" for n in range(100)), "utf-8")
        monkeypatch.setattr(edit_workouts, "EDITOR_OUTPUT", output)
        with pytest.raises(edit_workouts.EditorNotStarted) as failed:
            self.start([False], codes=[2])
        assert "line 99" in str(failed.value) and "line 91" not in str(failed.value)

    def test_an_editor_someone_else_started_meanwhile_is_as_good(self):
        # Two starts at once: this one could not get the port and ended.
        assert self.start([False, True], codes=[None, 2]) == self.URL

    def test_it_does_not_wait_for_ever(self):
        with pytest.raises(edit_workouts.EditorNotStarted) as failed:
            self.start([False], timeout=3.0)
        assert "3 seconds" in str(failed.value)
        assert 2.9 < sum(self.slept) < 3.2

    def test_a_start_windows_refuses_is_an_error_too(self):
        def refused(command, output):
            raise PermissionError(13, "Access is denied")

        with pytest.raises(edit_workouts.EditorNotStarted) as failed:
            edit_workouts.start_editor(Settings(), starter=refused, running=never)
        assert "Access is denied" in str(failed.value)

    def test_uv_starts_it_when_it_is_found(self, monkeypatch):
        monkeypatch.setattr(edit_workouts.shutil, "which", lambda name: r"C:\x\uv.exe")
        command = edit_workouts.editor_command()
        assert command[:3] == [r"C:\x\uv.exe", "run", "python"]
        assert command[3:5] == ["-m", "homegym.edit"]
        assert command[5:7] == ["--idle-exit", str(edit_workouts.IDLE_EXIT_MINUTES)]
        assert command[7:] == ["--no-browser"]

    def test_without_uv_the_folders_own_python_does(self, monkeypatch, tmp_path):
        monkeypatch.setattr(edit_workouts.shutil, "which", lambda name: None)
        (tmp_path / "python.exe").touch()
        # Started from the icon, this runs on pythonw.exe.
        monkeypatch.setattr(
            edit_workouts.sys, "executable", str(tmp_path / "pythonw.exe")
        )
        command = edit_workouts.editor_command()
        assert command[0] == str(tmp_path / "python.exe")
        assert command[1:3] == ["-m", "homegym.edit"]
        assert command[-1] == "--no-browser"

    def test_a_python_with_another_name_is_used_as_it_is(self, monkeypatch, tmp_path):
        monkeypatch.setattr(edit_workouts.shutil, "which", lambda name: None)
        only = str(tmp_path / "python3")
        monkeypatch.setattr(edit_workouts.sys, "executable", only)
        assert edit_workouts.editor_command()[0] == only


class _Asked:
    """A stand-in for the editor's server, on a clock of the test's own."""

    def __init__(self, clock):
        self._clock = clock
        self.last = clock()
        self.quit_asked = threading.Event()

    def touch(self):
        self.last = self._clock()

    def idle_for(self):
        return self._clock() - self.last


class TestTheEditorStopsByItself:
    def wait(self, jumps):
        """How long the editor waited, on a clock where each sleep takes half
        a second, or what ``jumps`` says for that look."""
        now, looks = [0.0], [0]

        def sleep(seconds):
            now[0] += jumps.get(looks[0], seconds)
            looks[0] += 1

        def clock():
            return now[0]

        edit.wait_until_idle(_Asked(clock), 20, sleep=sleep, clock=clock)
        return now[0]

    def test_it_waits_the_minutes_it_is_given(self):
        assert 20 * 60 < self.wait({}) <= 20 * 60 + 1

    def test_the_time_the_pc_slept_does_not_count(self):
        # Eight hours asleep after a minute: the whole wait begins again.
        asleep = 8 * 60 * 60
        assert self.wait({120: asleep}) > asleep + 60 + 20 * 60

    def test_with_no_request_it_stops(self, tmp_path, capsys):
        workouts = tmp_path / "workouts.json"
        workouts.write_bytes(first_run.EXAMPLE.read_bytes())
        # 0.01 minutes: it stops at the first look after 0.6 s.
        code = edit.main(
            [
                "--path",
                str(workouts),
                "--port",
                "0",
                "--no-browser",
                "--idle-exit",
                "0.01",
            ]
        )
        assert code == 0
        out = capsys.readouterr().out
        assert "No page has asked for 0.01 minutes: the editor stops." in out

    def test_a_request_counts_as_a_page(self, tmp_path):
        import urllib.request

        workouts = tmp_path / "workouts.json"
        workouts.write_bytes(first_run.EXAMPLE.read_bytes())
        server = edit.EditServer(workouts, Settings(), port=0)
        server.start()
        try:
            server.last_request -= 3600
            assert server.idle_for() > 3500
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"{server.url}api/session", timeout=5) as reply:
                reply.read()
            assert server.idle_for() < 60
        finally:
            server.stop()

    @pytest.mark.parametrize("minutes", ["0", "-1", "nan", "inf"])
    def test_a_bad_idle_exit_is_refused(self, minutes, capsys):
        with pytest.raises(SystemExit) as stopped:
            edit.main(["--idle-exit", minutes, "--no-browser", "--port", "0"])
        assert stopped.value.code == 2
        assert "--idle-exit must be a number of minutes above 0" in (
            capsys.readouterr().err
        )
