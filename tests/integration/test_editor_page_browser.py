"""The editor page and the editor server together, in a real (headless) browser.

Each test starts the real :class:`~homegym.edit.EditServer` on
port 0 for a temporary copy of the example workout file, opens the page in
headless Chrome or Edge, drives it with a small script that runs inside the
page, and then reads what the server wrote. Everything between the two is
real: the token, the Host and Origin checks, the Content-Type, the version
check, the validation, the place an error names, the backup.

The only stand-ins are the driver script, appended to the real page; a
session view on a port of its own that says a session is running, so the
editor never asks the session view's own port; and, for the conflict tests,
``_OutsideWrite``, the real server with one seam: right after the page's
first read it saves the file the way another program would. A test that
opens the page is skipped when no Chrome or Edge is installed.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from homegym import edit, editor_page, session_message, store
from homegym.log import SessionLog
from homegym.settings import Settings

# A workout file of its own, so the example can change without these tests.
EXAMPLE = Path(__file__).resolve().parents[1] / "data" / "editor_workouts.json"
SESSION_NOTE = "A session is running. Changes apply from the next session."
# The session view's and the editor's own ports: a test never uses them.
OWN_PORTS = {8231, 8232}
# The page as the program makes it, kept before a test puts its driver in: a test
# that opens the page twice must not get the first driver in the second page.
RENDER_PAGE = editor_page.render_editor_page


def _browser() -> str | None:
    for candidate in (
        os.environ.get("CHROME"),
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


BROWSER = _browser()
BROWSER_TIMEOUT = 120


# --- The driver: a script that runs inside the page -----------------------------

# Helpers every driver starts with. The driver ends by writing what it found as
# JSON into <pre id="results">, which the test reads from the dumped DOM.
DRIVER_HEAD = r"""
(async function () {
  const out = { steps: [] };
  const step = (s) => out.steps.push(s);
  const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)];
  const btn = (t) => qa("button").find((b) => b.textContent.trim() === t);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (f, what) => {
    for (let i = 0; i < 400; i++) { if (f()) return; await sleep(25); }
    throw new Error("timed out waiting for " + what);
  };
  const type = (input, text) => { input.value = text; input.dispatchEvent(new Event("input", { bubbles: true })); };
  const choose = (select, value) => { select.value = value; select.dispatchEvent(new Event("change", { bubbles: true })); };
  const rows = () => qa("table.rows tbody tr");
  const vals = (tr) => [...tr.querySelectorAll("input.val")];
  // A set in the list beside the page, by its name (the text after the grip).
  const setItem = (name) => qa("aside li").find((li) => li.childNodes[1].nodeValue === name);
  const menu = (el, label) => {
    el.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, clientX: 40, clientY: 40 }));
    qa("#ctx button").find((b) => b.textContent.startsWith(label)).click();
  };
  const advanced = (on) => { const cb = q(".details-toggle input"); if (cb.checked !== on) cb.click(); };
  const focusedRow = () => rows().indexOf(document.activeElement && document.activeElement.closest("tr"));
  // The disk of the open page: beside a set's name, else top right.
  const disk = () => q(".picker button.disk, .sheet-bar button.disk");
  // Click a disk (or another button that saves) and wait for the server's
  // answer: the page shows "Saving…" from the click until the answer is in,
  // so an earlier "Saved" can never pass for this one. With no button: the
  // open page's disk, or, when it has nothing to save, the first disk that has.
  const save = async (button) => {
    const b = button || (disk() && !disk().disabled ? disk() : qa("button.disk").find((x) => !x.disabled));
    if (!b) throw new Error("no disk has anything to save");
    b.click();
    if (q("#status").textContent !== "Saving…") throw new Error("the click did not start a save");
    await until(() => q("#status").textContent !== "Saving…", "the save's answer");
  };
  const answers = [];
  window.prompt = () => answers.shift();
  window.confirm = () => true;
  try {
    await until(() => q("#status"), "the page to load");
"""
DRIVER_TAIL = r"""
  } catch (e) { out.error = String(e && e.stack || e); }
  const pre = document.createElement("pre");
  pre.id = "results"; pre.textContent = JSON.stringify(out);
  document.body.append(pre);
})();
"""


def _driver(body: str) -> str:
    return DRIVER_HEAD + body + DRIVER_TAIL


# --- The servers ------------------------------------------------------------------


class _SessionView:
    """Answers ``/state`` like a session view with a session running."""

    def __init__(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (http.server's required name)
                body = json.dumps({"finished": False}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def session_view():
    view = _SessionView()
    assert view.port not in OWN_PORTS
    yield view
    view.stop()


class _OutsideWrite(edit.EditServer):
    """An editor whose file another program saves right after the page has
    read it: the set Core is renamed there."""

    outside_name = "Core (saved elsewhere)"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads = 0

    def load(self) -> dict:
        answer = super().load()
        self.reads += 1
        if self.reads == 1:
            doc = store.loads(self.path.read_text("utf-8"))
            doc["exercise_sets"][0]["name"] = self.outside_name
            _write(self.path, doc)
        return answer


@contextmanager
def _editor(
    path: Path, body: str, session_view, monkeypatch, cls=edit.EditServer, settings=None
):
    """The real editor server for ``path``, its page carrying the driver."""
    monkeypatch.setattr(
        editor_page,
        "render_editor_page",
        lambda token: RENDER_PAGE(token).replace(
            "</body>", f"<script>{_driver(body)}</script></body>"
        ),
    )
    settings = Settings() if settings is None else settings
    server = cls(path, settings, port=0, session_port=session_view.port)
    server.start()
    try:
        assert server.port not in OWN_PORTS
        yield server
    finally:
        server.stop()


def _kill_tree(process: subprocess.Popen) -> None:
    """Stop ``process`` and every process it started: a browser leaves its
    helpers running when only the first process is killed."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()


def _run_to_end(command: list[str], timeout: float) -> str:
    """The standard output of ``command``. Past ``timeout`` seconds its whole
    process tree is stopped and the test fails."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        # On POSIX its own process group, so killpg reaches what it starts.
        start_new_session=os.name != "nt",
    )
    try:
        stdout, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        pytest.fail(f"{Path(command[0]).name} did not finish within {timeout} s")
    return stdout


def _browse(url: str, tmp_path: Path) -> list:
    """Open ``url`` in the headless browser and return the driver's steps."""
    stdout = _run_to_end(
        [
            BROWSER,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={tmp_path / 'profile'}",
            "--virtual-time-budget=30000",
            "--window-size=1400,900",
            "--dump-dom",
            url,
        ],
        BROWSER_TIMEOUT,
    )
    match = re.search(r'<pre id="results">(.*?)</pre>', stdout, re.S)
    assert match, f"the page wrote no results:\n{stdout[-2000:]}"
    found = json.loads(html.unescape(match.group(1)))
    assert "error" not in found, found
    return found["steps"]


def run_page(
    path, body, session_view, monkeypatch, tmp_path, cls=edit.EditServer, settings=None
):
    if BROWSER is None:
        pytest.skip("no Chrome or Edge")
    with _editor(path, body, session_view, monkeypatch, cls, settings) as server:
        return _browse(server.url, tmp_path)


# --- The workout file -------------------------------------------------------------


def _write(path: Path, doc: dict) -> None:
    path.write_text(store.dumps(doc), encoding="utf-8", newline="\n")


def _backups(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.stem}.backup-*{path.suffix}"))


@pytest.fixture
def workout_file(tmp_path: Path) -> Path:
    """A copy of the example file, with a duration written as whole seconds,
    which a file may hold and the page shows as m:ss but must not rewrite."""
    path = tmp_path / "workouts.json"
    _write(path, _example())
    return path


def _example() -> dict:
    """The example file as the workout_file fixture writes it."""
    doc = store.loads(EXAMPLE.read_text("utf-8"))
    doc["pools"]["exercises"][0]["time"] = 75
    return doc


def _named(blocks: list, name: str) -> dict:
    return next(b for b in blocks if b["name"] == name)


# Every page, every set, in both modes: what showing the page does must never
# change the document.
VISIT_EVERYTHING = r"""
    for (const on of [false, true, false]) {
      advanced(on);
      for (const tab of ["Workout now", "Exercise sets", "Stretch sets", "Exercises", "Stretches"]) {
        btn(tab).click();
        for (const name of qa("aside li").map((li) => li.childNodes[1].nodeValue)) setItem(name).click();
      }
    }
    btn("Workout now").click();
"""


# --- The tests --------------------------------------------------------------------


def test_an_unchanged_save_writes_nothing(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        VISIT_EVERYTHING
        + r"""
    step(q("#status").textContent);
    await until(() => !q("#session-note").hidden, "the session note");
    step(q("#session-note").textContent);
    // Nothing to save: Workout now has no disk and no words beside it (its pick saves itself), and Ctrl+S says so.
    step(!disk() && q("#pick-status").textContent === "");
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
    step(q("#status").textContent);
    step(q("#notice-text").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ""
    assert steps[1] == SESSION_NOTE
    # Nothing was written, so the page does not say «Saved».
    assert steps[2] is True
    assert steps[3] == ""
    assert steps[4] == "Nothing to save in Workout now."
    assert workout_file.read_bytes() == before
    assert _backups(workout_file) == []


def test_an_edit_round_keeps_everything_it_did_not_touch(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        VISIT_EVERYTHING
        + r"""
    // Advanced mode off.
    advanced(false);
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");                 // plain seconds, written as m:ss
    rows()[1].querySelector("td.flag input").click();
    rows()[0].querySelector("input.name").dispatchEvent(
      new KeyboardEvent("keydown", { key: "ArrowDown", altKey: true, bubbles: true }));
    btn("Stretch sets").click();
    setItem("Everyday").click();
    type(vals(rows()[0])[1], "0,5");                // a comma, written as a number
    btn("Exercises").click();
    type(vals(rows()[1])[0], "2:10");
    // Advanced mode on.
    advanced(true);
    btn("Stretch sets").click();
    choose(rows()[1].querySelector("select"), "4");
    btn("Exercises").click();
    type(vals(rows()[2])[1], "0:40");              // movement time
    btn("Stretches").click();
    type(vals(rows()[0])[1], "3");                 // effort, written as a whole number
    btn("Workout now").click();
    btn("× 1/3").click();
    // The scale is on the line of the sets: set + set × scale.
    const line = q(".pick .pair");
    step([...line.children].map((c) => c.className || (c.querySelector("label") || {}).textContent));
    step([q(".pair .scale label").textContent, q(".pair .scale input").value,
      q(".pair .scale .presets button.on").textContent, q(".pair .scale .summary").textContent]);
    step(q(".pair").getBoundingClientRect().height < 220
      && q(".pair .scale").getBoundingClientRect().top === line.children[0].getBoundingClientRect().top);
    step(q(".card.pick").textContent.includes("Frequency") || q(".card.pick").textContent.includes("factor"));
    btn("Exercise sets").click();
    menu(setItem("Legs"), "Move to top");
    advanced(false);
    btn("Workout now").click();
    step([q(".pick .pair").children.length, !!q(".pair .scale")]);  // nothing of it without Advanced mode
    // The scale was saved by itself, and alone; the rest waits for a disk.
    await until(() => q("#status").textContent !== "Saving…", "the pick's own save");
    step([q("#status").textContent, q("#pick-status").textContent.startsWith("✓ saved"), (q(".sheet-bar .others") || {}).textContent]);
    btn("Exercise sets").click();
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["Exercise set", "plus", "Stretch set", "plus", "scale"]
    assert steps[1] == ["Scale", "1/3", "× 1/3", "1/3 = 1/3 as often as the set says"]
    assert steps[2] is True  # one line, the scale level with the sets
    assert steps[3] is False
    assert steps[4] == [3, False]
    assert steps[5][:2] == ["● unsaved changes", True]
    assert steps[5][2].startswith("unsaved elsewhere: Legs")
    assert steps[6].startswith("Saved")

    expected = _example()
    legs = _named(expected["exercise_sets"], "Legs")
    legs["rows"][0]["time"] = "1:30"
    ticked = legs["rows"][1]
    if ticked.pop("no_stretch_after", False) is False:
        ticked["no_stretch_after"] = True
    legs["rows"][0], legs["rows"][1] = legs["rows"][1], legs["rows"][0]
    common = _named(expected["stretch_sets"], "Everyday")
    common["rows"][0]["frequency"] = 0.5
    common["rows"][1]["effort"] = 4
    expected["pools"]["exercises"][1]["time"] = "2:10"
    expected["pools"]["exercises"][2]["exercise_time"] = "0:40"
    expected["pools"]["stretches"][0]["effort"] = 3
    expected["tonight"]["stretch_scale"] = 1 / 3
    expected["exercise_sets"].remove(legs)
    expected["exercise_sets"].insert(0, legs)

    # Compared as text, so a number that changed type (1 and 1.0) shows too.
    assert workout_file.read_text("utf-8") == store.dumps(expected)
    # Two saves: the scale by itself, then the disk.
    assert len(_backups(workout_file)) == 2


def test_the_last_row_of_an_exercise_set_has_the_tick_by_itself(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const ticks = () => rows().map((tr) => tr.querySelector("td.flag input").checked);
    const add = (name) => { btn("+ Add exercise").click(); type(rows().at(-1).querySelector("input.name"), name); };
    btn("Exercise sets").click();
    // A set from before is not changed by being opened.
    setItem("Core").click();
    step([ticks().at(-1), q("#status").textContent]);
    add("Squats, 15 reps");
    step(ticks().slice(-2));
    // A new set: the tick follows the last row, and stays off when taken off.
    q("aside .aside-actions button").click();
    type(rows()[0].querySelector("input.name"), "Squats, 15 reps");
    step(ticks());
    add("Superman hold, 20 seconds");
    step(ticks());
    rows()[1].querySelector("td.flag input").click();
    rows()[1].querySelector("button[title='Move up']").click();
    step(ticks());
    await save();
    step(q("#status").textContent);
    // The setting off: the empty box on the last row says so.
    q("#gear").click();
    q("#set-allow_stretches_after_last_exercise").click();
    btn("Exercise sets").click();
    step(rows().map((tr) => tr.querySelector("td.note").textContent));
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [False, ""]
    assert steps[1] == [False, True]
    assert steps[2] == [True]
    assert steps[3] == [False, True]
    assert steps[4] == [False, False]
    assert steps[5].startswith("Saved")
    assert steps[6] == ["", "no stretching here: turned off in Settings"]
    sets = store.loads(workout_file.read_text("utf-8"))["exercise_sets"]
    assert _named(sets, "Core")["rows"][-1] == {
        "name": "Squats, 15 reps",
        "no_stretch_after": True,
    }
    assert _named(sets, "New exercise set")["rows"] == [
        {"name": "Superman hold, 20 seconds"},
        {"name": "Squats, 15 reps", "no_stretch_after": False},
    ]


def test_a_conflict_can_be_read_again(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    rows()[0].querySelector("td.flag input").click();
    await save();
    step(q("#notice-text").textContent);
    btn("Reload the file (discards your changes here)").click();
    await until(() => setItem("Core (saved elsewhere)"), "the file read again");
    step(q("#status").textContent);
    setItem("Core (saved elsewhere)").click();
    rows()[0].querySelector("td.flag input").click();
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
    )
    assert "changed after this page read it" in steps[0]
    assert steps[1] == ""
    assert steps[2].startswith("Saved")

    expected = _example()
    core = expected["exercise_sets"][0]
    core["name"] = _OutsideWrite.outside_name
    if core["rows"][0].pop("no_stretch_after", False) is False:
        core["rows"][0]["no_stretch_after"] = True
    assert workout_file.read_text("utf-8") == store.dumps(expected)


def test_a_conflict_can_be_saved_over(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    rows()[0].querySelector("td.flag input").click();
    await save();
    step(q("#notice-text").textContent);
    await save(btn("Save mine over it"));
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
    )
    assert "changed after this page read it" in steps[0]
    assert steps[1].startswith("Saved")

    expected = _example()
    legs = _named(expected["exercise_sets"], "Legs")
    if legs["rows"][0].pop("no_stretch_after", False) is False:
        legs["rows"][0]["no_stretch_after"] = True
    assert workout_file.read_text("utf-8") == store.dumps(expected)
    # What the other program saved is kept in the backup.
    (backup,) = _backups(workout_file)
    assert _OutsideWrite.outside_name in backup.read_text("utf-8")


def test_errors_in_names_are_listed_and_each_points_at_its_row(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Full body, 30 min").click();
    type(rows()[3].querySelector("input.name"), "press [a // b");
    setItem("Legs").click();
    type(rows()[2].querySelector("input.name"), "a 80% // b 50%");
    await save();
    btn("Workout now").click();
    step(q("#notice-text").textContent);
    const link = (part) => qa("#notice-text li button.where").find((b) => b.textContent.includes(part));
    for (const part of ["Legs", "Full body"]) {
      link(part).click();
      step([q(".bar nav button.active").textContent, q("h2.page").textContent, focusedRow()]);
    }
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert "Not saved" in steps[0]
    assert "2 things must be fixed first" in steps[0]
    assert "exercise set 'Legs', row 3" in steps[0]
    assert "exercise set 'Full body, 30 min', row 4" in steps[0]
    assert steps[1] == ["Exercise sets", "Legs", 2]
    assert steps[2] == ["Exercise sets", "Full body, 30 min", 3]
    assert workout_file.read_bytes() == before
    assert _backups(workout_file) == []


def test_an_error_in_a_stretch_set_points_at_its_row(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    type(vals(rows()[4])[0], "9x");
    await save();
    btn("Workout now").click();
    step(q("#notice-text").textContent);
    q("#notice-text li button.where").click();
    step([q(".bar nav button.active").textContent, q("h2.page").textContent, focusedRow()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert "stretch set 'Everyday', row 5, time" in steps[0]
    assert steps[1] == ["Stretch sets", "Everyday", 4]
    assert workout_file.read_bytes() == before
    assert _backups(workout_file) == []


# What the page holds and what the server has: "Add to pool" changes only the
# first until Save.
POOL_HELPERS = r"""
    const note = (tr) => tr.querySelector("td.note").textContent;
    const add = (tr) => tr.querySelector("button.add-to-pool").click();
    const onDisk = async () => (await (await fetch("/api/doc")).json()).doc.pools;
"""


def test_a_name_outside_the_exercise_pool_is_marked_and_added_with_its_time(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        POOL_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    const name = () => rows()[1].querySelector("input.name");
    type(name(), "pistol squats");
    type(vals(rows()[1])[0], "2:30");
    step(note(rows()[1]));
    type(name(), "Squats, 15 reps");
    step(note(rows()[1]));
    type(name(), "pistol squats");
    step(note(rows()[1]));
    add(rows()[1]);
    step(note(rows()[1]));
    step((await onDisk()).exercises.some((d) => d.name === "pistol squats"));
    type(rows()[2].querySelector("input.name"), "bear crawl // crab walk");
    step(note(rows()[2]));
    add(rows()[2]);
    step(note(rows()[2]));
    btn("Exercises").click();
    step(qa("input.name").filter((i) => ["pistol squats", "bear crawl", "crab walk"].includes(i.value)).length);
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    # Marked while typing, gone for a name the pool has, back again.
    assert steps[0] == "not in poolAdd to pool"
    assert steps[1] == "" or "not in pool" not in steps[1]
    assert steps[2] == "not in poolAdd to pool"
    # Added: the mark goes, and nothing is written before Save.
    assert "not in pool" not in steps[3]
    assert steps[4] is False
    # A row with two names the pool lacks and no time: one click adds both.
    assert steps[5] == "not in poolAdd to pool"
    assert "not in pool" not in steps[6]
    assert steps[7] == 3
    assert steps[8].startswith("Saved")
    doc = store.loads(workout_file.read_text("utf-8"))
    pool = doc["pools"]["exercises"]
    assert _named(pool, "pistol squats") == {"name": "pistol squats", "time": "2:30"}
    assert _named(pool, "bear crawl") == {"name": "bear crawl"}
    assert _named(pool, "crab walk") == {"name": "crab walk"}
    legs = _named(doc["exercise_sets"], "Legs")["rows"]
    assert legs[1] == {"name": "pistol squats", "time": "2:30"}
    assert legs[2] == {"name": "bear crawl // crab walk"}


def test_add_all_to_pool_adds_each_missing_name_of_the_set_once(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        POOL_HELPERS
        + r"""
    const all = () => q("button.add-all-to-pool");
    const shown = () => !!all() && !all().hidden;
    btn("Exercise sets").click();
    setItem("Legs").click();
    step(shown());                                  // every name is in the pool
    const name = (i) => rows()[i].querySelector("input.name");
    type(name(1), "pistol squats");
    type(vals(rows()[1])[0], "2:30");
    type(name(2), "Pistol  squats");                // the same name, another time
    type(vals(rows()[2])[0], "1:00");
    type(name(3), "bear crawl // crab walk");       // no time
    type(name(4), "crab walk");
    type(vals(rows()[4])[0], "0:40");
    type(name(5), "Squats, 15 reps");              // in the pool already
    type(vals(rows()[5])[0], "0:05");
    type(name(6), "frog jumps");                    // first with no time,
    type(vals(rows()[6])[0], "");
    type(name(7), "Frog jumps");                    // then a later row gives one
    type(vals(rows()[7])[0], "0:20");
    step(shown());
    step(all().title);
    all().click();
    step(shown());
    step(rows().filter((tr) => note(tr).includes("not in pool")).length);
    step((await onDisk()).exercises.some((d) => d.name === "pistol squats"));
    btn("Stretch sets").click();
    setItem("Everyday").click();
    step(shown());
    all().click();
    step(shown());
    step(rows().filter((tr) => note(tr).includes("not in pool")).length);
    // The set itself is unchanged: the pool's disk saves.
    btn("Stretches").click();
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] is False
    assert steps[1] is True
    assert steps[2].startswith("Add the 4 names of this set that are not in the")
    # One click: the button and every mark go, and nothing is written yet.
    assert steps[3:6] == [False, 0, False]
    assert steps[6:9] == [True, False, 0]
    assert steps[9].startswith("Saved")

    before = _example()
    doc = store.loads(workout_file.read_text("utf-8"))
    pool = doc["pools"]["exercises"]
    # Each name once, with the time of the first row from the top that gives
    # one, also when an earlier row named it with no time (crab walk, frog
    # jumps); a name the pool had is left as it was.
    assert pool[: len(before["pools"]["exercises"])] == before["pools"]["exercises"]
    assert pool[len(before["pools"]["exercises"]) :] == [
        {"name": "pistol squats", "time": "2:30"},
        {"name": "bear crawl"},
        {"name": "crab walk", "time": "0:40"},
        {"name": "frog jumps", "time": "0:20"},
    ]
    stretches = doc["pools"]["stretches"]
    old = before["pools"]["stretches"]
    assert stretches[: len(old)] == old
    new = stretches[len(old) :]
    assert new
    # Only a name and a time: never probability or effort.
    assert all(set(entry) <= {"name", "time"} for entry in new)
    assert len({entry["name"].lower() for entry in new}) == len(new)


def test_a_name_outside_the_stretch_pool_is_marked_without_advanced_mode(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        POOL_HELPERS
        + r"""
    btn("Stretch sets").click();
    setItem("Legs and hips").click();
    step(q(".details-toggle input").checked);
    type(rows()[0].querySelector("input.name"), "neck rolls");
    step(note(rows()[0]));
    add(rows()[0]);
    step(note(rows()[0]));
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] is False
    assert steps[1] == "not in poolAdd to pool"
    assert "not in pool" not in steps[2]
    assert steps[3].startswith("Saved")
    doc = store.loads(workout_file.read_text("utf-8"))
    # Name and the row's time only: never a frequency or an effort.
    assert _named(doc["pools"]["stretches"], "neck rolls") == {
        "name": "neck rolls",
        "time": "1:30",
    }
    # The row keeps the frequency it had before it was renamed.
    assert _named(doc["stretch_sets"], "Legs and hips")["rows"][0] == {
        "name": "neck rolls",
        "time": "1:30",
        "frequency": 1.5,
    }


def test_a_pool_name_in_another_case_or_spacing_is_not_marked_and_parts_in_the_pool_are_skipped(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        POOL_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    const name = (i) => rows()[i].querySelector("input.name");
    type(name(1), "SQUATS,  15 reps");
    step(note(rows()[1]));
    type(name(2), "Squats, 15 reps // pistol   squats");
    step([note(rows()[2]), rows()[2].querySelector("td.note div").title]);
    add(rows()[2]);
    step(note(rows()[2]));
    // A trailing 1.0 is no chance to the reader, so it is part of the name.
    type(name(3), "Plank, 30 seconds // box jumps 1.0");
    step(rows()[3].querySelector("td.note div").title);
    add(rows()[3]);
    step(note(rows()[3]));
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert "not in pool" not in steps[0]
    assert steps[1] == [
        "not in poolAdd to pool",
        "'pistol   squats' is not in the exercise pool",
    ]
    assert "not in pool" not in steps[2]
    assert steps[3] == "'box jumps 1.0' is not in the exercise pool"
    assert "not in pool" not in steps[4]
    assert steps[5].startswith("Saved")
    doc = store.loads(workout_file.read_text("utf-8"))
    names = [d["name"] for d in doc["pools"]["exercises"]]
    assert names.count("Squats, 15 reps") == 1
    assert names.count("Plank, 30 seconds") == 1
    assert "pistol squats" in names
    assert "box jumps 1.0" in names
    legs = _named(doc["exercise_sets"], "Legs")["rows"]
    assert legs[1]["name"] == "SQUATS,  15 reps"
    assert legs[2]["name"] == "Squats, 15 reps // pistol   squats"


def test_the_stretch_pool_shows_no_frequency_and_a_row_without_one_comes_every_session(
    workout_file, session_view, monkeypatch, tmp_path
):
    doc = _example()
    pooled = doc["pools"]["stretches"][0]["name"]
    doc["stretch_sets"][0]["rows"].insert(0, {"name": pooled})
    _write(workout_file, doc)
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    // A header's own words, without the Frequency column's «?».
    const headers = () => qa("table.rows thead th").map((th) => th.childNodes[0] ? th.childNodes[0].textContent : "");
    advanced(true);
    btn("Stretches").click();
    step(headers());
    btn("Stretch sets").click();
    step(headers());
    const frequency = vals(rows()[0])[1];
    step([frequency.value, frequency.placeholder]);
    btn("Exercise sets").click();
    step(headers());
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert "Effort" in steps[0] and "Frequency" not in steps[0]
    assert "Frequency" in steps[1] and "Probability" not in steps[1]
    # A stretch's time column says Duration; an exercise set's keeps Time.
    assert "Usual duration" in steps[0] and "Usual time" not in steps[0]
    assert "Duration" in steps[1] and "Time" not in steps[1]
    assert "Time" in steps[3] and "Duration" not in steps[3]
    # The name is in the pool, and still nothing stands behind the row: it
    # comes every session.
    assert steps[2] == ["", "every"]
    assert workout_file.read_bytes() == before


def test_renaming_or_deleting_the_picked_sets_moves_tonight_with_them(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Delete");          // the picked one: the first takes its place
    answers.push("Core renamed");
    menu(setItem("Core"), "Rename");
    btn("Stretch sets").click();
    answers.push("Common");
    menu(setItem("Everyday"), "Rename");          // the picked one
    menu(setItem("Common"), "Delete");                  // and then gone: the first takes its place
    btn("Workout now").click();
    step(qa(".card.pick select").map((s) => s.value));
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["Core renamed", "Legs and hips"]
    assert steps[1].startswith("Saved")

    expected = _example()
    expected["exercise_sets"].remove(
        _named(expected["exercise_sets"], "Full body, 30 min")
    )
    expected["exercise_sets"][0]["name"] = "Core renamed"
    expected["stretch_sets"].remove(_named(expected["stretch_sets"], "Everyday"))
    expected["tonight"] = {
        "exercise_set": "Core renamed",
        "stretch_set": "Legs and hips",
    }
    assert workout_file.read_text("utf-8") == store.dumps(expected)


def test_stats_says_how_often_you_train(
    workout_file, session_view, monkeypatch, tmp_path
):
    body = r"""
    step(!!q("#per-week"));                          // not on Workout now
    q("#stats").click();
    await until(() => !q("#stats-body").textContent.startsWith("Reading"), "the stats");
    step(q("#per-week").textContent);
    """
    # No log: a session counts 1 a week, and the page says so.
    steps = run_page(workout_file, body, session_view, monkeypatch, tmp_path)
    assert steps == [
        False,
        "There is no training log yet, so 1 session a week is assumed.",
    ]

    # A log in tmp_path with 13 sessions in the last 28 days: 3.25 a week.
    log = tmp_path / "session_log.sqlite3"
    now = dt.datetime.now().replace(microsecond=0)
    for days_ago in [30] + [2 * k + 1 for k in range(13)]:
        writer = SessionLog(log)
        start = now - dt.timedelta(days=days_ago)
        writer.start("Legs", start)
        writer.record_exercise("squats", start + dt.timedelta(minutes=5))
    before = log.read_bytes()
    steps = run_page(
        workout_file,
        body,
        session_view,
        monkeypatch,
        tmp_path,
        settings=Settings(session_log_path=log),
    )
    assert steps == [False, "You train about 3.3 times a week (last 28 days)."]
    assert log.read_bytes() == before


def test_stats_opens_from_the_graph_button_and_shows_the_days(
    workout_file, session_view, monkeypatch, tmp_path
):
    log = tmp_path / "session_log.sqlite3"
    _log_with_sessions(log, 8)
    steps = run_page(
        workout_file,
        r"""
    const tools = qa(".bar .right button").map((b) => b.id);
    step(tools.indexOf("help") - tools.indexOf("stats"));     // just left of «?»
    q("#stats").click();
    step(q("#stats").getAttribute("aria-pressed") === "true" && document.activeElement === q("#stats"));             // the keyboard stays there
    await until(() => q("table.days"), "the days");
    step([qa("td.trained").length, qa("td.today").length, q("#days-trained").textContent]);
    step(q("#stats-status").textContent === q("#per-week").textContent);
    step([!!disk(), q("table.days").scrollWidth <= q(".card").clientWidth]);
    const history = await (await fetch(q("#history-link").href)).text();
    step([q("#history-link").textContent, history.includes("<h1>Training history</h1>"), history.includes('<a href="/">')]);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
    step(q("#notice-text").textContent);
    q("#stats").click();
    step(!!q("#start"));                                      // back on Workout now
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=Settings(session_log_path=log),
    )
    assert steps == [
        1,
        True,
        [8, 1, "8 sessions on 8 days:"],
        True,
        [False, True],
        ["Training history", True, True],
        "Nothing to save in Stats.",
        True,
    ]


def _log_with_sessions(log, count):
    """A session log in tmp_path with ``count`` sessions in the last 28 days,
    and one before them, so N is count / 4."""
    now = dt.datetime.now().replace(microsecond=0)
    for days_ago in [30] + [2 * k + 1 for k in range(count)]:
        writer = SessionLog(log)
        start = now - dt.timedelta(days=days_ago)
        writer.start("Legs", start)
        writer.record_exercise("squats", start + dt.timedelta(minutes=5))


def test_the_frequency_column_explains_itself_and_marks_every_session(
    workout_file, session_view, monkeypatch, tmp_path
):
    log = tmp_path / "session_log.sqlite3"
    _log_with_sessions(log, 8)  # N = 2
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    const freq = (tr) => vals(tr)[1];
    const every = (tr) => { const m = tr.querySelector(".every"); return !!m && !m.hidden; };
    btn("Stretch sets").click();
    setItem("Everyday").click();              // tonight's set, factor 1
    step(!!q("#frequency-help"));
    qa("th button.qhelp")[0].click();
    step(q("#frequency-help").textContent);
    // 6 and 3 a week come every session; 1.5 does not. Shown as written.
    step(rows().slice(0, 3).map((tr) => [freq(tr).value, every(tr)]));
    type(freq(rows()[2]), "2");                      // f / N = 1
    step(every(rows()[2]));
    type(freq(rows()[2]), "1.9");
    step(every(rows()[2]));
    type(freq(rows()[2]), "");                       // blank: every session already
    step([every(rows()[2]), freq(rows()[2]).placeholder]);
    // Tonight's factor 1/3: 2 is no longer every session, 6 is.
    btn("Workout now").click();
    advanced(true);
    btn("× 1/3").click();
    advanced(false);
    btn("Stretch sets").click();
    type(freq(rows()[2]), "2");
    step(every(rows()[2]));
    type(freq(rows()[2]), "6");
    step(every(rows()[2]));
    step(rows()[0].querySelector(".every").title);
    // Another set is not tonight's: the scale does not count there.
    setItem("Legs and hips").click();
    step(every(rows()[0]));
    qa("th button.qhelp")[0].click();
    step(!!q("#frequency-help"));
    // The set's total follows tonight's scale on tonight's set.
    const total = () => q(".foot .total").textContent;
    setItem("Everyday").click();
    type(vals(rows()[2])[0], "10:00");              // a long stretch, f / N = 1,
    type(freq(rows()[2]), "2");                      // so the scale shows in minutes
    const third = total();
    btn("Workout now").click();
    const onWorkout = q(".pick .summary:last-child") ? qa(".pick .summary")[1].textContent : "";
    advanced(true);
    btn("× 1").click();
    advanced(false);
    btn("Stretch sets").click();
    step([third, total(), onWorkout.includes(third.replace(" per session", "").replace("About ", ""))]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=Settings(session_log_path=log),
    )
    assert steps[0] is False
    assert steps[1].startswith("Frequency is times per week")
    assert "Never more than this in 7 days" in steps[1]
    assert (
        "If you train more often than f a week, the chance per session is f / N"
        in steps[1]
    )
    assert "you train about 2 times a week" in steps[1]
    assert "Blank: no limit, chance 1 (× tonight's scale)." in steps[1]
    assert steps[2] == [["6", True], ["3", True], ["1.5", False]]
    assert steps[3:5] == [True, False]
    assert steps[5] == [False, "every"]
    assert steps[6:8] == [False, True]
    assert steps[8] == (
        "6 a week with about 2 sessions a week and the scale 1/3: chance 1 "
        "each session, still at most 6 times in 7 days, and only when it fits "
        "in the rests. The number is kept as written."
    )
    # 1.5 in Legs and hips with N = 2 and no factor: not every session.
    assert steps[9] is False
    assert steps[10] is False
    # Under 1/3 the set's total is smaller than under 1, and it is the same
    # time Workout now shows for tonight.
    third, whole, same = steps[11]
    assert third != whole
    assert same is True
    # Nothing was saved: the page only shows.
    assert workout_file.read_bytes() == before


class _Starts(edit.EditServer):
    """An editor whose session start is a stand-in: it records the file as a
    session would read it, and runs nothing. A session would read this very
    file (WORKOUTS_PATH)."""

    starts: list[bytes] = []

    class _Done:
        def poll(self):
            return 0

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            starter=self._start,
            session_settings=lambda: Settings(workouts_path=self.path),
            **kwargs,
        )

    def _start(self, command):
        assert command == edit.SESSION_COMMAND
        type(self).starts.append(self.path.read_bytes())
        return self._Done()


class _NoSession:
    """A session view's port with nothing on it: no session runs."""

    def __init__(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        self.port = probe.getsockname()[1]
        probe.close()
        assert self.port not in OWN_PORTS


START = r"""
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    q("#start").click();
    await until(() => !q("#notice").hidden && !/Saving/.test(q("#status").textContent) && !q("#start").textContent.includes("Starting"), "the start's answer");
    step(q("#notice-text").textContent);
"""


def test_start_saves_first_then_starts(workout_file, monkeypatch, tmp_path):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        r"""
    choose(qa(".card.pick select")[0], "Core");
    """
        + START,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0].startswith("Started.")
    saved = workout_file.read_bytes()
    assert store.loads(saved.decode("utf-8"))["tonight"]["exercise_set"] == "Core"
    # One start, and it read the file as saved by that click.
    assert _Starts.starts == [saved]
    assert len(_backups(workout_file)) == 1


@pytest.mark.parametrize(
    "tab", ["Exercise sets", "Stretch sets", "Exercises", "Stretches"]
)
def test_start_on_an_edit_tab_shows_workout_now_and_starts_nothing(
    workout_file, monkeypatch, tmp_path, tab
):
    monkeypatch.setattr(_Starts, "starts", [])
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    const active = () => q(".bar nav button.active").textContent;
    const posts = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (options && options.method && options.method !== "GET") posts.push(String(url));
      return realFetch(url, options);
    };
    step([active(), !!q("#to-start")]);
    btn("%s").click();
    step([active(), !!q("#start")]);
    // One edit, not saved: the time on the first row.
    const time = () => vals(rows()[0])[0];
    type(time(), "1:23");
    q("#to-start").click();
    step([active(), !!q("#to-start"), posts.length]);
    step([q("#status").textContent, document.activeElement.id]);
    btn("%s").click();
    step([time().value, q("#status").textContent]);
    q("#to-start").click();
    step(posts.length);
    """
        % (tab, tab)
        + START
        + r"""
    step(posts);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    # Workout now has its own Start and not the one that leads there.
    assert steps[0] == ["Workout now", False]
    assert steps[1] == [tab, False]
    # The click led to Workout now, and sent nothing.
    assert steps[2] == ["Workout now", False, 0]
    # The edit is still unsaved, and the Start that starts has the focus.
    assert steps[3] == ["● unsaved changes", "start"]
    # Back on the tab the edit is as it was typed, and still nothing was sent.
    assert steps[4] == ["1:23", "● unsaved changes"]
    assert steps[5] == 0
    # The click on Workout now starts, as before: it saves the edit, then one
    # start, which reads the file as saved.
    assert steps[6].startswith("Started.")
    assert steps[7] == ["/api/doc", "/api/start"]
    saved = workout_file.read_bytes()
    assert saved != before and b'"1:23"' in saved
    assert _Starts.starts == [saved]
    assert len(_backups(workout_file)) == 1


def test_start_with_nothing_changed_starts_and_writes_nothing(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file, START, _NoSession(), monkeypatch, tmp_path, cls=_Starts
    )
    assert steps[0].startswith("Started.")
    assert _Starts.starts == [before]
    assert workout_file.read_bytes() == before
    assert _backups(workout_file) == []


def test_start_with_errors_saves_nothing_and_starts_nothing(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(rows()[2].querySelector("input.name"), "a 80% // b 50%");
    btn("Workout now").click();
    """
        + START,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0].startswith("Not saved.")
    assert "exercise set 'Legs', row 3" in steps[0]
    assert _Starts.starts == []
    assert workout_file.read_bytes() == before


class _ReadsAnother(edit.EditServer):
    """An editor whose session would read another file, so a start is
    refused before anything runs."""

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            starter=self._start,
            session_settings=lambda: Settings(
                workouts_path=self.path.with_name("other.json")
            ),
            **kwargs,
        )

    def _start(self, command):
        raise AssertionError("no session may start")


def test_a_refused_start_says_not_started_once(workout_file, monkeypatch, tmp_path):
    steps = run_page(
        workout_file, START, _NoSession(), monkeypatch, tmp_path, cls=_ReadsAnother
    )
    other = workout_file.with_name("other.json")
    assert steps[0] == (
        f"Not started. A session reads {other}, not {workout_file}; set "
        f"WORKOUTS_PATH to this file to start it from here"
    )


def test_a_frequency_shows_as_written_and_is_saved_as_typed(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    step(rows().slice(0, 3).map((tr) => vals(tr)[1].value));
    step(qa(".cap").length);
    type(vals(rows()[2])[1], "2,5");
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    # 6 and 3 times a week are shown as written: above N, every session
    # until the cap. No mark says a value "acts as" another.
    assert steps[0] == ["6", "3", "1.5"]
    assert steps[1] == 0
    assert steps[2].startswith("Saved")
    doc = store.loads(workout_file.read_text("utf-8"))
    rows = _named(doc["stretch_sets"], "Everyday")["rows"]
    assert rows[2]["frequency"] == 2.5


def test_a_long_frequency_survives_a_load_and_a_save_unchanged(
    workout_file, session_view, monkeypatch, tmp_path
):
    # An import writes f = p x N exactly: 0.0448875 x 3.25 = 0.145884375.
    doc = _example()
    common = _named(doc["stretch_sets"], "Everyday")
    common["rows"][3]["frequency"] = 0.145884375
    _write(workout_file, doc)
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    const f = vals(rows()[3])[1];
    step([f.value, f.title]);
    type(vals(rows()[2])[1], "2");
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    # Shown short, exact in the tooltip, and written back exactly.
    assert steps[0] == ["0.146", "Exactly 0.145884375"]
    assert steps[1].startswith("Saved")
    saved = store.loads(workout_file.read_text("utf-8"))
    rows = _named(saved["stretch_sets"], "Everyday")["rows"]
    assert rows[3]["frequency"] == 0.145884375
    assert '"frequency": 0.145884375' in workout_file.read_text("utf-8")


def test_a_negative_frequency_says_it_cannot_be_negative(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    // A row with nothing to say yet: its name is in the pool, it has a time.
    const i = rows().findIndex((tr) => !tr.querySelector("td.note").textContent);
    const note = () => rows()[i].querySelector("td.note").textContent;
    type(vals(rows()[i])[1], "-1");
    step([note(), vals(rows()[i])[1].classList.contains("bad")]);
    type(vals(rows()[i])[1], "often");
    step(note());
    type(vals(rows()[i])[1], "0");
    step(note());
    type(vals(rows()[i])[1], "9".repeat(309));
    step([note(), vals(rows()[i])[1].classList.contains("bad"), JSON.stringify(stretchSets()[si].rows[i].frequency)]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["cannot be negative", True]
    assert steps[1] == "write times a week"
    assert steps[2] == ""  # 0 is never, and fine
    # 309 digits read as Infinity, which JSON would write as null: the text
    # is kept, so a save is refused as no number rather than saved as null.
    assert steps[3] == ["too large", True, '"' + "9" * 309 + '"']
    assert workout_file.read_bytes() == before


def test_start_is_off_while_a_session_runs(
    workout_file, session_view, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        r"""
    await until(() => !q("#session-note").hidden, "the session note");
    step([q("#start").disabled, q("#start").textContent, q("#start-note").textContent]);
    q("#start").click();
    await sleep(200);
    step(q("#notice").hidden);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    disabled, label, note = steps[0]
    assert disabled is True
    assert label == "A session is running"
    assert note.startswith("A session is running.")
    assert steps[1] is True  # a click on it did nothing
    assert _Starts.starts == []


def test_the_example_file_is_read_as_it_is(workout_file):
    # The tests above count on these; a new example file must keep them true.
    doc = _example()
    names = [b["name"] for b in doc["exercise_sets"]]
    assert names[:3] == ["Core", "Legs", "Full body, 30 min"]
    assert [b["name"] for b in doc["stretch_sets"]][:2] == [
        "Everyday",
        "Legs and hips",
    ]
    assert doc["tonight"] == {
        "exercise_set": "Full body, 30 min",
        "stretch_set": "Everyday",
    }
    assert store.loads(workout_file.read_text("utf-8")) == doc


# A stand-in for a browser that hangs: it starts a helper that writes a tick
# to a file every 50 ms (and gives up by itself after 30 s), then sleeps.
_HANGING_BROWSER = r"""
import subprocess, sys
helper = (
    "import sys, time\n"
    "for _ in range(600):\n"
    "    with open(sys.argv[1], 'a') as f: f.write('.')\n"
    "    time.sleep(0.05)\n"
)
subprocess.Popen(
    [sys.executable, "-c", helper, sys.argv[1]],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
import time
time.sleep(60)
"""


def test_a_browser_that_hangs_is_stopped_with_all_it_started(tmp_path):
    ticks = tmp_path / "ticks"
    script = tmp_path / "hanging_browser.py"
    script.write_text(_HANGING_BROWSER, encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match="did not finish within 3 s"):
        _run_to_end([sys.executable, str(script), str(ticks)], timeout=3)
    assert ticks.exists(), "the helper never started"
    time.sleep(0.3)
    stopped_at = ticks.stat().st_size
    time.sleep(0.6)
    assert ticks.stat().st_size == stopped_at, "the helper is still running"


def test_exercises_show_both_waits_and_what_a_blank_gets(
    workout_file, session_view, monkeypatch, tmp_path
):
    # Both waits are shown in normal mode, and a blank shows this machine's
    # value, sent by the server, not the program's own 1:00 and 5:00.
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    advanced(false);
    btn("Exercises").click();
    const heads = qa("table.rows thead th");
    step(heads.map((t) => t.textContent).filter(Boolean).join(" | "));
    const tip = (label) => heads.find((t) => t.textContent === label).title;
    step(tip("Wait before stretches").includes("Blank: 0:45"));
    step(tip("Total duration").includes("Blank: 4:00"));
    const row = (name) => rows().find((tr) => { const n = tr.querySelector("input.name"); return n && n.value === name; });
    const plain = row("Plank, 30 seconds");
    step(vals(plain).map((v) => v.value + "/" + v.placeholder).join(" "));
    const pushUps = row("Slow push-ups, 3 sets of 8");
    step(vals(pushUps).map((v) => v.value + "/" + v.placeholder + "/" + v.classList.contains("override")).join(" "));
    // An exercise set row shows the pool's wait before stretches in its tip.
    btn("Exercise sets").click();
    setItem("Full body, 30 min").click();
    const setRow = (name) => rows().find((tr) => tr.querySelector("input.name").value === name);
    step(vals(setRow("Slow push-ups, 3 sets of 8"))[0].title.split("\n").pop());
    step(vals(setRow("Squats, 15 reps"))[0].title.split("\n").pop());
    // Shaking out waits 0:30 before the next exercise: a session caps 0:45 there.
    step(vals(setRow("Shake out your arms and legs"))[0].title.split("\n").pop());
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=Settings(
            session_log_path=tmp_path / "log.sqlite3",
            fallback_interval=dt.timedelta(minutes=4),
            default_exercise_time=dt.timedelta(seconds=45),
        ),
    )
    assert steps == [
        "Exercise | Total duration | Wait before stretches | Used",
        True,
        True,
        "2:00/4:00 /0:45",
        "4:00/4:00/false 2:00/0:45/true",
        "Wait before stretches: 2:00 (the exercise pool)",
        "Wait before stretches: 0:45 (the default)",
        "Wait before stretches: 0:30 (capped at the exercise's total duration; "
        "the default is 0:45)",
    ]
    assert workout_file.read_bytes() == before


def test_the_wait_before_stretches_shows_the_cap_a_session_uses(
    session_view, monkeypatch, tmp_path
):
    # A session caps the wait before stretches at the interval (resolve.py),
    # so the page shows the capped value, and says why.
    doc = _example()
    push_ups = "Slow push-ups, 3 sets of 8"  # pool: 4:00, stretches after 2:00
    full = _named(doc["exercise_sets"], "Full body, 30 min")
    row = next(r for r in full["rows"] if r["name"] == push_ups)
    row["time"] = "1:00"
    path = tmp_path / "workouts.json"
    _write(path, doc)
    before = path.read_bytes()
    steps = run_page(
        path,
        r"""
    btn("Exercise sets").click();
    setItem("Full body, 30 min").click();
    const setRow = (name) => rows().find((tr) => tr.querySelector("input.name").value === name);
    step(vals(setRow("Slow push-ups, 3 sets of 8"))[0].title.split("\n").pop());
    btn("Exercises").click();
    const row = (name) => rows().find((tr) => { const n = tr.querySelector("input.name"); return n && n.value === name; });
    const note = (tr) => tr.querySelector("td.note").textContent;
    const plank = row("Plank, 30 seconds");           // 2:00, no wait of its own
    step(note(plank));
    type(vals(plank)[1], "2:30");
    step(note(plank));
    type(vals(plank)[1], "2:00");
    step(note(plank));
    type(vals(plank)[1], "");
    // A blank wait under a short interval is the default, capped as meant.
    step(note(row("Shake out your arms and legs")));  // 0:30, blank: 1:00
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [
        "Wait before stretches: 1:00 (capped at this row's time; "
        "the exercise pool says 2:00)",
        "",
        "longer than the exercise's total duration: no stretches after it",
        "",
        "",
    ]
    assert path.read_bytes() == before


# --- Settings: five values in settings.json, behind the gear ----------------------


def _settings_file(workouts: Path) -> Path:
    return workouts.with_name("settings.json")


def test_the_gear_opens_settings_and_save_writes_settings_json(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    own = _settings_file(workout_file)
    assert not own.exists()
    steps = run_page(
        workout_file,
        r"""
    const active = () => (q(".bar nav button.active") || {}).textContent || null;
    const field = (key) => q("#set-" + key);
    // The gear is no tab, and Settings is not among the tabs.
    step([qa(".bar nav button").map((b) => b.textContent).includes("Settings"), !!q("#gear")]);
    q("#gear").click();
    step([active(), q(".settings-page h2").textContent, q("#gear").classList.contains("on")]);
    // Blank fields, with the program's own values faint in them.
    step(["voice", "speech_rate", "fallback_interval", "default_exercise_time"].map((k) => field(k).value + "|" + field(k).placeholder));
    step(field("allow_stretches_after_last_exercise").checked);
    step(q("#status").textContent);
    type(field("fallback_interval"), "1:11");
    type(field("speech_rate"), "180");
    type(field("voice"), "Zira");
    field("allow_stretches_after_last_exercise").click();
    step(q("#status").textContent);
    // A bad value is marked at once, and the save says where.
    type(field("default_exercise_time"), "soon");
    step(field("default_exercise_time").classList.contains("bad"));
    await save();
    step(q("#notice-text").textContent.includes("settings, default_exercise_time"));
    type(field("default_exercise_time"), "0:45");
    step(field("default_exercise_time").classList.contains("bad"));
    await save();
    step(q("#status").textContent.startsWith("Saved"));
    // A blank time on the other tabs now shows the fallback set here.
    btn("Exercise sets").click();
    step(q(".legend").textContent.includes("1:11?"));
    // The gear again closes Settings.
    q("#gear").click(); q("#gear").click();
    step(active());
    // Saved once: nothing more to save (Workout now has no disk).
    step(!disk());
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [False, True]
    assert steps[1] == [None, "Settings", True]
    assert steps[2] == ["|the PC's own voice", "|250", "|5:00", "|1:00"]
    assert steps[3] is True
    assert steps[4] == ""
    assert steps[5] == "● unsaved changes"
    assert steps[6:] == [
        True,
        True,
        False,
        True,
        True,
        "Workout now",
        True,
        "",
    ]
    assert json.loads(own.read_bytes()) == {
        "fallback_interval": "1:11",
        "default_exercise_time": "0:45",
        "allow_stretches_after_last_exercise": False,
        "voice": "Zira",
        "speech_rate": 180,
    }
    # The workout file holds pools and sets only: it is not touched.
    assert workout_file.read_bytes() == before
    assert _backups(workout_file) == []
    # The first settings file had none before it to keep.
    assert _backups(own) == []
    assert not list(tmp_path.glob("*.tmp"))


def test_settings_emptied_again_are_written_as_none(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    own = _settings_file(workout_file)
    old = b'{"speech_rate": 180, "allow_stretches_after_last_exercise": false}'
    own.write_bytes(old)
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    const field = (key) => q("#set-" + key);
    step([field("speech_rate").value, field("allow_stretches_after_last_exercise").checked]);
    type(field("speech_rate"), "");
    field("allow_stretches_after_last_exercise").click();
    await save();
    step(q("#status").textContent.startsWith("Saved"));
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [["180", False], True]
    assert own.read_text(encoding="utf-8") == "{}\n"
    # The old one is kept as a backup.
    assert [b.read_bytes() for b in _backups(own)] == [old]
    assert workout_file.read_bytes() == before


def test_a_visit_to_settings_writes_no_file(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    step(disk().disabled);
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [True, ""]
    assert workout_file.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == [
        "workouts.json"
    ]


def test_a_settings_file_that_cannot_be_read_is_shown_and_left_alone(
    workout_file, session_view, monkeypatch, tmp_path
):
    own = _settings_file(workout_file)
    bad = b'{"speech_rate": "fast", "voice": "Zira"}'
    own.write_bytes(bad)
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    step(q("#settings-error").textContent);
    step(qa("table.settings input, table.settings select").every((f) => f.disabled));
    // Nothing of the file is shown as if it held.
    step([q("#set-voice").value, q("#set-speech_rate").value]);
    step(disk().disabled);
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert "The settings cannot be changed here." in steps[0]
    assert f"{own}, speech_rate: expected a whole number" in steps[0]
    assert steps[1:] == [True, ["", ""], True, ""]
    assert own.read_bytes() == bad
    assert _backups(own) == []


def test_a_settings_file_that_changed_is_not_saved_over(
    workout_file, session_view, monkeypatch, tmp_path
):
    own = _settings_file(workout_file)
    theirs = b'{"speech_rate": 200}'
    own.write_bytes(theirs)
    steps = run_page(
        workout_file,
        r"""
    // As if another program wrote the file after this page read it: the
    // save names a version the file does not have.
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (String(url) === "/api/settings") options = { ...options, body: JSON.stringify({ ...JSON.parse(options.body), version: "0".repeat(64) }) };
      return realFetch(url, options);
    };
    q("#gear").click();
    type(q("#set-speech_rate"), "300");
    await save();
    step(q("#notice-text").textContent);
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0].startswith(
        "Not saved: settings.json changed after this page read it."
    )
    assert steps[1] == "● unsaved changes"
    assert own.read_bytes() == theirs
    assert _backups(own) == []


def test_a_value_the_settings_file_sets_is_shown_locked(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    const field = (key) => q("#set-" + key);
    const row = (key) => field(key).closest("tr");
    step([field("fallback_interval").value, field("fallback_interval").disabled, row("fallback_interval").querySelector(".locked").textContent]);
    step([field("voice").value, field("voice").disabled]);
    // The others are open, and show this PC's values faint.
    step([field("speech_rate").disabled, field("speech_rate").placeholder, !!row("speech_rate").querySelector(".locked")]);
    btn("Exercise sets").click();
    step(q(".legend").textContent.includes("4:00?"));
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=Settings(
            session_log_path=tmp_path / "log.sqlite3",
            fallback_interval=dt.timedelta(minutes=4),
            voice="Zira",
            env_keys=frozenset({"FALLBACK_INTERVAL_SECONDS", "VOICE"}),
        ),
    )
    assert steps == [
        [
            "4:00",
            True,
            "Set on this PC in the settings file (FALLBACK_INTERVAL_SECONDS), "
            "which wins. Change it there.",
        ],
        ["Zira", True],
        [False, "250", False],
        True,
    ]
    assert workout_file.read_bytes() == before


def test_download_hands_the_browser_the_file_as_last_saved(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    // The browser's own download is caught here, so the test writes no file:
    // what the page hands over is read back instead.
    const handed = [];
    HTMLAnchorElement.prototype.click = function () { handed.push([this.download, this.href]); };
    const sent = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (String(url) === "/api/download") sent.push([String(url), (options.method || "GET"), !!options.headers["X-Edit-Token"]]);
      return realFetch(url, options);
    };
    q("#gear").click();
    // An unsaved setting: the download is the workout file, which has none.
    type(q("#set-speech_rate"), "180");
    btn("⭳ Download workout file").click();
    await until(() => handed.length === 1, "the download");
    step(sent);
    step([handed[0][0], handed[0][1].startsWith("blob:")]);
    step(await (await realFetch(handed[0][1])).text());
    step(q("#notice-text").textContent);
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [["/api/download", "GET", True]]
    assert steps[1] == ["workouts.json", True]
    assert steps[2].encode("utf-8") == before
    assert "settings" not in json.loads(steps[2])
    assert steps[3] == (
        "Downloaded workouts.json. It is in the folder your browser downloads to."
    )
    assert steps[4] == "● unsaved changes"
    assert workout_file.read_bytes() == before
    assert _backups(workout_file) == []


class _Voices(edit.EditServer):
    """The editor with a list of voices of its own: Windows is never asked."""

    NAMES = [
        "Microsoft David Desktop - English (United States)",
        "Microsoft Zira Desktop - English (United States)",
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, voice_names=lambda: list(self.NAMES), **kwargs)


def test_the_voice_is_picked_from_the_pcs_voices(
    workout_file, session_view, monkeypatch, tmp_path
):
    own = _settings_file(workout_file)
    # Written the short way a session also understands.
    short = b'{"voice": "microsoft zira desktop"}'
    own.write_bytes(short)
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    await until(() => q("#set-voice").tagName === "SELECT", "the list of voices");
    const voice = () => q("#set-voice");
    step([...voice().options].map((o) => o.textContent));
    // The written name means Zira, so Zira is shown as picked; nothing changed.
    step([voice().value, q("#status").textContent]);
    choose(voice(), "Microsoft David Desktop - English (United States)");
    step([voice().value, q("#status").textContent]);
    await save();
    choose(voice(), "");
    await save();
    step(q("#status").textContent.startsWith("Saved"));
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_Voices,
    )
    assert steps[0] == ["The PC's own voice", *_Voices.NAMES]
    assert steps[1] == [_Voices.NAMES[1], ""]
    assert steps[2] == [_Voices.NAMES[0], "● unsaved changes"]
    assert steps[3] is True
    # Two saves: the full name of the one picked, then no voice at all. Each
    # kept the file before it as a backup.
    kept = [b.read_bytes() for b in _backups(own)]
    assert len(kept) == 2 and short in kept
    assert {"voice": _Voices.NAMES[0]} in [json.loads(b) for b in kept]
    assert own.read_text(encoding="utf-8") == "{}\n"


class _Hears(_Voices):
    """Its voice check only records: nothing is ever spoken."""

    played = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, voice_player=self._play, **kwargs)

    def _play(self, settings):
        self.played.append((settings.voice, settings.speech_rate))
        if settings.voice in self.NAMES:
            return settings.voice, True
        return self.NAMES[-1], settings.voice is None

    def session_running(self):
        # The page's session view says one runs; here the PC is quiet.
        return False


def test_hear_it_plays_the_voice_on_the_page_before_it_is_saved(
    workout_file, session_view, monkeypatch, tmp_path
):
    own = _settings_file(workout_file)
    own.write_bytes(b'{"voice": "Some Other Voice"}')
    monkeypatch.setattr(_Hears, "played", [])
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    await until(() => q("#set-voice").tagName === "SELECT", "the list of voices");
    const hear = () => q("#hear-voice"), note = () => q("#hear-note").textContent;
    const press = async () => {
      hear().focus(); hear().click();
      step([hear().textContent, hear().getAttribute("aria-disabled"), hear().disabled]);
      hear().click();  // a second press while it speaks does nothing
      await until(() => hear().textContent === "Hear it", "the voice to end");
      step([note(), document.activeElement === hear()]);
    };
    await press();
    q("#set-voice").focus();
    choose(q("#set-voice"), "Microsoft David Desktop - English (United States)");
    // The page was drawn again: the list keeps the keyboard, the note is gone,
    // and the button is what comes after the list.
    step([document.activeElement === q("#set-voice"), note(),
      q("#set-voice").compareDocumentPosition(hear()) === Node.DOCUMENT_POSITION_FOLLOWING]);
    type(q("#set-speech_rate"), "180");
    await press();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_Hears,
    )
    speaking = ["Speaking…", "true", False]
    assert steps == [
        speaking,
        [
            "The voice 'Some Other Voice' was not found on this PC. "
            f"{_Voices.NAMES[1]} spoke instead.",
            True,
        ],
        [True, "", True],
        speaking,
        [
            f"That was {_Voices.NAMES[0]}. Heard nothing? Check the volume of the PC.",
            True,
        ],
        "● unsaved changes",
    ]
    assert _Hears.played == [("Some Other Voice", 250), (_Voices.NAMES[0], 180)]
    assert own.read_bytes() == b'{"voice": "Some Other Voice"}'


class _OneVoice(_Hears):
    """A PC with one voice, as a new one may have."""

    NAMES = ["Microsoft Zira Desktop - English (United States)"]


def test_a_pc_with_one_voice_has_a_list_and_can_hear_it(
    workout_file, session_view, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Hears, "played", [])
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    await until(() => q("#set-voice").tagName === "SELECT", "the list of voices");
    step([...q("#set-voice").options].map((o) => o.textContent));
    q("#hear-voice").click();
    await until(() => q("#hear-voice").textContent === "Hear it", "the voice to end");
    step([q("#hear-note").textContent, q("#hear-note").classList.contains("bad")]);
    // The button stands on the line of the list, not below it.
    const list = q("#set-voice").getBoundingClientRect(), b = q("#hear-voice").getBoundingClientRect();
    step(b.left >= list.right && b.top < list.bottom && b.bottom > list.top);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OneVoice,
    )
    name = _OneVoice.NAMES[0]
    assert steps == [
        ["The PC's own voice", name],
        [f"That was {name}. Heard nothing? Check the volume of the PC.", False],
        True,
    ]
    assert _Hears.played == [(None, 250)]


def test_hear_it_says_why_nothing_was_played(
    workout_file, session_view, monkeypatch, tmp_path
):
    # The session view says a session runs, so the editor refuses.
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    await until(() => q("#hear-voice"), "the button");
    q("#hear-voice").click();
    await until(() => q("#hear-voice").textContent === "Hear it", "the answer");
    step([q("#hear-note").textContent, q("#hear-note").classList.contains("bad")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_Voices,
    )
    assert steps == [["A session is running. Try the voice when it is done.", True]]


def test_a_saved_voice_that_is_not_on_this_pc_still_shows(
    workout_file, session_view, monkeypatch, tmp_path
):
    own = _settings_file(workout_file)
    own.write_bytes(b'{"voice": "Some Other Voice"}')
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    await until(() => q("#set-voice").tagName === "SELECT", "the list of voices");
    const voice = q("#set-voice");
    step([voice.selectedOptions[0].textContent, voice.options.length]);
    step(disk().disabled);
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_Voices,
    )
    assert steps == [["Some Other Voice (not on this PC)", 4], True, ""]
    # It is kept as written until another is picked.
    assert own.read_bytes() == b'{"voice": "Some Other Voice"}'
    assert _backups(own) == []


def test_without_a_list_of_voices_the_voice_is_typed(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const asked = [];
    const realFetch = window.fetch;
    window.fetch = async (url, options) => {
      const res = await realFetch(url, options);
      if (String(url) === "/api/voices") asked.push(await res.clone().json());
      return res;
    };
    q("#gear").click();
    await until(() => asked.length === 1, "the answer about voices");
    await sleep(50);
    step([asked[0], q("#set-voice").tagName, q("#set-voice").placeholder]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [[{"voices": None}, "INPUT", "the PC's own voice"]]


def test_a_part_for_this_workout_file_plugs_into_settings(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    // The stretch unit is the first part.
    step([q("#file-settings").hidden, !!q("#stretch-unit")]);
    FILE_SETTINGS_PARTS.push((box) => box.append(h("p", { id: "my-part" }, "tonight: " + doc.tonight.exercise_set)));
    await reloadDoc();
    step([q("#file-settings").hidden, q("#file-settings h3").textContent, q("#my-part").textContent.startsWith("tonight: ")]);
    // Still on Settings after the reload, with nothing unsaved.
    step([!!q(".settings-page"), q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [
        [False, True],
        [False, "This workout file", True],
        [True, ""],
    ]
    assert workout_file.read_bytes() == before


def test_saving_only_settings_leaves_a_workout_file_a_session_wrote(
    workout_file, session_view, monkeypatch, tmp_path
):
    # A session ended and wrote its next-time changes after the page read
    # the file; then only the speech rate is changed here and saved.
    steps = run_page(
        workout_file,
        r"""
    const puts = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (options && options.method === "PUT") puts.push(String(url));
      return realFetch(url, options);
    };
    q("#gear").click();
    type(q("#set-speech_rate"), "180");
    await save();
    step([...puts]);
    step([q("#status").textContent.startsWith("Saved"), q("#notice-text").textContent.startsWith("Saved: Settings."), !!btn("Save mine over it")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
    )
    assert steps[0] == ["/api/settings"]
    assert steps[1] == [True, True, False]
    theirs = _example()
    theirs["exercise_sets"][0]["name"] = _OutsideWrite.outside_name
    # The session's file stands, with no backup made of it.
    assert workout_file.read_text("utf-8") == store.dumps(theirs)
    assert _backups(workout_file) == []
    assert json.loads(_settings_file(workout_file).read_bytes()) == {"speech_rate": 180}


def test_a_refused_workout_save_says_the_settings_were_saved(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    rows()[0].querySelector("td.flag input").click();
    q("#gear").click();
    type(q("#set-speech_rate"), "180");
    await save();
    step(q("#notice-text").textContent);
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
    )
    assert "the workout file changed after this page read it" in steps[0]
    assert (
        "Your settings were saved (settings.json); the workout file was not."
        in steps[0]
    )
    assert steps[1] == "● unsaved changes"
    assert json.loads(_settings_file(workout_file).read_bytes()) == {"speech_rate": 180}
    assert _backups(workout_file) == []


# --- Saving per unit: each set, each pool, the order of each list of sets,
# Workout now and Settings has its own disk. Every disk saves the whole file.

UNIT_HELPERS = r"""
    const dotted = () => qa("aside li.unsaved").map((li) => li.childNodes[1].nodeValue);
    const others = () => (q(".picker .others, .sheet-bar .others") || {}).textContent || "";
    const orderDisk = () => q("aside .aside-head button.disk");
"""


def test_each_set_has_a_dot_and_a_disk_of_its_own(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    step([dotted(), disk().disabled, q("#status").textContent]);
    const time = () => vals(rows()[1])[0];
    type(time(), "0:50");
    // The dot is on Legs only, and its disk is orange.
    step([dotted(), disk().disabled, disk().classList.contains("unsaved"), q("#status").textContent]);
    setItem("Core").click();
    step([disk().disabled, others()]);
    // Back as it was saved: nothing is unsaved any more.
    setItem("Legs").click();
    type(time(), "");
    step([dotted(), disk().disabled, q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [[], True, ""]
    assert steps[1] == [["Legs"], False, True, "● unsaved changes"]
    assert steps[2] == [True, "unsaved elsewhere: Legs"]
    assert steps[3] == [[], True, ""]
    assert workout_file.read_bytes() == before


def test_a_disk_saves_the_whole_file_and_says_what_else_it_saved(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    btn("Exercises").click();
    type(vals(rows()[1])[0], "2:10");
    btn("Exercise sets").click();
    setItem("Legs").click();
    rows()[0].querySelector("td.flag input").click();
    step([others(), disk().title]);
    await save();
    step([q("#notice-text").textContent, q("#status").textContent.startsWith("Saved"), dotted(), others()]);
    btn("Exercises").click();
    step(disk().disabled);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [
        "also saves: Exercises",
        "Save Legs (also saves: Exercises) (Ctrl+S)",
    ]
    assert steps[1][0].startswith("Saved: Legs, and also Exercises.")
    assert steps[1][1:] == [True, [], ""]
    assert steps[2] is True
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["pools"]["exercises"][1]["time"] == "2:10"
    assert _named(doc["exercise_sets"], "Legs")["rows"][0].get(
        "no_stretch_after"
    ) != _named(_example()["exercise_sets"], "Legs")["rows"][0].get("no_stretch_after")
    assert len(_backups(workout_file)) == 1


def test_the_order_of_the_sets_new_sets_and_deleted_sets_are_units(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    btn("Exercise sets").click();
    step(orderDisk().disabled);
    menu(setItem("Full body, 30 min"), "Move to top");
    // The set itself is unchanged: the disk of the list's order has it.
    step([orderDisk().disabled, dotted(), disk().disabled, others()]);
    setItem("Core").click();
    menu(setItem("Core"), "Delete");
    q("aside .aside-actions button").click();
    type(rows()[0].querySelector("input.name"), "Squats, 15 reps");
    step([dotted(), q("h2.page").textContent, others()]);
    // Ctrl+S saves the open set, and the rest goes with it.
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
    await until(() => q("#status").textContent !== "Saving…", "the save's answer");
    step([q("#notice-text").textContent, dotted(), orderDisk().disabled]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] is True
    assert steps[1] == [
        False,
        [],
        True,
        "unsaved elsewhere: the order of the exercise sets",
    ]
    assert steps[2] == [
        ["New exercise set"],
        "New exercise set",
        "also saves: Core (deleted) restore, the order of the exercise sets",
    ]
    assert steps[3][0].startswith(
        "Saved: New exercise set, and also Core (deleted), the order of the exercise sets."
    )
    assert steps[3][1:] == [[], True]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert [s["name"] for s in doc["exercise_sets"]] == [
        "Full body, 30 min",
        "Legs",
        "Full body, 1 hour",
        "New exercise set",
    ]


def test_start_asks_before_it_saves_unsaved_units(workout_file, monkeypatch, tmp_path):
    monkeypatch.setattr(_Starts, "starts", [])
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    const asked = [];
    window.confirm = (text) => { asked.push(text); return false; };
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    btn("Workout now").click();
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    q("#start").click();
    await until(() => asked.length, "the question");
    step([asked, q("#notice-text").textContent, q("#status").textContent]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0][0] == ["Save first, then start?\n\nUnsaved: Legs."]
    assert steps[0][1] == "Not started. Nothing was saved. Unsaved: Legs."
    assert steps[0][2] == "● unsaved changes"
    assert _Starts.starts == []
    assert workout_file.read_bytes() == before


class _OutsideWriteStarts(_OutsideWrite, _Starts):
    """Another program saves the file right after the page read it, and the
    session start is a stand-in."""


def test_a_session_file_shows_chance_and_saves_probability(
    workout_file, session_view, monkeypatch, tmp_path
):
    from homegym.stretch_unit import switch_unit

    doc, _ = switch_unit(_example(), "session", 3)
    _write(workout_file, doc)
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    const head = q("#number-head");
    step([head.firstChild.textContent, head.title, head.querySelector("button").title]);
    step(rows().slice(0, 3).map((tr) => vals(tr)[1].value));
    step(rows()[0].querySelector(".every").hidden);
    type(vals(rows()[2])[1], "0.4");
    await save();
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0][0] == "Chance"
    assert steps[0][1].startswith("The chance this stretch comes in a session")
    assert steps[0][2].startswith("Chance is per session")
    assert steps[1] == ["2", "1", "0.5"]
    assert steps[2] is False  # a chance of 2: every session
    assert steps[3].startswith("Saved")
    saved = store.loads(workout_file.read_text("utf-8"))
    assert saved["stretch_unit"] == "session"
    row = _named(saved["stretch_sets"], "Everyday")["rows"][2]
    assert row["probability"] == 0.4 and "frequency" not in row


def test_a_week_file_shows_frequency(workout_file, session_view, monkeypatch, tmp_path):
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    step(q("#number-head").firstChild.textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["Frequency"]


def test_a_session_file_estimates_by_chance_and_assumes_no_n(
    workout_file, session_view, monkeypatch, tmp_path
):
    from homegym.stretch_unit import switch_unit

    doc, _ = switch_unit(_example(), "session", 3)
    common = _named(doc["stretch_sets"], "Everyday")
    common["rows"] = [
        {"name": "Hip flexor stretch, left side", "time": "10:00", "probability": 0.5}
    ]
    _write(workout_file, doc)
    steps = run_page(
        workout_file,
        r"""
    q("#stats").click();
    await until(() => !q("#stats-body").textContent.startsWith("Reading"), "the stats");
    step(q("#per-week").textContent);
    btn("Stretch sets").click();
    setItem("Everyday").click();
    const total = () => q(".foot .total").textContent;
    step(total());
    type(vals(rows()[0])[1], "0.2");
    step(total());
    type(vals(rows()[0])[1], "3");
    step(total());
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    # No log here, and per session N is not used: nothing «assumed».
    assert steps[0] == "There is no training log yet."
    # 10 min × chance: 0.5, 0.2, and 3 stops at every session.
    assert steps[1:] == [
        "About 5 min of stretching per session",
        "About 2 min of stretching per session",
        "About 10 min of stretching per session",
    ]


def test_a_week_file_with_no_log_says_n_is_assumed(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    q("#stats").click();
    await until(() => !q("#stats-body").textContent.startsWith("Reading"), "the stats");
    step(q("#per-week").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["There is no training log yet, so 1 session a week is assumed."]


# --- The stretch unit, behind the gear ------------------------------------------


def _settings_log(workout_file):
    return Settings(session_log_path=workout_file.parent / "no-log.sqlite3")


def test_the_gear_switches_the_unit_asking_for_n_and_back(
    workout_file, session_view, monkeypatch, tmp_path
):
    # No log here: the page asks for N, and the switch uses it.
    before = store.loads(workout_file.read_text("utf-8"))
    steps = run_page(
        workout_file,
        r"""
    q("#gear").click();
    step([q("#unit-week").checked, q("#unit-session").checked]);
    answers.push("3.25");
    q("#unit-session").click();
    await until(() => q("#unit-report"), "the report");
    step([q("#notice").className, q("#notice-text b").textContent, qa("#unit-report li").map((li) => li.textContent)[0]]);
    step([!!q(".settings-page"), q("#unit-session").checked, q("#status").textContent]);
    step([q("#unit-week").disabled, q("#unit-session").disabled]);
    btn("Stretch sets").click();
    step(q("#number-head").firstChild.textContent);
    q("#gear").click();
    answers.push("3.25");
    hideNotice();
    q("#unit-week").click();
    await until(() => q("#notice") && !q("#notice").hidden && q("#unit-report"), "the report back");
    step(q("#notice-text b").textContent);
    step([q("#unit-week").disabled, q("#unit-session").disabled]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    assert steps[0] == [True, False]
    assert steps[1] == [
        "ok",
        "The stretch numbers are now a chance each session. ",
        "N = 3.25 sessions a week, as you gave it.",
    ]
    assert steps[2] == [True, True, ""]
    assert steps[3] == [False, False]
    assert steps[4] == "Chance"
    assert steps[5] == "The stretch numbers are now times a week. "
    assert steps[6] == [False, False]
    after = store.loads(workout_file.read_text("utf-8"))
    assert "stretch_unit" not in after
    assert after["stretch_sets"] == [
        {
            **s,
            "rows": [
                r
                for r in (
                    {
                        k: v
                        for k, v in row.items()
                        if not (k == "frequency" and v == 3.25)
                    }
                    for row in s["rows"]
                )
            ],
        }
        for s in before["stretch_sets"]
    ]
    assert len(_backups(workout_file)) == 2


def test_the_gear_saves_first_and_a_cancelled_n_switches_nothing(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    type(vals(rows()[2])[1], "2");
    q("#gear").click();
    // Dirty: confirm (true here) saves first; then no N is given.
    q("#unit-session").click();
    await until(() => q("#status").textContent === "not switched", "the refusal");
    step([q("#unit-week").checked, q("#unit-session").checked, q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    assert steps == [[True, False, "not switched"]]
    saved = store.loads(workout_file.read_text("utf-8"))
    assert "stretch_unit" not in saved
    rows = _named(saved["stretch_sets"], "Everyday")["rows"]
    assert rows[2]["frequency"] == 2


@pytest.mark.parametrize("unit", ["week", "session"])
def test_no_session_in_28_days_is_said_as_such(
    workout_file, session_view, monkeypatch, tmp_path, unit
):
    from homegym.stretch_unit import switch_unit

    if unit == "session":
        _write(workout_file, switch_unit(_example(), "session", 3)[0])
    log = tmp_path / "session_log.sqlite3"
    now = dt.datetime.now()
    for days in (40, 50):
        writer = SessionLog(log)
        writer.start("Legs", now - dt.timedelta(days=days, hours=1))
        writer.record_exercise("squats", now - dt.timedelta(days=days))
        writer.finish(now - dt.timedelta(days=days))
    steps = run_page(
        workout_file,
        r"""
    q("#stats").click();
    await until(() => !q("#stats-body").textContent.startsWith("Reading"), "the stats");
    step(q("#per-week").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=Settings(session_log_path=log),
    )
    if unit == "week":
        assert steps == [
            "No sessions in the last 28 days, so 1 session a week is assumed."
        ]
    else:
        # Per session, N is not used: nothing «assumed».
        assert steps == ["No sessions in the last 28 days."]


@pytest.mark.parametrize("unit", ["week", "session"])
def test_a_second_log_is_said_on_workout_now_and_on_stats(
    workout_file, session_view, monkeypatch, tmp_path, unit
):
    from homegym import data_files
    from homegym.stretch_unit import switch_unit

    if unit == "session":
        _write(workout_file, switch_unit(_example(), "session", 3)[0])
    said = ["only this file's log is counted", None]
    monkeypatch.setattr(data_files, "two_logs_note", lambda *a: said.pop(0))
    steps = run_page(
        workout_file,
        r"""
    const line = () => q("#log-note") ? q("#log-note").textContent : null;
    step(line());
    q("#stats").click();
    await until(() => !q("#stats-body").textContent.startsWith("Reading"), "the stats");
    step(line());
    await load();
    await until(() => !q("#stats-body").textContent.startsWith("Reading"), "the stats");
    step(line());
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["Note: only this file's log is counted"] * 2 + [None]


def test_with_nothing_unsaved_a_changed_file_is_read_again_not_saved_over(
    workout_file, monkeypatch, tmp_path
):
    # A session ended and wrote the file after the page read it; the page
    # has no change of its own, so every disk is grey, and Start is pressed:
    # it saves first.
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        r"""
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    await save(q("#start"));
    step(q("#notice-text").textContent + " [" + q("#notice").className + "]");
    step([!!btn("Save mine over it"), !!btn("Reload the file (discards your changes here)")]);
    step(q("#status").textContent);
    btn("Exercise sets").click();
    step(!!setItem("Core (saved elsewhere)"));
    // The page now holds the file as it is: Start has nothing to write.
    btn("Workout now").click();
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    await save(q("#start"));
    await until(() => !q("#start").textContent.includes("Starting"), "the start's answer");
    step(q("#notice-text").textContent);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_OutsideWriteStarts,
    )
    assert steps[0].startswith(
        "The workout file had changed since this page read it, so the page has "
        "read it again."
    )
    assert "nothing was written" in steps[0]
    assert steps[0].endswith(" [info]")  # told as information, not as an error
    assert steps[1] == [False, False]
    assert steps[2] == ""
    assert steps[3] is True
    assert steps[4].startswith("Started.")
    assert len(_Starts.starts) == 1
    theirs = _example()
    theirs["exercise_sets"][0]["name"] = _OutsideWrite.outside_name
    assert workout_file.read_text("utf-8") == store.dumps(theirs)
    assert _backups(workout_file) == []


def _switch_and_wait(js_before=""):
    """Driver lines: click «a chance each session» in the gear and wait until
    the switch is over (the page is no longer locked)."""
    return (
        js_before
        + r"""
    q("#gear").click();
    q("#unit-session").click();
    await until(() => q("#app") && !q("#app").inert && q("#status").textContent !== "Switching…" && q("#status").textContent !== "Saving…", "the switch");
"""
    )


def test_a_cancelled_save_first_switches_nothing_and_keeps_the_edit(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    const posts = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => { if (options && options.method === "POST") posts.push(String(url)); return realFetch(url, options); };
    const asked = [];
    window.confirm = (text) => { asked.push(text); return false; };
    btn("Stretch sets").click();
    setItem("Everyday").click();
    type(vals(rows()[2])[1], "2");
    q("#gear").click();
    q("#unit-session").click();
    await until(() => !q("#app").inert, "the lock to lift");
    step([posts, q("#unit-week").checked, q("#status").textContent, doc.stretch_sets.find((s) => s.name === "Everyday").rows[2].frequency]);
    // Not locked out: both choices can be clicked again.
    step([q("#unit-week").disabled, q("#unit-session").disabled]);
    step(asked);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    assert steps == [
        [[], True, "● unsaved changes", 2],
        [False, False],
        [
            "Save first, then switch?\n\nUnsaved: Everyday.\n\n"
            "The switch converts the saved file."
        ],
    ]
    assert workout_file.read_bytes() == before


def test_a_failed_save_first_switches_nothing(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        _switch_and_wait(
            r"""
    btn("Stretch sets").click();
    setItem("Everyday").click();
    type(vals(rows()[2])[1], "-1");
"""
        )
        + r"""
    step([q("#notice-text b").textContent, q("#unit-week").checked, !!q("#unit-report")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    assert steps == [["Not saved. ", True, False]]
    assert workout_file.read_bytes() == before


def test_a_file_changed_elsewhere_is_not_switched(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        _switch_and_wait()
        + r"""
    step([q("#notice").className, q("#notice-text b").textContent, !!btn("Reload the file"), q("#status").textContent]);
    btn("Reload the file").click();
    await until(() => q("#gear") && q("#notice").hidden, "the file read again");
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
        settings=_settings_log(workout_file),
    )
    assert steps == [
        [
            "error",
            "Not switched: the workout file changed after this page read it. ",
            True,
            "not switched",
        ]
    ]
    assert "stretch_unit" not in store.loads(workout_file.read_text("utf-8"))
    assert _backups(workout_file) == []


def test_a_refused_page_is_told_to_reload(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        _switch_and_wait(
            r"""
    const realFetch = window.fetch;
    window.fetch = (url, options) => realFetch(url, url === "/api/stretch-unit"
      ? { ...options, headers: { ...options.headers, "X-Edit-Token": "an old one" } } : options);
"""
        )
        + r"""
    step([q("#notice-text b").textContent, q("#unit-week").checked]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    assert steps == [["Not switched: the editor refused this page. ", True]]
    assert workout_file.read_bytes() == before


def test_a_number_too_large_to_convert_is_named(
    workout_file, session_view, monkeypatch, tmp_path
):
    from homegym.stretch_unit import switch_unit

    doc, _ = switch_unit(_example(), "session", 3)
    _named(doc["stretch_sets"], "Everyday")["rows"][0]["probability"] = 1e308
    _write(workout_file, doc)
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        r"""
    const asked = [];
    window.prompt = (text) => { asked.push(text); return "3"; };
    q("#gear").click();
    q("#unit-week").click();
    await until(() => !q("#app").inert && q("#status").textContent === "not switched", "the refusal");
    step([q("#notice-text b").textContent, q("#notice-text").textContent.includes("too large to convert"), q("#unit-session").checked]);
    step([asked.length, asked[0].includes("How many times a week do you train?")]);
    step([q("#unit-week").disabled, q("#unit-session").disabled]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    assert steps == [["Not switched. ", True, True], [1, True], [False, False]]
    assert workout_file.read_bytes() == before


def test_the_page_is_locked_while_switching_and_holds_the_answer_if_a_reload_fails(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const seen = [];
    let switched = false;
    const realFetch = window.fetch;
    window.fetch = async (url, options) => {
      if (url === "/api/stretch-unit") { seen.push(q("#app").inert); const r = await realFetch(url, options); switched = true; return r; }
      // Reading the file again after the switch fails.
      if (switched && url === "/api/doc" && !(options && options.method)) throw new TypeError("gone");
      return realFetch(url, options);
    };
    answers.push("2");
    q("#gear").click();
    q("#unit-session").click();
    await until(() => !q("#app").inert && switched, "the switch");
    step([seen, doc.stretch_unit, version, isDirty()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        settings=_settings_log(workout_file),
    )
    import hashlib

    # Locked for both requests (the one that asked for N, and the switch).
    assert steps[0][0] == [True, True]
    # The page holds the switched file, not the one from before.
    assert steps[0][1] == "session"
    assert steps[0][2] == hashlib.sha256(workout_file.read_bytes()).hexdigest()
    # Nothing shows as unsaved: the snapshot is the switched file's.
    assert steps[0][3] is False


@pytest.mark.parametrize(
    "tab, name, kind, rest",
    [
        (
            "Exercise sets",
            "Core",
            "exercise",
            ["Legs", "Full body, 30 min", "Full body, 1 hour"],
        ),
        ("Stretch sets", "Legs and hips", "stretch", ["Everyday"]),
    ],
)
def test_a_deleted_set_alone_is_saved_by_the_disk_of_its_list(
    workout_file, session_view, monkeypatch, tmp_path, tab, name, kind, rest
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + f"""
    btn("{tab}").click();
    menu(setItem("{name}"), "Delete");
"""
        + r"""
    step([orderDisk().disabled, orderDisk().title, disk().disabled, others()]);
    // Ctrl+S on the open set, which is unchanged: the list's disk saves.
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
    await until(() => q("#status").textContent !== "Saving…", "the save's answer");
    step([q("#notice-text").textContent, orderDisk().disabled, q("#status").textContent.startsWith("Saved")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    order = f"the order of the {kind} sets"
    assert steps[0] == [
        False,
        f"Save {order} (Ctrl+S)",
        True,
        f"unsaved elsewhere: {name} (deleted) restore, {order}",
    ]
    assert steps[1][0].startswith(f"Saved: {order}.")
    assert steps[1][1:] == [True, True]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert [s["name"] for s in doc[f"{kind}_sets"]] == rest


def test_an_edit_made_while_the_settings_are_saved_is_saved_with_the_file(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    let release;
    const held = new Promise((r) => { release = r; });
    const realFetch = window.fetch;
    window.fetch = async (url, options) => {
      if (String(url) === "/api/settings") await held;
      return realFetch(url, options);
    };
    q("#gear").click();
    type(q("#set-speech_rate"), "180");
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[1])[0], "0:50");
    disk().click();
    // The settings request is on its way: one more edit to Legs.
    type(vals(rows()[2])[0], "0:40");
    release();
    await until(() => q("#status").textContent !== "Saving…", "the save's answer");
    step([dotted(), disk().disabled, q("#status").textContent.startsWith("Saved")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    # The second edit went in the file, so it is not shown as unsaved.
    assert steps[0] == [[], True, True]
    legs = _named(store.loads(workout_file.read_text("utf-8"))["exercise_sets"], "Legs")
    assert [legs["rows"][1].get("time"), legs["rows"][2].get("time")] == [
        "0:50",
        "0:40",
    ]


# --- The X on a set: close it, Discard, and Restore a deleted set.

CLOSE_HELPERS = r"""
    const shutX = () => q(".picker button.shut");
    const dialog = () => q("#ask-close");
    const choice = (label) => qa("#ask-close button").find((b) => b.textContent === label);
    const activeSets = () => qa("aside li.active").length;
"""


def test_the_x_closes_a_saved_set_and_the_list_opens_it_again(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    step(shutX().title);
    shutX().click();
    // Nothing unsaved: it closes without asking.
    step([!!dialog(), q(".closed-sheet").textContent, activeSets(), rows().length, !!q(".picker")]);
    setItem("Legs").click();
    step([q("h2.page").textContent, activeSets(), !!q(".closed-sheet")]);
    // The pools have no X.
    btn("Exercises").click();
    step(qa("button.shut").length);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == "Close Legs: open it again from the list"
    assert steps[1] == [
        False,
        "No exercise set is open.← Open one from the list.",
        0,
        0,
        False,
    ]
    assert steps[2] == ["Legs", 1, False]
    assert steps[3] == 0
    assert workout_file.read_bytes() == before


def test_the_x_on_a_changed_set_asks_and_discard_puts_it_back(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Exercises").click();
    type(vals(rows()[1])[0], "2:10");
    btn("Exercise sets").click();
    // The picked set, renamed and changed.
    setItem("Full body, 30 min").click();
    answers.push("Full body");
    menu(setItem("Full body, 30 min"), "Rename");
    type(vals(rows()[1])[0], "0:50");
    step(shutX().title);
    shutX().click();
    step([q("#ask-close h3").textContent, qa("#ask-close p").map((p) => p.textContent),
      qa("#ask-close button").map((b) => b.textContent), document.activeElement.textContent]);
    // Cancel leaves it open, as it is.
    choice("Cancel").click();
    step([!!dialog(), q("h2.page").textContent, dotted()]);
    // Escape too.
    shutX().click();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    step(!!dialog());
    shutX().click();
    choice("Discard changes").click();
    step([!!dialog(), !!q(".closed-sheet"), dotted(), q("#status").textContent]);
    setItem("Full body, 30 min").click();
    step([vals(rows()[1])[0].value, disk().disabled]);
    btn("Workout now").click();
    step(qa(".card.pick select")[0].value);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == "Close Full body: asks whether to save or discard its changes"
    assert steps[1] == [
        "Close 'Full body'?",
        [
            "It has unsaved changes.",
            "Save also saves: Workout now, Exercises. The file is one document.",
        ],
        ["Cancel", "Discard changes", "Save"],
        "Save",
    ]
    assert steps[2] == [False, "Full body", ["Full body"]]
    assert steps[3] is False
    # Only the set is put back: the pool's change is still unsaved.
    assert steps[4] == [False, True, [], "● unsaved changes"]
    assert steps[5] == ["", True]
    # The pick follows the set's name back.
    assert steps[6] == "Full body, 30 min"
    assert workout_file.read_bytes() == before


def test_save_in_the_close_dialog_saves_and_closes(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[1])[0], "0:50");
    shutX().click();
    await save(choice("Save"));
    step([!!dialog(), !!q(".closed-sheet"), q("#notice-text").textContent, dotted()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0][:2] == [False, True]
    assert steps[0][2].startswith("Saved: Legs.")
    assert steps[0][3] == []
    legs = _named(store.loads(workout_file.read_text("utf-8"))["exercise_sets"], "Legs")
    assert legs["rows"][1]["time"] == "0:50"


def test_discard_removes_a_new_set_that_was_never_saved(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Stretch sets").click();
    q("aside .aside-actions button").click();
    shutX().click();
    step(qa("#ask-close p").map((p) => p.textContent));
    choice("Discard changes").click();
    step([qa("aside li").map((li) => li.childNodes[1].nodeValue), dotted(), q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["It is new and was never saved. Discard removes it."]
    assert steps[1] == [["Everyday", "Legs and hips"], [], ""]
    assert workout_file.read_bytes() == before


def test_a_deleted_set_stays_struck_through_and_restore_puts_it_back(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    const struck = () => qa("aside li.deleted s").map((s) => s.textContent);
    btn("Exercise sets").click();
    setItem("Core").click();
    type(vals(rows()[0])[0], "9:00");        // changed, then deleted
    menu(setItem("Core"), "Delete");
    step([struck(), q("aside li.deleted").title]);
    qa("aside li.deleted button").find((b) => b.textContent === "Restore").click();
    // Back at its place, as it was last saved.
    step([qa("aside li").map((li) => li.childNodes[1].nodeValue), struck(), q("#status").textContent]);
    setItem("Core").click();
    step(vals(rows()[0])[0].value);
    // From «unsaved elsewhere» on another page too.
    menu(setItem("Core"), "Delete");
    btn("Workout now").click();
    btn("restore").click();
    step([q("#status").textContent, others()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [["Core"], "Deleted. It is gone from the file at the next save."]
    assert steps[1] == [
        ["Core", "Legs", "Full body, 30 min", "Full body, 1 hour"],
        [],
        "",
    ]
    assert steps[2] == "2:00"
    assert steps[3] == ["", ""]
    assert workout_file.read_bytes() == before


def test_deleting_the_picked_set_also_saves_workout_now(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Delete");
    step(orderDisk().title);
    await save(orderDisk());
    step(q("#notice-text").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == (
        "Save the order of the exercise sets (also saves: Workout now) (Ctrl+S)"
    )
    assert steps[1].startswith(
        "Saved: the order of the exercise sets, and also Workout now."
    )
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["tonight"]["exercise_set"] == "Core"
    assert "Full body, 30 min" not in [s["name"] for s in doc["exercise_sets"]]


def test_the_help_button_shows_a_demo_that_changes_nothing(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_text("utf-8")
    steps = run_page(
        workout_file,
        r"""
    const asked = [], real = window.fetch;
    window.fetch = (...a) => { asked.push(String(a[0])); return real(...a); };
    const xhrOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (...a) { asked.push("xhr " + a[1]); return xhrOpen.apply(this, a); };
    navigator.sendBeacon = (...a) => { asked.push("beacon " + a[0]); return true; };
    const unsaved = () => isDirty();
    const docThen = JSON.stringify(doc), unsavedThen = unsaved();
    const mini = () => q("#demo .mini");
    const stepIs = async (n) => {
      for (let i = 0; i < 800 && !(mini() && mini().dataset.step === n); i++) await sleep(25);
      if (!mini() || mini().dataset.step !== n) throw new Error("timed out waiting for step " + n);
    };
    step([!!q("#demo"), q("#help").textContent, q("#help").title]);
    q("#help").focus();
    q("#help").click();
    // The keyboard is in the demo, and the page behind is out of reach.
    step([document.activeElement.id, q("#app").inert]);
    step([q("#demo .panel").getAttribute("aria-label"), q("#demo .caption").textContent, q("#demo .dots button.on").title, qa("#demo .dots button").length]);
    // Step 1 makes a set and names it; the disk then says there is something to save.
    await stepIs("2");
    step([q("#demo .msetname").textContent, q("#demo .list .newone").textContent, q("#demo .mdisk").classList.contains("unsaved")]);
    // Pause holds the picture, Play goes on.
    q("#demo-pause").click();
    await sleep(300);
    const held = q("#demo .mini").innerHTML;
    await sleep(1500);
    step([q("#demo-pause").textContent, q("#demo .mini").innerHTML === held]);
    q("#demo-pause").click();
    step(q("#demo-pause").textContent);
    // A dot jumps to its step, with the picture as that step starts.
    qa("#demo .dots button")[2].click();
    step([mini().dataset.step, q("#demo .dots button.on").title, qa("#demo .mrow").length,
      qa("#demo .mtime.own").map((t) => t.textContent), q("#demo .mdisk").classList.contains("unsaved")]);
    qa("#demo .dots button")[3].click();
    await until(() => mini().classList.contains("insession") && qa("#demo .mline").length === 3, "the session picture");
    step([q("#demo .caption").textContent, qa("#demo .mline .mn.sub").length, q("#demo .msession .name").textContent !== ""]);
    // After the last step it starts over.
    await stepIs("1");
    step(mini().classList.contains("insession"));
    // Esc closes it and reaches no other key handler; the keyboard is back on «?».
    let leaked = 0;
    const seen = (e) => { if (e.key === "Escape") leaked++; };
    document.addEventListener("keydown", seen);
    q("#demo-close").dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    document.removeEventListener("keydown", seen);
    step([!!q("#demo"), leaked, document.activeElement.id, q("#app").inert]);
    // So does the X.
    q("#help").click();
    q("#demo-close").click();
    step([!!q("#demo"), document.activeElement.id, q("#app").inert]);
    // With reduced motion asked for it opens paused, and Play starts it.
    const media = window.matchMedia;
    window.matchMedia = (query) => ({ matches: query.includes("prefers-reduced-motion") });
    q("#help").click();
    await sleep(1500);
    const still = [q("#demo-pause").textContent, mini().dataset.step, q("#demo .caption").textContent.slice(0, 3), !!q("#demo .list .newone")];
    q("#demo-pause").click();
    await stepIs("2");
    step([...still, q("#demo-pause").textContent]);
    window.matchMedia = media;
    q("#demo-close").click();
    // Nothing of it reached the page's own state or the server.
    step([q("#status").textContent, JSON.stringify(doc) === docThen, unsaved() === unsavedThen, unsaved(),
      asked.filter((u) => !u.startsWith("/api/session"))]);
    // A scale too small to show rounded.
    step([scaleMeans(0.0001), scaleMeans(0.001), scaleMeans(0), scaleMeans(1e-7)]);
    // A render of the page while the demo is open leaves the demo as it is,
    // and opening it again leaves one demo.
    q("#help").click();
    const box = q("#demo");
    render();
    step([q("#demo") === box, q("#app").inert, document.activeElement.id]);
    openDemo();
    step([qa("#demo").length, q("#demo") !== box, q("#app").inert, document.activeElement.id]);
    q("#demo-close").click();
    step([!!q("#demo"), q("#app").inert, document.activeElement.id]);
    // With the demo closed, Esc is the page's own again: it closes a menu.
    btn("Exercise sets").click();
    setItem("Legs").dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, clientX: 40, clientY: 40 }));
    const menuThere = !!q("#ctx");
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    step([menuThere, !!q("#ctx"), isDirty()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [False, "?", "How it works: a short demo"]
    assert steps[1] == ["demo-close", True]
    assert steps[2] == [
        "How it works",
        "1/4Exercise sets: make a new set and give it a name.",
        "Step 1",
        4,
    ]
    assert steps[3] == ["My new set", "My new set", True]
    assert steps[4] == ["▶ Play", True]
    assert steps[5] == "❚❚ Pause"
    assert steps[6][:3] == ["3", "Step 3", 3]
    assert steps[6][3:] == [["1:30"], False]
    assert steps[7][0].startswith("4/4You train while the session runs")
    assert steps[7][1:] == [1, True]
    assert steps[8] is False
    assert steps[9] == [False, 0, "help", False]
    assert steps[10] == [False, "help", False]
    assert steps[11] == ["▶ Play", "1", "1/4", False, "❚❚ Pause"]
    assert steps[12] == ["", True, True, False, []]
    assert steps[13] == [
        "0.0001 = almost never",
        "0.001 = 0.001 as often as the set says",
        "0 = no stretches",
        "0.0000001 = almost never",
    ]
    assert steps[14] == [True, True, "demo-close"]
    assert steps[15] == [1, True, True, "demo-close"]
    assert steps[16] == [False, False, "help"]
    assert steps[17] == [True, False, False]
    assert workout_file.read_text("utf-8") == before
    assert _backups(workout_file) == []


def test_the_tools_are_in_the_tab_row(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const top = (el) => Math.round(el.getBoundingClientRect().top);
    const inRow = () => {
      const bar = q(".bar").getBoundingClientRect();
      return [...q(".bar .right").children].every((el) => {
        const r = el.getBoundingClientRect();
        return r.top >= bar.top && r.bottom <= bar.bottom;
      });
    };
    // Workout now: the status, Advanced mode, Stats, «?», the gear and the X, right of the tabs.
    step([...q(".bar").children].map((c) => c.className));
    step([...q(".bar .right").children].map((c) => c.id || c.className));
    step([inRow(), q(".bar").getBoundingClientRect().height < 80, !!q(".tools")]);
    // An edit tab: the small Start is there too, still in the one row.
    btn("Exercise sets").click();
    step([...q(".bar .right").children].map((c) => c.id || c.className));
    step([inRow(), q(".bar").getBoundingClientRect().height < 80]);
    // The tabs and the tools sit on one line.
    step(top(q("#gear")) < q(".bar").getBoundingClientRect().bottom && top(q(".bar nav.edit")) === top(q(".bar nav.main")));
    // The note of a running session is a line of its own, under the row.
    await until(() => !q("#session-note").hidden, "the session note");
    step(top(q("#session-note")) >= Math.round(q(".bar").getBoundingClientRect().bottom));
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["main", "edit", "right"]
    assert steps[1] == ["status", "details-toggle", "stats", "help", "gear", "quit"]
    assert steps[2] == [True, True, False]
    assert steps[3] == [
        "status",
        "details-toggle",
        "to-start",
        "stats",
        "help",
        "gear",
        "quit",
    ]
    assert steps[4] == [True, True]
    assert steps[5] is True
    assert steps[6] is True


def test_the_tab_row_tells_which_file_is_open(
    workout_file, session_view, monkeypatch, tmp_path
):
    # The status is empty at rest, so the path stands on the row itself.
    steps = run_page(
        workout_file,
        r"""
    step([q("#status").textContent, q(".bar").title]);
    step(qa(".card.pick select").map((s) => s.title.startsWith("The pick is saved")));
    btn("Exercises").click();
    step(q(".bar").title);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    title = f"This page edits {workout_file}"
    assert steps == [["", title], [True, True], title]


PICK_HELPERS = r"""
    const pickOf = (i) => qa(".card.pick select")[i];
    const settled = () => until(() => q("#status").textContent !== "Saving…", "the pick's own save");
    // null: no status at all (a disk in its place); "" at rest.
    const pickStatus = () => { const s = q("#pick-status"); return s ? s.textContent : null; };
"""


def test_the_pick_saves_itself_and_nothing_else(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    step([pickStatus(), !!disk()]);
    // Something else is unsaved, on another page.
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    btn("Workout now").click();
    // Two picks right after each other: the second waits for the first.
    choose(pickOf(0), "Core");
    choose(pickOf(1), "Legs and hips");
    step([q("#status").textContent, pickStatus()]);
    await settled();
    await until(() => !isDirty() || !unitUnsaved(unitOf("tonight")), "both picks saved");
    await settled();
    step([unsavedUnits().map((u) => u.name), q("#status").textContent, pickStatus().startsWith("✓ saved"), !!disk(),
      q(".sheet-bar .others").textContent, q("#notice").hidden]);
    // The scale saves itself too.
    advanced(true);
    type(q(".pair .scale input"), "1/2");
    q(".pair .scale input").dispatchEvent(new Event("change", { bubbles: true }));
    await settled();
    step([unsavedUnits().map((u) => u.name), q("#scale-means").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["", False]
    assert steps[1] == ["Saving…", "saving…"]
    assert steps[2] == [
        ["Legs"],
        "● unsaved changes",
        True,
        False,
        "unsaved elsewhere: Legs",
        True,
    ]
    assert steps[3] == [["Legs"], "1/2 = 1/2 as often as the set says"]
    # The file holds the pick, and Legs as it was.
    expected = _example()
    expected["tonight"] = {
        "exercise_set": "Core",
        "stretch_set": "Legs and hips",
        "stretch_scale": 0.5,
    }
    assert workout_file.read_text("utf-8") == store.dumps(expected)


def test_a_pick_is_never_saved_over_a_file_that_changed(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    choose(pickOf(0), "Legs");
    await settled();
    step(q("#notice-text").textContent);
    step([q("#notice").className, !!btn("Save mine over it"), !!btn("Reload the file (discards your changes here)")]);
    // The pick stays, unsaved: the disk is there with its dot.
    step([doc.tonight.exercise_set, unsavedUnits().map((u) => u.name), q("#status").textContent,
      !!disk() && disk().classList.contains("unsaved"), pickStatus()]);
    // Read again, the pick is the file's; picked again, it saves itself.
    btn("Reload the file (discards your changes here)").click();
    await until(() => q("#status") && q("#status").textContent === "" && pickOf(0), "the file read again");
    step([doc.tonight.exercise_set, pickStatus(), !!disk()]);
    choose(pickOf(0), "Legs");
    await settled();
    step([isDirty(), pickStatus().startsWith("✓ saved"), q("#notice").hidden]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
    )
    assert steps[0].startswith(
        "The pick was not saved: the workout file changed after this page read it."
    )
    assert "Nothing was written." in steps[0]
    assert "Your pick is still here, unsaved." in steps[0]
    assert steps[1] == ["error", False, True]
    assert steps[2] == ["Legs", ["Workout now"], "● unsaved changes", True, None]
    assert steps[3] == ["Full body, 30 min", "", False]
    assert steps[4] == [False, True, True]
    theirs = _example()
    theirs["exercise_sets"][0]["name"] = _OutsideWrite.outside_name
    theirs["tonight"]["exercise_set"] = "Legs"
    assert workout_file.read_text("utf-8") == store.dumps(theirs)
    # One backup: of the other program's file, when the second pick was saved.
    assert len(_backups(workout_file)) == 1


def test_a_pick_the_saved_file_does_not_know_waits_for_the_disk(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    // A new set, not saved yet, is picked.
    btn("Exercise sets").click();
    q("aside .aside-actions button").click();
    type(rows()[0].querySelector("input.name"), "Squats, 15 reps");
    btn("Workout now").click();
    choose(pickOf(0), "New exercise set");
    await settled();
    step(q("#notice-text").textContent);
    step([unsavedUnits().map((u) => u.name), !!disk() && disk().classList.contains("unsaved"), q(".sheet-bar .others").textContent]);
    const asked = await (await fetch("/api/doc", { cache: "no-store" })).json();
    step(asked.doc.tonight.exercise_set);
    // The disk saves the pick with the set it names.
    await save();
    step([q("#notice-text").textContent, isDirty(), pickStatus(), !!disk()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0].startswith(
        "The pick was not saved. It is saved alone, into the file as last saved, "
        "and does not fit there:"
    )
    assert "Your pick is still here, unsaved." in steps[0]
    assert steps[1] == [
        ["Workout now", "New exercise set"],
        True,
        "also saves: New exercise set",
    ]
    assert steps[2] == "Full body, 30 min"  # the file was not touched
    assert steps[3][0].startswith("Saved: Workout now, and also New exercise set.")
    assert steps[3][1] is False
    assert steps[3][2] is not None and steps[3][3] is False
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["tonight"]["exercise_set"] == "New exercise set"
    assert workout_file.read_bytes() != before


def test_a_new_exercise_set_starts_as_the_open_one_does(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const added = () => {
      q("aside .aside-actions button").click();
      return exerciseSets().at(-1).rows;
    };
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "0:20");  // a time on the row is not taken along
    step(added());
    step([rows().length, focusedRow(), vals(rows()[0])[0].value]);
    // Not one name of the pool: a blank row.
    setItem("Legs").click();
    type(rows()[0].querySelector("input.name"), "prepare");
    step(added());
    // A new stretch set starts with a blank row, as before.
    btn("Stretch sets").click();
    q("aside .aside-actions button").click();
    step(stretchSets().at(-1).rows);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [
        # The only row is the last one, so it is ticked. A stretch row has no tick.
        [{"name": "March in place", "no_stretch_after": True}],
        [1, 0, ""],
        [{"name": "", "no_stretch_after": True}],
        [{"name": ""}],
    ]


def test_start_waits_for_a_pick_that_is_on_its_way(workout_file, monkeypatch, tmp_path):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    const asked = [];
    window.confirm = (text) => { asked.push(text); return true; };
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    choose(pickOf(0), "Core");
    q("#start").click();
    await until(() => q("#notice-text").textContent.startsWith("Started."), "the start");
    step([asked, isDirty()]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    # The pick was saved by itself, so Start had nothing to ask about.
    assert steps[0] == [[], False]
    assert len(_Starts.starts) == 1
    assert (
        store.loads(_Starts.starts[0].decode("utf-8"))["tonight"]["exercise_set"]
        == "Core"
    )


def test_start_waits_for_the_second_of_two_quick_picks(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    const asked = [];
    window.confirm = (text) => { asked.push(text); return true; };
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    // What the bar shows right after the second pick is sent.
    const seen = [], realFetch = window.fetch;
    let puts = 0;
    window.fetch = (url, opts) => {
      // Looked at some microtasks later: after the first pick's save has
      // ended for good, and before any answer to the second can be in.
      if (opts && opts.method === "PUT" && ++puts === 2) (async () => {
        for (let i = 0; i < 20; i++) await null;
        seen.push([pickStatus(), !!disk(), !!pickSaving]);
      })();
      return realFetch(url, opts);
    };
    choose(pickOf(0), "Core");
    choose(pickOf(1), "Legs and hips");
    // The second pick waits for the first: Start waits for both.
    q("#start").click();
    await until(() => seen.length, "the second pick on its way");
    step(seen[0]);
    await until(() => q("#notice-text").textContent.startsWith("Started."), "the start");
    step([asked, isDirty()]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    # While the second is on its way the bar says so, and shows no disk.
    assert steps[0] == ["saving…", False, True]
    assert steps[1] == [[], False]
    assert len(_Starts.starts) == 1
    assert store.loads(_Starts.starts[0].decode("utf-8"))["tonight"] == {
        "exercise_set": "Core",
        "stretch_set": "Legs and hips",
    }


def test_a_refused_disk_save_keeps_its_notice_when_a_pick_waited(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    disk().click();
    // A pick made while the disk's save is on its way waits for its answer.
    btn("Workout now").click();
    choose(pickOf(0), "Legs");
    await settled();
    await sleep(300);
    step([q("#notice-text").textContent.startsWith("Not saved: the workout file changed after this page read it."),
      !!btn("Save mine over it"), q("#status").textContent, unsavedUnits().map((u) => u.name), !!disk() && disk().classList.contains("unsaved")]);
    // Nothing of this page is in the file before the click.
    const fileNow = async () => {
      const d = (await (await fetch("/api/doc", { cache: "no-store" })).json()).doc;
      return [d.tonight.exercise_set, d.exercise_sets.find((x) => x.name === "Legs").rows[0].time];
    };
    step(await fileNow());
    btn("Save mine over it").click();
    await settled();
    step([isDirty(), q("#notice-text").textContent]);
    step(await fileNow());
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_OutsideWrite,
    )
    assert steps[0] == [
        True,
        True,
        "● unsaved changes",
        ["Workout now", "Legs"],
        True,
    ]
    legs_time = _named(_example()["exercise_sets"], "Legs")["rows"][0].get("time")
    assert legs_time != "1:30"
    assert steps[1] == ["Full body, 30 min", legs_time]
    assert steps[2][0] is False
    assert steps[2][1].startswith("Saved")
    # Both went in with the click: the pick and Legs' «90».
    assert steps[3] == ["Legs", "1:30"]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["tonight"]["exercise_set"] == "Legs"
    assert _named(doc["exercise_sets"], "Legs")["rows"][0]["time"] == "1:30"


# A save that never gets an answer: the request hangs until the page gives it
# up. (A slow server would not do: the browser's virtual time stands still
# while a real request is on its way.)
NO_ANSWER = r"""
    saveTimeoutMs = 200;
    const realFetch = window.fetch;
    let hangs = ["PUT"];
    window.fetch = (url, opts) => (opts && hangs.includes(opts.method)
      ? new Promise((_, refuse) => opts.signal.addEventListener("abort", () => refuse(opts.signal.reason)))
      : realFetch(url, opts));
"""


def test_a_save_with_no_answer_gives_up_and_start_does_not_hang(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + NO_ANSWER
        + r"""
    const asked = [];
    window.confirm = (text) => { asked.push(text); return false; };
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    choose(pickOf(0), "Core");
    // Start waits for the pick, and stops when the pick's save gives up:
    // the pick's notice stays, and nothing is asked.
    q("#start").click();
    await settled();
    await sleep(300);
    step([saving, !!pickSaving, asked, q("#notice-text").textContent, !!disk() && disk().classList.contains("unsaved"),
      starting, q("#start").disabled]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0][:3] == [False, False, []]
    assert steps[0][3].startswith(
        "The pick was not saved. The editor did not answer within 0 seconds"
    )
    assert "It may still have been saved" in steps[0][3]
    assert steps[0][4:] == [True, False, False]
    assert _Starts.starts == []


def test_a_pick_save_that_gets_no_answer_says_so(workout_file, monkeypatch, tmp_path):
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + NO_ANSWER
        + r"""
    choose(pickOf(0), "Core");
    await settled();
    step([q("#notice").className, q("#notice-text").textContent, saving, q("#status").textContent]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0][0] == "error"
    assert steps[0][1].startswith(
        "The pick was not saved. The editor did not answer within 0 seconds"
    )
    assert "Your pick is still here, unsaved." in steps[0][1]
    assert steps[0][2:] == [False, "● unsaved changes"]


def test_start_waits_for_a_disk_save_on_its_way(workout_file, monkeypatch, tmp_path):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        r"""
    const asked = [];
    window.confirm = (text) => { asked.push(text); return true; };
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    disk().click();
    btn("Workout now").click();
    step([saving, q("#start").disabled]);
    q("#start").click();
    await until(() => q("#notice-text").textContent.startsWith("Started."), "the start");
    step([asked, isDirty()]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0] == [True, False]
    # The disk's save was done when Start went on: nothing left to ask about.
    assert steps[1] == [[], False]
    assert len(_Starts.starts) == 1
    started = store.loads(_Starts.starts[0].decode("utf-8"))
    assert _named(started["exercise_sets"], "Legs")["rows"][0]["time"] == "1:30"


def test_a_disk_save_that_gets_no_answer_says_so_and_start_stops(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        NO_ANSWER
        + r"""
    const asked = [];
    window.confirm = (text) => { asked.push(text); return true; };
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    disk().click();
    // Start, clicked while the disk's save is on its way, waits and then stops.
    btn("Workout now").click();
    q("#start").click();
    await until(() => !saving, "the save to give up");
    await sleep(300);
    step([q("#notice").className, q("#notice-text").textContent, q("#status").textContent, asked, starting]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0][0] == "error"
    assert steps[0][1].startswith(
        "Not saved. The editor did not answer within 0 seconds"
    )
    assert steps[0][2:] == ["● unsaved changes", [], False]
    assert _Starts.starts == []
    assert workout_file.read_bytes() == before


def test_a_settings_save_that_gets_no_answer_stops_the_whole_save(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        NO_ANSWER
        + r"""
    const sent = [];
    const hanging = window.fetch;
    window.fetch = (url, opts) => { if (opts && opts.method === "PUT") sent.push(url); return hanging(url, opts); };
    // Something unsaved in the workout file too.
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    q("#gear").click();
    type(q("#set-speech_rate"), "180");
    disk().click();
    await until(() => !saving, "the save to give up");
    step([q("#notice").className, q("#notice-text").textContent, sent, unsavedUnits().map((u) => u.name)]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0][0] == "error"
    assert steps[0][1].startswith(
        "Not saved. The editor did not answer within 0 seconds"
    )
    # The settings go first; with no answer, the workout file is not sent.
    assert steps[0][2] == ["/api/settings"]
    assert steps[0][3] == ["Legs", "Settings"]
    assert workout_file.read_bytes() == before
    assert not _settings_file(workout_file).exists()


def test_a_start_that_gets_no_answer_gives_the_button_back(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        NO_ANSWER
        + r"""
    hangs = ["POST"];
    await until(() => q("#start") && !q("#start").disabled, "Start to be on");
    q("#start").click();
    await until(() => q("#notice-text").textContent.startsWith("Not started."), "the start to give up");
    step([q("#notice-text").textContent, starting, q("#start").disabled, q("#start").textContent.includes("Start")]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    assert steps[0][0].startswith(
        "Not started. The editor did not answer within 0 seconds"
    )
    assert steps[0][1:] == [False, False, True]
    assert _Starts.starts == []


def test_discard_and_restore_are_refused_when_the_name_is_taken(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    answers.push("Legs 2", "Legs");
    menu(setItem("Legs"), "Rename");
    menu(setItem("Full body, 1 hour"), "Rename");
    setItem("Legs 2").click();
    shutX().click();
    choice("Discard changes").click();
    step([q("#notice-text").textContent, q("h2.page").textContent, !!q(".closed-sheet"), !!dialog()]);
    menu(setItem("Core"), "Delete");
    answers.push("Core");
    menu(setItem("Legs 2"), "Rename");
    qa("aside li.deleted button")[0].click();
    step([q("#notice-text").textContent, qa("aside li.deleted s").map((s) => s.textContent)]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [
        "There is already one called 'Legs'. Rename that one first.",
        "Legs 2",
        False,
        False,
    ]
    assert steps[1] == [
        "There is already one called 'Core'. Rename that one first.",
        ["Core"],
    ]


def test_the_pick_comes_back_with_discard_after_a_duplicate_and_with_restore(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    const pick = () => qa(".card.pick select")[0].value;
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Duplicate");
    btn("Workout now").click();
    choose(qa(".card.pick select")[0], "Full body, 30 min (copy)");
    // The pick saves itself, and is refused: the copy is not in the file yet.
    await until(() => q("#status").textContent !== "Saving…", "the pick's answer");
    btn("Exercise sets").click();
    setItem("Full body, 30 min (copy)").click();
    shutX().click();
    choice("Discard changes").click();
    btn("Workout now").click();
    step([pick(), q("#status").textContent]);
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Delete");
    btn("Workout now").click();
    step(pick());
    btn("restore").click();
    step([pick(), q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["Full body, 30 min", ""]
    assert steps[1] == "Core"
    assert steps[2] == ["Full body, 30 min", ""]


def test_a_refused_save_in_the_close_dialog_leaves_the_set_open(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(rows()[2].querySelector("input.name"), "press [a");
    shutX().click();
    await save(choice("Save"));
    step([q("#notice-text").textContent.startsWith("Not saved"), !!q(".closed-sheet"), q("h2.page").textContent, dotted()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [True, False, "Legs", ["Legs"]]
    assert workout_file.read_bytes() == before


def test_a_save_takes_the_struck_set_out_of_the_list(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    const errors = [];
    window.addEventListener("error", (e) => errors.push(String(e.message)));
    btn("Exercise sets").click();
    menu(setItem("Core"), "Delete");
    const restore = q("aside li.deleted button");
    await save(orderDisk());
    step([qa("aside li.deleted").length, qa("aside li").map((li) => li.childNodes[1].nodeValue)]);
    // A Restore kept from before the save puts nothing back.
    restore.click();
    await sleep(50);
    step([errors, qa("aside li").map((li) => li.childNodes[1].nodeValue), q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    rest = ["Legs", "Full body, 30 min", "Full body, 1 hour"]
    assert steps[0] == [0, rest]
    assert steps[1] == [[], rest, steps[1][2]]
    assert not steps[1][2].startswith("●")


def test_the_close_dialog_is_modal_and_gives_the_focus_back(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    const tab = (shift) => document.activeElement.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Tab", shiftKey: shift, bubbles: true }));
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[1])[0], "0:50");
    shutX().focus();
    shutX().click();
    step([q("#ask-close .box").getAttribute("aria-modal"), q("#app").inert, document.activeElement.textContent]);
    tab(false);
    step(document.activeElement.textContent);
    tab(true); tab(true);
    step(document.activeElement.textContent);
    choice("Cancel").click();
    step([q("#app").inert, document.activeElement === shutX()]);
    shutX().click();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    step([!!dialog(), q("#app").inert, document.activeElement === shutX()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["true", True, "Save"]
    # Tab goes round the box's three buttons.
    assert steps[1] == "Cancel"
    assert steps[2] == "Discard changes"
    assert steps[3] == [False, True]
    assert steps[4] == [False, False, True]


def test_an_emptied_list_still_shows_the_deleted_sets(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    btn("Stretch sets").click();
    q("aside .aside-actions button").click();
    menu(setItem("Everyday"), "Delete");
    menu(setItem("Legs and hips"), "Delete");
    shutX().click();
    choice("Discard changes").click();
    step([q(".intro").textContent, qa("ul.deleted-sets s").map((s) => s.textContent)]);
    qa("ul.deleted-sets button")[0].click();
    qa("aside li.deleted button")[0].click();
    step([qa("aside li").map((li) => li.childNodes[1].nodeValue), q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [
        "There is no stretch set yet.",
        ["Everyday", "Legs and hips"],
    ]
    assert steps[1] == [["Everyday", "Legs and hips"], ""]
    assert workout_file.read_bytes() == before


def test_restore_keeps_a_set_picked_after_the_delete(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const pick = () => qa(".card.pick select")[0].value;
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Delete");          // the saved pick: Core takes it
    btn("Workout now").click();
    choose(qa(".card.pick select")[0], "Legs");
    await until(() => q("#status").textContent !== "Saving…", "the pick's answer");
    btn("restore").click();
    step(pick());
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["Legs"]


def test_discard_finds_the_saved_pick_by_the_set_after_a_rename(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        CLOSE_HELPERS
        + r"""
    const pick = () => qa(".card.pick select")[0].value;
    btn("Exercise sets").click();
    // The saved pick is renamed, and another set takes its old name.
    answers.push("Full body", "Full body, 30 min");
    menu(setItem("Full body, 30 min"), "Rename");
    menu(setItem("Legs"), "Rename");
    menu(setItem("Core"), "Duplicate");
    btn("Workout now").click();
    choose(qa(".card.pick select")[0], "Core (copy)");
    await until(() => q("#status").textContent !== "Saving…", "the pick's answer");
    btn("Exercise sets").click();
    setItem("Core (copy)").click();
    shutX().click();
    choice("Discard changes").click();
    btn("Workout now").click();
    step(pick());
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["Full body"]


def test_the_pick_holds_after_a_list_is_emptied_and_another_set_restored(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        CLOSE_HELPERS
        + r"""
    const pick = () => qa(".card.pick select")[1].value;
    btn("Stretch sets").click();
    q("aside .aside-actions button").click();
    btn("Workout now").click();
    choose(qa(".card.pick select")[1], "New stretch set");
    await until(() => q("#status").textContent !== "Saving…", "the pick's answer");
    btn("Stretch sets").click();
    menu(setItem("Everyday"), "Delete");
    menu(setItem("Legs and hips"), "Delete");
    shutX().click();
    choice("Discard changes").click();
    // Legs and hips was not the saved pick, and the pick names no set now.
    qa("ul.deleted-sets button")[1].click();
    btn("Workout now").click();
    step(pick());
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["Legs and hips"]


def test_the_page_comes_back_after_every_way_out_of_the_dialog(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + r"""
    const open = () => { setItem("Legs").click(); type(vals(rows()[1])[0], "0:50"); shutX().click(); };
    btn("Exercise sets").click();
    open();
    // Ctrl+S does nothing while the box is open.
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
    step([q("#status").textContent, !!dialog()]);
    q("#ask-close").click();                         // beside the box
    step([!!dialog(), q("#app").inert]);
    shutX().click();
    choice("Discard changes").click();
    step([!!dialog(), q("#app").inert, !!q(".closed-sheet")]);
    open();
    await save(choice("Save"));
    step([!!dialog(), q("#app").inert, !!q(".closed-sheet")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["● unsaved changes", True]
    assert steps[1] == [False, False]
    assert steps[2] == [False, False, True]
    assert steps[3] == [False, False, True]


def test_restore_picks_its_set_again_after_a_rename_and_after_chained_deletes(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    const pick = () => qa(".card.pick select")[0].value;
    const restore = (name) => qa("aside li.deleted").find((li) => li.querySelector("s").textContent === name).querySelector("button").click();
    btn("Exercise sets").click();
    // Deleted while picked: Core takes the pick, and is renamed.
    menu(setItem("Full body, 30 min"), "Delete");
    answers.push("Core2");
    menu(setItem("Core"), "Rename");
    restore("Full body, 30 min");
    btn("Workout now").click();
    step(pick());
    // Two deletes: Core2 took the pick, then Legs took it from Core2.
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Delete");
    menu(setItem("Core2"), "Delete");
    restore("Full body, 30 min");
    btn("Workout now").click();
    step(pick());
    // The other way round: the later one first, then the first.
    btn("Exercise sets").click();
    menu(setItem("Full body, 30 min"), "Delete");
    menu(setItem("Legs"), "Delete");
    restore("Legs");
    btn("Workout now").click();
    step(pick());
    // Legs is in the file, so its pick saves itself; Restore waits for that.
    await until(() => !saving && !pickSaving, "the pick's answer");
    btn("Exercise sets").click();
    restore("Full body, 30 min");
    btn("Workout now").click();
    step([pick(), q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[:3] == ["Full body, 30 min", "Full body, 30 min", "Legs"]
    assert steps[3][0] == "Full body, 30 min"


def test_a_new_set_in_an_emptied_list_takes_a_pick_that_names_no_set(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        CLOSE_HELPERS
        + r"""
    btn("Stretch sets").click();
    q("aside .aside-actions button").click();
    answers.push("Mine");
    menu(setItem("New stretch set"), "Rename");
    btn("Workout now").click();
    choose(qa(".card.pick select")[1], "Mine");
    await until(() => q("#status").textContent !== "Saving…", "the pick's answer");
    btn("Stretch sets").click();
    menu(setItem("Everyday"), "Delete");
    menu(setItem("Legs and hips"), "Delete");
    shutX().click();
    choice("Discard changes").click();
    btn("+ new stretch set").click();
    btn("Workout now").click();
    step(qa(".card.pick select")[1].value);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == ["New stretch set"]


@pytest.mark.parametrize("tab", ["Exercises", "Stretches"])
def test_discard_changes_puts_a_pool_back(
    workout_file, session_view, monkeypatch, tmp_path, tab
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + f"""
    btn("{tab}").click();
"""
        + r"""
    const discard = () => btn("Discard changes");
    const first = () => vals(rows()[0])[0].value;
    const was = first();
    step(!!discard());
    type(vals(rows()[0])[0], "9:59");
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[1])[0], "0:50");
    btn("Workout now").click();
"""
        + f"""
    btn("{tab}").click();
"""
        + r"""
    step([!!discard(), discard().title]);
    // No: nothing changes.
    window.confirm = () => false;
    discard().click();
    step(first());
    window.confirm = () => true;
    discard().click();
    step([first() === was, !!discard(), disk().disabled, others()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] is False
    assert steps[1] == [True, f"Put {tab} back as it was last saved"]
    assert steps[2] == "9:59"
    # Only the pool goes back: Legs is still unsaved.
    assert steps[3] == [True, False, True, "unsaved elsewhere: Legs"]
    assert workout_file.read_bytes() == before


def test_discard_on_a_pool_is_off_during_a_save_and_puts_back_what_sets_inherit(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + r"""
    const discard = () => btn("Discard changes");
    let release;
    const held = new Promise((r) => { release = r; });
    const realFetch = window.fetch;
    window.fetch = async (url, options) => {
      if (String(url) === "/api/doc" && options && options.method === "PUT") await held;
      return realFetch(url, options);
    };
    btn("Exercises").click();
    // A rename in the pool and a new time: a set's row inherits from it.
    const name = rows()[1].querySelector("input.name");
    const was = name.value;
    type(name, "renamed raises");
    type(vals(rows()[1])[0], "9:59");
    disk().click();
    step([q("#status").textContent, discard().disabled]);
    release();
    await until(() => q("#status").textContent !== "Saving…", "the save's answer");
    window.fetch = realFetch;
    type(vals(rows()[1])[0], "8:00");
    discard().click();
    // Back to what the save wrote, not to what the page first read.
    step([rows()[1].querySelector("input.name").value, vals(rows()[1])[0].value, disk().disabled]);
    // What a set inherits follows the pool back.
    const inherited = () => {
      btn("Exercise sets").click();
      setItem("Legs").click();
      const row = rows().find((tr) => tr.querySelector("input.name").value === "renamed raises");
      return row ? vals(row)[0].placeholder : null;
    };
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(rows()[2].querySelector("input.name"), "renamed raises");
    await save();
    const savedTime = inherited();
    btn("Exercises").click();
    type(vals(rows()[1])[0], "7:00");
    const changedTime = inherited();
    btn("Exercises").click();
    discard().click();
    step([savedTime, changedTime, inherited()]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == ["Saving…", True]
    assert steps[1] == ["renamed raises", "9:59", True]
    assert steps[2] == ["9:59", "7:00", "9:59"]


def test_a_restore_that_picks_a_saved_set_saves_the_pick_and_start_waits_for_it(
    workout_file, monkeypatch, tmp_path
):
    monkeypatch.setattr(_Starts, "starts", [])
    steps = run_page(
        workout_file,
        r"""
    const puts = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (options && options.method === "PUT") puts.push([String(url), JSON.parse(options.body).doc?.tonight?.exercise_set]);
      return realFetch(url, options);
    };
    const restore = (name) => qa("aside li.deleted").find((li) => li.querySelector("s").textContent === name).querySelector("button").click();
    btn("Exercise sets").click();
    // The saved pick is Full body, 30 min; Core takes it, then Legs.
    menu(setItem("Full body, 30 min"), "Delete");
    menu(setItem("Core"), "Delete");
    step(puts.length);
    // Core comes back and is picked again: a set the file holds.
    restore("Core");
    btn("Workout now").click();
    q("#start").click();
    await until(() => !q("#notice").hidden && !q("#start").textContent.includes("Starting"), "the start's answer");
    step([puts, q("#notice-text").textContent]);
    """,
        _NoSession(),
        monkeypatch,
        tmp_path,
        cls=_Starts,
    )
    # Delete alone saves nothing.
    assert steps[0] == 0
    puts, said = steps[1]
    # The pick went alone first, and Start sent the whole file only after it.
    assert puts == [["/api/doc", "Core"], ["/api/doc", "Core"]]
    assert said.startswith("Started.")
    started = store.loads(_Starts.starts[0].decode("utf-8"))
    assert started["tonight"]["exercise_set"] == "Core"
    assert "Full body, 30 min" not in [s["name"] for s in started["exercise_sets"]]


def test_a_new_set_that_takes_the_pick_leaves_it_unsaved_with_nothing_sent(
    workout_file, session_view, monkeypatch, tmp_path
):
    before = workout_file.read_bytes()
    steps = run_page(
        workout_file,
        CLOSE_HELPERS
        + r"""
    const puts = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (options && options.method === "PUT") puts.push(String(url));
      return realFetch(url, options);
    };
    btn("Stretch sets").click();
    q("aside .aside-actions button").click();
    answers.push("Mine");
    menu(setItem("New stretch set"), "Rename");
    menu(setItem("Everyday"), "Delete");
    menu(setItem("Legs and hips"), "Delete");
    shutX().click();
    choice("Discard changes").click();
    // The pick names no set; the new set takes it, and the file has no such set.
    btn("+ new stretch set").click();
    await sleep(100);
    btn("Workout now").click();
    step([qa(".card.pick select")[1].value, puts, q("#status").textContent, !!q("#pick-unsaved")]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [["New stretch set", [], "● unsaved changes", False]]
    assert workout_file.read_bytes() == before


# The first PUT of /api/doc waits until release() is called.
HOLD_FIRST_PUT = r"""
    let release;
    const gate = new Promise((r) => { release = r; });
    let held = 0;
    const heldFetch = window.fetch;
    window.fetch = async (url, options) => {
      if (options && options.method === "PUT" && url === "/api/doc" && !held++) await gate;
      return heldFetch(url, options);
    };
"""


def test_a_pick_moved_back_while_a_pick_is_saving_is_saved_after_it(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        HOLD_FIRST_PUT
        + r"""
    choose(qa(".card.pick select")[0], "Legs");
    step([saving, held]);
    // While Legs is on its way, the pick goes back to the one last saved,
    // as Discard, Restore or a new set can move it.
    const before = sameText(doc.tonight);
    doc.tonight.exercise_set = "Full body, 30 min";
    pickMoved(before);
    release();
    await until(() => !saving && !pickSaving, "both answers");
    step([q("#status").textContent.startsWith("Saved"), unsavedUnits().map((u) => u.name)]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [True, 1]
    assert steps[1] == [True, []]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["tonight"]["exercise_set"] == "Full body, 30 min"


def test_the_x_and_restore_wait_while_a_save_is_on_its_way(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + HOLD_FIRST_PUT
        + r"""
    window.confirm = () => true;
    btn("Exercise sets").click();
    menu(setItem("Core"), "Delete");
    setItem("Legs").click();
    const restore = () => q("aside li.deleted button");
    const bar = () => q(".others button.link");
    step([shutX().disabled, restore().disabled]);
    btn("Workout now").click();
    choose(qa(".card.pick select")[0], "Legs");
    btn("Exercise sets").click();
    step([saving, shutX().disabled, restore().disabled]);
    // Clicked or called, they change nothing while the pick is saving.
    shutX().click();
    closeUnit(openUnit());
    restoreDeleted(unsavedUnits().find((u) => u.deleted));
    step([!!dialog(), !!q(".closed-sheet"), exerciseSets().some((s) => s.name === "Core")]);
    release();
    await until(() => !saving && !pickSaving, "the pick's answer");
    step([shutX().disabled, restore().disabled]);
    restore().click();
    step(exerciseSets().some((s) => s.name === "Core"));
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [False, False]
    assert steps[1] == [True, True, True]
    assert steps[2] == [False, False, False]
    assert steps[3] == [False, False]
    assert steps[4] is True


def test_the_close_dialogs_save_waits_for_a_pick_on_its_way(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        UNIT_HELPERS
        + CLOSE_HELPERS
        + HOLD_FIRST_PUT
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "90");
    shutX().click();
    // A pick starts saving while the box is open (in the page, a pick that
    // waited for another save can).
    doc.tonight.exercise_set = "Core";
    savePickSoon();
    step([!!dialog(), saving, held]);
    choice("Save").click();
    await sleep(200);
    // It waits: the set is still open, and nothing was lost.
    step([!!q(".closed-sheet"), saving, unsavedUnits().map((u) => u.name)]);
    release();
    await until(() => !!q(".closed-sheet"), "the set to close");
    await until(() => !saving && !pickSaving, "the answers");
    step([q("#notice-text").textContent.startsWith("Saved: Legs"), unsavedUnits().map((u) => u.name)]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps[0] == [True, True, 1]
    assert steps[1][0] is False and steps[1][1] is True
    assert "Legs" in steps[1][2]
    assert steps[2] == [True, []]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["tonight"]["exercise_set"] == "Core"
    assert _named(doc["exercise_sets"], "Legs")["rows"][0]["time"] == "1:30"


# --- The X: Stop HomeGym ----------------------------------------------------------


@pytest.mark.parametrize("change", [False, True])
def test_the_x_stops_and_asks_only_about_unsaved_changes(
    workout_file, tmp_path, monkeypatch, session_view, change
):
    body = """
    const asked = [];
    let answer = false;
    window.confirm = (text) => { asked.push(text); return answer; };
    const last = qa(".bar .right button").pop();
    step([last.id, last.getAttribute("aria-label")]);
    if (CHANGE) {
      btn("Exercise sets").click();
      type(vals(rows()[0])[0], "9:59");
      q("#quit").click();
      await sleep(300);
      // The answer was no: still here, with the change.
      step([!!q(".bar"), asked.length, asked[0].startsWith("Stop without saving?")]);
      answer = true;
    }
    q("#quit").click();
    await until(() => q(".stopped-page"), "the last page");
    step([q(".stopped-page").textContent, asked.length]);
    """.replace(
        "CHANGE", "true" if change else "false"
    )
    before = workout_file.read_bytes()
    with _editor(workout_file, body, session_view, monkeypatch) as server:
        steps = _browse(server.url, tmp_path)
        assert server.quit_asked.is_set()
    assert steps[0] == ["quit", "Stop HomeGym"]
    if change:
        assert steps[1] == [True, 1, True]
    # On a port of its own this is an editor beside the main one.
    assert steps[-1] == [
        "This editor is stopped.You can close this tab.",
        2 if change else 0,
    ]
    assert workout_file.read_bytes() == before


# --- An editor started again under the page --------------------------------------


class _StartedAgain(edit.EditServer):
    """From the page's view an editor that is stopped and started again right
    after the page has read the file: the token is a new one. With ``other``,
    the new editor is that of another folder, with a file of its own."""

    other: Path | None = None

    def load(self) -> dict:
        answer = super().load()
        if not getattr(self, "again", False):
            self.again = True
            self.token = "a-new-token"
            if type(self).other is not None:
                self.path = type(self).other
        return answer


# Every request the page sends that is not only a read.
COUNT_POSTS = r"""
    const posts = [];
    const realFetch = window.fetch;
    window.fetch = (url, options) => {
      if (options && options.method && options.method !== "GET") posts.push(String(url));
      return realFetch(url, options);
    };
"""


def test_a_disk_saves_to_an_editor_that_was_started_again(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        COUNT_POSTS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "9:59");
    await save();
    step([q("#notice-text").textContent.startsWith("Saved: Legs"), isDirty(), [...posts]]);
    // The page has the new token now: the next save is one request.
    posts.length = 0;
    type(vals(rows()[0])[0], "9:58");
    await save();
    step([isDirty(), posts]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_StartedAgain,
    )
    assert steps == [
        [True, False, ["/api/doc", "/api/doc"]],
        [False, ["/api/doc"]],
    ]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert _named(doc["exercise_sets"], "Legs")["rows"][0]["time"] == "9:58"


def test_the_pick_and_the_settings_save_to_an_editor_started_again(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        PICK_HELPERS
        + r"""
    choose(pickOf(0), "Core");
    await settled();
    await until(() => !isDirty(), "the pick saved");
    step(q("#notice").hidden);
    token = "an old one";
    q("#gear").click();
    type(q("#set-fallback_interval"), "1:11");
    await save();
    step(isDirty());
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_StartedAgain,
    )
    assert steps == [True, False]
    doc = store.loads(workout_file.read_text("utf-8"))
    assert doc["tonight"]["exercise_set"] == "Core"
    assert "1:11" in _settings_file(workout_file).read_text("utf-8")


def test_the_editor_of_another_folder_gets_no_save_and_the_changes_stay(
    workout_file, session_view, monkeypatch, tmp_path
):
    # The same bytes: the version alone would let the save through.
    other = tmp_path / "other" / "workouts.json"
    other.parent.mkdir()
    before = workout_file.read_bytes()
    other.write_bytes(before)
    monkeypatch.setattr(_StartedAgain, "other", other)
    steps = run_page(
        workout_file,
        COUNT_POSTS
        + r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    type(vals(rows()[0])[0], "9:59");
    await save();
    step(q("#notice-text").textContent);
    step([vals(rows()[0])[0].value, q("#status").textContent, disk().disabled, posts]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_StartedAgain,
    )
    assert steps[0].startswith("Not saved: the editor refused this page. ")
    assert str(other) in steps[0] and str(workout_file) in steps[0]
    assert "lost" not in steps[0]
    assert steps[1] == ["9:59", "● unsaved changes", False, ["/api/doc"]]
    assert workout_file.read_bytes() == before == other.read_bytes()


def test_an_idle_page_does_not_take_in_the_file_of_another_folder(
    workout_file, session_view, monkeypatch, tmp_path
):
    other = tmp_path / "other" / "workouts.json"
    other.parent.mkdir()
    other.write_bytes(workout_file.read_bytes())
    monkeypatch.setattr(_StartedAgain, "other", other)
    steps = run_page(
        workout_file,
        r"""
    // What the page does by itself when a session has written new times.
    await readNewTimes();
    step([q(".fatal").textContent, docPath]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_StartedAgain,
    )
    text, shown = steps[0]
    assert text.startswith("This is another workout file.")
    assert str(other) in text and "reload the page" in text
    assert shown == str(workout_file)


def test_the_x_is_not_sent_again_by_itself(
    workout_file, session_view, monkeypatch, tmp_path
):
    body = (
        COUNT_POSTS
        + r"""
    q("#quit").click();
    await until(() => !q("#notice").hidden, "the notice");
    step([q("#notice-text").textContent.includes("Press ✕ once more"), posts.length]);
    await until(() => !q("#quit").disabled, "the X to be on");
    q("#quit").click();
    await until(() => q(".stopped-page"), "the last page");
    step(posts);
    """
    )
    with _editor(
        workout_file, body, session_view, monkeypatch, cls=_StartedAgain
    ) as server:
        steps = _browse(server.url, tmp_path)
        assert server.quit_asked.is_set()
    assert steps == [[True, 1], ["/api/quit", "/api/quit"]]


# --- What the last session changed ----------------------------------------------


def _session_wrote(path: Path, **more) -> None:
    """A session ends: a new time for the first exercise of Legs, and the
    message about it."""
    before = path.read_bytes()
    doc = store.loads(before.decode("utf-8"))
    row = _named(doc["exercise_sets"], "Legs")["rows"][0]
    row["time"] = "9:05"
    _write(path, doc)
    session_message.leave(
        {
            "id": "one",
            "at": time.time(),
            "file": str(path),
            "changed": [{"name": "dips", "where": "Legs", "from": 540, "to": 545}],
            "remarks": [],
            "not_saved": [],
            "failure": None,
            "before": edit.version_of(before),
            "after": edit.version_of(path.read_bytes()),
            **more,
        }
    )


class _SessionEnds(edit.EditServer):
    """An editor whose page is open when a session ends: the second time the
    page asks about the session, it has just written its times."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asks = 0

    def session_running(self) -> bool:
        self.asks += 1
        if self.asks == 2:
            _session_wrote(self.path)
        return False


def test_the_message_is_there_when_the_page_loads(
    workout_file, session_view, monkeypatch, tmp_path
):
    _session_wrote(workout_file)
    steps = run_page(
        workout_file,
        r"""
    await until(() => q("#session-ok"), "the message");
    step(q("#session-text").textContent);
    step(!!q("#session-behind"));
    btn("Exercise sets").click();
    step(q("#session-text").textContent);
    q("#session-ok").click();
    step(q("#session-message").hidden);
    for (let i = 0; i < 50; i++) {
      if (!(await (await fetch("/api/session")).json()).message) break;
      await new Promise((r) => setTimeout(r, 50));
    }
    step((await (await fetch("/api/session")).json()).message);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    said = "Changed in the session, for next time: dips 9:00 → 9:05"
    assert steps == [said, False, said, True, None]


def test_an_open_page_with_nothing_unsaved_reads_the_new_times(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    await checkSession();
    await until(() => q("#session-ok") && doc.exercise_sets.find((x) => x.name === "Legs").rows[0].time === "9:05", "the new times");
    step(q("#session-text").textContent);
    step([editPage, exerciseSets()[ei].name, q("#status").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_SessionEnds,
    )
    assert steps[0] == "Changed in the session, for next time: dips 9:00 → 9:05"
    assert steps[1] == ["esets", "Legs", ""]


def test_an_open_page_with_unsaved_changes_keeps_them_and_asks_at_the_save(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    btn("Exercise sets").click();
    setItem("Legs").click();
    rows()[0].querySelector("td.flag input").click();
    await checkSession();
    step(q("#session-text").textContent);
    step(q("#status").textContent);
    q("#session-ok").click();
    await save();
    step(q("#notice-text").textContent);
    await save(btn("Save mine over it (drops the new times)"));
    step(q("#status").textContent);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_SessionEnds,
    )
    assert "You have unsaved changes" in steps[0]
    assert steps[1] == "● unsaved changes"
    # Remembered after OK.
    assert steps[2].startswith(
        "Not saved: a session has ended and saved new times for next time. "
        "dips 9:00 → 9:05Pick one:"
    )
    assert "Reload the file (discards your changes here)" in steps[2]
    assert steps[3].startswith("Saved")
    legs = _named(store.loads(workout_file.read_text("utf-8"))["exercise_sets"], "Legs")
    assert legs["rows"][0].get("time") != "9:05"


def test_a_failed_save_is_an_error_with_the_times(
    workout_file, session_view, monkeypatch, tmp_path
):
    lost = {"name": "dips", "where": "Legs", "from": 540, "to": 545, "reason": None}
    _session_wrote(
        workout_file,
        changed=[],
        not_saved=[lost],
        failure="disk full",
        before=None,
        after=None,
    )
    steps = run_page(
        workout_file,
        r"""
    await until(() => q("#session-ok"), "the message");
    step([q("#session-message").className, q("#session-text").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [
        [
            "error",
            "The new times for next time were not saved: disk full. "
            "Nothing was written.You had set: dips 9:00 → 9:05",
        ]
    ]


def test_a_training_that_was_not_recorded_is_an_error(
    workout_file, session_view, monkeypatch, tmp_path
):
    said = "This training was not recorded: disk full."
    _session_wrote(workout_file, changed=[], before=None, after=None, log=said)
    steps = run_page(
        workout_file,
        r"""
    await until(() => q("#session-ok"), "the message");
    step([q("#session-message").className, q("#session-text").textContent]);
    """,
        session_view,
        monkeypatch,
        tmp_path,
    )
    assert steps == [["error", said]]


def test_a_field_being_typed_in_is_not_lost_to_the_new_times(
    workout_file, session_view, monkeypatch, tmp_path
):
    steps = run_page(
        workout_file,
        r"""
    advanced(true);
    btn("Workout now").click();
    const scale = q(".scale input");
    scale.focus();
    scale.value = "0.5";
    await checkSession();
    step([q(".scale input") === scale, scale.value, q("#session-behind").textContent]);
    scale.value = "1";
    scale.blur();
    await checkSession();
    await until(() => q("#session-ok") && !q("#session-behind"), "the new times");
    step(exerciseSets().find((x) => x.name === "Legs").rows[0].time);
    """,
        session_view,
        monkeypatch,
        tmp_path,
        cls=_SessionEnds,
    )
    assert steps[0][:2] == [True, "0.5"]
    assert steps[0][2].startswith("This page still shows the old times.")
    assert steps[1] == "9:05"
