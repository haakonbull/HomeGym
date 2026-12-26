"""The editor page module: one self-contained HTML document.

The page may talk to the editor server and nothing else, and it may never make
a sound or keep anything in the browser: those are checked on the text of the
page itself, so a later change cannot slip one in.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from homegym import editor_page
from homegym.content import normalize_name
from homegym.namecell import NameCellError, parse_name_cell
from homegym.editor_page import render_editor_page

PAGE = render_editor_page("test-token")


def test_the_page_is_one_html_document_with_the_token_in_a_meta_tag():
    assert PAGE.startswith("<!DOCTYPE html>")
    assert PAGE.rstrip().endswith("</html>")
    assert '<meta name="edit-token" content="test-token">' in PAGE


def test_the_token_is_escaped_so_it_cannot_break_out_of_the_tag():
    page = render_editor_page('"><script>alert(1)</script>')
    assert "<script>alert(1)" not in page
    assert 'content="&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;"' in page


@pytest.mark.parametrize(
    "forbidden",
    [
        # sound
        "speechSynthesis",
        "SpeechSynthesis",
        "<audio",
        "new Audio",
        "AudioContext",
        # storage in the browser
        "localStorage",
        "sessionStorage",
        "indexedDB",
        "document.cookie",
        "caches.open",
        # anything fetched from outside
        "http://",
        "https://",
        "<script src",
        "<link",
        "@import",
        "XMLHttpRequest",
        "WebSocket",
        "EventSource",
        "sendBeacon",
        "import(",
    ],
)
def test_the_page_has_no_sound_no_storage_and_nothing_external(forbidden):
    assert forbidden not in PAGE


def test_every_request_the_page_makes_goes_to_the_editor_api():
    # ask() passes its own path on to fetch, so its callers are held to the
    # same: a path written out where the request is made.
    wrapper = PAGE[PAGE.index("async function ask(url, options = {})") :]
    wrapper = wrapper[: wrapper.index("\n}\n")]
    assert wrapper.count("fetch(") == wrapper.count("fetch(url, {") == 1
    page = PAGE.replace(wrapper, "")
    calls = re.findall(r"\b(?:fetch|ask)\((?!\))", page)
    targets = re.findall(r'\b(?:fetch|ask)\(\s*"([^"]*)"', page)
    assert calls, "the page must load the document"
    assert len(targets) == len(calls), "every fetch names its path as a literal"
    assert set(targets) == {
        "/",
        "/api/doc",
        "/api/session",
        "/api/message-read",
        "/api/start",
        "/api/quit",
        "/api/voices",
        "/api/settings",
        "/api/download",
        "/api/stretch-unit",
        "/api/voice-check",
        "/api/stats",
    }


def test_a_save_gives_up_after_fifteen_seconds():
    # The notice takes its number from this, so it says «within 15 seconds».
    assert "let saveTimeoutMs = 15000;" in PAGE
    # Through ask(): the three saves and the voice check.
    assert PAGE.count("limited: true") == 4
    assert "options.limited ? { signal: saveSignal() }" in PAGE
    # Itself, Start, the session, Stop HomeGym and the page read for its token.
    assert PAGE.count("signal: saveSignal()") == 5


def test_workout_now_warns_of_a_second_training_log():
    # A user who never opens Stats must see it too (test_stats_page.py).
    page = PAGE[PAGE.index("function renderWorkoutPage(") :]
    assert "logNoteLine()" in page[: page.index("\n}\n")]


def test_the_styles_fetch_nothing():
    assert re.findall(r"url\(([^)]*)\)", PAGE) == []


def test_the_page_says_what_a_running_session_means_for_a_save():
    assert "A session is running. Changes apply from the next session." in PAGE


def test_start_saves_first_and_sends_the_start_nothing_but_the_token():
    start = PAGE[PAGE.index("async function startWorkout()") :]
    start = start[: start.index("\n}\n")]
    # Saved first, with the same checks as Save; started only when it went
    # through.
    assert "if (!(await save())) return;" in start
    assert start.index("await save()") < start.index('fetch("/api/start"')
    # A POST with the token and no body: nothing from the page reaches the
    # command. The signal only makes the page stop waiting after a while.
    assert (
        'fetch("/api/start", { method: "POST", signal: saveSignal(), '
        'headers: { "X-Edit-Token": token } })' in start
    )
    # Refused by an editor that was started again: the user presses once more.
    assert start.count("/api/start") == 1
    assert "body:" not in start


def test_start_is_off_while_a_session_runs():
    button = PAGE[PAGE.index("function startButton()") :]
    button = button[: button.index("\n}\n")]
    assert "disabled: off" in button
    assert "const off = sessionRunning || starting;" in button
    assert 'const SESSION_RUNNING = "A session is running";' in PAGE


def test_the_x_asks_only_about_unsaved_changes_and_sends_only_the_token():
    stop = PAGE[PAGE.index("async function quitHomeGym()") :]
    stop = stop[: stop.index("\n}\n")]
    assert stop.count("confirm(") == 1
    assert "if (isDirty() && !confirm(`Stop without saving?" in stop
    assert (
        'fetch("/api/quit", { method: "POST", signal: saveSignal(), '
        'headers: { "X-Edit-Token": token } })' in stop
    )
    assert stop.count("/api/quit") == 1
    assert "body:" not in stop


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_script_is_valid_javascript(tmp_path):
    script = tmp_path / "editor.js"
    script.write_text(editor_page._JS + editor_page.STATS_JS, encoding="utf-8")
    result = subprocess.run(
        ["node", "--check", str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


# --- The name grammar: the page reads a cell exactly as the reader does ------------

# Each cell is read by namecell.py and by the page's port of it: both must give
# the same parts with the same chances, or both refuse the cell.
NAME_CELLS = [
    "dips",
    "a // b",
    "a // b 1.0",
    "a // b 3",
    "a // b 100%",
    "a // b 0%",
    "a 0.3 // b",
    "a 30% // b",
    "a 99.9% // b",
    "a 0.5 // b 0.5",
    "a 0.7 // b 0.7",
    "a 0.5 // b 0.4",
    "a 0.2 // b 0.3 // c // d",
    "a && b // c",
    "a && b 0.4 // c",
    "a // 0.5",
    "rest 0.5",
    "incline 30 deg // rows",
    "round 3 // round 2.5",
    "a .5 // b",
    "a 5. // b",
    "a 0.5e0 // b",
    "a 5e-1 // b",
    "a 1_0% // b",
    "a 0.1_5 // b",
    "a 1__0% // b",
    "a +0.5 // b",
    "a -0.5 // b",
    "a nan% // b",
    "a inf% // b",
    "a 0.5% // b",
    "foam roller on calf [left side // right side]",
    "foam roller on calf [left side && right side]",
    "x [a 0.7 // b]",
    "x [a 1.0 // b]",
    "x [a && b 0.5]",
    "x [a // b] // c",
    "[a // b] [c // d]",
    "x ] [ a // b",
    "x [a // b && c]",
    "x [a b]",
    "x [a // ]",
    "x [a // b] 0.5",
    "x [0.5 // b]",
    "x [a // b",
    " a  //  b ",
    "a//b",
    "a /// b",
    "",
    "   ",
    "a &&",
    "&& a",
    "Two  Dips",
    "a\u00a0// b 0.5",
    "a // b\u00a00.5",
    "a //\u3000b",
    "a\ufeff // b",
    "a\x1c// b 0.5",
]


def _read_by_the_reader(text):
    try:
        cell = parse_name_cell(text)
    except NameCellError:
        return None
    return [[list(a.parts), round(a.probability, 12)] for a in cell.alternatives]


_HARNESS = r"""
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const cells = input.cells.map((t) => {
  const c = parseCell(t);
  return c.error ? null : c.alts.map((a) => [a.parts, a.p]);
});
process.stdout.write(JSON.stringify({ cells, names: input.names.map(normName) }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_reads_a_name_cell_exactly_as_the_reader_does(tmp_path):
    script = tmp_path / "namecell.js"
    script.write_text(editor_page._NAMECELL_JS + _HARNESS, encoding="utf-8")
    result = subprocess.run(
        ["node", str(script)],
        input=json.dumps({"cells": NAME_CELLS, "names": NAME_CELLS}),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    page = json.loads(result.stdout)
    by_page = [
        None if c is None else [[parts, round(p, 12)] for parts, p in c]
        for c in page["cells"]
    ]
    differ = [
        (text, reader, mine)
        for text, reader, mine in zip(
            NAME_CELLS, map(_read_by_the_reader, NAME_CELLS), by_page
        )
        if reader != mine
    ]
    assert differ == []
    assert page["names"] == [normalize_name(text) for text in NAME_CELLS]


def _function(name):
    """The source of one top-level function of the page's script."""
    start = editor_page._JS.index(f"function {name}(")
    return editor_page._JS[start : editor_page._JS.index("\n}\n", start) + 3]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_new_exercise_set_starts_with_the_first_exercise_of_the_open_set(tmp_path):
    cases = [
        ({"rows": [{"name": "Warm up"}, {"name": "Squats"}]}, "Warm up"),
        # Name only: the time comes from the pool.
        ({"rows": [{"name": "Warm up", "time": "0:20"}]}, "Warm up"),
        # Found as the reader finds it, and kept as written.
        ({"rows": [{"name": "warm  UP"}]}, "warm  UP"),
        # Not one name of the pool: a blank row.
        ({"rows": [{"name": "prepare"}]}, ""),
        ({"rows": [{"name": "Warm up // Squats"}]}, ""),
        ({"rows": [{"name": " "}]}, ""),
        ({"rows": [{}]}, ""),
        ({"rows": []}, ""),
        (None, ""),  # there is no set yet
    ]
    script = tmp_path / "first_row.js"
    script.write_text(
        editor_page._NAMECELL_JS
        + 'const norm = (s) => normName(String(s ?? ""));\n'
        + 'const blank = (v) => v == null || String(v).trim() === "";\n'
        + "const exercisePool = () => "
        + '[{ name: "Warm up", time: "2:00" }, { name: "Squats" }];\n'
        + _function("lookup")
        + _function("firstExerciseRow")
        + f"const sets = {json.dumps([s for s, _ in cases])};\n"
        + "console.log(JSON.stringify("
        + "sets.map((s) => firstExerciseRow(s ?? undefined))));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [{"name": name} for _, name in cases]


def test_the_table_covers_both_refused_and_read_cells():
    read = [text for text in NAME_CELLS if _read_by_the_reader(text) is not None]
    assert 10 < len(read) < len(NAME_CELLS) - 10


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_times_a_session_saved_are_told_in_few_words(tmp_path):
    def change(name, before, after, where="Legs"):
        return {"name": name, "where": where, "from": before, "to": after}

    many = [change(f"e{i}", 60, 60 + i) for i in range(1, 8)]
    script = tmp_path / "session_times.js"
    script.write_text(
        "const h = (tag, attrs, ...kids) => "
        + "({ textContent: kids.join(''), toString() { return this.textContent; } });\n"
        + "let version = 'v1', missed = [];\n"
        + _function("fmt")
        + "".join(
            line + "\n"
            for line in editor_page._JS.splitlines()
            if line.startswith(("const timeChange", "const dotted", "const FEW_TIMES"))
        )
        + _function("someTimes")
        + _function("missedTimes")
        + _function("changedBySession")
        + f"const many = {json.dumps(many)};\n"
        + "const text = (list) => someTimes(list).filter(Boolean).join('');\n"
        + "const out = [text(many.slice(0, 1)), text(many.slice(0, 3)), text(many)];\n"
        # Two sessions moved the same time: said once, from first to last.
        + f"missed = [{{before: 'v1', after: 'v2', changed: {json.dumps([change('a', 60, 65)])}}},"
        + f" {{before: 'v2', after: 'v3', changed: {json.dumps([change('a', 65, 70)])}}}];\n"
        + "out.push(text(missedTimes()), changedBySession('v3'), changedBySession('v4'));\n"
        + "missed.shift(); out.push(changedBySession('v3'));\n"
        + "console.log(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    one, three, seven, twice, by_session, by_both, unseen = json.loads(result.stdout)
    assert one == "e1 1:00 → 1:01"
    assert three == "e1 1:00 → 1:01 · e2 1:00 → 1:02 · e3 1:00 → 1:03"
    assert seven == three + " and 4 more"
    assert twice == "a 1:00 → 1:10"
    assert by_session == "a session has ended and saved new times for next time"
    assert "another window or program may have saved too" in by_both
    assert unseen == by_both


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_when_the_page_reads_a_sessions_new_times(tmp_path):
    # Each case: what is unsaved, the page's version and read time, then the
    # message of each poll; and what it did: messages shown, times read, missed.
    def message(name, after="v2", at=20):
        return {"id": name, "after": after, "at": at}

    one, two = message("one"), message("two", "v3", 30)
    cases = [
        (False, "v1", 10, [one], ["one"], 1, 0),
        (True, "v1", 10, [one, one], ["one"], 0, 1),
        (True, "v1", 10, [one, two], ["one", "two"], 0, 2),
        # The page has them already: read after the session, or saved since.
        (True, "v2", 25, [one], ["one"], 0, 0),
        (True, "v9", 25, [one], ["one"], 0, 0),
        # Nothing was written, so there is nothing to read.
        (False, "v1", 10, [message("bad", None)], ["bad"], 0, 0),
        # Read in another tab: the box goes, the times are still missed.
        (True, "v1", 10, [one, None], ["one", None], 0, 1),
        # Gone at one poll and back at the next: missed once.
        (True, "v1", 10, [one, None, one], ["one", None, "one"], 0, 1),
    ]
    script = tmp_path / "take_message.js"
    script.write_text(
        "let sessionMessage, sessionMessageRead, missed, version, docReadAt;\n"
        "let dirty, shown, reads;\n"
        "const nothingGoesOn = () => !dirty, $ = () => null;\n"
        "const readNewTimes = () => { reads++; missed = []; };\n"
        "const drawSessionBox = () => shown.push(sessionMessage && sessionMessage.id);\n"
        + _function("takeSessionMessage")
        + f"const cases = {json.dumps([c[:4] for c in cases])};\n"
        + "console.log(JSON.stringify(cases.map(([d, v, at, polls]) => {\n"
        "  dirty = d; version = v; docReadAt = at; shown = []; reads = 0;\n"
        "  sessionMessage = null; sessionMessageRead = null; missed = [];\n"
        "  polls.forEach(takeSessionMessage);\n"
        "  return [shown, reads, missed.length];\n"
        "})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [list(c[4:]) for c in cases]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_field_in_use_keeps_the_page_from_reading_the_file(tmp_path):
    line = next(
        line
        for line in editor_page._JS.splitlines()
        if line.startswith("const nothingGoesOn")
    )
    script = tmp_path / "typing.js"
    script.write_text(
        "const isDirty = () => false;\n"
        "let saving, pickSaving, starting, switchingUnit, readingNewTimes, tag, bad;\n"
        "const document = { get activeElement() {\n"
        "  return tag && { matches: (s) => s.replace(/:not\\(.*?\\)/, '').split(', ').includes(tag) }; } };\n"
        "const $ = (s) => s === '.scale input.bad' ? bad : null;\n"
        + _function("typing")
        + line
        + "\nconst out = ['input', 'select', 'textarea', 'body', 'button', null]\n"
        "  .map((t) => { tag = t; return nothingGoesOn(); });\n"
        "tag = 'body'; bad = {}; out.push(nothingGoesOn());\n"
        "console.log(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [False] * 3 + [True] * 3 + [False]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", ["save", "savePick"])
def test_a_refused_save_goes_on_until_it_can_say_what_changed(tmp_path, name):
    # The reason comes at once, the save (so also the disks) ends only when the
    # session has been asked, and the whole notice comes in that same step.
    js = editor_page._JS
    start = js.index(f"async function {name}(")
    source = js[start : js.index("\n}\n", start) + 3]
    script = tmp_path / "refused.js"
    script.write_text(
        "let saving = false, pickQueued = false, sessionRunning = false, pickNotice;\n"
        "let version = 'v1', missed = [];\n"
        "const doc = { tonight: {} }, saved = { doc: { json: '{}' } }, log = [];\n"
        "const h = (tag, attrs, ...kids) => kids.flat(9).join('');\n"
        "const W = (x) => x, SESSION_NOTE = '';\n"
        "const $ = () => ({ firstChild: null });\n"
        "const yes = () => true, no = () => false, nothing = () => {};\n"
        "const isDirty = yes, unitUnsaved = yes, docUnsaved = yes;\n"
        "const settingsUnsaved = no, updateSaveBars = nothing, saveSignal = nothing;\n"
        "const unitOf = nothing, docSnapshot = nothing, sameText = nothing;\n"
        "const toSave = () => doc, setStatus = nothing;\n"
        "const ask = async () => ({ status: 409 });\n"
        "const readBody = async () => ({ json: { version: 'v2' }, text: '' });\n"
        "const notice = (kind, ...kids) => log.push([saving, kids.flat(9).join('')]);\n"
        "const finishSave = () => { saving = false; log.push('ended'); };\n"
        "const checkSession = async () => {\n"
        "  log.push('asks'); await null; missed = ['dips']; log.push('answer'); };\n"
        "const missedTimes = () => missed, someTimes = (x) => x;\n"
        "const changedBySession = () => 'a session has ended';\n"
        + source
        + f"{name}().then((ok) => console.log(JSON.stringify([ok, log])));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    ok, log = json.loads(result.stdout)
    assert ok is False
    (first_saving, first), *between, (last_saving, last) = log
    assert between == ["asks", "answer", "ended"]
    assert first_saving is True and last_saving is False
    assert "saved: the workout file changed after this page read it" in first
    assert "saved: a session has ended" in last and "dips" in last
