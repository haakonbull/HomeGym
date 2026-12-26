"""The + and − for next time in the session view: POST /next-time has the
editor's guard: the Host must be this server, an Origin is required and must
be this server, and the run's token must come in its header. It changes only
memory, through the injected ``nudge``. Every server here binds port 0;
nothing speaks."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import re

import pytest

from homegym.merge import PlannedExercise, PlannedStretch, SessionPlan
from homegym.next_time import EXERCISE_POOL, PlanTargets, Target
from homegym.webview import (
    NEXT_TIME_TOKEN_HEADER,
    SessionServer,
    SessionOver,
    StalePlan,
    compute_view,
    render_page,
    session_line_targets,
    session_plan_summary,
)

S = dt.timedelta(seconds=1)
START = dt.datetime(2026, 12, 22, 18, 0)


def plan():
    return SessionPlan(
        workout_heading="Legs",
        exercises=(
            PlannedExercise(
                name="squat",
                interval=180 * S,
                exercise_time=60 * S,
                stretches=(PlannedStretch("hip", 40 * S, 3),),
                silent_rest=80 * S,
            ),
            PlannedExercise(
                name="end",
                interval=30 * S,
                exercise_time=30 * S,
                stretches=(),
                silent_rest=0 * S,
            ),
        ),
    )


class Clicks:
    """A stand-in for main's nudge: records each click."""

    def __init__(self, answer=None, error=None):
        self.calls = []
        self.answer = (
            {"seconds": 181, "delta": 1, "where": "w"} if answer is None else answer
        )
        self.error = error

    def __call__(self, line, delta, version):
        self.calls.append((line, delta, version))
        if self.error is not None:
            raise self.error
        return self.answer


@pytest.fixture
def served():
    """A running server with + and − for next time, and its recorder."""
    clicks = Clicks()
    server = SessionServer(
        lambda: compute_view(plan(), START, START),
        port=0,
        next_times=lambda: {"version": 0, "lines": [None, None, None, None]},
        nudge=clicks,
        next_time_note="saved when the session ends",
    )
    server.start()
    try:
        yield server, clicks
    finally:
        server.stop()


def post(server, headers=None, body=None, *, host=True, origin=True, token=True):
    """POST /next-time with the right Host, Origin and token unless told
    otherwise; ``headers`` replace or add to them. Returns status and JSON."""
    _, port = server._bound_address()
    sent = {"Content-Type": "application/json"}
    if host:
        sent["Host"] = f"127.0.0.1:{port}"
    if origin:
        sent["Origin"] = f"http://127.0.0.1:{port}"
    if token:
        sent[NEXT_TIME_TOKEN_HEADER] = server.next_time_token
    sent.update(headers or {})
    data = json.dumps(
        {"line": 0, "delta": 1, "version": 0} if body is None else body
    ).encode("utf-8")
    sent["Content-Length"] = str(len(data))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest("POST", "/next-time", skip_host=True, skip_accept_encoding=True)
        for key, value in sent.items():
            conn.putheader(key, value)
        conn.endheaders(data)
        response = conn.getresponse()
        raw = response.read()
        try:
            return response.status, json.loads(raw)
        except ValueError:
            return response.status, None  # http.server's own error page
    finally:
        conn.close()


def get(server, path, host=None):
    _, port = server._bound_address()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={} if host is None else {"Host": host})
        response = conn.getresponse()
        return response.status, response.read().decode("utf-8")
    finally:
        conn.close()


# --- The guard ---------------------------------------------------------------


def test_the_right_host_origin_and_token_are_let_in(served):
    server, clicks = served
    assert post(server) == (200, clicks.answer)
    assert clicks.calls == [(0, 1, 0)]


def test_localhost_is_this_server_too(served):
    server, clicks = served
    _, port = server._bound_address()
    status, _ = post(
        server,
        {"Host": f"localhost:{port}", "Origin": f"http://localhost:{port}"},
    )
    assert status == 200 and len(clicks.calls) == 1


@pytest.mark.parametrize(
    "case",
    [
        "no host",
        "other host",
        "other port in host",
        "no origin",
        "other origin",
        "other port in origin",
        "https origin",
        "null origin",
        "no token",
        "wrong token",
        "empty token",
    ],
)
def test_the_guard_refuses_and_nothing_changes(served, case):
    server, clicks = served
    _, port = server._bound_address()
    kwargs, headers = {}, {}
    if case == "no host":
        kwargs["host"] = False
    elif case == "other host":
        headers["Host"] = f"evil.example:{port}"
    elif case == "other port in host":
        headers["Host"] = f"127.0.0.1:{port + 1}"
    elif case == "no origin":
        kwargs["origin"] = False
    elif case == "other origin":
        headers["Origin"] = "http://evil.example"
    elif case == "other port in origin":
        headers["Origin"] = f"http://127.0.0.1:{port + 1}"
    elif case == "https origin":
        headers["Origin"] = f"https://127.0.0.1:{port}"
    elif case == "null origin":
        headers["Origin"] = "null"
    elif case == "no token":
        kwargs["token"] = False
    elif case == "wrong token":
        last = "a" if server.next_time_token[-1] != "a" else "b"
        headers[NEXT_TIME_TOKEN_HEADER] = server.next_time_token[:-1] + last
    elif case == "empty token":
        headers[NEXT_TIME_TOKEN_HEADER] = ""

    assert post(server, headers, **kwargs) == (403, {"error": "forbidden"})
    assert clicks.calls == []


def test_each_server_has_a_token_of_its_own():
    a = SessionServer(lambda: None, port=0)
    b = SessionServer(lambda: None, port=0)
    assert a.next_time_token != b.next_time_token
    assert len(a.next_time_token) >= 40


# --- The click ---------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"line": 0, "delta": 1},
        {"line": 0, "delta": 1, "version": 0, "more": 1},
        {"line": True, "delta": 1, "version": 0},
        {"line": 0, "delta": 1.0, "version": 0},
        {"line": "0", "delta": 1, "version": 0},
        {"line": -1, "delta": 1, "version": 0},
        {"line": 0, "delta": 0, "version": 0},
        {"line": 0, "delta": 3601, "version": 0},
        [0, 1, 0],
    ],
)
def test_a_click_that_is_not_exactly_a_click_is_refused(served, body):
    server, clicks = served
    assert post(server, body=body)[0] == 400
    assert clicks.calls == []


def test_a_click_must_be_json(served):
    server, clicks = served
    assert post(server, {"Content-Type": "text/plain"})[0] == 400
    assert clicks.calls == []


def test_a_big_body_is_refused(served):
    server, clicks = served
    status, _ = post(
        server, body={"line": 0, "delta": 1, "version": 0, "pad": "x" * 2000}
    )
    assert status == 400 and clicks.calls == []


def test_a_line_with_no_target_is_not_found():
    server = SessionServer(lambda: None, port=0, nudge=lambda *a: None)
    server.start()
    try:
        assert post(server)[0] == 404
    finally:
        server.stop()


def test_a_click_on_a_replaced_plan_is_a_conflict():
    server = SessionServer(lambda: None, port=0, nudge=Clicks(error=StalePlan()))
    server.start()
    try:
        assert post(server)[0] == 409
    finally:
        server.stop()


def test_without_nudge_there_is_no_endpoint_and_no_token_in_the_page():
    server = SessionServer(
        lambda: compute_view(plan(), START, START),
        port=0,
        next_time_note="needs the workout file",
    )
    server.start()
    try:
        assert post(server)[0] == 404
        status, page = get(server, "/")
        assert status == 200
        assert "const NEXT_TIME_TOKEN = null;" in page
        assert server.next_time_token not in page
        assert (
            '<div id="next-time-note" class="faint">needs the workout file</div>'
            in page
        )
    finally:
        server.stop()


def test_a_history_in_another_log_is_said_under_the_plan():
    server = SessionServer(
        lambda: compute_view(plan(), START, START),
        port=0,
        history_note="the log at <there> is not used",
    )
    server.start()
    try:
        said = 'id="history-note" class="faint">Note: the log at &lt;there&gt; is'
        assert said in get(server, "/")[1]
        # It names files on this machine: not under another name.
        _, port = server._bound_address()
        _, page = get(server, "/", host=f"evil.example:{port}")
        assert 'id="history-note"' not in page
    finally:
        server.stop()
    assert 'id="history-note"' not in render_page(compute_view(plan(), START, START))


def test_the_old_controls_need_no_token():
    # The guard covers what starts a program or changes a time: pause and stop
    # still take a plain POST with no token, as before, and answer with the
    # page.
    import urllib.request

    pressed = []
    server = SessionServer(
        lambda: compute_view(plan(), START, START),
        port=0,
        pause=lambda: pressed.append("pause"),
        stop=lambda: pressed.append("stop"),
        nudge=Clicks(),
    )
    url = server.start()
    try:
        for path in ("pause", "stop"):
            request = urllib.request.Request(url + path, method="POST")
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 200  # 303 to the page, followed
    finally:
        server.stop()
    assert pressed == ["pause", "stop"]


# --- The page and /state -----------------------------------------------------


def test_the_page_carries_the_token_in_its_script_and_never_in_a_url(served):
    server, _ = served
    status, page = get(server, "/")
    assert status == 200
    assert f'const NEXT_TIME_TOKEN = "{server.next_time_token}";' in page
    assert page.count(server.next_time_token) == 1
    for url in re.findall(r'(?:href|action|src)="([^"]*)"', page):
        assert server.next_time_token not in url
    assert (
        '<div id="next-time-note" class="faint">saved when the session ends</div>'
        in page
    )


def test_state_carries_each_lines_time_for_next_time(served):
    server, _ = served
    status, body = get(server, "/state")
    state = json.loads(body)
    assert state["next_time"] == {"version": 0, "lines": [None, None, None, None]}
    assert state["current_item"] == "squat"


def test_a_failing_next_time_view_leaves_state_as_it_was():
    def broken():
        raise RuntimeError("boom")

    server = SessionServer(
        lambda: compute_view(plan(), START, START), port=0, next_times=broken
    )
    server.start()
    try:
        status, body = get(server, "/state")
        assert status == 200 and "next_time" not in json.loads(body)
    finally:
        server.stop()


def test_render_page_without_a_token_offers_no_buttons():
    page = render_page(compute_view(plan(), START, START))
    assert "const NEXT_TIME_TOKEN = null;" in page
    assert 'id="next-time-note"' not in page


# --- Lines and their targets -------------------------------------------------


def test_each_summary_line_has_its_target_in_order():
    squat = Target(EXERCISE_POOL, "squat", read=180 * S, used=180 * S)
    hip = Target(EXERCISE_POOL, "hip", read=40 * S, used=40 * S)
    targets = PlanTargets(exercises=(squat, None), stretches=((hip,), ()))
    lines = session_line_targets(plan(), targets)
    summary = session_plan_summary(plan()).splitlines()
    assert len(lines) == len(summary) == 4
    assert lines == [squat, None, hip, None]  # the silent rest takes none
    assert "(silent rest)" in summary[1]


def test_without_targets_every_line_has_none():
    assert session_line_targets(plan(), None) == [None] * 4


def test_a_page_asked_for_under_another_host_gets_no_token(served):
    # A name rebound to 127.0.0.1 gets the page, but not the token, and its
    # /state carries no next-time lines: the guard holds on the way out too.
    server, _ = served
    _, port = server._bound_address()
    status, page = get(server, "/", host=f"evil.example:{port}")
    assert status == 200
    assert server.next_time_token not in page
    assert "const NEXT_TIME_TOKEN = null;" in page
    status, body = get(server, "/state", host=f"evil.example:{port}")
    assert status == 200 and "next_time" not in json.loads(body)
    assert 'id="next-time-note"' not in page  # nor the note
    status, page = get(server, "/", host=f"localhost:{port}")
    assert server.next_time_token in page


def test_the_page_shows_buttons_only_for_the_plan_they_belong_to():
    page = render_page(compute_view(plan(), START, START), next_time_token="t")
    assert "if (next && next.summary !== summary) next = null;" in page


def test_the_page_and_state_name_the_run(served):
    server, _ = served
    _, page = get(server, "/")
    assert f'const RUN_ID = "{server.run_id}";' in page
    _, body = get(server, "/state")
    assert json.loads(body)["run_id"] == server.run_id
    assert server.run_id != SessionServer(lambda: None, port=0).run_id


def test_rows_get_the_extra_columns_only_when_buttons_are_possible():
    view = compute_view(plan(), START, START)
    assert 'class="with-next"' not in render_page(view, next_time_note="n")
    assert '<div id="plan-summary" class="with-next">' in render_page(
        view, next_time_token="t"
    )


@pytest.mark.parametrize("too_big", [False, True])
def test_a_refusal_with_a_body_is_answered_not_reset(served, too_big):
    # The body of a refused click is read (or, past the limit, drained after
    # the answer), so Windows never resets the connection before the answer.
    server, clicks = served
    body = {
        "line": 0,
        "delta": 1,
        "version": 0,
        "pad": "x" * (5000 if too_big else 500),
    }
    for _ in range(5):
        assert post(server, {"Origin": "null"}, body=body)[0] == 403
    assert clicks.calls == []


@pytest.mark.parametrize("size", [600, 4 * 1024 * 1024])
def test_a_refused_body_is_drained_so_the_client_gets_the_answer(served, size):
    # Straight on the socket, the way a slow client sends: the head, a pause
    # in which a server that does not wait for the body has answered and
    # closed, then the body, then the client reads. Closed with the body
    # unread, the connection is reset and the client gets the reset, not the
    # answer; so within the limit the body is read first, and past it
    # drained after the answer.
    import socket
    import time

    server, clicks = served
    _, port = server._bound_address()
    body = b'{"pad": "' + b"x" * (size - 11) + b'"}'
    head = (
        "POST /next-time HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Origin: null\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode("ascii")
    for _ in range(3):
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(head)
            time.sleep(0.3)
            sock.sendall(body)
            sock.shutdown(socket.SHUT_WR)
            answer = b""
            while chunk := sock.recv(65536):
                answer += chunk
        assert answer.startswith(b"HTTP/1.0 403"), answer[:200]
        assert answer.endswith(b'{"error": "forbidden"}')
    assert clicks.calls == []


def test_a_click_after_the_session_is_over_is_gone_not_a_conflict():
    server = SessionServer(lambda: None, port=0, nudge=Clicks(error=SessionOver()))
    server.start()
    try:
        assert post(server) == (410, {"error": "the session has ended"})
    finally:
        server.stop()


# --- Tonight's scale ---------------------------------------------------------


@pytest.mark.parametrize(
    "scale, text",
    [
        (1.0, None),
        (1 / 3, "1/3"),
        (0.25, "1/4"),
        (0.1, "1/10"),
        (2.0, "2"),
        (0.15, "0.15"),
        (0.0, "0"),
    ],
)
def test_the_scale_is_written_as_the_editor_writes_it(scale, text):
    from homegym.webview import scale_text

    assert scale_text(scale) == text


def test_the_view_shows_the_scale_only_when_it_is_not_1():
    plain = compute_view(plan(), START, START, stretch_pool_heading="Hips")
    scaled = compute_view(
        plan(), START, START, stretch_pool_heading="Hips", stretch_scale=1 / 3
    )
    assert plain.to_dict()["stretch_scale_text"] is None
    assert scaled.to_dict()["stretch_scale_text"] == "1/3"
    assert '<span id="stretch-scale" hidden>' in render_page(plain)
    assert (
        'stretch set: <span id="stretch-set">Hips</span><span id="stretch-scale">'
        ' · Scale: <span id="scale-value">1/3</span></span>' in render_page(scaled)
    )
    finished = compute_view(
        plan(), START, START + dt.timedelta(hours=1), stretch_scale=0.5
    )
    assert finished.finished and finished.to_dict()["stretch_scale_text"] == "1/2"
