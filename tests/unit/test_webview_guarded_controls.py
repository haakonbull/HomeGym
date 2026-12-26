"""The session-view button that starts a program, «configure workouts with
Excel» (POST /open-workbook), has exactly the /next-time guard: this server's Host, its Origin, and the
run's token in the header. A refused click starts and opens nothing. Every
server here binds port 0; nothing speaks.

Another method, a trailing slash or a query string gets no further: the
guard holds for /next-time too."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import socket

import pytest

from homegym.merge import PlannedExercise, SessionPlan
from homegym.webview import (
    GUARDED_CONTROLS,
    NEXT_TIME_TOKEN_HEADER,
    SessionServer,
    compute_view,
)

S = dt.timedelta(seconds=1)
START = dt.datetime(2026, 12, 22, 18, 0)
ENDPOINTS = sorted(GUARDED_CONTROLS)
# Every path behind the guard: the button, and + and − for next time.
ALL_GUARDED = sorted(GUARDED_CONTROLS | {"/next-time"})
CLICK = json.dumps({"line": 0, "delta": 1, "version": 0}).encode("utf-8")


def plan():
    return SessionPlan(
        workout_heading="Legs",
        exercises=(
            PlannedExercise(
                name="squat",
                interval=60 * S,
                exercise_time=60 * S,
                stretches=(),
                silent_rest=0 * S,
            ),
        ),
    )


@pytest.fixture
def served():
    """A server with the button and + and −, and what each was asked to
    do."""
    pressed: list[str] = []

    def nudge(line, delta, version):
        pressed.append("/next-time")
        return {"delta": delta, "where": "exercise set row"}

    server = SessionServer(
        lambda: compute_view(plan(), START, START),
        port=0,
        open_workbook=lambda: pressed.append("/open-workbook"),
        nudge=nudge,
    )
    server.start()
    assert server._bound_address()[1] not in (8231, 8232)
    try:
        yield server, pressed
    finally:
        server.stop()


def post(server, path, **how):
    return request(server, "POST", path, **how)[0]


def request(
    server,
    method,
    path,
    *,
    host=True,
    origin=True,
    token=True,
    headers=None,
    body=b"",
):
    """Send ``method path`` with the headers the page sends unless told
    otherwise; ``headers`` replace or add to the right ones. Returns the
    status and the headers of the answer."""
    _, port = server._bound_address()
    sent = {"Content-Length": str(len(body))}
    if body:
        sent["Content-Type"] = "application/json"
    if host:
        sent["Host"] = f"127.0.0.1:{port}"
    if origin:
        sent["Origin"] = f"http://127.0.0.1:{port}"
    if token:
        sent[NEXT_TIME_TOKEN_HEADER] = server.next_time_token
    sent.update(headers or {})
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for key, value in sent.items():
            conn.putheader(key, value)
        conn.endheaders(body)
        response = conn.getresponse()
        response.read()
        return response.status, response.headers
    finally:
        conn.close()


def get(server, host=None, with_headers=False):
    _, port = server._bound_address()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/", headers={} if host is None else {"Host": host})
        response = conn.getresponse()
        page = response.read().decode("utf-8")
        if with_headers:
            return response.status, page, response.headers
        return response.status, page
    finally:
        conn.close()


def test_it_is_guarded():
    assert GUARDED_CONTROLS == {"/open-workbook"}


@pytest.mark.parametrize("path", ENDPOINTS)
def test_the_right_request_is_let_in(served, path):
    server, pressed = served
    assert post(server, path) == 200
    assert pressed == [path]


@pytest.mark.parametrize("path", ENDPOINTS)
@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param({"origin": False}, id="no-origin"),
        pytest.param({"headers": {"Origin": "http://evil.example"}}, id="cross-origin"),
        pytest.param({"headers": {"Origin": "null"}}, id="null-origin"),
        pytest.param({"host": False}, id="no-host"),
        pytest.param({"headers": {"Host": "evil.example"}}, id="wrong-host"),
        pytest.param({"token": False}, id="no-token"),
        pytest.param({"headers": {NEXT_TIME_TOKEN_HEADER: "wrong"}}, id="wrong-token"),
        pytest.param({"headers": {NEXT_TIME_TOKEN_HEADER: ""}}, id="empty-token"),
    ],
)
def test_a_wrong_request_is_refused_and_nothing_is_done(served, path, wrong):
    server, pressed = served
    assert post(server, path, **wrong) == 403
    assert pressed == []


@pytest.mark.parametrize("path", ENDPOINTS)
def test_a_plain_form_post_is_refused(served, path):
    # What another site's auto-submitted form sends: no token, its own Origin.
    server, pressed = served
    status = post(
        server,
        path,
        token=False,
        headers={
            "Origin": "http://evil.example",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert status == 403
    assert pressed == []


def test_the_page_shows_it_with_the_token(served):
    server, _ = served
    status, page = get(server)
    assert status == 200
    assert 'data-guarded="/open-workbook"' in page
    assert f'const CONTROL_TOKEN = "{server.next_time_token}";' in page
    assert 'action="/open-workbook"' not in page


def test_a_page_under_another_host_gets_neither_it_nor_the_token(served):
    # A rebound name gets the page, but nothing to start a program with.
    server, _ = served
    status, page = get(server, host="evil.example")
    assert status == 200
    assert 'data-guarded="' not in page
    assert "const CONTROL_TOKEN = null;" in page
    assert server.next_time_token not in page


def test_without_it_there_is_no_token_in_the_page():
    server = SessionServer(lambda: compute_view(plan(), START, START), port=0)
    server.start()
    try:
        status, page = get(server)
        assert status == 200
        assert "const CONTROL_TOKEN = null;" in page
        assert server.next_time_token not in page
        for path in ENDPOINTS:
            assert post(server, path) == 404
    finally:
        server.stop()


def test_a_failing_action_is_a_500_and_the_view_goes_on(capsys):
    def boom():
        raise RuntimeError("could not start")

    server = SessionServer(
        lambda: compute_view(plan(), START, START), port=0, open_workbook=boom
    )
    server.start()
    try:
        assert post(server, "/open-workbook") == 500
        assert get(server)[0] == 200
    finally:
        server.stop()
    assert "control /open-workbook failed: could not start" in capsys.readouterr().err


def body_for(path):
    return CLICK if path == "/next-time" else b""


@pytest.mark.parametrize("path", ALL_GUARDED)
@pytest.mark.parametrize(
    "method, status",
    [("GET", 404), ("HEAD", 501), ("OPTIONS", 501), ("PUT", 501), ("DELETE", 501)],
)
def test_another_method_does_nothing_even_with_the_token(served, path, method, status):
    # Only POST reaches the guard; HEAD and OPTIONS have no handler at all,
    # so not even a preflight is answered with a yes.
    server, pressed = served
    answer, headers = request(server, method, path, body=body_for(path))
    assert answer == status
    assert pressed == []
    assert headers.get("Access-Control-Allow-Origin") is None


@pytest.mark.parametrize("path", ALL_GUARDED)
def test_a_trailing_slash_is_another_path(served, path):
    server, pressed = served
    assert request(server, "POST", path + "/", body=body_for(path))[0] == 404
    assert pressed == []


@pytest.mark.parametrize("path", ALL_GUARDED)
@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param({"token": False}, id="no-token"),
        pytest.param({"headers": {"Origin": "http://evil.example"}}, id="cross-origin"),
        pytest.param({"headers": {"Host": "evil.example"}}, id="wrong-host"),
    ],
)
def test_a_query_string_is_guarded_as_without_one(served, path, wrong):
    # The token in the query is not the token: only the header counts.
    server, pressed = served
    query = f"{path}?{NEXT_TIME_TOKEN_HEADER}={server.next_time_token}"
    assert request(server, "POST", query, body=body_for(path), **wrong)[0] == 403
    assert pressed == []
    assert request(server, "POST", query, body=body_for(path))[0] == 200
    assert pressed == [path]


@pytest.mark.parametrize(
    "method, path, status",
    [
        ("POST", "/nowhere", 404),
        ("POST", "/restart", 404),  # a control this server does not have
        ("GET", "/nowhere", 404),
        ("PUT", "/next-time", 501),
        ("DELETE", "/", 501),
        ("POST", "/pause", 303),
    ],
)
def test_an_answer_waits_until_the_body_is_read(method, path, status):
    # Closed with the body unread, the connection is reset on Windows, and
    # now and then the client got the reset instead of the answer. So the
    # headers alone get no answer yet; the last byte of the body brings it.
    server = SessionServer(
        lambda: compute_view(plan(), START, START), port=0, pause=lambda: None
    )
    server.start()
    try:
        _, port = server._bound_address()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
            head = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            client.sendall(f"{head}Content-Length: 2\r\n\r\nx".encode("ascii"))
            client.settimeout(0.3)
            with pytest.raises(TimeoutError):
                client.recv(1)
            client.settimeout(5)
            client.sendall(b"x")
            answer = b""
            while part := client.recv(4096):
                answer += part
        assert answer.split()[1] == str(status).encode("ascii")
    finally:
        server.stop()


def test_a_request_line_that_makes_no_sense_is_answered():
    # It has no headers to look for a body in.
    server = SessionServer(lambda: compute_view(plan(), START, START), port=0)
    server.start()
    try:
        _, port = server._bound_address()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
            client.sendall(b"what is this now\r\n\r\n")
            assert b"400" in client.recv(4096)
    finally:
        server.stop()


def test_the_page_with_the_token_is_never_stored(served):
    server, _ = served
    status, page, headers = get(server, with_headers=True)
    assert status == 200 and server.next_time_token in page
    assert headers["Cache-Control"] == "no-store"


def test_the_page_has_a_line_for_why_a_button_did_nothing(served):
    server, _ = served
    page = get(server)[1]
    assert '<div id="control-status" class="faint" hidden></div>' in page
    assert "403: EARLIER_SESSION" in page


def test_without_the_button_there_is_no_such_line():
    server = SessionServer(lambda: compute_view(plan(), START, START), port=0)
    server.start()
    try:
        assert 'id="control-status"' not in get(server)[1]
    finally:
        server.stop()
