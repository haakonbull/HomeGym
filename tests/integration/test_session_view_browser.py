"""The + and − for next time in a real (headless) browser.

The real session view server, on port 0, with main's own wiring of a click
(``_nudge``, ``_next_time_view``) to a live session made from a workout file
in ``tmp_path``. The page is the real page with a small driver script added;
it clicks + the way a person would, and the test then reads what the session
holds. The countdown is read before and after: a click never changes it.
Nothing speaks, and no file is written: writing is main's, at the end.
A test is skipped when no Chrome or Edge is installed.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import random
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import homegym.main as main_module
from homegym import store, webview
from homegym.content import (
    build_content,
    selected_stretch_block,
    selected_workout,
)
from homegym.merge import merge
from homegym.next_time import plan_targets
from homegym.resolve import resolve_workout
from homegym.settings import Settings
from tests.integration.test_editor_page_browser import BROWSER, _run_to_end

START = dt.datetime(2026, 12, 22, 18, 0)

DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (f, what) => {
    for (let i = 0; i < 400; i++) { if (f()) return; await sleep(25); }
    throw new Error("waited in vain for " + what);
  };
  try {
    await until(() => document.querySelector(".next-time button"), "the buttons");
    const rows = [...document.querySelectorAll("#plan-summary .plan-row")];
    out.withButtons = rows.filter((r) => r.querySelector(".next-time button")).map((r) => r.dataset.line);
    out.countdownBefore = document.getElementById("countdown").textContent;
    const plus = rows[0].querySelector(".next-time button");
    out.title = plus.title;
    plus.click();
    plus.click();  // a quick second click: 5 seconds
    await until(() => rows[0].querySelector(".next-note").textContent.includes("0:06"), "the note");
    out.note = rows[0].querySelector(".next-note").textContent;
    const time = () => {
      const t = document.querySelector('.plan-row[data-line="0"] .plan-time');
      return [t.textContent, t.classList.contains("next"), t.title, getComputedStyle(t).color];
    };
    out.time = time();
    const width = () => Math.round(document.getElementById("plan-summary").getBoundingClientRect().width);
    out.width = width();
    await sleep(600);  // a few polls later the note and the buttons are still there
    out.noteAfterPolls = document.querySelector('.plan-row[data-line="0"] .next-note').textContent;
    out.sameButton = document.querySelector(".next-time button") === plus;
    out.countdownAfter = document.getElementById("countdown").textContent;
    out.timeAfterPolls = time();
    out.widthAfter = width();
    out.others = rows.slice(1).filter((r) => r.querySelector(".plan-time.next")).length;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def document():
    return {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "none"},
        "pools": {
            "exercises": [{"name": "squat", "time": "3:00", "exercise_time": "1:00"}],
            "stretches": [],
        },
        "exercise_sets": [
            {
                "name": "Legs",
                "rows": [
                    {"name": "prepare", "time": "4:00"},
                    {"name": "squat // lunge"},
                    {"name": "squat"},
                    {"name": "bow", "time": "3:00"},
                ],
            }
        ],
        "stretch_sets": [],
    }


def live_session():
    doc = document()
    settings = Settings()
    content = build_content(store.raw_content(doc))
    rng = random.Random(1)
    resolved = resolve_workout(
        selected_workout(content, rng), content.default_values, settings, rng=rng
    )
    plan = merge(resolved, selected_stretch_block(content), settings, random.Random(1))
    live = main_module._LiveSession(
        plan=plan,
        started=START,
        display_started=START,
        targets=plan_targets(doc, resolved, plan, None),
        next_time_on=True,
        next_time_note=main_module.NEXT_TIME_SAVED_AT_THE_END,
    )
    return live


def browse(
    tmp_path,
    monkeypatch,
    driver,
    change=lambda page: page,
    closed=False,
    at=dt.timedelta(0),
):
    """Serve a live session, open its page with ``driver`` added (and the
    page changed by ``change`` first), and return the driver's findings and
    the live session. ``closed``: the session is over already. ``at``: how
    far into the session the page is, and stays."""
    if BROWSER is None:
        pytest.skip("no Chrome or Edge")
    live = live_session()
    live.closed = closed
    real_render = webview.render_page
    monkeypatch.setattr(
        webview,
        "render_page",
        lambda *a, **k: change(real_render(*a, **k)).replace(
            "</body>", f"<script>{driver}</script></body>"
        ),
    )
    server = webview.SessionServer(
        lambda: webview.compute_view(live.plan, START, START + at),
        port=0,
        next_times=lambda: main_module._next_time_view(live),
        nudge=lambda line, delta, version: main_module._nudge(
            live, line, delta, version
        ),
        next_time_note=live.next_time_note,
    )
    url = server.start()
    assert not url.endswith((":8231/", ":8232/"))
    try:
        stdout = _run_to_end(
            [
                BROWSER,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={tmp_path / 'profile'}",
                "--virtual-time-budget=20000",
                "--window-size=1400,900",
                "--dump-dom",
                url,
            ],
            120,
        )
    finally:
        server.stop()
    match = re.search(r'<pre id="results">(.*?)</pre>', stdout, re.S)
    assert match, stdout[-2000:]
    found = json.loads(html.unescape(match.group(1)))
    assert "error" not in found, found
    return found, live


def test_a_click_moves_the_time_for_next_time_and_not_the_countdown(
    tmp_path, monkeypatch
):
    found, live = browse(tmp_path, monkeypatch, DRIVER)

    # prepare and the plain squat have buttons; the // row and the last
    # exercise have none.
    assert found["withButtons"] == ["0", "2"]
    assert found["note"] == "+0:06 next time \u00b7 exercise set row"
    assert found["noteAfterPolls"] == found["note"]
    assert found["sameButton"]
    assert found["countdownBefore"] == found["countdownAfter"]
    assert "This session is not changed" in found["title"]
    # The new time stands in the time column, in its own colour, and the plan
    # keeps its width.
    assert found["time"] == [
        "   4:06",
        True,
        "This session: 4:00. Next time: 4:06.",
        "rgb(255, 214, 138)",
    ]
    assert found["timeAfterPolls"] == found["time"]
    assert found["width"] == found["widthAfter"]
    assert found["others"] == 0
    ((target, time),) = live.pending.changes()
    assert (target.name, time) == ("prepare", dt.timedelta(minutes=4, seconds=6))


BACK_AGAIN_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const time = () => {
    const t = document.querySelector('.plan-row[data-line="0"] .plan-time');
    return [t.textContent, t.classList.contains("next"), t.title];
  };
  try {
    for (let i = 0; i < 200 && !document.querySelector(".next-time button"); i++) await sleep(25);
    const [plus, minus] = document.querySelectorAll('.plan-row[data-line="0"] .next-time button');
    plus.click();
    for (let i = 0; i < 200 && !time()[1]; i++) await sleep(25);
    out.up = time();
    minus.click();
    for (let i = 0; i < 200 && time()[1]; i++) await sleep(25);
    out.back = time();
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def test_minus_after_plus_gives_the_line_its_own_time_again(tmp_path, monkeypatch):
    found, _ = browse(tmp_path, monkeypatch, BACK_AGAIN_DRIVER)
    assert found["up"] == ["   4:01", True, "This session: 4:00. Next time: 4:01."]
    assert found["back"] == ["   4:00", False, ""]


DONE_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    for (let i = 0; i < 200 && !document.querySelector(".plan-row[data-line]"); i++) await sleep(25);
    await sleep(500);
    const rows = [...document.querySelectorAll("#plan-summary .plan-row")];
    out.opacity = rows.map((r) => getComputedStyle(r).opacity);
    out.marked = rows.map((r) => !!r.querySelector(".plan-marker-active"));
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


@pytest.mark.parametrize(
    "minutes, opacity, marked",
    [
        (0, ["1", "1", "1", "1"], [True, False, False, False]),
        (5, ["0.45", "1", "1", "1"], [False, True, False, False]),
        (60, ["0.45", "0.45", "0.45", "0.45"], [False, False, False, False]),
    ],
)
def test_the_lines_behind_the_current_one_are_weaker(
    tmp_path, monkeypatch, minutes, opacity, marked
):
    found, _ = browse(
        tmp_path, monkeypatch, DONE_DRIVER, at=dt.timedelta(minutes=minutes)
    )
    assert found == {"opacity": opacity, "marked": marked}


STALE_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    for (let i = 0; i < 200 && document.getElementById("next-time-status").hidden; i++) await sleep(25);
    out.status = document.getElementById("next-time-status").textContent;
    out.buttons = document.querySelectorAll(".next-time button").length;
    out.rows = document.querySelectorAll("#plan-summary .plan-row").length;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""

# Clicks + after ``{before}`` has run, then reads the status line at the
# pace a person would: after 1 and 3 seconds (a dozen polls later), and after
# 6, when a click's line has gone.
REFUSED_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const status = () => document.getElementById("next-time-status");
  const shown = () => status().hidden ? "" : status().textContent;
  try {
    for (let i = 0; i < 200 && !document.querySelector(".next-time button"); i++) await sleep(25);
    const plus = document.querySelector(".next-time button");
    {before}
    plus.click();
    {again}
    await sleep(1000); out.at1 = shown();
    await sleep(2000); out.at3 = shown();
    await sleep(3000); out.at6 = shown();
    out.buttons = document.querySelectorAll(".next-time button").length;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def test_a_tab_from_an_earlier_session_shows_no_buttons_and_says_why(
    tmp_path, monkeypatch
):
    # The page names another run than the server now serving /state, as a
    # tab left open from session A does once session B holds the port.
    found, live = browse(
        tmp_path,
        monkeypatch,
        STALE_DRIVER,
        lambda page: re.sub(
            r'const RUN_ID = "[0-9a-f]+";', 'const RUN_ID = "0ld";', page
        ),
    )
    assert found["buttons"] == 0 and found["rows"] == 4
    assert found["status"].startswith("This page is from an earlier session.")
    assert not live.pending


NOT_SAVED = "The click was not saved: "
ENDED = "The session has ended: + and \u2212 are off."
UNREACHABLE = "The session cannot be reached: + and \u2212 come back when it answers."
OLD_TOKEN = lambda page: re.sub(  # noqa: E731
    r'const NEXT_TIME_TOKEN = "[^"]+";', 'const NEXT_TIME_TOKEN = "old";', page
)
# Only /next-time answers as told; /state goes on as before.
ONLY_NEXT_TIME = "const realFetch = window.fetch; window.fetch = (u, o) => u === '/next-time' ? {answer} : realFetch(u, o);"
CASES = {
    # case: (before the click, again after it, page change, at 1 s, at 3 s, at 6 s, buttons, clicks kept)
    "an old token": (
        "",
        "",
        OLD_TOKEN,
        NOT_SAVED + "this page is from an earlier session.",
        None,
        "",
        4,
        0,
    ),
    "a replaced plan": (
        "nextTime.version = 99;",
        "",
        None,
        NOT_SAVED + "the plan changed. Click again.",
        None,
        "",
        4,
        0,
    ),
    # A quick second click that is saved leaves the first one's failure up.
    "a failure, then a saved click": (
        "nextTime.version = 99;",
        "await sleep(400); plus.click();",
        None,
        NOT_SAVED + "the plan changed. Click again.",
        None,
        "",
        4,
        1,
    ),
    # The server cannot be reached: the polls fail too, and their line wins
    # over the click's; it never says the session has ended.
    "the session gone": (
        "window.fetch = () => Promise.reject(new TypeError('Failed to fetch'));",
        "",
        None,
        UNREACHABLE,
        UNREACHABLE,
        UNREACHABLE,
        0,
        0,
    ),
    # Only the click fails on the network; the polls go on.
    "a click lost on the network": (
        ONLY_NEXT_TIME.replace(
            "{answer}", "Promise.reject(new TypeError('Failed to fetch'))"
        ),
        "",
        None,
        NOT_SAVED + "the session could not be reached.",
        None,
        "",
        4,
        0,
    ),
    "a closed session": (
        ONLY_NEXT_TIME.replace(
            "{answer}", "Promise.resolve(new Response('{}', { status: 410 }))"
        ),
        "",
        None,
        ENDED,
        ENDED,
        ENDED,
        0,
        0,
    ),
    # A click that hangs is given up after five seconds, and says so.
    "a hung click": (
        ONLY_NEXT_TIME.replace(
            "{answer}",
            "new Promise((_, no) => o.signal.addEventListener('abort', () => no(new DOMException('aborted', 'AbortError'))))",
        ),
        "",
        None,
        "",
        "",
        NOT_SAVED + "the session did not answer.",
        4,
        0,
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_a_click_that_is_not_saved_says_so_for_a_while(tmp_path, monkeypatch, case):
    before, again, change, at1, at3, at6, buttons, kept = CASES[case]
    driver = REFUSED_DRIVER.replace("{before}", before).replace("{again}", again)
    found, live = browse(tmp_path, monkeypatch, driver, change or (lambda page: page))
    assert found["at1"].startswith(at1) and (at1 or not found["at1"]), found
    assert found["at3"] == (
        found["at1"] if at3 is None else at3
    ), found  # a dozen polls later
    assert found["at6"] == at6, found  # a click's line is gone after five seconds
    assert found["buttons"] == buttons
    assert len(live.pending.changes()) == kept


# The polls fail for about a second (four in a row), then come back.
HICCUP_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const status = () => document.getElementById("next-time-status");
  const shown = () => status().hidden ? "" : status().textContent;
  const buttons = () => document.querySelectorAll(".next-time button").length;
  try {
    for (let i = 0; i < 200 && !buttons(); i++) await sleep(25);
    out.before = buttons();
    let fails = 0;
    const realFetch = window.fetch;
    window.fetch = (u, o) => String(u).startsWith("/state?page=") && fails++ < 4
      ? Promise.reject(new TypeError("Failed to fetch")) : realFetch(u, o);
    for (let i = 0; i < 200 && buttons(); i++) await sleep(25);
    out.during = buttons(); out.statusDuring = shown();
    await sleep(2000);
    out.after = buttons(); out.statusAfter = shown(); out.fails = fails;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def test_a_short_hiccup_in_the_polls_gives_the_buttons_back(tmp_path, monkeypatch):
    found, _ = browse(tmp_path, monkeypatch, HICCUP_DRIVER)
    assert found["before"] == 4
    assert found["during"] == 0 and found["statusDuring"] == UNREACHABLE
    assert found["after"] == 4 and found["statusAfter"] == "", found


CLOSED_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const status = () => document.getElementById("next-time-status");
  try {
    for (let i = 0; i < 200 && status().hidden; i++) await sleep(25);
    out.at0 = status().textContent;
    await sleep(2000);
    out.at2 = status().hidden ? "" : status().textContent;
    out.buttons = document.querySelectorAll(".next-time button").length;
    out.rows = document.querySelectorAll("#plan-summary .plan-row").length;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def test_a_closed_session_in_state_shows_the_ended_line(tmp_path, monkeypatch):
    found, _ = browse(tmp_path, monkeypatch, CLOSED_DRIVER, closed=True)
    assert found["at0"] == found["at2"] == ENDED
    assert found["buttons"] == 0 and found["rows"] == 4


GUARDED_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const forms = [...document.querySelectorAll("form[data-guarded]")];
    out.forms = forms.map((f) => f.dataset.guarded);
    out.url = location.href;
    for (const form of forms) form.querySelector("button").click();
    await sleep(1500);
    out.titles = forms.map((f) => f.querySelector("button").title);
    out.urlAfter = location.href;
    const status = document.getElementById("control-status");
    out.status = status.hidden ? "" : status.textContent;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


# Waits for the guarded buttons' status line, with no click.
STATUS_DRIVER = r"""
(async function () {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const status = document.getElementById("control-status");
    for (let i = 0; i < 200 && status.hidden; i++) await sleep(25);
    out.status = status.hidden ? "" : status.textContent;
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def guarded_browse(tmp_path, monkeypatch, driver, change=lambda page: page, **actions):
    """Serve a session with the guarded buttons wired to ``actions``, open
    its page with ``driver`` added (and the page changed by ``change``
    first), and return the driver's findings."""
    if BROWSER is None:
        pytest.skip("no Chrome or Edge")
    real_render = webview.render_page
    monkeypatch.setattr(
        webview,
        "render_page",
        lambda *a, **k: change(real_render(*a, **k)).replace(
            "</body>", f"<script>{driver}</script></body>"
        ),
    )
    plan = live_session().plan
    server = webview.SessionServer(
        lambda: webview.compute_view(plan, START, START), port=0, **actions
    )
    url = server.start()
    assert not url.endswith((":8231/", ":8232/"))
    try:
        stdout = _run_to_end(
            [
                BROWSER,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={tmp_path / 'profile'}",
                "--virtual-time-budget=10000",
                "--dump-dom",
                url,
            ],
            120,
        )
    finally:
        server.stop()
    match = re.search(r'<pre id="results">(.*?)</pre>', stdout, re.S)
    assert match, stdout[-2000:]
    found = json.loads(html.unescape(match.group(1)))
    assert "error" not in found, found
    return found


def test_the_guarded_button_works_from_the_page_itself(tmp_path, monkeypatch):
    # «configure workouts with Excel» sends the run's token from the page's
    # script: a real browser click gets through the
    # guard, and the page stays where it is.
    pressed: list[str] = []
    found = guarded_browse(
        tmp_path,
        monkeypatch,
        GUARDED_DRIVER,
        open_workbook=lambda: pressed.append("/open-workbook"),
    )
    assert found["forms"] == ["/open-workbook"]
    assert pressed == ["/open-workbook"]
    assert found["titles"] == [""]
    assert found["urlAfter"] == found["url"]
    assert found["status"] == ""


EARLIER_SESSION = (
    "This page is from an earlier session. Reload the page to use these buttons."
)
OLD_CONTROL_TOKEN = lambda page: re.sub(  # noqa: E731
    r'const CONTROL_TOKEN = "[^"]+";', 'const CONTROL_TOKEN = "old";', page
)
OLD_RUN = lambda page: re.sub(  # noqa: E731
    r'const RUN_ID = "[0-9a-f]+";', 'const RUN_ID = "0ld";', page
)


def test_an_old_tab_s_click_says_reload_the_page(tmp_path, monkeypatch):
    # A tab from before a restart: the server takes another token now, so
    # the click is a 403, and the page says so instead of failing in silence.
    # The run id is left as it is, so the line comes from the click alone.
    pressed: list[str] = []
    found = guarded_browse(
        tmp_path,
        monkeypatch,
        GUARDED_DRIVER,
        OLD_CONTROL_TOKEN,
        open_workbook=lambda: pressed.append("/open-workbook"),
    )
    assert pressed == []
    assert found["titles"] == ["not done (403)"]
    assert found["status"] == EARLIER_SESSION
    assert found["urlAfter"] == found["url"]


def test_an_old_tab_says_reload_the_page_before_any_click(tmp_path, monkeypatch):
    # /state names another run: the line shows without a click.
    found = guarded_browse(
        tmp_path,
        monkeypatch,
        STATUS_DRIVER,
        OLD_RUN,
        open_workbook=lambda: None,
    )
    assert found["status"] == EARLIER_SESSION


def test_a_failed_start_says_so_on_the_page(tmp_path, monkeypatch):
    def boom():
        raise RuntimeError("could not start")

    found = guarded_browse(tmp_path, monkeypatch, GUARDED_DRIVER, open_workbook=boom)
    assert found["titles"] == ["not done (500)"]
    assert found["status"] == "It could not be started. The session's window says why."


# --- The end of the session --------------------------------------------------


class _Editor:
    """A page on another port, as the editor's is."""

    def __init__(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (http.server's required name)
                body = b"<!doctype html><p id='editor'>the editor</p>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def stop_in_the_browser(tmp_path, monkeypatch, driver, after_stop):
    """Serve a session, run ``driver`` in its page, and return the page the
    browser ends on. ``after_stop`` gives the ending for each ask after the
    stop, by its number."""
    if BROWSER is None:
        pytest.skip("no Chrome or Edge")
    live = live_session()
    stops, asks = [], []

    def ending():
        if not stops:
            return None
        asks.append(None)
        return after_stop(len(asks))

    real_render = webview.render_page
    monkeypatch.setattr(
        webview,
        "render_page",
        lambda *a, **k: real_render(*a, **k).replace(
            "</body>", f"<script>{driver}</script></body>"
        ),
    )
    server = webview.SessionServer(
        lambda: webview.compute_view(live.plan, START, START),
        port=0,
        stop=lambda: stops.append("stop"),
        pause=lambda: None,
        ending=ending,
    )
    url = server.start()
    assert not url.endswith((":8231/", ":8232/"))
    try:
        page = _run_to_end(
            [
                BROWSER,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={tmp_path / 'profile'}",
                "--virtual-time-budget=20000",
                "--window-size=1400,900",
                "--dump-dom",
                url,
            ],
            120,
        )
    finally:
        server.stop()
    return page, stops


CLICK_STOP = """
window.confirm = () => { document.title = "asked"; return false; };
if (!document.body.classList.contains("over"))
  setTimeout(() => document.querySelector("#stop-form button").click(), 500);
"""
# The script's own request fails: the form must still stop the session.
CLICK_STOP_WITHOUT_FETCH = (
    """
const realFetch = window.fetch;
window.fetch = (path, how) =>
  path === "/stop" ? Promise.reject(new Error("no")) : realFetch(path, how);
"""
    + CLICK_STOP
)


@pytest.mark.parametrize("driver", [CLICK_STOP, CLICK_STOP_WITHOUT_FETCH])
def test_one_click_on_stop_ends_at_the_editor(tmp_path, monkeypatch, driver):
    editor = _Editor()
    try:
        page, stops = stop_in_the_browser(
            tmp_path,
            monkeypatch,
            driver,
            lambda asked: (
                webview.Ending(True, webview.EDITOR_OPENING)
                if asked < 4
                else webview.Ending(True, webview.EDITOR_READY, editor.url)
            ),
        )
    finally:
        editor.stop()
    assert stops == ["stop"]
    assert "the editor</p>" in page


@pytest.mark.parametrize(
    "ending, text",
    [
        (
            webview.Ending(True, webview.EDITOR_FAILED, cancelled=True),
            "The editor could not be opened. Double-click Edit workouts",
        ),
        (
            webview.Ending(True, cancelled=True, saved=True),
            "The exercises you finished are saved. You can close this tab.",
        ),
        # A voice that was lost: the page stays, though an editor is ready.
        (
            webview.Ending(
                True, webview.EDITOR_READY, "http://127.0.0.1:9/", why="No voice."
            ),
            'No voice.</span> <a id="ending-link" href="http://127.0.0.1:9/">',
        ),
    ],
)
def test_with_no_editor_to_go_to_the_page_stays_and_says_so(
    tmp_path, monkeypatch, ending, text
):
    page, stops = stop_in_the_browser(
        tmp_path, monkeypatch, CLICK_STOP, lambda asked: ending
    )
    assert stops == ["stop"]
    assert '<body class="over">' in page
    heading = "Session stopped" if ending.why else "Workout cancelled"
    assert f'<div id="current">{heading}</div>' in page
    assert f'<span id="ending-text">{text}' in page
    assert "<title>HomeGym</title>" in page  # nothing was asked
