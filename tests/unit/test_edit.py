"""The workout editor's server: Host, Origin and token checks, the
version check, validation before a save, the atomic write with a backup,
the session ask, and the file it refuses to edit. Port 0 and temp files
only; nothing here makes a sound."""

import dataclasses
import datetime as dt
import hashlib
import html
import sqlite3
import http.client
import json
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from homegym import edit, first_run, session_lock, store, stretch_history
from homegym.exclusive_server import ExclusiveServer
from homegym.log import SessionLog
from homegym.settings import PROJECT_ROOT, Settings, SettingsError


def document(**overrides):
    doc = {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "Pool"},
        "pools": {
            "exercises": [{"name": "squat", "time": "3:00", "exercise_time": "1:00"}],
            "stretches": [{"name": "hip", "time": "0:40"}],
        },
        "exercise_sets": [
            {"name": "Legs", "rows": [{"name": "prepare", "time": 240}]},
            {"name": "Arms", "rows": [{"name": "squat", "no_stretch_after": True}]},
        ],
        "stretch_sets": [
            {
                "name": "Pool",
                "rows": [
                    {"name": "hip", "frequency": 0.9},
                    {"name": "calf", "time": 30},
                ],
            },
            {"name": "Other", "rows": [{"name": "neck", "time": "0:20"}]},
        ],
    }
    doc.update(overrides)
    return doc


@pytest.fixture
def closed_port():
    """A port nothing listens on, held for the whole test: bound but not
    listening, so no other socket gets it and a connect to it cannot loop
    back to itself."""
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.bind(("127.0.0.1", 0))
    yield held.getsockname()[1]
    held.close()


@pytest.fixture
def workouts(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def server(workouts, closed_port):
    running = edit.EditServer(
        workouts, Settings(), port=0, session_port=closed_port, request_timeout=1.0
    )
    running.start()
    yield running
    running.stop()


def request(server, method, path, body=None, headers=None, host=None):
    """One request with full control over Host, Origin and the rest."""
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    # host=False sends no Host header at all.
    sent = {"Host": host if host is not None else f"127.0.0.1:{server.port}"}
    if host is False:
        sent["Host"] = None
    sent.update(headers or {})
    data = body if isinstance(body, bytes) else None
    if body is not None and data is None:
        data = json.dumps(body).encode("utf-8")
    if data is not None and "Content-Length" not in sent:
        sent["Content-Length"] = str(len(data))
    for key, value in sent.items():
        if value is not None:
            connection.putheader(key, value)
    connection.endheaders()
    if data is not None:
        connection.send(data)
    response = connection.getresponse()
    raw = response.read()
    connection.close()
    return response.status, raw, response


def as_json(raw: bytes):
    return json.loads(raw.decode("utf-8"))


def put(server, body, **headers):
    sent = {
        "Origin": f"http://127.0.0.1:{server.port}",
        "X-Edit-Token": server.token,
        "Content-Type": "application/json",
    }
    sent.update(headers)
    return request(server, "PUT", "/api/doc", body, sent)


def loaded(server):
    status, raw, _ = request(server, "GET", "/api/doc")
    assert status == 200
    return as_json(raw)


def backups(workouts):
    return sorted(workouts.parent.glob("workouts.backup-*.json"))


class TestReading:
    def test_the_page_carries_the_token(self, server):
        status, raw, response = request(server, "GET", "/")
        assert status == 200
        assert response.getheader("Content-Type") == "text/html; charset=utf-8"
        assert f'<meta name="edit-token" content="{server.token}">' in raw.decode()

    def test_the_document_its_version_and_path(self, server, workouts):
        body = loaded(server)
        assert body["version"] == hashlib.sha256(workouts.read_bytes()).hexdigest()
        assert body["doc"] == document()
        assert body["path"] == str(workouts.resolve())

    def test_an_int_time_stays_an_int(self, server):
        rows = loaded(server)["doc"]["exercise_sets"][0]["rows"]
        assert rows == [{"name": "prepare", "time": 240}]

    @pytest.mark.parametrize("schema", [1, 2])
    def test_an_old_schema_says_import_again(self, server, workouts, schema):
        workouts.write_text(json.dumps({"schema": schema}), encoding="utf-8")
        status, raw, _ = request(server, "GET", "/api/doc")
        assert status == 422
        (error,) = as_json(raw)["errors"]
        assert error["where"] == "the workout file"
        assert "import the workbook again" in error["message"]

    def test_a_file_that_is_not_json(self, server, workouts):
        workouts.write_text("{", encoding="utf-8")
        status, raw, _ = request(server, "GET", "/api/doc")
        assert status == 422
        assert "not valid JSON" in as_json(raw)["errors"][0]["message"]

    def test_a_file_that_is_gone(self, server, workouts):
        workouts.unlink()
        status, raw, _ = request(server, "GET", "/api/doc")
        assert status == 404
        assert "is gone" in as_json(raw)["errors"][0]["message"]

    def test_no_file_of_the_project_is_served(self, server):
        for path in (
            "/background.jpg",
            "/images/background.jpg",
            "/../README.md",
            "/workouts.json",
            "/state",
        ):
            assert request(server, "GET", path)[0] == 404, path

    def test_the_icon_is_an_empty_answer(self, server):
        # Browsers ask for it on their own; an empty 204 keeps a 404 out of
        # the console, and names no type or length.
        status, raw, response = request(server, "GET", "/favicon.ico")
        assert (status, raw) == (204, b"")
        assert response.getheader("Content-Length") is None
        assert response.getheader("Content-Type") is None
        assert response.getheader("X-Frame-Options") == "DENY"

    def test_no_page_may_frame_or_cache_it(self, server):
        _, _, response = request(server, "GET", "/api/doc")
        assert response.getheader("X-Frame-Options") == "DENY"
        assert response.getheader("Cache-Control") == "no-store"


class TestSessionsPerWeek:
    """How often you train, sent with the document: read from the session
    log without writing to it. Every log here is in tmp_path."""

    def serve(self, workouts, log, closed_port):
        running = edit.EditServer(
            workouts,
            Settings(session_log_path=log),
            port=0,
            session_port=closed_port,
            request_timeout=1.0,
        )
        running.start()
        return running

    def read(self, workouts, log, closed_port):
        server = self.serve(workouts, log, closed_port)
        try:
            return loaded(server)["sessions_per_week"]
        finally:
            server.stop()

    def test_it_is_the_sessions_of_the_last_28_days_per_week(
        self, workouts, tmp_path, closed_port
    ):
        log = tmp_path / "session_log.sqlite3"
        now = dt.datetime.now().replace(microsecond=0)
        # One session before the window, and 8 in it, days apart.
        for days_ago in (30, 25, 22, 19, 16, 13, 10, 7, 4):
            writer = SessionLog(log)
            start = now - dt.timedelta(days=days_ago)
            writer.start("Legs", start)
            writer.record_exercise("squats", start + dt.timedelta(minutes=5))
            writer.finish(start + dt.timedelta(hours=1))
        before = hashlib.sha256(log.read_bytes()).hexdigest()
        names = sorted(p.name for p in tmp_path.iterdir())
        assert self.read(workouts, log, closed_port) == 2.0
        # Read only: the same bytes, and no journal left beside it.
        assert hashlib.sha256(log.read_bytes()).hexdigest() == before
        assert sorted(p.name for p in tmp_path.iterdir()) == names

    def test_no_log_is_null_and_is_not_created(self, workouts, tmp_path, closed_port):
        log = tmp_path / "session_log.sqlite3"
        assert self.read(workouts, log, closed_port) is None
        assert not log.exists()

    def test_an_unreadable_log_is_null_and_left_as_it_is(
        self, workouts, tmp_path, closed_port
    ):
        log = tmp_path / "session_log.sqlite3"
        log.write_bytes(b"not a database" * 100)
        assert self.read(workouts, log, closed_port) is None
        assert log.read_bytes() == b"not a database" * 100

    @pytest.mark.parametrize("place", ["user", "."])
    def test_the_real_log_is_never_read_by_a_test(self, server, monkeypatch, place):
        # tests/conftest.py: a test never opens the project's own log, in
        # user/ or in the root, also when it exists. The spies sit where
        # the reader looks at a file at call time: whether it is one, and the
        # SQLite connect. Without the guard the path reaches them both.
        real = (edit.PROJECT_ROOT / place / "session_log.sqlite3").resolve()
        server.settings = dataclasses.replace(server.settings, session_log_path=real)
        seen = []
        is_file, connect = Path.is_file, stretch_history.sqlite3.connect

        def spy_is_file(path):
            seen.append(("is_file", Path(path).resolve()))
            return is_file(path)

        def spy_connect(target, *args, **kwargs):
            seen.append(("connect", str(target)))
            return connect(target, *args, **kwargs)

        monkeypatch.setattr(Path, "is_file", spy_is_file)
        monkeypatch.setattr(stretch_history.sqlite3, "connect", spy_connect)
        assert loaded(server)["sessions_per_week"] is None
        assert ("is_file", real) not in seen
        assert not any(
            kind == "connect" and real.as_uri() in target for kind, target in seen
        )

    def test_a_locked_log_waits_at_most_the_busy_timeout_and_is_null(
        self, workouts, tmp_path, closed_port
    ):
        log = tmp_path / "session_log.sqlite3"
        writer = SessionLog(log)
        start = dt.datetime.now().replace(microsecond=0) - dt.timedelta(days=2)
        writer.start("Legs", start)
        writer.record_exercise("squats", start + dt.timedelta(minutes=5))
        server = self.serve(workouts, log, closed_port)
        lock = sqlite3.connect(log, isolation_level=None)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            connection = http.client.HTTPConnection(
                "127.0.0.1", server.port, timeout=30
            )
            began = time.monotonic()
            connection.request(
                "GET", "/api/doc", headers={"Host": f"127.0.0.1:{server.port}"}
            )
            response = connection.getresponse()
            body = json.loads(response.read())
            waited = time.monotonic() - began
            connection.close()
            lock.execute("ROLLBACK")
            unlocked = loaded(server)["sessions_per_week"]
        finally:
            lock.close()
            server.stop()
        # SQLite's busy timeout is 5 s; then the log reads as no log.
        assert response.status == 200
        assert body["sessions_per_week"] is None
        assert 4 <= waited < 15
        assert unlocked == 1.0


class TestHostOriginAndToken:
    @pytest.mark.parametrize("host", ["evil.example:{port}", "127.0.0.1", "", None])
    @pytest.mark.parametrize("path", ["/", "/api/doc", "/api/session", "/favicon.ico"])
    def test_a_foreign_host_is_refused(self, server, host, path):
        named = host.format(port=server.port) if host is not None else False
        status, raw, _ = request(server, "GET", path, host=named)
        assert status == 403
        assert as_json(raw) == {"error": "forbidden"}

    def test_localhost_is_this_server_too(self, server):
        status, _, _ = request(
            server, "GET", "/api/doc", host=f"localhost:{server.port}"
        )
        assert status == 200

    def test_a_foreign_origin_cannot_read(self, server):
        status, _, _ = request(
            server, "GET", "/api/doc", headers={"Origin": "http://evil.example"}
        )
        assert status == 403

    def test_a_foreign_host_cannot_save(self, server, workouts):
        before = workouts.read_bytes()
        body = {"version": loaded(server)["version"], "doc": document()}
        connection_host = f"evil.example:{server.port}"
        status, _, _ = request(
            server,
            "PUT",
            "/api/doc",
            body,
            {
                "Origin": f"http://127.0.0.1:{server.port}",
                "X-Edit-Token": server.token,
                "Content-Type": "application/json",
            },
            host=connection_host,
        )
        assert status == 403
        assert workouts.read_bytes() == before

    @pytest.mark.parametrize(
        "origin", ["http://evil.example", "http://127.0.0.1:1", "null", None]
    )
    def test_a_save_needs_this_origin(self, server, workouts, origin):
        before = workouts.read_bytes()
        doc = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        status, _, _ = put(
            server, {"version": loaded(server)["version"], "doc": doc}, Origin=origin
        )
        assert status == 403
        assert workouts.read_bytes() == before
        assert backups(workouts) == []

    @pytest.mark.parametrize("token", ["", "wrong", None])
    def test_a_save_needs_the_token(self, server, workouts, token):
        before = workouts.read_bytes()
        doc = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        status, raw, _ = put(
            server,
            {"version": loaded(server)["version"], "doc": doc},
            **{"X-Edit-Token": token},
        )
        assert status == 403
        assert as_json(raw) == {"error": "forbidden"}
        assert workouts.read_bytes() == before

    def test_each_run_has_its_own_token(self, workouts):
        first = edit.EditServer(workouts, Settings(), port=0)
        second = edit.EditServer(workouts, Settings(), port=0)
        assert first.token != second.token
        assert len(first.token) >= 40


class TestTheRequest:
    def test_only_json(self, server, workouts):
        before = workouts.read_bytes()
        body = {"version": loaded(server)["version"], "doc": document()}
        status, _, _ = put(server, body, **{"Content-Type": "text/plain"})
        assert status == 415
        assert workouts.read_bytes() == before

    def test_json_with_a_charset_is_json(self, server):
        doc = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        body = {"version": loaded(server)["version"], "doc": doc}
        status, _, _ = put(
            server, body, **{"Content-Type": "application/json; charset=utf-8"}
        )
        assert status == 200

    def raw_put(self, server, promised: int, sent: bytes, close: bool):
        """A PUT that promises ``promised`` bytes and sends ``sent``, then
        keeps the connection open or closes its sending side."""
        connection = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        head = (
            f"PUT /api/doc HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n"
            f"Origin: http://127.0.0.1:{server.port}\r\n"
            f"X-Edit-Token: {server.token}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {promised}\r\n\r\n"
        )
        connection.sendall(head.encode("ascii") + sent)
        if close:
            connection.shutdown(socket.SHUT_WR)
        answer = b""
        while chunk := connection.recv(4096):
            answer += chunk
        connection.close()
        return int(answer.split(b" ", 2)[1])

    def refused_put(self, server, body: bytes, promised=None, **headers):
        """A PUT sent whole, read only after the server has had time to
        answer and close. A refusal that leaves the body unread makes Windows
        reset the connection, and the reset throws the answer away."""
        sent = {
            "Host": f"127.0.0.1:{server.port}",
            "Origin": f"http://127.0.0.1:{server.port}",
            "X-Edit-Token": server.token,
            "Content-Type": "application/json",
            "Content-Length": str(len(body) if promised is None else promised),
        }
        sent.update(headers)
        head = "PUT /api/doc HTTP/1.1\r\n" + "".join(
            f"{key}: {value}\r\n" for key, value in sent.items()
        )
        connection = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        try:
            connection.sendall(head.encode("ascii") + b"\r\n" + body)
            time.sleep(0.3)
            answer = b""
            while chunk := connection.recv(4096):
                answer += chunk
        finally:
            connection.close()
        return int(answer.split(b" ", 2)[1]), answer.split(b"\r\n\r\n", 1)[1]

    @pytest.mark.parametrize(
        "headers, status",
        [
            ({"X-Edit-Token": "wrong"}, 403),
            ({"Origin": "http://evil.example"}, 403),
            ({"Content-Type": "text/plain"}, 415),
        ],
    )
    def test_a_refusal_reaches_the_client_whole(
        self, server, workouts, headers, status
    ):
        before = workouts.read_bytes()
        pad = b" " * (1024 * 1024)
        body = json.dumps({"version": "x", "doc": document()}).encode() + pad
        assert self.refused_put(server, body, **headers)[0] == status
        assert workouts.read_bytes() == before
        assert loaded(server)["version"]  # the server still answers

    def test_a_body_too_large_is_refused_unread_but_answered(self, server, workouts):
        before = workouts.read_bytes()
        status, answer = self.refused_put(
            server, b"x" * (256 * 1024), promised=edit.MAX_BODY + 1
        )
        assert status == 413
        assert b"over 2 MB" in answer
        assert workouts.read_bytes() == before

    def test_a_body_that_never_arrives_frees_its_thread(self, server, workouts):
        before = workouts.read_bytes()
        started = time.monotonic()
        assert self.raw_put(server, 100, b'{"version"', close=False) == 408
        assert time.monotonic() - started < 4  # the 1 s timeout, not forever
        assert workouts.read_bytes() == before
        assert loaded(server)["version"]  # the server still answers

    def test_a_body_shorter_than_promised(self, server, workouts):
        before = workouts.read_bytes()
        assert self.raw_put(server, 100, b'{"version"', close=True) == 400
        assert workouts.read_bytes() == before

    def test_a_body_over_2_mb_is_refused_unread(self, server, workouts):
        before = workouts.read_bytes()
        status, _, _ = put(server, b"{}", **{"Content-Length": str(edit.MAX_BODY + 1)})
        assert status == 413
        assert workouts.read_bytes() == before

    @pytest.mark.parametrize(
        "body",
        [
            b"not json",
            b'{"version": "x"}',
            b'{"version": 1, "doc": {}}',
            b'{"version": "x", "doc": {}, "more": 1}',
            b'{"version": "x", "doc": {"schema": NaN}}',
            b'{"version": "x", "version": "y", "doc": {}}',
        ],
    )
    def test_a_bad_body(self, server, workouts, body):
        before = workouts.read_bytes()
        status, raw, _ = put(server, body)
        assert status == 400
        assert "error" in as_json(raw)
        assert workouts.read_bytes() == before

    def test_other_methods_and_paths(self, server):
        # POST is only for /api/start: elsewhere it is an unknown path.
        assert request(server, "POST", "/api/doc", b"")[0] == 404
        assert request(server, "DELETE", "/api/doc")[0] in (405, 501)
        assert put(server, {"version": "x", "doc": {}}, **{})[0] != 404
        status, _, _ = request(
            server,
            "PUT",
            "/api/other",
            {"version": "x", "doc": {}},
            {
                "Origin": f"http://127.0.0.1:{server.port}",
                "X-Edit-Token": server.token,
                "Content-Type": "application/json",
            },
        )
        assert status == 404


class TestSaving:
    def test_a_save_writes_the_file_and_keeps_a_backup(self, server, workouts):
        before = workouts.read_bytes()
        doc = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        status, raw, _ = put(server, {"version": loaded(server)["version"], "doc": doc})

        assert status == 200
        after = workouts.read_bytes()
        assert after == store.dumps(doc).encode("utf-8")
        assert as_json(raw) == {"version": hashlib.sha256(after).hexdigest()}
        assert [b.read_bytes() for b in backups(workouts)] == [before]
        assert not list(workouts.parent.glob("*.tmp"))
        assert loaded(server)["doc"] == doc

    def test_every_save_keeps_its_own_backup(self, server, workouts, monkeypatch):
        monkeypatch.setattr(store, "_stamp", lambda: "20261222-090000")
        first = workouts.read_bytes()
        for exercise_set in ("Arms", "Legs"):
            doc = document(
                tonight={"exercise_set": exercise_set, "stretch_set": "none"}
            )
            body = {"version": loaded(server)["version"], "doc": doc}
            assert put(server, body)[0] == 200
        kept = [b.read_bytes() for b in backups(workouts)]
        assert len(kept) == 2
        assert first in kept

    def test_an_unchanged_document_writes_nothing(self, server, workouts):
        before = workouts.read_bytes()
        body = loaded(server)
        status, raw, _ = put(server, {"version": body["version"], "doc": body["doc"]})
        assert status == 200
        assert as_json(raw)["version"] == body["version"]
        assert workouts.read_bytes() == before
        assert backups(workouts) == []

    def hand_written(self, workouts):
        """The file as a person might write it: 2.0 and 1.0, which the page
        can only send back as 2 and 1."""
        doc = document()
        doc["stretch_sets"][0]["rows"][1]["effort"] = 2.0
        doc["stretch_sets"][0]["rows"][0]["frequency"] = 1.0
        text = store.dumps(doc)
        assert '"effort": 2.0' in text and '"frequency": 1.0' in text
        workouts.write_text(text, encoding="utf-8", newline="\n")
        return doc

    def as_the_page_sends_it(self, value):
        """What the page sends back for ``value``: JS has one number type, so
        a whole float comes back as an int, and nothing else changes."""
        if isinstance(value, dict):
            return {key: self.as_the_page_sends_it(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.as_the_page_sends_it(item) for item in value]
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    def test_the_page_helper_changes_only_whole_floats(self):
        sent = self.as_the_page_sends_it(
            {"a": [2.0, 1.05, 0.5, True, "1.0"], "b": 240.0, "c": 7}
        )
        assert sent == {"a": [2, 1.05, 0.5, True, "1.0"], "b": 240, "c": 7}
        assert [type(x) for x in sent["a"][:2]] == [int, float]
        assert type(sent["b"]) is int

    def test_a_broken_file_with_the_same_values_is_fixed(self, server, workouts):
        # "time": 240.0 is not a duration (only a whole number of seconds or
        # "m:ss" is), so the file as it stands does not run. The page sends
        # 240, which does; the save must write it, not call it unchanged.
        broken = document()
        broken["exercise_sets"][0]["rows"][0]["time"] = 240.0
        text = store.dumps(broken)
        assert '"time": 240.0' in text
        workouts.write_text(text, encoding="utf-8", newline="\n")
        before = workouts.read_bytes()
        assert edit.validate(json.loads(text), Settings())
        body = loaded(server)
        sent = self.as_the_page_sends_it(body["doc"])
        assert sent == document()

        status, raw, _ = put(server, {"version": body["version"], "doc": sent})

        assert status == 200
        after = workouts.read_bytes()
        assert after == store.dumps(sent).encode("utf-8")
        assert '"time": 240\n' in after.decode("utf-8")
        assert as_json(raw)["version"] == hashlib.sha256(after).hexdigest()
        assert [b.read_bytes() for b in backups(workouts)] == [before]

    def test_schema_3_point_0_is_fixed_by_a_direct_save(self, server, workouts):
        text = store.dumps(document()).replace('"schema": 4,', '"schema": 4.0,')
        workouts.write_text(text, encoding="utf-8", newline="\n")
        before = workouts.read_bytes()
        version = hashlib.sha256(before).hexdigest()

        status, _, _ = put(server, {"version": version, "doc": document()})

        assert status == 200
        assert workouts.read_bytes() == store.dumps(document()).encode("utf-8")
        assert [b.read_bytes() for b in backups(workouts)] == [before]

    def test_2_point_0_sent_back_as_2_writes_nothing(self, server, workouts):
        self.hand_written(workouts)
        before = workouts.read_bytes()
        body = loaded(server)
        sent = self.as_the_page_sends_it(body["doc"])
        assert sent["stretch_sets"][0]["rows"][1]["effort"] == 2
        assert type(sent["stretch_sets"][0]["rows"][1]["effort"]) is int

        status, raw, _ = put(server, {"version": body["version"], "doc": sent})

        assert status == 200
        assert as_json(raw)["version"] == body["version"]
        assert workouts.read_bytes() == before
        assert backups(workouts) == []

    def test_a_real_change_beside_them_is_written(self, server, workouts):
        self.hand_written(workouts)
        before = workouts.read_bytes()
        body = loaded(server)
        sent = self.as_the_page_sends_it(body["doc"])
        sent["tonight"]["stretch_set"] = "Other"

        status, _, _ = put(server, {"version": body["version"], "doc": sent})

        assert status == 200
        assert workouts.read_bytes() == store.dumps(sent).encode("utf-8")
        assert [b.read_bytes() for b in backups(workouts)] == [before]

    @pytest.mark.parametrize(
        "mine, theirs, same",
        [
            (2, 2.0, True),
            (1, 1.0, True),
            (0.5, 0.5, True),
            (2, 2.5, False),
            (True, 1, False),
            (1, True, False),
            (False, 0, False),
            (True, True, True),
            ("2", 2, False),
            ({"a": 1, "b": 2}, {"b": 2.0, "a": 1}, True),
            ({"a": 1}, {"a": 1, "b": 2}, False),
            ([1, 2], [2, 1], False),
            ([1, 2], [1.0, 2.0], True),
            ([1], [1, 1], False),
            ({"a": [1]}, {"a": [1]}, True),
        ],
    )
    def test_same_values(self, mine, theirs, same):
        assert edit._same_values(mine, theirs) is same

    def test_a_file_that_cannot_be_read_is_never_the_same(self):
        assert not edit._same_values(document(), edit._parsed(b"{"))
        assert not edit._same_values(document(), edit._parsed(b"\xff\xfe"))

    def test_the_same_content_in_another_key_order_gives_the_same_bytes(
        self, server, workouts
    ):
        before = workouts.read_bytes()
        body = loaded(server)
        shuffled = {key: body["doc"][key] for key in reversed(list(body["doc"]))}
        assert put(server, {"version": body["version"], "doc": shuffled})[0] == 200
        assert workouts.read_bytes() == before

    def test_the_order_of_the_sets_is_kept(self, server, workouts):
        doc = document()
        doc["exercise_sets"].reverse()
        doc["stretch_sets"].reverse()
        assert put(server, {"version": loaded(server)["version"], "doc": doc})[0] == 200
        saved = json.loads(workouts.read_text(encoding="utf-8"))
        assert [s["name"] for s in saved["exercise_sets"]] == ["Arms", "Legs"]
        assert [s["name"] for s in saved["stretch_sets"]] == ["Other", "Pool"]

    def test_a_failed_replace_leaves_the_old_file(self, server, workouts, monkeypatch):
        before = workouts.read_bytes()

        def refused(*_args):
            raise PermissionError(13, "Permission denied", str(workouts))

        monkeypatch.setattr(store.os, "replace", refused)
        doc = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        status, raw, _ = put(server, {"version": loaded(server)["version"], "doc": doc})
        assert status == 500
        assert "the file there is unchanged" in as_json(raw)["error"]
        assert workouts.read_bytes() == before
        assert not list(workouts.parent.glob("*.tmp"))


class TestTheVersionCheck:
    def test_an_outside_write_after_the_check_is_not_overwritten(
        self, server, workouts, monkeypatch
    ):
        # Another program writes the file while the save is validated, after
        # the version was checked: the save is refused, the outside write
        # stays, and no backup is taken of either.
        outside = store.dumps(
            document(tonight={"exercise_set": "Legs", "stretch_set": "Other"})
        )
        real_validate = edit.validate

        def validate_while_written(doc, settings):
            workouts.write_text(outside, encoding="utf-8", newline="\n")
            return real_validate(doc, settings)

        monkeypatch.setattr(edit, "validate", validate_while_written)
        doc = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        status, raw, _ = put(server, {"version": loaded(server)["version"], "doc": doc})

        assert status == 409
        now = workouts.read_bytes()
        assert now == outside.encode("utf-8")
        assert as_json(raw) == {
            "error": "stale",
            "version": hashlib.sha256(now).hexdigest(),
        }
        assert backups(workouts) == []
        assert not list(workouts.parent.glob("*.tmp"))

    def test_the_backup_is_the_bytes_that_were_checked(self, workouts):
        checked = workouts.read_bytes()
        backup = store.write_atomically(workouts, "new\n", expected=checked)
        assert backup.read_bytes() == checked
        assert workouts.read_text(encoding="utf-8") == "new\n"

    def test_a_write_checked_against_other_bytes_writes_nothing(self, workouts):
        before = workouts.read_bytes()
        with pytest.raises(store.FileChanged) as raised:
            store.write_atomically(workouts, "new\n", expected=b"other bytes")
        assert raised.value.current == before
        assert workouts.read_bytes() == before
        assert backups(workouts) == []
        assert not list(workouts.parent.glob("*.tmp"))

    def test_a_file_changed_since_it_was_loaded_is_not_overwritten(
        self, server, workouts
    ):
        old_version = loaded(server)["version"]
        changed = document(tonight={"exercise_set": "Legs", "stretch_set": "none"})
        workouts.write_text(store.dumps(changed), encoding="utf-8", newline="\n")
        before = workouts.read_bytes()

        status, raw, _ = put(server, {"version": old_version, "doc": document()})

        assert status == 409
        assert as_json(raw) == {
            "error": "stale",
            "version": hashlib.sha256(before).hexdigest(),
        }
        assert workouts.read_bytes() == before
        assert backups(workouts) == []

    def test_two_tabs_the_second_save_is_stale(self, server):
        version = loaded(server)["version"]
        first = document(tonight={"exercise_set": "Arms", "stretch_set": "none"})
        second = document(tonight={"exercise_set": "Legs", "stretch_set": "Other"})
        assert put(server, {"version": version, "doc": first})[0] == 200
        assert put(server, {"version": version, "doc": second})[0] == 409

    def test_a_file_deleted_since_it_was_loaded(self, server, workouts):
        version = loaded(server)["version"]
        workouts.unlink()
        status, raw, _ = put(server, {"version": version, "doc": document()})
        assert status == 409
        assert as_json(raw) == {"error": "stale", "version": None}
        assert not workouts.exists()


class TestValidation:
    def refused(self, server, workouts, doc):
        before = workouts.read_bytes()
        status, raw, _ = put(server, {"version": loaded(server)["version"], "doc": doc})
        assert status == 422
        assert workouts.read_bytes() == before
        assert backups(workouts) == []
        return as_json(raw)["errors"]

    def test_a_bad_value_names_its_place(self, server, workouts):
        doc = document()
        doc["stretch_sets"][0]["rows"][1]["frequency"] = "often"
        assert self.refused(server, workouts, doc) == [
            {
                "where": "stretch set 'Pool', row 2, frequency",
                "message": "frequency must be a number of times a week, got 'often'",
            }
        ]

    def test_a_set_tonight_does_not_pick_is_checked_too(self, server, workouts):
        doc = document()
        doc["stretch_sets"][1]["rows"][0]["time"] = "soon"
        doc["exercise_sets"][1]["rows"].append({"name": "squat //"})
        errors = self.refused(server, workouts, doc)
        assert [e["where"] for e in errors] == [
            "stretch set 'Other', row 1, time",
            "exercise set 'Arms', row 2",
        ]

    def test_tonight_must_name_a_set(self, server, workouts):
        doc = document(tonight={"exercise_set": "Sunday", "stretch_set": "Pool"})
        (error,) = self.refused(server, workouts, doc)
        assert error["where"] == "tonight, exercise_set"
        assert error["message"].startswith("there is no exercise set named 'Sunday'")

    def test_tonight_may_pick_none_and_random(self, server, workouts):
        doc = document(tonight={"exercise_set": "random", "stretch_set": "none"})
        assert put(server, {"version": loaded(server)["version"], "doc": doc})[0] == 200

    def test_a_shape_error_stops_at_once(self, server, workouts):
        doc = document(schema=1)
        (error,) = self.refused(server, workouts, doc)
        assert error["where"] == "the workout file"

    def test_a_document_that_is_not_an_object(self, server, workouts):
        (error,) = self.refused(server, workouts, [1, 2])
        assert error == {
            "where": "the workout file",
            "message": "expected an object, got list",
        }

    def test_the_tick_must_be_true_or_false(self, server, workouts):
        doc = document()
        doc["exercise_sets"][1]["rows"][0]["no_stretch_after"] = "yes"
        (error,) = self.refused(server, workouts, doc)
        assert error["where"] == "exercise set 'Arms', row 1, no_stretch_after"

    @pytest.mark.parametrize(
        "text, where, message",
        [
            (
                "tonight, stretch_scale: cannot be negative",
                "tonight, stretch_scale",
                "cannot be negative",
            ),
            (
                "exercise set 'Legs: heavy', row 3: bad",
                "exercise set 'Legs: heavy', row 3",
                "bad",
            ),
            (
                'stretch set "it\'s", row 1, time: bad',
                'stretch set "it\'s", row 1, time',
                "bad",
            ),
            (
                "exercise pool, row 2, exercise_time: bad",
                "exercise pool, row 2, exercise_time",
                "bad",
            ),
            (
                "exercise_sets: two exercise sets share",
                "exercise_sets",
                "two exercise sets share",
            ),
            (
                "exercise set 3: expected an object",
                "exercise set 3",
                "expected an object",
            ),
            ("something without a place", "", "something without a place"),
        ],
    )
    def test_where_and_message_are_split(self, text, where, message):
        from homegym.content import MalformedWorkbookError

        assert edit.problem(MalformedWorkbookError(text)) == {
            "where": where,
            "message": message,
        }


class TestTheSession:
    def stub_session(self, state):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                seen.append(("GET", self.path))
                body = json.dumps(state).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):  # noqa: N802
                seen.append(("POST", self.path))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        stub = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        return stub, seen

    @pytest.mark.parametrize("finished, running", [(False, True), (True, False)])
    def test_a_session_view_says_whether_it_runs(self, workouts, finished, running):
        stub, seen = self.stub_session({"finished": finished})
        server = edit.EditServer(
            workouts, Settings(), port=0, session_port=stub.server_address[1]
        )
        server.start()
        try:
            status, raw, _ = request(server, "GET", "/api/session")
        finally:
            server.stop()
            stub.shutdown()
            stub.server_close()
        assert status == 200
        assert as_json(raw) == {"running": running, "message": None}
        # The editor only ever asks; it sends the session nothing.
        assert seen == [("GET", "/state")]

    def test_no_session_is_not_running(self, server):
        status, raw, _ = request(server, "GET", "/api/session")
        assert (status, as_json(raw)) == (200, {"running": False, "message": None})

    def test_something_that_is_not_http_is_not_a_session(self, workouts):
        # Something else on the session view's port answers with no HTTP at
        # all: http.client raises BadStatusLine, which is no OSError.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def answer():
            connection, _ = listener.accept()
            with connection:
                connection.recv(1024)
                connection.sendall(b"hello, I am no web server\r\n\r\n")

        threading.Thread(target=answer, daemon=True).start()
        server = edit.EditServer(
            workouts, Settings(), port=0, session_port=listener.getsockname()[1]
        )
        server.start()
        try:
            status, raw, _ = request(server, "GET", "/api/session")
        finally:
            server.stop()
            listener.close()
        assert (status, as_json(raw)) == (200, {"running": False, "message": None})

    def test_the_session_port_is_the_session_views(self, workouts):
        server = edit.EditServer(workouts, Settings(webview_port=9123))
        assert server._session_port == 9123
        assert server.port == 8232


class TestTheFileToEdit:
    def test_the_path_given_wins(self, tmp_path, workouts):
        other = tmp_path / "other.json"
        other.write_text("{}", encoding="utf-8")
        settings = Settings(workouts_path=workouts)
        assert edit.workout_file(other, settings) == other.resolve()
        assert edit.workout_file(None, settings) == workouts.resolve()

    @pytest.mark.parametrize(
        "name", ["book.xlsx", "Book.XLSX", "workouts", "notes.txt"]
    )
    def test_never_a_workbook_or_anything_but_json(self, tmp_path, name):
        path = tmp_path / name
        path.write_bytes(b"PK")
        with pytest.raises(SettingsError, match="never writes to a workbook"):
            edit.workout_file(path, Settings())
        with pytest.raises(SettingsError, match="never writes to a workbook"):
            edit.workout_file(None, Settings(workouts_path=path))

    def test_nothing_named_is_the_default_workout_file(self):
        # user/workouts.json in the project (here the temporary one from
        # tests/conftest.py); workout_file alone makes nothing, so a missing
        # one names the example and the import.
        with pytest.raises(SettingsError) as raised:
            edit.workout_file(None, Settings())
        message = str(raised.value)
        assert message.startswith(f"{first_run.default_workouts()} does not exist")
        assert "python -m homegym.import_xlsx" in message
        assert not first_run.default_workouts().exists()

    def test_a_missing_file_names_the_import(self, tmp_path):
        with pytest.raises(SettingsError, match="import_xlsx"):
            edit.workout_file(tmp_path / "none.json", Settings())

    def test_a_folder(self, tmp_path):
        folder = tmp_path / "workouts.json"
        folder.mkdir()
        with pytest.raises(SettingsError, match="is a folder"):
            edit.workout_file(folder, Settings())

    def test_main_refuses_a_workbook_and_starts_nothing(
        self, tmp_path, monkeypatch, capsys
    ):
        book = tmp_path / "book.xlsx"
        book.write_bytes(b"PK")
        monkeypatch.setattr(edit, "load_settings", lambda: Settings())
        monkeypatch.setattr(
            edit.EditServer, "start", lambda self: pytest.fail("started")
        )
        assert edit.main(["--path", str(book)]) == 2
        assert "never writes to a workbook" in capsys.readouterr().err
        assert book.read_bytes() == b"PK"

    def test_main_names_a_port_in_use(self, server, workouts, monkeypatch, capsys):
        # A second editor on the port of one that runs.
        monkeypatch.setattr(edit, "load_settings", lambda: Settings())
        monkeypatch.setattr(edit.time, "sleep", lambda _s: pytest.fail("served"))
        args = ["--path", str(workouts), "--port", str(server.port), "--no-browser"]
        assert edit.main(args) == 2
        assert "Is the editor open already?" in capsys.readouterr().err

    def test_a_second_editor_cannot_share_the_port(self, server, workouts):
        second = edit.EditServer(workouts, Settings(), port=server.port)
        with pytest.raises(OSError):
            second.start()
        second.stop()

    def test_address_reuse_only_where_there_is_no_exclusive_bind(self):
        # Windows: the exclusive bind, never SO_REUSEADDR. Elsewhere:
        # SO_REUSEADDR, so a restart does not fail on TIME_WAIT.
        exclusive = hasattr(socket, "SO_EXCLUSIVEADDRUSE")
        assert ExclusiveServer.allow_reuse_address is (not exclusive)

    def test_main_refuses_the_session_views_port(self, workouts, monkeypatch, capsys):
        monkeypatch.setattr(edit, "load_settings", lambda: Settings())
        monkeypatch.setattr(
            edit.EditServer, "start", lambda self: pytest.fail("started")
        )
        assert edit.main(["--path", str(workouts), "--port", "8231"]) == 2
        assert "the session view's (WEBVIEW_PORT)" in capsys.readouterr().err


class _Started:
    """A stand-in for a started session process: alive until ``end()``."""

    def __init__(self):
        self.code = None

    def poll(self):
        return self.code

    def end(self):
        self.code = 0


class _Starter:
    """Records each start instead of running anything."""

    def __init__(self, fails: OSError | None = None):
        self.commands = []
        self.processes = []
        self.fails = fails

    def __call__(self, command):
        if self.fails is not None:
            raise self.fails
        self.commands.append(list(command))
        self.processes.append(_Started())
        return self.processes[-1]


@pytest.fixture
def free_port():
    """A port nothing holds: bound for a moment to find it, then let go, so
    the start's own check can bind it."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    assert port not in (8231, 8232)
    return port


class TestStartingASession:
    def editor(self, workouts, session_port, starter, reads=None, **kwargs):
        """An editor whose session would read ``reads`` (default: its own
        file), and whose starts go to ``starter``."""
        reads = workouts if reads is None else reads
        server = edit.EditServer(
            workouts,
            Settings(),
            port=0,
            session_port=session_port,
            starter=starter,
            session_settings=kwargs.pop(
                "session_settings", lambda: Settings(workouts_path=reads)
            ),
            end_wait=kwargs.pop("end_wait", 0.2),
            **kwargs,
        )
        server.start()
        return server

    def post(self, server, body=b"", path="/api/start", **headers):
        sent = {
            "Origin": f"http://127.0.0.1:{server.port}",
            "X-Edit-Token": server.token,
        }
        sent.update(headers)
        return request(server, "POST", path, body, sent)

    def test_it_starts_the_session_as_the_launcher_does(self, workouts, free_port):
        before = workouts.read_bytes()
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert (status, as_json(raw)) == (200, {"started": True})
        assert starter.commands == [[sys.executable, "-m", "homegym"]]
        assert workouts.read_bytes() == before
        assert backups(workouts) == []

    def test_the_command_takes_nothing_from_the_request(self):
        # The session reads its file from WORKOUTS_PATH, like every session.
        assert edit.SESSION_COMMAND == [sys.executable, "-m", "homegym"]

    @pytest.mark.parametrize(
        "headers",
        [
            {"X-Edit-Token": "wrong"},
            {"X-Edit-Token": None},
            {"Origin": None},
            {"Origin": "http://evil.example"},
            {"Origin": "null"},
        ],
    )
    def test_it_needs_the_token_and_this_origin(self, workouts, free_port, headers):
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            status, raw, _ = self.post(server, **headers)
        finally:
            server.stop()
        assert (status, as_json(raw)) == (403, {"error": "forbidden"})
        assert starter.commands == []

    @pytest.mark.parametrize("host", ["evil.example", "localhost.evil.example", False])
    def test_it_needs_this_host(self, workouts, free_port, host):
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            sent = {
                "Origin": f"http://127.0.0.1:{server.port}",
                "X-Edit-Token": server.token,
            }
            status, _, _ = request(server, "POST", "/api/start", b"", sent, host=host)
        finally:
            server.stop()
        assert status == 403
        assert starter.commands == []

    @pytest.mark.parametrize(
        "body, headers, status",
        [
            (b"{}", {}, 400),
            (b'{"command": "calc"}', {}, 400),
            (b"x", {"Content-Length": str(edit.MAX_BODY + 1)}, 413),
            (b"", {"Content-Length": "soon"}, 400),
        ],
    )
    def test_it_takes_no_body(self, workouts, free_port, body, headers, status):
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            got, _, _ = self.post(server, body, **headers)
        finally:
            server.stop()
        assert got == status
        assert starter.commands == []

    def test_only_post_to_the_start_starts(self, workouts, free_port):
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            assert request(server, "GET", "/api/start")[0] == 404
            assert self.post(server, path="/api/stop")[0] == 404
            assert self.post(server, path="/api/doc")[0] == 404
        finally:
            server.stop()
        assert starter.commands == []

    def test_not_while_a_session_runs_and_it_is_sent_nothing(self, workouts):
        stub, seen = TestTheSession().stub_session({"finished": False})
        starter = _Starter()
        server = self.editor(workouts, stub.server_address[1], starter)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
            stub.shutdown()
            stub.server_close()
        assert (status, as_json(raw)) == (409, {"error": edit.SESSION_RUNNING})
        assert starter.commands == []
        # Asked, never told: the running session is not stopped or touched.
        assert set(seen) == {("GET", "/state")}

    def test_not_when_the_session_views_port_is_taken(self, workouts, closed_port):
        # Another program holds the port: a new session would get no page and
        # has no window, so nobody could stop it. It is not a session, and
        # the answer says what is so and what to do.
        starter = _Starter()
        server = self.editor(workouts, closed_port, starter)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert (status, as_json(raw)) == (
            409,
            {"error": first_run.session_port_taken(closed_port)},
        )
        assert starter.commands == []

    def test_not_twice_while_the_first_is_starting(self, workouts, free_port):
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            assert self.post(server)[0] == 200
            # The first has not bound the session view's port yet.
            status, raw, _ = self.post(server)
            assert (status, as_json(raw)) == (
                409,
                {"error": f"{edit.SESSION_MESSAGE}."},
            )
            starter.processes[0].end()
            assert self.post(server)[0] == 200
        finally:
            server.stop()
        assert len(starter.commands) == 2

    def test_not_from_a_file_that_is_not_valid(self, workouts, free_port):
        broken = document()
        broken["exercise_sets"][0]["rows"][0]["time"] = "soon"
        workouts.write_text(store.dumps(broken), encoding="utf-8", newline="\n")
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 422
        assert as_json(raw)["errors"]
        assert starter.commands == []

    def test_not_from_a_file_that_cannot_be_read(self, workouts, free_port):
        workouts.write_bytes(b"{")
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 422
        assert starter.commands == []

    def test_not_when_a_session_would_read_another_file(
        self, workouts, free_port, tmp_path
    ):
        other = tmp_path / "other.json"
        starter = _Starter()
        server = self.editor(workouts, free_port, starter, reads=other)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 409
        # The page puts «Not started.» in front, so the text says only why.
        assert as_json(raw)["error"].startswith(f"A session reads {other}, not ")
        assert "WORKOUTS_PATH" in as_json(raw)["error"]
        assert starter.commands == []

    def test_not_from_the_editor_of_the_example_sets(self, free_port, tmp_path):
        # «Edit example sets»: the editor on the example file (--path), while
        # a session reads the user's own file. Start is refused, and nothing
        # is written: no log, no settings, no backup.
        examples = tmp_path / "examples"
        examples.mkdir()
        example = examples / "example_workouts.json"
        example.write_bytes(
            (edit.PROJECT_ROOT / "examples" / "example_workouts.json").read_bytes()
        )
        before = example.read_bytes()
        own = tmp_path / "workouts.json"
        log = tmp_path / "session_log.sqlite3"
        starter = _Starter()
        server = edit.EditServer(
            example,
            Settings(session_log_path=log),
            port=0,
            session_port=free_port,
            starter=starter,
            session_settings=lambda: Settings(workouts_path=own, session_log_path=log),
        )
        server.start()
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 409
        assert as_json(raw)["error"].startswith(f"A session reads {own}, not ")
        assert starter.commands == []
        assert example.read_bytes() == before
        assert sorted(p.name for p in tmp_path.rglob("*")) == [
            "example_workouts.json",
            "examples",
        ]

    def test_not_when_a_session_would_read_the_workbook(self, workouts, free_port):
        # WORKBOOK_PATH alone keeps the workbook.
        starter = _Starter()
        server = self.editor(
            workouts,
            free_port,
            starter,
            session_settings=lambda: Settings(env_keys=frozenset({"WORKBOOK_PATH"})),
        )
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 409
        assert str(Settings().workbook_path) in as_json(raw)["error"]
        assert starter.commands == []

    def test_not_when_the_settings_cannot_be_read(self, workouts, free_port):
        def broken_settings():
            raise SettingsError("WEBVIEW_PORT: not a port")

        starter = _Starter()
        server = self.editor(
            workouts, free_port, starter, session_settings=broken_settings
        )
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 409
        assert as_json(raw)["error"] == (
            "The settings cannot be read: WEBVIEW_PORT: not a port"
        )
        assert starter.commands == []

    def test_not_while_another_session_holds_the_start_lock(
        self, workouts, free_port, tmp_path
    ):
        log = tmp_path / "log.sqlite3"
        starter = _Starter()
        server = self.editor(
            workouts,
            free_port,
            starter,
            session_settings=lambda: Settings(
                workouts_path=workouts, session_log_path=log
            ),
        )
        try:
            with session_lock.SessionLock(session_lock.lock_path(log)) as other:
                assert other.acquire()
                status, raw, _ = self.post(server)
            again, _, _ = self.post(server)
        finally:
            server.stop()
        assert (status, as_json(raw)) == (409, {"error": session_lock.ALREADY})
        # Let go: the next click starts it.
        assert again == 200
        assert len(starter.commands) == 1

    def test_the_started_session_can_take_the_lock_the_editor_tried(
        self, workouts, free_port, tmp_path, monkeypatch
    ):
        # End to end with a real child process in place of the session,
        # started by the editor's own start_detached with its own flags: the
        # editor's try lets go at once, and the child inherits no handle, so
        # the child takes the start lock as a session's main does.
        log = tmp_path / "log.sqlite3"
        output = tmp_path / "child.log"
        monkeypatch.setattr(edit, "SESSION_OUTPUT", output)
        child = (
            "import sys\n"
            "from homegym.session_lock import SessionLock\n"
            "lock = SessionLock(sys.argv[1])\n"
            "print('held' if lock.acquire() and lock.held else 'refused')\n"
        )
        answers = []

        def start_child(command):
            assert command == edit.SESSION_COMMAND
            process = edit.start_detached(
                [sys.executable, "-c", child, str(session_lock.lock_path(log))]
            )
            process.wait(timeout=60)
            answers.append(output.read_text().strip())
            return process

        server = self.editor(
            workouts,
            free_port,
            start_child,
            session_settings=lambda: Settings(
                workouts_path=workouts, session_log_path=log
            ),
        )
        try:
            status, _, _ = self.post(server)
        finally:
            server.stop()
        assert status == 200
        assert answers == ["held"]

    def test_not_when_the_file_is_gone(self, workouts, free_port):
        starter = _Starter()
        server = self.editor(workouts, free_port, starter)
        try:
            workouts.unlink()
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert (status, as_json(raw)) == (409, {"error": f"{workouts} is gone"})
        assert starter.commands == []

    def test_a_start_that_fails_says_so(self, workouts, free_port):
        starter = _Starter(fails=FileNotFoundError(2, "No such file"))
        server = self.editor(workouts, free_port, starter)
        try:
            status, raw, _ = self.post(server)
        finally:
            server.stop()
        assert status == 500
        assert "could not start a session" in as_json(raw)["error"]

    def test_the_session_is_started_on_its_own_without_a_window(
        self, monkeypatch, tmp_path
    ):
        seen = {}

        def fake_popen(command, **kwargs):
            seen["command"] = command
            seen.update(kwargs)
            return "process"

        monkeypatch.setattr(edit.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(edit, "SESSION_OUTPUT", tmp_path / "out.log")
        assert edit.start_detached(["python", "-m", "x"]) == "process"
        assert seen["command"] == ["python", "-m", "x"]
        assert seen["cwd"] == edit.PROJECT_ROOT
        assert seen["stdin"] == edit.subprocess.DEVNULL
        assert seen["stderr"] == edit.subprocess.STDOUT
        assert seen["stdout"].name == str(tmp_path / "out.log")
        if sys.platform == "win32":
            flags = seen["creationflags"]
            assert flags & edit.subprocess.CREATE_NO_WINDOW
            assert flags & edit.subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            assert seen["start_new_session"] is True

    def test_a_real_editor_starts_real_sessions(self, workouts):
        server = edit.EditServer(workouts, Settings(), port=0)
        assert server._starter is edit.start_detached
        assert server._session_settings is edit.load_settings


@pytest.mark.parametrize(
    "state, runs",
    [
        ({"finished": False}, True),
        # Told to stop: finished at once, also while the voice ends its line.
        ({"finished": True, "ending": {}}, False),
        ({}, False),
    ],
)
def test_a_session_that_was_told_to_stop_does_not_count_as_running(state, runs):
    class View(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(state).encode("utf-8"))

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), View) as view:
        thread = threading.Thread(target=view.handle_request)
        thread.start()
        assert edit.session_running(view.server_port) is runs
        thread.join(timeout=10)


def test_the_editor_loads_no_speech():
    """The editor makes no sound: importing it loads neither speech nor the
    runner."""
    code = (
        "import sys, homegym.edit; "
        "print(sorted(m for m in sys.modules if m.startswith('homegym')))"
    )
    loaded_modules = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    for module in ("speech", "runner", "keep_awake", "main"):
        assert f"homegym.{module}'" not in loaded_modules
    assert "homegym.edit'" in loaded_modules


def test_the_doc_says_what_a_blank_time_gets_on_this_machine(
    workouts, tmp_path, closed_port
):
    # The page shows these in a blank time, so they must be the settings a
    # session plans with, in seconds.
    server = edit.EditServer(
        workouts,
        Settings(
            session_log_path=tmp_path / "log.sqlite3",
            fallback_interval=dt.timedelta(minutes=4),
            default_exercise_time=dt.timedelta(seconds=45),
        ),
        port=0,
        session_port=closed_port,
        request_timeout=1.0,
    )
    server.start()
    try:
        body = loaded(server)
    finally:
        server.stop()
    assert body["settings_defaults"] == {
        "fallback_interval": 240,
        "default_exercise_time": 45,
        "allow_stretches_after_last_exercise": True,
        "voice": None,
        "speech_rate": 250,
    }
    # Nothing came from the settings file of this PC, so none is locked.
    assert body["settings_locked"] == {}
    plain = Settings()
    assert edit._seconds(plain.fallback_interval) == 300
    assert edit._seconds(plain.default_exercise_time) == 60
    assert edit._seconds(dt.timedelta(seconds=1.5)) == 1.5


# --- Settings in the workout file, and the download ------------------------------


def test_the_doc_names_the_settings_the_settings_file_locks(
    workouts, tmp_path, closed_port
):
    server = edit.EditServer(
        workouts,
        Settings(
            session_log_path=tmp_path / "log.sqlite3",
            fallback_interval=dt.timedelta(minutes=4),
            voice="Zira",
            env_keys=frozenset({"FALLBACK_INTERVAL_SECONDS", "VOICE", "EDITOR_PORT"}),
        ),
        port=0,
        session_port=closed_port,
        request_timeout=1.0,
    )
    server.start()
    try:
        body = loaded(server)
    finally:
        server.stop()
    # Only the five settings.json may set, and only those the settings
    # file of this PC sets.
    assert body["settings_locked"] == {"fallback_interval": 240, "voice": "Zira"}


def put_settings(server, body, **headers):
    sent = {
        "Origin": f"http://127.0.0.1:{server.port}",
        "X-Edit-Token": server.token,
        "Content-Type": "application/json",
    }
    sent.update(headers)
    return request(server, "PUT", "/api/settings", body, sent)


def settings_backups(workouts):
    return sorted(workouts.parent.glob("settings.backup-*.json"))


def folder(workouts):
    return sorted(path.name for path in workouts.parent.iterdir())


def test_settings_live_in_their_own_file_beside_the_workout_file(server, workouts):
    assert server.settings_path == workouts.with_name("settings.json")
    first = loaded(server)
    assert (first["settings"], first["settings_version"]) == ({}, None)
    assert first["settings_path"] == str(workouts.with_name("settings.json"))
    assert first["settings_error"] is None
    # Reading made no file.
    assert folder(workouts) == ["workouts.json"]


def test_settings_are_saved_to_settings_json_and_read_back(server, workouts):
    before = workouts.read_bytes()
    status, raw, _ = put_settings(
        server,
        {
            "version": None,
            "settings": {"speech_rate": 180, "fallback_interval": "4:00"},
        },
    )
    assert status == 200
    path = workouts.with_name("settings.json")
    # One fixed order, whatever order the page sent.
    assert path.read_text(encoding="utf-8") == (
        '{\n  "fallback_interval": "4:00",\n  "speech_rate": 180\n}\n'
    )
    assert as_json(raw) == {"version": edit.version_of(path.read_bytes())}
    again = loaded(server)
    assert again["settings"] == {"fallback_interval": "4:00", "speech_rate": 180}
    assert again["settings_version"] == as_json(raw)["version"]
    # The workout file holds pools and sets only: it is not touched.
    assert workouts.read_bytes() == before
    assert "settings" not in again["doc"]
    # A first write has no old file to keep.
    assert folder(workouts) == ["settings.json", "workouts.json"]


def test_a_second_save_keeps_the_old_settings_as_a_backup(server, workouts):
    path = workouts.with_name("settings.json")
    _, raw, _ = put_settings(server, {"version": None, "settings": {"voice": "Zira"}})
    old = path.read_bytes()
    status, raw, _ = put_settings(
        server, {"version": as_json(raw)["version"], "settings": {"voice": "David"}}
    )
    assert status == 200
    assert json.loads(path.read_bytes()) == {"voice": "David"}
    assert [b.read_bytes() for b in settings_backups(workouts)] == [old]
    assert not list(workouts.parent.glob("*.tmp"))


def test_no_settings_and_no_file_writes_nothing(server, workouts):
    status, raw, _ = put_settings(server, {"version": None, "settings": {}})
    assert (status, as_json(raw)) == (200, {"version": None})
    assert folder(workouts) == ["workouts.json"]


def test_unchanged_settings_are_not_written_again(server, workouts):
    path = workouts.with_name("settings.json")
    path.write_text('{"speech_rate": 180}', encoding="utf-8")
    version = loaded(server)["settings_version"]
    status, raw, _ = put_settings(
        server, {"version": version, "settings": {"speech_rate": 180}}
    )
    assert (status, as_json(raw)) == (200, {"version": version})
    assert path.read_text(encoding="utf-8") == '{"speech_rate": 180}'
    assert settings_backups(workouts) == []


def test_emptied_settings_leave_an_empty_object_and_a_backup(server, workouts):
    path = workouts.with_name("settings.json")
    path.write_text('{"speech_rate": 180}\n', encoding="utf-8")
    version = loaded(server)["settings_version"]
    status, _, _ = put_settings(server, {"version": version, "settings": {}})
    assert status == 200
    assert path.read_text(encoding="utf-8") == "{}\n"
    assert len(settings_backups(workouts)) == 1


@pytest.mark.parametrize(
    "settings, where",
    [
        ({"speech_rate": "fast"}, "settings, speech_rate"),
        ({"fallback_interval": 0}, "settings, fallback_interval"),
        ({"voice": ""}, "settings, voice"),
        ({"webview_port": 80}, "settings"),
        ([], "settings"),
    ],
)
def test_a_bad_setting_is_refused_and_nothing_is_written(
    server, workouts, settings, where
):
    status, raw, _ = put_settings(server, {"version": None, "settings": settings})
    assert status == 422
    assert as_json(raw)["errors"][0]["where"] == where
    assert folder(workouts) == ["workouts.json"]


def test_a_settings_file_that_changed_is_not_written_over(server, workouts):
    path = workouts.with_name("settings.json")
    path.write_text('{"speech_rate": 180}', encoding="utf-8")
    version = loaded(server)["settings_version"]
    path.write_text('{"speech_rate": 200}', encoding="utf-8")
    status, raw, _ = put_settings(
        server, {"version": version, "settings": {"speech_rate": 300}}
    )
    assert status == 409
    assert as_json(raw) == {
        "error": "stale",
        "version": edit.version_of(path.read_bytes()),
    }
    assert path.read_text(encoding="utf-8") == '{"speech_rate": 200}'
    assert settings_backups(workouts) == []


def test_a_settings_file_made_meanwhile_is_not_written_over(server, workouts):
    path = workouts.with_name("settings.json")
    assert loaded(server)["settings_version"] is None
    path.write_text('{"voice": "Zira"}', encoding="utf-8")
    status, raw, _ = put_settings(
        server, {"version": None, "settings": {"voice": "David"}}
    )
    assert status == 409 and as_json(raw)["error"] == "stale"
    assert path.read_text(encoding="utf-8") == '{"voice": "Zira"}'


def test_a_settings_file_that_is_gone_is_not_made_again(server, workouts):
    path = workouts.with_name("settings.json")
    path.write_text('{"voice": "Zira"}', encoding="utf-8")
    version = loaded(server)["settings_version"]
    path.unlink()
    status, raw, _ = put_settings(
        server, {"version": version, "settings": {"voice": "David"}}
    )
    assert (status, as_json(raw)) == (409, {"error": "stale", "version": None})
    assert not path.exists()


@pytest.mark.parametrize(
    "text, said",
    [
        ('{"speech_rate": "fast"}', "settings.json, speech_rate: expected a whole"),
        ('{"volume": 3}', "settings.json: unknown field 'volume'"),
        ("[1, 2]", "settings.json: expected an object"),
        ("{not json", "settings.json"),
        ('{"voice": "a", "voice": "b"}', "the field 'voice' appears twice"),
    ],
)
def test_an_unreadable_settings_file_is_named_and_never_written_over(
    server, workouts, text, said
):
    path = workouts.with_name("settings.json")
    path.write_text(text, encoding="utf-8")
    body = loaded(server)
    # The file and the field, and nothing of it is taken.
    assert said in body["settings_error"]
    assert str(path) in body["settings_error"]
    assert (body["settings"], body["settings_version"]) == ({}, None)
    for version in (None, edit.version_of(path.read_bytes())):
        status, raw, _ = put_settings(
            server, {"version": version, "settings": {"speech_rate": 180}}
        )
        assert status == 409
        assert said in as_json(raw)["error"]
        assert "does not write over" in as_json(raw)["error"]
    assert path.read_text(encoding="utf-8") == text
    assert settings_backups(workouts) == []
    # The workout file can still be saved.
    first = loaded(server)
    doc = first["doc"]
    doc["exercise_sets"][1]["name"] = "Renamed"
    assert put(server, {"version": first["version"], "doc": doc})[0] == 200


def test_settings_bytes_that_are_not_utf8_are_an_error_not_a_crash(server, workouts):
    workouts.with_name("settings.json").write_bytes(b'{"voice": "\xff"}')
    assert "not UTF-8 text" in loaded(server)["settings_error"]


@pytest.mark.parametrize(
    "headers, status",
    [
        ({"X-Edit-Token": None}, 403),
        ({"X-Edit-Token": "wrong"}, 403),
        ({"Origin": "http://evil.example"}, 403),
        ({"Origin": None}, 403),
        ({"Content-Type": "text/plain"}, 415),
    ],
)
def test_a_settings_save_is_guarded_like_a_save(server, workouts, headers, status):
    answer = put_settings(
        server, {"version": None, "settings": {"speech_rate": 180}}, **headers
    )
    assert answer[0] == status
    assert folder(workouts) == ["workouts.json"]


def test_a_settings_save_is_refused_to_another_host(server, workouts):
    sent = {
        "Origin": f"http://127.0.0.1:{server.port}",
        "X-Edit-Token": server.token,
        "Content-Type": "application/json",
    }
    status, _, _ = request(
        server,
        "PUT",
        "/api/settings",
        {"version": None, "settings": {"speech_rate": 180}},
        sent,
        host="evil.example",
    )
    assert status == 403
    assert folder(workouts) == ["workouts.json"]


@pytest.mark.parametrize(
    "body",
    [
        {"settings": {}},
        {"version": None},
        {"version": 3, "settings": {}},
        {"version": None, "settings": {}, "doc": {}},
        [],
    ],
)
def test_a_settings_save_must_have_the_right_shape(server, workouts, body):
    assert put_settings(server, body)[0] == 400
    assert folder(workouts) == ["workouts.json"]


def test_the_workout_file_takes_no_settings(server, workouts):
    before = workouts.read_bytes()
    first = loaded(server)
    doc = first["doc"]
    doc["settings"] = {"speech_rate": 180}
    status, raw, _ = put(server, {"version": first["version"], "doc": doc})
    assert status == 422
    assert "unknown field 'settings'" in json.dumps(as_json(raw))
    assert workouts.read_bytes() == before


def test_a_workout_file_named_settings_json_has_no_settings_file(tmp_path, closed_port):
    path = tmp_path / "settings.json"
    path.write_text(store.dumps(document()), encoding="utf-8", newline="\n")
    before = path.read_bytes()
    running = edit.EditServer(
        path, Settings(), port=0, session_port=closed_port, request_timeout=1.0
    )
    running.start()
    try:
        body = loaded(running)
        answer = put_settings(
            running, {"version": None, "settings": {"speech_rate": 180}}
        )
    finally:
        running.stop()
    assert body["settings_path"] is None and body["settings_error"]
    assert answer[0] == 409
    assert path.read_bytes() == before


def test_download_gives_the_files_bytes_as_an_attachment(server, workouts):
    status, raw, response = request(
        server, "GET", "/api/download", headers={"X-Edit-Token": server.token}
    )
    assert status == 200
    assert raw == workouts.read_bytes()
    assert (
        response.getheader("Content-Disposition")
        == 'attachment; filename="workouts.json"'
    )
    assert response.getheader("Content-Type") == "application/json; charset=utf-8"
    assert response.getheader("Cache-Control") == "no-store"
    # A download writes nothing.
    assert backups(workouts) == []


@pytest.mark.parametrize(
    "headers, host",
    [
        ({}, None),  # no token: a link on another site
        ({"X-Edit-Token": "wrong"}, None),
        ({"X-Edit-Token": None, "Origin": "http://evil.example"}, None),
        ({"X-Edit-Token": "TOKEN"}, "evil.example"),  # another Host
        ({"X-Edit-Token": "TOKEN", "Origin": "http://evil.example"}, None),
    ],
)
def test_download_is_refused_without_the_token_or_from_elsewhere(
    server, workouts, headers, host
):
    sent = {
        key: (server.token if value == "TOKEN" else value)
        for key, value in headers.items()
    }
    status, raw, response = request(
        server, "GET", "/api/download", headers=sent, host=host
    )
    assert status == 403
    assert workouts.read_bytes() not in raw
    assert response.getheader("Content-Disposition") is None


def test_download_of_a_file_that_is_gone_is_a_404(server, workouts):
    workouts.unlink()
    status, raw, _ = request(
        server, "GET", "/api/download", headers={"X-Edit-Token": server.token}
    )
    assert status == 404
    assert "is gone" in as_json(raw)["error"]


def test_the_attachment_name_is_safe_in_a_header():
    assert edit._attachment("workouts.json") == 'attachment; filename="workouts.json"'
    assert edit._attachment('a"b\r\nX: y.json') == (
        'attachment; filename="a_b__X_ y.json"; '
        "filename*=UTF-8''a%22b%0D%0AX%3A%20y.json"
    )
    assert edit._attachment("økt.json") == (
        "attachment; filename=\"_kt.json\"; filename*=UTF-8''%C3%B8kt.json"
    )


def test_a_save_is_checked_with_the_settings_a_session_will_use(server, workouts):
    # A session applies settings.json before it reads the sets, so the check
    # before a save does too.
    workouts.with_name("settings.json").write_text(
        '{"fallback_interval": "1:11"}', encoding="utf-8"
    )
    seen = []
    real = edit.resolve_workout

    def spy(workout, defaults, settings, rng):
        seen.append(settings.fallback_interval)
        return real(workout, defaults, settings, rng=rng)

    first = loaded(server)
    doc = first["doc"]
    doc["exercise_sets"][1]["name"] = "Renamed"
    import unittest.mock

    with unittest.mock.patch.object(edit, "resolve_workout", spy):
        assert put(server, {"version": first["version"], "doc": doc})[0] == 200
    assert seen and set(seen) == {dt.timedelta(seconds=71)}


def test_the_settings_file_of_this_pc_wins_in_the_check_too(workouts, closed_port):
    workouts.with_name("settings.json").write_text(
        '{"fallback_interval": "1:11", "speech_rate": 180}', encoding="utf-8"
    )
    running = edit.EditServer(
        workouts,
        Settings(
            fallback_interval=dt.timedelta(minutes=4),
            env_keys=frozenset({"FALLBACK_INTERVAL_SECONDS"}),
        ),
        port=0,
        session_port=closed_port,
        request_timeout=1.0,
    )
    used = running.run_settings()
    assert used.fallback_interval == dt.timedelta(minutes=4)
    assert used.speech_rate == 180


def test_an_unreadable_settings_file_leaves_the_check_this_machines(
    workouts, closed_port
):
    workouts.with_name("settings.json").write_text("{", encoding="utf-8")
    base = Settings()
    running = edit.EditServer(
        workouts, base, port=0, session_port=closed_port, request_timeout=1.0
    )
    # Nothing from the file: only the log is the workout file's own.
    assert running.run_settings() == dataclasses.replace(
        base, session_log_path=workouts.with_name("session_log.sqlite3")
    )


# --- The voices installed on this PC ----------------------------------------------


def _with_voices(workouts, closed_port, voice_names):
    return edit.EditServer(
        workouts,
        Settings(),
        port=0,
        session_port=closed_port,
        request_timeout=1.0,
        voice_names=voice_names,
    )


def test_voices_are_read_once_and_served(workouts, closed_port):
    calls = []

    def names():
        calls.append(1)
        return ["Microsoft Zira Desktop - English (United States)", "Some Other Voice"]

    server = _with_voices(workouts, closed_port, names)
    server.start()
    try:
        first = request(server, "GET", "/api/voices")
        second = request(server, "GET", "/api/voices")
    finally:
        server.stop()
    assert first[0] == second[0] == 200
    assert (
        as_json(first[1])
        == as_json(second[1])
        == {
            "voices": [
                "Microsoft Zira Desktop - English (United States)",
                "Some Other Voice",
            ]
        }
    )
    assert calls == [1]


@pytest.mark.parametrize("failure", [None, RuntimeError("no SAPI"), OSError("COM")])
def test_voices_that_cannot_be_read_are_null_not_an_error(
    workouts, closed_port, failure
):
    calls = []

    def names():
        calls.append(1)
        if failure is not None:
            raise failure
        return None

    server = _with_voices(workouts, closed_port, names)
    server.start()
    try:
        status, raw, _ = request(server, "GET", "/api/voices")
        request(server, "GET", "/api/voices")
    finally:
        server.stop()
    assert (status, as_json(raw)) == (200, {"voices": None})
    # Not asked again in this run.
    assert calls == [1]


def test_voices_are_not_read_until_asked_for(workouts, closed_port):
    calls = []
    server = _with_voices(workouts, closed_port, lambda: calls.append(1) or [])
    server.start()
    try:
        loaded(server)
    finally:
        server.stop()
    assert calls == []


def test_voices_default_to_the_ones_windows_lists(server, monkeypatch):
    # The seam every test runs behind (conftest): the real reader is never
    # called, and its answer is what the editor serves.
    from homegym import installed_voices

    monkeypatch.setattr(
        installed_voices, "installed_voice_names", lambda: ["Only voice"]
    )
    status, raw, _ = request(server, "GET", "/api/voices")
    assert as_json(raw) == {"voices": ["Only voice"]}


def test_voices_are_refused_to_another_host(server):
    status, raw, _ = request(server, "GET", "/api/voices", host="evil.example")
    assert status == 403


def test_a_settings_file_that_appears_at_the_last_moment_is_not_replaced(
    server, workouts, monkeypatch
):
    # The file is made after the editor looked and found none, right before
    # its write.
    path = workouts.with_name("settings.json")
    real = store.write_atomically

    def late(target, text, *args, **kwargs):
        path.write_bytes(b'{"voice": "Zira"}')
        return real(target, text, *args, **kwargs)

    monkeypatch.setattr(store, "write_atomically", late)
    status, raw, _ = put_settings(
        server, {"version": None, "settings": {"voice": "David"}}
    )
    assert status == 409
    assert as_json(raw) == {
        "error": "stale",
        "version": edit.version_of(b'{"voice": "Zira"}'),
    }
    assert path.read_bytes() == b'{"voice": "Zira"}'
    assert folder(workouts) == ["settings.json", "workouts.json"]


class TestSwitchingTheStretchUnit:
    """POST /api/stretch-unit: every number converted with N, under the same
    guard and checks as a save."""

    def serve(self, workouts, closed_port, log):
        running = edit.EditServer(
            workouts,
            Settings(session_log_path=log),
            port=0,
            session_port=closed_port,
            request_timeout=1.0,
        )
        running.start()
        return running

    @pytest.fixture
    def log(self, tmp_path):
        return tmp_path / "session_log.sqlite3"  # absent until a test writes it

    @pytest.fixture
    def running(self, workouts, closed_port, log):
        server = self.serve(workouts, closed_port, log)
        yield server
        server.stop()

    def post(self, server, body, **headers):
        sent = {
            "Origin": f"http://127.0.0.1:{server.port}",
            "X-Edit-Token": server.token,
            "Content-Type": "application/json",
        }
        sent.update(headers)
        return request(server, "POST", "/api/stretch-unit", body, sent)

    def version(self, workouts):
        return hashlib.sha256(workouts.read_bytes()).hexdigest()

    def test_to_session_and_back_with_n_given(self, running, workouts):
        status, raw, _ = self.post(
            running,
            {"version": self.version(workouts), "unit": "session", "per_week": 2},
        )
        assert status == 200, raw
        answer = as_json(raw)
        on_disk = store.loads(workouts.read_text("utf-8"))
        assert answer["doc"] == on_disk
        assert answer["version"] == self.version(workouts)
        assert answer["stretch_unit"] == "session"
        assert on_disk["stretch_unit"] == "session"
        assert on_disk["stretch_sets"][0]["rows"] == [
            {"name": "hip", "probability": 0.45},
            {"name": "calf", "time": 30},
        ]
        assert answer["report"][0] == "N = 2 sessions a week, as you gave it."
        assert (
            "frequency 0.9 a week -> chance 0.45 a session: 1 row" in answer["report"]
        )
        assert len(backups(workouts)) == 1
        assert loaded(running)["doc"] == on_disk

        status, raw, _ = self.post(
            running,
            {"version": answer["version"], "unit": "week", "per_week": 2},
        )
        assert status == 200, raw
        assert workouts.read_text("utf-8") == store.dumps(document())
        assert len(backups(workouts)) == 2

    def test_n_is_read_from_the_log_read_only(self, running, workouts, log):
        now = dt.datetime.now()
        for days in (1, 2, 3, 4, 5, 6, 7, 8, 60):
            writer = SessionLog(log)
            writer.start("Legs", now - dt.timedelta(days=days, hours=1))
            writer.record_exercise("squats", now - dt.timedelta(days=days))
            writer.finish(now - dt.timedelta(days=days))
        before = hashlib.sha256(log.read_bytes()).hexdigest()
        status, raw, _ = self.post(
            running, {"version": self.version(workouts), "unit": "session"}
        )
        assert status == 200, raw
        assert as_json(raw)["report"][0].startswith(
            "N = 2 sessions a week, from the session log"
        )
        rows = store.loads(workouts.read_text("utf-8"))["stretch_sets"][0]["rows"]
        assert rows[0]["probability"] == pytest.approx(0.45)
        assert hashlib.sha256(log.read_bytes()).hexdigest() == before

    @pytest.mark.parametrize("state", ["missing", "unreadable"])
    def test_no_log_to_read_asks_for_n_and_writes_nothing(
        self, running, workouts, log, state
    ):
        if state == "unreadable":
            log.write_bytes(b"not a database" * 100)
        before = workouts.read_bytes()
        status, raw, _ = self.post(
            running, {"version": self.version(workouts), "unit": "session"}
        )
        assert status == 422
        answer = as_json(raw)
        assert answer["needs"] == "per_week"
        assert "how many times a week you train is unknown" in answer["error"]
        assert workouts.read_bytes() == before
        assert backups(workouts) == []
        assert log.exists() == (state == "unreadable")

    def write_log(self, log, days_ago):
        now = dt.datetime.now()
        for days in days_ago:
            writer = SessionLog(log)
            writer.start("Legs", now - dt.timedelta(days=days, hours=1))
            writer.record_exercise("squats", now - dt.timedelta(days=days))
            writer.finish(now - dt.timedelta(days=days))

    @pytest.mark.parametrize("state", ["empty", "old"])
    def test_no_session_in_28_days_asks_for_n_and_writes_nothing(
        self, running, workouts, log, state
    ):
        # N would be the floor of 1: never assumed, since a switch converts
        # every number for good (3.25 times too high a chance, every f = 1
        # without its cap on the way back).
        if state == "empty":
            import homegym.log as log_module

            conn = sqlite3.connect(log)
            conn.executescript(log_module._SCHEMA)
            conn.close()
        else:
            self.write_log(log, (40, 50, 60))
        before = workouts.read_bytes()
        status, raw, _ = self.post(
            running, {"version": self.version(workouts), "unit": "session"}
        )
        assert status == 422, raw
        answer = as_json(raw)
        assert answer["needs"] == "per_week"
        expected = (
            "holds no session yet"
            if state == "empty"
            else "shows no session in the last 28 days"
        )
        assert expected in answer["error"]
        assert workouts.read_bytes() == before
        assert backups(workouts) == []

    @pytest.mark.parametrize(
        "unit, says", [("week", "per week already"), ("month", "the unit must be")]
    )
    def test_a_bad_or_the_same_unit_is_named_before_n_is_asked_for(
        self, running, workouts, unit, says
    ):
        # No log here: the unit is checked first, so this is no «needs».
        status, raw, _ = self.post(
            running, {"version": self.version(workouts), "unit": unit}
        )
        assert status == 422
        answer = as_json(raw)
        assert "needs" not in answer
        assert says in answer["errors"][0]["message"]

    def test_a_stale_version_writes_nothing(self, running, workouts):
        before = workouts.read_bytes()
        status, raw, _ = self.post(
            running, {"version": "0" * 64, "unit": "session", "per_week": 2}
        )
        assert status == 409
        assert as_json(raw) == {"error": "stale", "version": self.version(workouts)}
        assert workouts.read_bytes() == before

    def test_the_same_unit_is_refused(self, running, workouts):
        status, raw, _ = self.post(
            running, {"version": self.version(workouts), "unit": "week", "per_week": 2}
        )
        assert status == 422
        assert "per week already" in as_json(raw)["errors"][0]["message"]
        assert backups(workouts) == []

    def test_a_file_that_is_not_valid_is_not_switched(self, running, workouts):
        doc = document(tonight={"exercise_set": "Legs", "stretch_set": "Gone"})
        workouts.write_text(store.dumps(doc), encoding="utf-8", newline="\n")
        before = workouts.read_bytes()
        status, raw, _ = self.post(
            running,
            {"version": self.version(workouts), "unit": "session", "per_week": 2},
        )
        assert status == 422
        assert as_json(raw)["errors"]
        assert workouts.read_bytes() == before

    def test_a_number_too_large_to_convert_writes_nothing(self, running, workouts):
        doc = document(stretch_unit="session")
        doc["stretch_sets"][0]["rows"][0] = {"name": "hip", "probability": 1e308}
        workouts.write_text(store.dumps(doc), encoding="utf-8", newline="\n")
        before = workouts.read_bytes()
        status, raw, _ = self.post(
            running, {"version": self.version(workouts), "unit": "week", "per_week": 3}
        )
        assert status == 422
        assert "too large to convert" in as_json(raw)["errors"][0]["message"]
        assert workouts.read_bytes() == before

    @pytest.mark.parametrize(
        "body",
        [
            {"unit": "session"},
            {"version": "x"},
            {"version": "x", "unit": "session", "doc": {}},
            {"version": 1, "unit": "session"},
            [1],
        ],
    )
    def test_a_bad_body_is_refused(self, running, workouts, body):
        before = workouts.read_bytes()
        status, _, _ = self.post(running, body)
        assert status == 400
        assert workouts.read_bytes() == before

    @pytest.mark.parametrize("per_week", [0, 0.5, "2", True, None, 51, 10**400])
    def test_n_must_be_a_number_from_1_to_50(self, running, workouts, per_week):
        body = {
            "version": self.version(workouts),
            "unit": "session",
            "per_week": per_week,
        }
        status, raw, _ = self.post(running, body)
        assert status == 400  # null too: leave the key out to read the log
        assert "N, your sessions a week, must be a number from 1 to 50" in (
            as_json(raw)["error"]
        )
        assert backups(workouts) == []

    @pytest.mark.parametrize(
        "headers",
        [
            {"X-Edit-Token": "wrong"},
            {"X-Edit-Token": None},
            {"Origin": None},
            {"Origin": "http://evil.example"},
        ],
    )
    def test_it_needs_this_origin_and_the_token(self, running, workouts, headers):
        before = workouts.read_bytes()
        body = {"version": self.version(workouts), "unit": "session", "per_week": 2}
        status, _, _ = self.post(running, body, **headers)
        assert status == 403
        assert workouts.read_bytes() == before

    def test_a_foreign_host_is_refused(self, running, workouts):
        before = workouts.read_bytes()
        sent = {
            "Origin": f"http://127.0.0.1:{running.port}",
            "X-Edit-Token": running.token,
            "Content-Type": "application/json",
        }
        body = {"version": self.version(workouts), "unit": "session", "per_week": 2}
        status, _, _ = request(
            running, "POST", "/api/stretch-unit", body, sent, host="evil.example"
        )
        assert status == 403
        assert workouts.read_bytes() == before

    def test_only_json(self, running, workouts):
        body = {"version": self.version(workouts), "unit": "session", "per_week": 2}
        status, _, _ = self.post(running, body, **{"Content-Type": "text/plain"})
        assert status == 415


class TestSessionsCounted:
    """GET /api/doc's sessions_counted: what N is counted from, so the page
    can say «no sessions in the last 28 days» rather than show N = 1."""

    def read(self, workouts, log, closed_port):
        server = edit.EditServer(
            workouts,
            Settings(session_log_path=log),
            port=0,
            session_port=closed_port,
            request_timeout=1.0,
        )
        server.start()
        try:
            body = loaded(server)
        finally:
            server.stop()
        return body["sessions_per_week"], body["sessions_counted"]

    def write_log(self, log, days_ago):
        now = dt.datetime.now()
        for days in days_ago:
            writer = SessionLog(log)
            writer.start("Legs", now - dt.timedelta(days=days, hours=1))
            writer.record_exercise("squats", now - dt.timedelta(days=days))
            writer.finish(now - dt.timedelta(days=days))

    def test_sessions_in_the_window_are_counted(self, workouts, tmp_path, closed_port):
        log = tmp_path / "session_log.sqlite3"
        self.write_log(log, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 40))
        assert self.read(workouts, log, closed_port) == (2.5, 10)

    def test_only_old_sessions_count_none(self, workouts, tmp_path, closed_port):
        log = tmp_path / "session_log.sqlite3"
        self.write_log(log, (40, 50))
        assert self.read(workouts, log, closed_port) == (1.0, 0)

    def test_no_log_counts_nothing(self, workouts, tmp_path, closed_port):
        log = tmp_path / "session_log.sqlite3"
        assert self.read(workouts, log, closed_port) == (None, None)
        assert not log.exists()


class TestStats:
    """GET /api/stats: this workout file's own log, behind the same checks as
    the document, and a plain state when there is nothing to read."""

    def test_it_reads_the_log_beside_the_workout_file(self, server, workouts):
        log = workouts.with_name("session_log.sqlite3")
        writer = SessionLog(log)
        writer.start("Legs", dt.datetime.now() - dt.timedelta(hours=1))
        writer.record_exercise("squats", dt.datetime.now())
        before = log.read_bytes()
        status, raw, _ = request(server, "GET", "/api/stats")
        assert status == 200
        body, doc = as_json(raw), loaded(server)
        assert (body["state"], body["days_trained"]) == ("read", 1)
        for key in ("sessions_per_week", "sessions_counted"):
            assert body[key] == doc[key]
        assert log.read_bytes() == before

    def test_no_log_and_a_damaged_one_are_answers_not_errors(self, server, workouts):
        status, raw, _ = request(server, "GET", "/api/stats")
        assert (status, as_json(raw)["state"]) == (200, "none")
        log = workouts.with_name("session_log.sqlite3")
        assert not log.exists()
        log.write_bytes(b"not a database" * 100)
        status, raw, _ = request(server, "GET", "/api/stats")
        assert (status, as_json(raw)["state"]) == (200, "unreadable")

    def test_another_host_or_origin_is_refused(self, server):
        assert request(server, "GET", "/api/stats", host="evil.example")[0] == 403
        origin = {"Origin": "http://evil.example"}
        assert request(server, "GET", "/api/stats", headers=origin)[0] == 403


class TestHistory:
    """GET /history: the session view's history page, in the editor."""

    def test_it_shows_this_files_own_log_and_changes_nothing(self, server, workouts):
        log = workouts.with_name("session_log.sqlite3")
        writer = SessionLog(log)
        writer.start("Legs", dt.datetime(2020, 1, 2, 18, 0))
        writer.record_exercise("squats", dt.datetime(2020, 1, 2, 18, 1))
        before = log.read_bytes()
        status, raw, headers = request(server, "GET", "/history")
        page = raw.decode("utf-8")
        assert status == 200
        assert "<title>Training history</title>" in page
        assert "Thu 2 Jan 2020, 18:00" in page and "squats" in page
        assert "Back to the editor" in page and "Back to the workout" not in page
        assert server.token not in page
        assert log.read_bytes() == before

    def test_no_log_and_a_damaged_one_are_said_in_plain_words(self, server, workouts):
        log = workouts.with_name("session_log.sqlite3")
        status, raw, _ = request(server, "GET", "/history")
        assert status == 200 and b"No sessions recorded yet" in raw
        assert not log.exists()
        log.write_bytes(b"not a database" * 100)
        status, raw, _ = request(server, "GET", "/history")
        assert status == 200 and b"The training log could not be read." in raw

    def test_another_host_or_origin_is_refused(self, server):
        assert request(server, "GET", "/history", host="evil.example")[0] == 403
        origin = {"Origin": "http://evil.example"}
        assert request(server, "GET", "/history", headers=origin)[0] == 403


class TestNoWorkbookNeeded:
    """A user without Excel is told how to get a workout file from the
    example first; the import from a workbook comes second."""

    @pytest.mark.parametrize(
        "given",
        [None, "book.xlsx", "missing.json"],
    )
    def test_the_example_comes_first(self, tmp_path, given):
        path = None if given is None else tmp_path / given
        with pytest.raises(SettingsError) as raised:
            edit.workout_file(path, Settings())
        message = str(raised.value)
        example = "the editor makes user/workouts.json from it"
        assert message.count("Start from the example: ") == 1
        assert message.index(example) < message.index("import_xlsx")
        # Never a copy by hand, which could land on a file that is there.
        assert "copy " not in message
        assert "with an Excel workbook of your own" in message
        assert "Make one from your workbook" not in message


def test_the_page_names_its_file_and_folder_beside_the_token(tmp_path):
    file = tmp_path / 'a"&<b>.json'  # no such name on Windows, and still safe
    page = edit.render_page("t0ken", file)
    head = page[: page.index("</head>")]
    escaped = html.escape(str(file))
    assert head.count(f'<meta name="edit-file" content="{escaped}">') == 1
    folder = html.escape(str(PROJECT_ROOT))
    assert head.count(f'<meta name="edit-folder" content="{folder}">') == 1
    assert head.index("edit-token") < head.index("edit-file") < 2000
