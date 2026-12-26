"""What the Stats page says, word for word: its own JavaScript run in node on
a small stand-in for the page's elements. No browser."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess

import pytest

from homegym import editor_page
from homegym.log import SessionLog
from homegym.stats import read_stats

NOW = dt.datetime(2026, 12, 23, 12, 0)
DAY = dt.timedelta(days=1)

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

STAND_IN = r"""
class El {
  constructor(tag) { this.tag = tag; this.nodeType = 1; this.kids = []; this.attrs = {}; this.className = ""; }
  replaceChildren(...kids) { this.kids = kids; }
  set textContent(text) { this.kids = [text]; }
  append(...kids) { this.kids.push(...kids); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener() {}
  get textContent() { return this.kids.map((k) => (typeof k === "string" ? k : k.textContent)).join(""); }
  all(tag) { return this.kids.flatMap((k) => (typeof k === "string" ? [] : [...(k.tag === tag ? [k] : []), ...k.all(tag)])); }
}
const document = { createElement: (tag) => new El(tag) };
let perWeek, sessionsCounted;
let logNote = null, unit = "week";
const stretchUnit = () => unit;
"""


def _own(name: str) -> str:
    """A function of the page itself, by its name."""
    found = re.search(
        rf"^(async )?function {name}\(.*?^}}$", editor_page._JS, re.S | re.M
    )
    return found.group(0) + "\n"


def said(tmp_path, stats, unit="week", note=None):
    """The page's paragraphs, and the rows of its table as (classes, text)."""
    script = tmp_path / "stats.js"
    script.write_text(
        STAND_IN
        + _own("h")
        + _own("logNoteLine")
        + editor_page.STATS_JS
        + f"""
unit = {json.dumps(unit)}; logNote = {json.dumps(note)};
const root = new El("div");
root.append(...statsContent({json.dumps(stats)}).filter(Boolean));
console.log(JSON.stringify({{
  text: root.kids.filter((k) => k.tag !== "table").map((p) => p.textContent),
  rows: root.all("tr").map((tr) => tr.kids.map((c) => [c.className, c.textContent])),
}}));
""",
        encoding="utf-8",
    )
    run = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert run.returncode == 0, run.stderr
    found = json.loads(run.stdout)
    return found["text"], found["rows"]


def log_with(tmp_path, days_ago):
    db = tmp_path / "log.sqlite3"
    for days in days_ago:
        log = SessionLog(db)
        log.start("Legs", NOW - days * DAY)
        log.record_exercise("squats", NOW - days * DAY)
    return db


def loaded(tmp_path, fetch):
    """What loadStats puts on the page and tells a screen reader, when
    ``fetch`` (JavaScript) is the editor's answer."""
    script = tmp_path / "load.js"
    script.write_text(
        STAND_IN
        + "".join(_own(name) for name in ("h", "logNoteLine", "readBody"))
        + editor_page.STATS_JS
        + f"""
globalThis.fetch = {fetch};
const box = new El("div"), status = new El("div");
loadStats(box, status).then(() => console.log(JSON.stringify([
  box.kids.map((k) => k.textContent), status.textContent, [perWeek, sessionsCounted]])));
""",
        encoding="utf-8",
    )
    run = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_a_screen_reader_is_told_the_first_sentence_only(tmp_path):
    stats = read_stats(log_with(tmp_path, [40, *range(1, 14)]), NOW)
    answer = json.dumps(json.dumps(stats))
    shown, status, known = loaded(
        tmp_path, f"async () => ({{ ok: true, text: async () => {answer} }})"
    )
    assert status == shown[0] == "You train about 3.3 times a week (last 28 days)."
    assert len(shown) == 6
    assert known == [3.25, 13]  # the Frequency column counts with the same


@pytest.mark.parametrize(
    "fetch, why",
    [
        (
            'async () => { throw new TypeError("no answer"); }',
            "The editor does not answer. It may have been closed: start it again.",
        ),
        (
            'async () => ({ ok: false, status: 500, text: async () => "{}" })',
            "The editor answered 500.",
        ),
    ],
)
def test_an_editor_that_gives_no_stats_is_said_plainly(tmp_path, fetch, why):
    shown, status, _ = loaded(tmp_path, fetch)
    assert shown == [f"The stats could not be read. {why}"]
    assert status == shown[0]


def test_the_history_is_a_plain_link(tmp_path):
    script = tmp_path / "link.js"
    script.write_text(
        STAND_IN
        + _own("h")
        + editor_page.STATS_JS
        + "const [a] = historyLink().all('a');"
        + "console.log(JSON.stringify([a.textContent, a.attrs.href]));",
        encoding="utf-8",
    )
    run = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == ["Training history", "/history"]


HOW = (
    "A session counts when you finished at least one exercise in it. Sessions "
    "that start less than 3 hours apart count as one. In a new log, the days "
    "since your first session are counted, and at least 7."
)


def test_a_log_with_sessions(tmp_path):
    db = log_with(tmp_path, [40, 27, 26, 12, 9, 8, 1, 1.25, 0])
    text, rows = said(tmp_path, read_stats(db, NOW))
    assert text == [
        "You train about 2 times a week (last 28 days).",
        "How often each stretch comes is worked out from this number.",
        "8 sessions on 7 days:",
        HOW,
        "Training history",
    ]
    assert [cell[1] for cell in rows[0]] == [
        *("Week of", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Sessions")
    ]
    assert [row[0][1] for row in rows[1:]] == [
        *("23 Nov", "30 Nov", "7 Dec", "14 Dec", "21 Dec")
    ]
    assert [row[-1] for row in rows[1:]] == [["sum", n] for n in "20123"]
    assert rows[1][1:4] == [["outside", ""]] * 3
    assert rows[5][1:5] == [
        ["", "21"],
        ["trained", "22 ✓2, 2 sessions"],
        ["trained today", "23 ✓, 1 session, today"],
        ["outside", ""],
    ]


def test_seldom_trained_is_not_called_once_a_week(tmp_path):
    db = log_with(tmp_path, [40, 5])
    text, _ = said(tmp_path, read_stats(db, NOW))
    assert text[:3] == [
        "You train once a week or less (last 28 days).",
        "How often each stretch comes is worked out from this number, and never "
        "from less than 1 a week.",
        "1 session on 1 day:",
    ]


def test_a_new_log_says_since_when(tmp_path):
    text, rows = said(tmp_path, read_stats(log_with(tmp_path, [5, 3, 1]), NOW))
    assert text[0] == "You train about 3 times a week (since 18 Dec)."
    # Mon 14 to Thu 17 Dec are before the log began: not days without training.
    assert rows[1][1:5] == [["outside", ""]] * 4
    assert rows[1][5] == ["trained", "18 ✓, 1 session"]


def test_just_over_one_is_about_once_a_week(tmp_path):
    stats = read_stats(log_with(tmp_path, [40, 4, 3, 2, 1]), NOW)
    text, _ = said(tmp_path, stats | {"sessions_per_week": 1.04})
    assert text[0] == "You train about once a week (last 28 days)."


def test_per_session_nothing_is_said_of_the_stretches(tmp_path):
    db = log_with(tmp_path, [40, *range(1, 14)])
    text, _ = said(tmp_path, read_stats(db, NOW), unit="session", note="another log")
    assert text == [
        "You train about 3.3 times a week (last 28 days).",
        "Note: another log",
        "13 sessions on 13 days:",
        HOW,
        "Training history",
    ]


@pytest.mark.parametrize(
    "unit, assumed", [("week", ", so 1 session a week is assumed"), ("session", "")]
)
def test_with_nothing_to_show_it_says_so_plainly(tmp_path, unit, assumed):
    none = read_stats(tmp_path / "log.sqlite3", NOW)
    assert said(tmp_path, none, unit) == (
        [f"There is no training log yet{assumed}.", "Your first session makes it."],
        [],
    )
    empty = read_stats(log_with(tmp_path, [-1]), NOW)
    assert said(tmp_path, empty, unit)[0] == [
        f"There are no sessions in the training log yet{assumed}."
    ]
    old = read_stats(log_with(tmp_path, [40]), NOW)
    assert said(tmp_path, old, unit)[0] == [
        f"No sessions in the last 28 days{assumed}.",
        "Training history",  # what is older is there
    ]
    db = tmp_path / "log.sqlite3"
    db.write_bytes(b"not a database at all, just some bytes" * 100)
    text, rows = said(tmp_path, read_stats(db, NOW), unit)
    assert text == [
        f"The training log could not be read{assumed}.",
        f"Nothing in it was changed. The reason: the session log {db} cannot be "
        "read: file is not a database",
    ]
    assert rows == []
