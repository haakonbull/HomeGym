"""The live, read-only browser session view.

The view is a pure function of the plan and how far the clock has moved, so the
state is asserted directly against a fake instant, and the HTTP endpoints are
exercised against a real loopback server driven by a fake clock — never a real
browser. Speech and controls live elsewhere; this page only displays.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import socket
import urllib.error
import urllib.request

from homegym.merge import (
    PlannedExercise,
    PlannedStretch,
    SessionPlan,
)
from homegym.log import (
    ExerciseTotal,
    SessionSummary,
    TrainingHistory,
)
from homegym.webview import (
    FINISHED_ITEM,
    SessionServer,
    SessionView,
    _split_time,
    compute_view,
    open_in_browser,
    render_page,
    session_plan_summary,
    session_segments,
)

SEC = dt.timedelta(seconds=1)
ZERO = dt.timedelta(0)
START = dt.datetime(2026, 8, 9, 18, 0, 0)


def _exercise(name, exercise_time, stretches=(), silent_rest=ZERO):
    return PlannedExercise(
        name=name,
        interval=exercise_time + sum((s.time for s in stretches), ZERO) + silent_rest,
        exercise_time=exercise_time,
        stretches=tuple(stretches),
        silent_rest=silent_rest,
    )


def _plan(*exercises):
    return SessionPlan(workout_heading="Monday", exercises=tuple(exercises))


def _sample_plan():
    # deadlift (60s) + silent rest (20s) → neck rolls (40s) → couch stretch
    # (120s) → cooldown (30s, last exercise, no rest). Total = 270s → finish 18:04:30.
    stretches = (
        PlannedStretch(name="neck rolls", time=40 * SEC, effort=1),
        PlannedStretch(name="couch stretch", time=120 * SEC, effort=4),
    )
    return _plan(
        _exercise("deadlift", 60 * SEC, stretches=stretches, silent_rest=20 * SEC),
        _exercise("cooldown", 30 * SEC),
    )


def test_segments_durations_sum_to_the_plans_total():
    plan = _sample_plan()
    total = sum((s.duration for s in session_segments(plan)), ZERO)
    assert total == plan.total_duration


def test_view_during_the_first_exercise_counts_down_and_looks_ahead():
    plan = _sample_plan()
    view = compute_view(plan, START, START + 10 * SEC)

    assert view.current_item == "deadlift"
    assert view.countdown == 70 * SEC  # 60s exercise time + 20s silent rest, 10s in
    assert view.next_exercise == "cooldown"
    assert view.upcoming_stretches == ("neck rolls", "couch stretch")
    assert "deadlift" in view.plan_summary
    assert "couch stretch" in view.plan_summary
    assert view.current_plan_line == 0
    assert view.finished is False


def test_view_finish_time_is_a_clock_time_not_a_remaining_duration():
    plan = _sample_plan()
    view = compute_view(plan, START, START + 10 * SEC)
    # 270s after 18:00:00 is 18:04:30.
    assert view.finish_time == dt.datetime(2026, 8, 9, 18, 4, 30)
    assert view.to_dict()["finish_time"] == "18:04"


def test_a_preview_speed_scales_elapsed_and_finish_alike():
    # --speed preview: 10 wall seconds at 10x are 100 session seconds, so the
    # view sits where a real session would be at 100s (inside neck rolls) —
    # and the whole 270s plan finishes 27 wall seconds after it started.
    plan = _sample_plan()
    view = compute_view(plan, START, START + 10 * SEC, speed=10.0)

    assert view.current_item == "neck rolls"
    assert view.countdown == 20 * SEC
    assert view.finish_time == dt.datetime(2026, 8, 9, 18, 0, 27)
    # The page reads the factor from the state, so its countdown can tick at
    # the preview pace instead of jumping a whole poll interval at each re-sync.
    assert view.to_dict()["speed"] == 10.0


def test_view_inside_a_stretch_shows_that_stretch_and_drops_it_from_upcoming():
    plan = _sample_plan()
    # 80s exercise+silent-rest cue interval + 10s into the 40s neck-rolls stretch.
    view = compute_view(plan, START, START + 90 * SEC)
    assert view.current_item == "neck rolls"
    assert view.countdown == 30 * SEC
    assert view.upcoming_stretches == ("couch stretch",)
    assert view.next_exercise == "cooldown"
    assert view.current_plan_line == 2


def test_view_late_in_the_last_stretch_keeps_showing_that_stretch():
    plan = _sample_plan()
    # 80 + 40 + 105 = 225s in; the final stretch runs to 240s.
    view = compute_view(plan, START, START + 225 * SEC)
    assert view.current_item == "couch stretch"
    assert view.countdown == 15 * SEC
    assert view.upcoming_stretches == ()
    assert view.next_exercise == "cooldown"
    assert view.current_plan_line == 3


def test_view_during_plain_silent_rest_keeps_showing_the_exercise():
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )

    view = compute_view(plan, START, START + 6 * SEC)

    assert view.current_item == "prepare"
    assert view.countdown == 1 * SEC
    assert view.upcoming_stretches == ()
    assert view.next_exercise == "deadlift"
    assert view.current_plan_line == 0


def test_view_after_the_end_is_finished():
    plan = _sample_plan()
    view = compute_view(plan, START, START + 500 * SEC)
    assert view.finished is True
    assert view.current_item is None
    assert view.next_exercise is None
    assert view.upcoming_stretches == ()
    assert view.current_plan_line is None
    # The finish time still reads as the real clock time it ended.
    assert view.finish_time == dt.datetime(2026, 8, 9, 18, 4, 30)


def test_view_before_the_start_clamps_to_the_first_item():
    plan = _sample_plan()
    view = compute_view(plan, START, START - 5 * SEC)
    assert view.current_item == "deadlift"
    assert view.countdown == 80 * SEC


def test_rendered_page_shows_the_current_state_and_never_speaks():
    plan = _sample_plan()
    view = compute_view(plan, START, START + 90 * SEC)
    page = render_page(view)
    assert "neck rolls" in page  # current item
    assert "cooldown" in page  # workout plan
    assert "couch stretch" in page  # upcoming stretch
    assert "Workout plan" not in page
    assert "Next exercise" not in page
    assert 'id="next-exercise"' not in page
    assert "effort 4" not in page
    assert "(silent rest)" in page
    assert page.index('id="plan-summary"') < page.index('id="finish-line"')
    assert "Upcoming stretches" not in page
    assert 'id="stretches"' not in page
    assert "18:04" in page  # finish clock time
    assert view.total_workout_duration == 270 * SEC
    assert view.to_dict()["total_workout_duration"] == "4:30"
    assert page.index('id="finish-line"') < page.index('id="workout-total-line"')
    assert "Total workout duration" in page
    assert '<span id="total-workout-duration">4:30</span>' in page
    assert view.total_stretch_time == 160 * SEC
    assert view.to_dict()["total_stretch_time"] == "2:40"
    assert page.index('id="workout-total-line"') < page.index('id="stretch-total-line"')
    assert "Total stretch time" in page
    assert '<span id="total-stretch-time">2:40</span>' in page
    # Display-only: the page must not reach for the browser's own speech.
    assert "speechSynthesis" not in page
    assert "<audio" not in page


def test_rendered_page_shows_workout_and_stretch_set_names_above_current_item():
    plan = _sample_plan()
    view = compute_view(
        plan,
        START,
        START + 10 * SEC,
        stretch_pool_heading="Stretch_all_common",
    )
    page = render_page(view)

    assert 'id="session-sets"' in page
    assert page.index('id="session-sets"') < page.index('id="current"')
    assert 'exercise set: <span id="workout-set">Monday</span>' in page
    assert 'stretch set: <span id="stretch-set">Stretch_all_common</span>' in page
    assert "#session-sets { font-size: 0.8rem;" in page
    assert view.to_dict()["workout_heading"] == "Monday"
    assert view.to_dict()["stretch_pool_heading"] == "Stretch_all_common"


def test_current_item_is_as_large_as_the_countdown():
    page = render_page(compute_view(_sample_plan(), START, START + 10 * SEC))
    assert (
        "#countdown, #current { font-size: 6rem; font-weight: bold; line-height: 0.95; }"
        in page
    )


def test_plan_summary_matches_the_terminal_style_sequence():
    summary = session_plan_summary(_sample_plan())

    assert "deadlift" in summary
    assert "    4:00" in summary
    assert summary.index("   (silent rest)") < summary.index("   (stretch) neck rolls")
    assert "   (stretch) neck rolls" in summary
    assert "    0:40" in summary
    assert "   (stretch) couch stretch" in summary
    assert "    2:00" in summary
    assert " rest " not in summary
    assert "effort" not in summary
    assert "  - neck rolls" not in summary
    assert "stretch neck rolls" not in summary


def test_rendered_plan_marks_the_current_row_without_prefixing_the_text():
    page = render_page(compute_view(_sample_plan(), START, START + 90 * SEC))

    assert "grid-template-columns: 1.2em max-content" in page
    assert "align-items: center" in page
    assert ".plan-marker-active { border-left: 0.62em solid #fff; }" in page
    assert (
        '<span class="plan-marker plan-marker-active"></span><span class="plan-text">   (stretch) neck rolls'
        in page
    )
    assert 'classList.toggle("plan-marker-active", index === currentLine)' in page


def _plan_rows(page: str) -> list[tuple[bool, str]]:
    """Each plan row as the server draws it: whether it is done, its text."""
    rows = re.findall(r'<div class="plan-row( done)?">(.*?)</div>', page)
    return [(bool(done), re.sub("<[^>]*>", "", row)) for done, row in rows]


def test_the_lines_behind_the_current_one_are_done():
    plan = _sample_plan()
    for seconds in (10, 90, 200):
        view = compute_view(plan, START, START + seconds * SEC)
        rows = _plan_rows(render_page(view))
        assert [done for done, _ in rows] == [
            index < view.current_plan_line for index in range(len(rows))
        ]
    # Skipped back to the start: nothing is done any more.
    back = compute_view(plan, START, START + 90 * SEC, net_skipped=-90 * SEC)
    assert not any(done for done, _ in _plan_rows(render_page(back)))


def test_every_line_is_done_when_the_session_is_finished():
    view = compute_view(_sample_plan(), START, START + dt.timedelta(hours=2))
    assert view.finished
    assert all(done for done, _ in _plan_rows(render_page(view)))


def test_the_time_of_a_line_stands_alone_and_the_text_is_unchanged():
    view = compute_view(_sample_plan(), START, START)
    page = render_page(view)
    assert [text for _, text in _plan_rows(page)] == view.plan_summary.splitlines()
    times = re.findall(r'<span class="plan-time">([^<]*)</span>', page)
    assert times == [line[-7:] for line in view.plan_summary.splitlines()]


def test_a_time_past_ten_hours_is_not_cut():
    assert _split_time("walk  10:00:00") == ("walk  ", "10:00:00")
    assert _split_time("walk     4:00") == ("walk  ", "   4:00")


def test_the_page_is_named_homegym():
    assert "<title>HomeGym</title>" in render_page(
        compute_view(_sample_plan(), START, START)
    )


class _FakeClock:
    """A movable wall clock: the test sets ``now`` and the server reads it."""

    def __init__(self, now: dt.datetime) -> None:
        self.now = now


def _get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.status, response.read().decode("utf-8")


def _get_bytes(url: str) -> tuple[int, str, bytes]:
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.status, response.headers["Content-Type"], response.read()


def test_endpoints_serve_state_and_html_from_a_fake_clock():
    plan = _sample_plan()
    fake = _FakeClock(START + 90 * SEC)
    server = SessionServer(lambda: compute_view(plan, START, fake.now), port=0)
    url = server.start()
    try:
        # Loopback only — never a routable address — so no firewall prompt.
        assert url.startswith("http://127.0.0.1:")

        status, body = _get(url + "state")
        assert status == 200
        state = json.loads(body)
        assert state["current_item"] == "neck rolls"
        assert state["countdown_seconds"] == 30
        assert state["next_exercise"] == "cooldown"
        assert state["upcoming_stretches"] == ["couch stretch"]
        assert "couch stretch" in state["plan_summary"]
        assert state["current_plan_line"] == 2
        assert state["finish_time"] == "18:04"
        assert state["finished"] is False

        # The same server reflects the clock moving on the next request.
        fake.now = START + 500 * SEC
        _status, body = _get(url + "state")
        assert json.loads(body)["finished"] is True

        status, page = _get(url)
        assert status == 200
        assert "<!doctype html>" in page.lower()
        assert FINISHED_ITEM in page
        # The background is drawn by the styles: the page fetches no image.
        assert "background: linear-gradient(" in page
        assert "url(" not in page
    finally:
        server.stop()


def test_stop_is_safe_before_start():
    # A view that never came up (e.g. a bind failure) must be safe to stop.
    server = SessionServer(lambda: None, port=0)
    server.stop()


# --- The controls that need no runner change ---------------------------------


def test_rendered_page_offers_open_workbook_button_and_history_link():
    plan = _sample_plan()
    page = render_page(
        compute_view(plan, START, START + 10 * SEC), control_token="run-token"
    )
    # A button that POSTs to open the workbook (the page never edits it
    # itself), sent by the script with the run's token.
    assert 'data-guarded="/open-workbook"' in page
    assert 'action="/open-workbook"' not in page
    assert 'method="post"' in page
    assert "configure workouts with Excel" in page
    # A matching small button to the already-served history page.
    assert 'method="get" action="/history"' in page
    assert "view history" in page
    assert "font-size: 0.95832rem; padding: 0 0.39996rem" in page
    # Still display-only for audio: the controls don't make the page speak.
    assert "speechSynthesis" not in page
    assert "<audio" not in page


def _post(url: str) -> int:
    request = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status


def _guarded_post(server, path: str) -> int:
    """POST ``path`` as the page does: its own Host and Origin, and the run's
    token in the header."""
    import http.client

    from homegym.webview import NEXT_TIME_TOKEN_HEADER

    _, port = server._bound_address()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            path,
            body=b"",
            headers={
                "Origin": f"http://127.0.0.1:{port}",
                NEXT_TIME_TOKEN_HEADER: server.next_time_token,
            },
        )
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()


# --- Skip controls: the signed net-skipped offset ----------------------------


def test_forward_skip_offset_moves_the_finish_earlier_and_the_cursor_ahead():
    # A forward skip drops planned time: net_skipped is positive, so the session
    # is shorter (finish moves earlier) and the effective position jumps ahead by
    # the dropped time.
    plan = _sample_plan()  # total 270s, un-skipped finish 18:04:30
    # 10s of real time in, but the first cue interval was dropped by a forward
    # skip: 10 + 70-left-of-deadlift reaches the next spoken cue.
    view = compute_view(plan, START, START + 10 * SEC, net_skipped=70 * SEC)

    # Finish moved 70s earlier: 18:04:30 - 70s = 18:03:20.
    assert view.finish_time == dt.datetime(2026, 8, 9, 18, 3, 20)
    # Effective elapsed = 10 + 70 = 80s: exactly at the end of "deadlift", so the
    # cursor has jumped to the next segment (the neck-rolls stretch).
    assert view.current_item == "neck rolls"


def test_back_skip_offset_moves_the_finish_later_and_the_cursor_back():
    # A back skip re-adds planned time: net_skipped is negative, so the session
    # is longer (finish moves later) and the effective position is pulled back.
    plan = _sample_plan()
    # 90s of real time in (normally 30s into the neck-rolls stretch), but a back
    # skip re-added a 60s interval: net_skipped = -60s.
    view = compute_view(plan, START, START + 90 * SEC, net_skipped=-60 * SEC)

    # Finish moved 60s later: 18:04:30 + 60s = 18:05:30.
    assert view.finish_time == dt.datetime(2026, 8, 9, 18, 5, 30)
    # Effective elapsed = 90 - 60 = 30s: back inside the first exercise.
    assert view.current_item == "deadlift"
    assert view.countdown == 50 * SEC  # 80s cue interval, effectively 30s in


def test_pause_elapsed_freezes_countdown_and_moves_finish_later():
    plan = _sample_plan()
    view = compute_view(
        plan,
        START,
        START + 90 * SEC,
        paused_elapsed=60 * SEC,
        paused=True,
    )

    assert view.current_item == "deadlift"
    assert view.countdown == 50 * SEC
    assert view.finish_time == dt.datetime(2026, 8, 9, 18, 5, 30)
    assert view.paused is True
    assert view.to_dict()["paused"] is True


def test_zero_offset_is_identical_to_the_un_skipped_view():
    # The default (and net-zero) case must match the three-argument model exactly.
    plan = _sample_plan()
    now = START + 90 * SEC
    assert compute_view(plan, START, now, net_skipped=ZERO) == compute_view(
        plan, START, now
    )


# --- The skip buttons and their endpoints ---


def test_rendered_page_offers_skip_controls_as_a_deliberate_anti_affordance():
    plan = _sample_plan()
    page = render_page(compute_view(plan, START, START + 10 * SEC))
    # Small, unappealing buttons that POST to the skip endpoints.
    assert 'action="/skip-forward"' in page
    assert 'action="/skip-back"' in page
    assert page.count('method="post"') >= 2
    # The anti-affordance is explicit in the markup, so it survives later polish.
    assert "anti-affordance" in page
    # Still display-only for audio: the controls don't make the page speak.
    assert "speechSynthesis" not in page
    assert "<audio" not in page


def test_skip_endpoints_invoke_the_injected_callbacks():
    plan = _sample_plan()
    calls: list[str] = []
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        skip_forward=lambda: calls.append("forward"),
        skip_back=lambda: calls.append("back"),
    )
    url = server.start()
    try:
        assert _post(url + "skip-forward") == 200  # 303 → GET / (urllib follows)
        assert _post(url + "skip-back") == 200
        assert calls == ["forward", "back"]
    finally:
        server.stop()


# --- Restart control ---------------------------------------------------------


def test_rendered_page_offers_restart_as_a_deliberate_anti_affordance():
    plan = _sample_plan()
    page = render_page(compute_view(plan, START, START + 10 * SEC))
    # A restart button that POSTs to the restart endpoint (starts the workout
    # over from the top).
    assert 'action="/restart"' in page
    # Restart is a rare escape hatch, styled as an anti-affordance like skip so
    # it survives later polish — the button sits inside the anti-affordance group.
    assert "anti-affordance" in page
    anti = page.index("anti-affordance")
    assert page.index('action="/restart"') > anti
    # Still display-only for audio: the control doesn't make the page speak.
    assert "speechSynthesis" not in page
    assert "<audio" not in page


def test_rendered_page_offers_stop_as_a_deliberate_anti_affordance():
    plan = _sample_plan()
    page = render_page(compute_view(plan, START, START + 10 * SEC))
    assert 'action="/stop"' in page
    anti = page.index("anti-affordance")
    assert page.index('action="/stop"') > anti
    assert "speechSynthesis" not in page
    assert "<audio" not in page


def test_rendered_page_offers_pause_and_resume_as_a_deliberate_anti_affordance():
    page = render_page(compute_view(_sample_plan(), START, START + 10 * SEC))
    assert 'action="/pause"' in page
    assert ">pause</button>" in page

    paused_page = render_page(
        compute_view(_sample_plan(), START, START + 10 * SEC, paused=True)
    )
    assert 'action="/pause"' in paused_page
    assert ">resume</button>" in paused_page


def test_small_controls_are_rendered_above_the_live_timer():
    page = render_page(
        compute_view(_sample_plan(), START, START + 10 * SEC),
        control_token="run-token",
    )

    assert page.index('id="skip-controls"') < page.index('id="current"')
    assert page.index('action="/stop"') < page.index('id="countdown"')
    assert page.index('data-guarded="/open-workbook"') < page.index('id="countdown"')
    assert page.index('action="/history"') < page.index('id="countdown"')


def test_the_button_says_that_it_cancels_and_does_not_pause():
    page = render_page(compute_view(_sample_plan(), START, START + 10 * SEC))
    form = page[page.index('id="stop-form"') :]
    assert '<button type="submit">cancel workout</button>' in form.split("</form>")[0]
    assert "stop session" not in page


def test_stop_and_excel_controls_are_right_aligned_with_stop_last():
    page = render_page(
        compute_view(_sample_plan(), START, START + 10 * SEC),
        control_token="run-token",
    )

    assert 'id="right-controls"' in page
    right = page[page.index('id="right-controls"') : page.index("  </div>\n  </div>")]
    assert right.index('data-guarded="/open-workbook"') < right.index('action="/stop"')
    assert 'id="left-controls"' in page
    assert "justify-content: space-between" in page
    assert "#right-controls { justify-content: flex-end; }" in page


def test_restart_endpoint_invokes_the_injected_callback():
    plan = _sample_plan()
    calls: list[str] = []
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        restart=lambda: calls.append("restart"),
    )
    url = server.start()
    try:
        # POST /restart drives the shared control; a 303 redirects the browser
        # back to the live page (urllib follows it), and the callback fired once.
        assert _post(url + "restart") == 200
        assert calls == ["restart"]
    finally:
        server.stop()


def test_pause_endpoint_invokes_the_injected_callback():
    plan = _sample_plan()
    calls: list[str] = []
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        pause=lambda: calls.append("pause"),
    )
    url = server.start()
    try:
        assert _post(url + "pause") == 200
        assert calls == ["pause"]
    finally:
        server.stop()


def test_stop_endpoint_invokes_the_injected_callback():
    plan = _sample_plan()
    calls: list[str] = []
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        stop=lambda: calls.append("stop"),
    )
    url = server.start()
    try:
        assert _post(url + "stop") == 200
        assert calls == ["stop"]
    finally:
        server.stop()


def test_control_action_failure_is_reported_and_session_continues(capsys):
    # No silent errors: a control callback that raises is not swallowed — the
    # failure surfaces on stderr and the click gets a 500 — but the running
    # session is preserved: the page is still served, so a failed control never
    # breaks the workout.
    plan = _sample_plan()

    def boom():
        raise RuntimeError("Excel refused to open")

    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        open_workbook=boom,
    )
    url = server.start()
    try:
        assert _guarded_post(server, "/open-workbook") == 500
        assert _get(url)[0] == 200  # session preserved
    finally:
        server.stop()

    err = capsys.readouterr().err
    assert "open-workbook" in err
    assert "Excel refused to open" in err


def test_restart_endpoint_absent_when_no_callback_given():
    plan = _sample_plan()
    server = SessionServer(lambda: compute_view(plan, START, START), port=0)
    url = server.start()
    try:
        try:
            _post(url + "restart")
            raise AssertionError("expected /restart to be absent (404)")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.stop()


def test_stop_endpoint_absent_when_no_callback_given():
    plan = _sample_plan()
    server = SessionServer(lambda: compute_view(plan, START, START), port=0)
    url = server.start()
    try:
        try:
            _post(url + "stop")
            raise AssertionError("expected /stop to be absent (404)")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.stop()


def test_skip_endpoints_absent_when_no_callbacks_given():
    plan = _sample_plan()
    server = SessionServer(lambda: compute_view(plan, START, START), port=0)
    url = server.start()
    try:
        for path in ("skip-forward", "skip-back"):
            try:
                _post(url + path)
                raise AssertionError(f"expected /{path} to be absent (404)")
            except urllib.error.HTTPError as exc:
                assert exc.code == 404
    finally:
        server.stop()


def test_open_workbook_post_invokes_the_injected_callback():
    plan = _sample_plan()
    calls: list[int] = []
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        open_workbook=lambda: calls.append(1),
    )
    url = server.start()
    try:
        # POST /open-workbook, with the run's token, drives the seam once —
        # the page never touches the workbook itself.
        assert _guarded_post(server, "/open-workbook") == 200
        assert calls == [1]
    finally:
        server.stop()


def test_open_workbook_endpoint_absent_when_no_callback_given():
    plan = _sample_plan()
    server = SessionServer(lambda: compute_view(plan, START, START), port=0)
    url = server.start()
    try:
        try:
            _post(url + "open-workbook")
            raise AssertionError("expected /open-workbook to be absent (404)")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.stop()


# --- Capability-aware rendering: only the served controls appear on the page ---


def test_display_only_page_omits_every_control_it_cannot_serve():
    # A view wired with no callbacks/provider (display-only) must not offer any
    # control button — a button that only 404s on click is worse than none. The
    # HTML omits skip, restart, open-workbook and history, matching the fact that
    # each of those endpoints is absent (404) on such a server.
    plan = _sample_plan()
    server = SessionServer(lambda: compute_view(plan, START, START + 10 * SEC), port=0)
    url = server.start()
    try:
        status, page = _get(url)
        assert status == 200
        # The core read-only state is still there.
        assert "deadlift" in page or "neck rolls" in page
        assert 'id="countdown"' in page
        # But no control the server does not back.
        assert 'action="/skip-forward"' not in page
        assert 'action="/skip-back"' not in page
        assert 'action="/pause"' not in page
        assert 'action="/restart"' not in page
        assert 'action="/stop"' not in page
        assert '"/open-workbook"' not in page
        assert 'action="/history"' not in page
        # The whole group is gone, not left as an empty box. (The CSS class is
        # always defined in <style>; assert on the actual div, not the class.)
        assert 'class="anti-affordance"' not in page
        assert 'id="skip-controls"' not in page

        # And clicking any of them would have 404'd — the HTML matches the routes.
        for path in (
            "skip-forward",
            "skip-back",
            "pause",
            "restart",
            "stop",
            "open-workbook",
        ):
            try:
                _post(url + path)
                raise AssertionError(f"expected /{path} to be absent (404)")
            except urllib.error.HTTPError as exc:
                assert exc.code == 404
    finally:
        server.stop()


def test_partially_wired_page_shows_only_the_supplied_controls():
    # A view given some callbacks but not others shows exactly the available ones.
    plan = _sample_plan()
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        skip_forward=lambda: None,
        history_provider=lambda: TrainingHistory(sessions=(), exercise_totals=()),
    )
    url = server.start()
    try:
        _status, page = _get(url)
        # Supplied controls are present.
        assert 'action="/skip-forward"' in page
        assert 'action="/history"' in page
        assert 'class="anti-affordance"' in page  # the group appears for skip-forward
        # Unsupplied ones are omitted.
        assert 'action="/skip-back"' not in page
        assert 'action="/pause"' not in page
        assert 'action="/restart"' not in page
        assert 'action="/stop"' not in page
        assert '"/open-workbook"' not in page
    finally:
        server.stop()


def test_fully_wired_page_keeps_every_control():
    # The fully wired server (as main builds it) still renders every control, so
    # the capability gating never strips the real session view.
    plan = _sample_plan()
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        history_provider=lambda: TrainingHistory(sessions=(), exercise_totals=()),
        open_workbook=lambda: None,
        skip_forward=lambda: None,
        skip_back=lambda: None,
        pause=lambda: None,
        restart=lambda: None,
        stop=lambda: None,
    )
    url = server.start()
    try:
        _status, page = _get(url)
        assert 'action="/skip-forward"' in page
        assert 'action="/skip-back"' in page
        assert 'action="/pause"' in page
        assert 'action="/restart"' in page
        assert 'action="/stop"' in page
        assert 'data-guarded="/open-workbook"' in page
        assert "configure workouts with Excel" in page
        assert "Open workbook in Excel" not in page
        assert 'action="/history"' in page
        assert "view history" in page
        assert 'class="anti-affordance"' in page
    finally:
        server.stop()


# --- Opening the browser is best-effort but not silent ---


def test_open_in_browser_reports_exception_to_stderr(capsys, monkeypatch):
    # No silent errors: when webbrowser.open raises, the failure is reported to
    # stderr as a note (mirroring the POST-control path) — it is not swallowed
    # with a bare pass — but the session still runs (no exception out).
    def boom(url):
        raise RuntimeError("no display")

    monkeypatch.setattr("homegym.webview.webbrowser.open", boom)
    open_in_browser("http://127.0.0.1:8231/")  # must not raise
    err = capsys.readouterr().err
    assert "note:" in err
    assert "http://127.0.0.1:8231/" in err
    assert "no display" in err


def test_open_in_browser_reports_false_return_to_stderr(capsys, monkeypatch):
    # webbrowser.open returns False when it launched no browser; that quiet
    # failure is also reported rather than ignored, and the session continues.
    monkeypatch.setattr("homegym.webview.webbrowser.open", lambda url: False)
    open_in_browser("http://127.0.0.1:8231/")  # must not raise
    err = capsys.readouterr().err
    assert "note:" in err
    assert "http://127.0.0.1:8231/" in err


def test_open_in_browser_is_silent_on_success(capsys, monkeypatch):
    # The common path — the browser opened — stays quiet: a note only appears
    # when something actually failed.
    monkeypatch.setattr("homegym.webview.webbrowser.open", lambda url: True)
    open_in_browser("http://127.0.0.1:8231/")
    assert capsys.readouterr().err == ""


# --- The read-only training history ------------------------------------------


def _sample_history():
    return TrainingHistory(
        sessions=(
            SessionSummary(
                workout="Monday",
                started_at="2026-08-09T18:00:00",
                ended_at="2026-08-09T18:12:00",
                exercise_count=2,
            ),
            SessionSummary(
                workout="Tuesday",
                started_at="2026-08-10T18:00:00",
                ended_at=None,
                exercise_count=1,
            ),
        ),
        exercise_totals=(
            ExerciseTotal(name="deadlift", count=2),
            ExerciseTotal(name="prepare", count=1),
        ),
    )


def test_history_endpoint_serves_html_and_json():
    history = _sample_history()
    server = SessionServer(lambda: None, port=0, history_provider=lambda: history)
    url = server.start()
    try:
        status, page = _get(url + "history")
        assert status == 200
        assert "<!doctype html>" in page.lower()
        assert "Monday" in page and "deadlift" in page

        status, body = _get(url + "history.json")
        assert status == 200
        payload = json.loads(body)
        assert payload["empty"] is False
        assert [s["workout"] for s in payload["sessions"]] == ["Monday", "Tuesday"]
    finally:
        server.stop()


def test_history_endpoint_absent_when_no_provider_given():
    # The live session view alone (no history_provider) has no /history endpoint.
    server = SessionServer(lambda: compute_view(_sample_plan(), START, START), port=0)
    url = server.start()
    try:
        try:
            _get(url + "history")
            raise AssertionError("expected /history to be absent (404)")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.stop()


# --- Exercise-level skip: next ▸▸ --------------------------------------------


def test_rendered_page_offers_the_next_exercise_jump_with_double_arrows():
    page = render_page(compute_view(_sample_plan(), START, START + 10 * SEC))
    # next ▸▸ posts to its own endpoint, inside the anti-affordance group.
    assert 'action="/skip-exercise-forward"' in page
    assert "next &#9656;&#9656;</button>" in page
    assert page.index('action="/skip-exercise-forward"') > page.index("anti-affordance")
    # The back button already jumps a whole exercise, and its label says so.
    assert "&#9666;&#9666; back</button>" in page


def test_skip_exercise_endpoint_invokes_the_injected_callback():
    plan = _sample_plan()
    calls: list[str] = []
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
        skip_exercise_forward=lambda: calls.append("exercise-forward"),
    )
    url = server.start()
    try:
        assert _post(url + "skip-exercise-forward") == 200  # 303 → GET /
        assert calls == ["exercise-forward"]
    finally:
        server.stop()


def test_skip_exercise_endpoint_and_button_absent_when_no_callback_given():
    plan = _sample_plan()
    server = SessionServer(
        lambda: compute_view(plan, START, START + 10 * SEC),
        port=0,
    )
    url = server.start()
    try:
        try:
            _post(url + "skip-exercise-forward")
            raise AssertionError("expected /skip-exercise-forward to be absent (404)")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
        _status, page = _get(url)
        assert 'action="/skip-exercise-forward"' not in page
    finally:
        server.stop()


def test_the_port_of_a_running_session_cannot_be_bound_by_another_server():
    server = SessionServer(lambda: None, port=0)
    port = int(server.start().rstrip("/").rsplit(":", 1)[1])
    try:
        # What HTTPServer does by default: on Windows SO_REUSEADDR would take
        # a port that is merely shared, so a second server could answer too.
        with socket.socket() as intruder:
            intruder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                intruder.bind(("127.0.0.1", port))
            except OSError:
                bound = False
            else:
                bound = True
        assert not bound
    finally:
        server.stop()


def test_a_new_session_binds_the_port_right_after_the_old_one_stopped():
    def view() -> SessionView:
        return compute_view(_sample_plan(), START, START)

    first = SessionServer(view, port=0)
    url = first.start()
    port = int(url.rstrip("/").rsplit(":", 1)[1])
    # One answered request leaves one server-side connection in TIME_WAIT,
    # in this same process. A second process and a browser that holds a
    # connection are not covered here.
    assert _get_bytes(url + "state")[0] == 200
    first.stop()

    second = SessionServer(view, port=port)
    try:
        assert second.start() == url
    finally:
        second.stop()
