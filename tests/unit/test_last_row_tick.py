"""«No stretch after» on the last row of an exercise set: the page's own
functions, run in node on plain lists of rows. No browser."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from homegym import editor_page, store

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

# The page's own table, buttons and boxes, on a stand-in for its elements. Only
# what has nothing to do with the tick is replaced: names, times and pools.
STAND_IN = r"""
class El {
  constructor(tag) { this.tag = tag; this.nodeType = 1; this.kids = []; this.attrs = {}; this.className = ""; this.on = {}; }
  get classList() {
    return { add: (c) => { this.className += " " + c; }, remove() {}, toggle() {}, contains: (c) => this.className.split(" ").includes(c) };
  }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = kids; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(kind, f) { this.on[kind] = f; }
  get textContent() { return this.kids.map((k) => (typeof k === "string" ? k : k.textContent)).join(""); }
  set textContent(text) { this.kids = [text]; }
  all(want) { return this.kids.flatMap((k) => (typeof k === "string" ? [] : [...(want(k) ? [k] : []), ...k.all(want)])); }
}
const document = { createElement: (tag) => new El(tag) };
let sets = [], settingOn = true, main, newSet;
let ei = 0, dragFrom = null, flashRow = null, pointedRow = null, focusAfter = null;
const closed = {}, FALLBACK_INTERVAL = 300;
const exerciseSets = () => sets, exercisePool = () => [], lookup = () => new Map();
const markDirty = () => {}, nameTip = () => {}, notInPool = () => {};
const stretchesAtTheEnd = () => settingOn;
const w = (key) => key, W = w, fmt = String, uniqueName = (name) => name;
const norm = (s) => s;
const blank = (v) => v === undefined || v === "";
const exerciseSetTotal = () => ({ sum: 0 }), detailLine = () => [];
const exerciseInfo = () => ({ noTime: [], noDefault: [], inheritedText: "", stretchWaitText: "" });
const addAllToPool = () => ({ button: new El("button"), note() {} });
const valueField = () => ({ input: new El("input"), box: new El("div") });
const legend = () => new El("div");
const setNav = (...args) => { newSet = args.at(-1); return new El("aside"); };
const render = () => { main = new El("main"); renderExerciseSets(main); };

const button = (where, want) => where.all((el) => el.tag === "button" && want(el))[0];
const lines = () => main.all((el) => el.tag === "tbody")[0].kids;
const open = (...rows) => { sets = [{ name: "A", rows }]; render(); return rows; };
const R = (name, tick) => (tick === undefined ? { name } : { name, no_stretch_after: tick });
const made = (name) => { open(R("x")); sets = [newSet()]; sets[0].rows[0].name = name; render(); return sets[0].rows; };
const add = (rows, name) => { button(main, (b) => b.textContent === "+ Add exercise").on.click(); rows.at(-1).name = name; };
const press = (i, title) => button(lines()[i], (b) => b.attrs.title === title).on.click();
const remove = (i) => press(i, "Remove");
const up = (i) => press(i, "Move up"), down = (i) => press(i, "Move down");
const user = (i, on) => { const box = lines()[i].all((el) => el.attrs.type === "checkbox")[0]; box.checked = on; box.on.change(); };
const reload = (rows) => open(...JSON.parse(JSON.stringify(rows)));
// One letter a row: its name, then + for a tick, - for one taken off.
const seen = (rows) => rows.map((r) => r.name + ({ true: "+", false: "-" }[r.no_stretch_after] ?? "")).join(" ");
const notes = () => lines().map((tr) => tr.all((el) => el.className === "note")[0].textContent);
"""


def _own(name: str) -> str:
    """A function of the page itself, by its name."""
    found = re.search(rf"^function {name}\(.*?^}}$", editor_page._JS, re.S | re.M)
    return found.group(0) + "\n"


def run(tmp_path, body):
    """What ``body``, a function body in JavaScript, returns."""
    js = editor_page._JS
    start = js.index("const placedTicks")
    script = tmp_path / "tick.js"
    script.write_text(
        STAND_IN
        + js[start : js.index("function uniqueName(", start)]
        + "".join(
            map(
                _own,
                ("h", "addRow", "rowShell", "firstExerciseRow", "renderExerciseSets"),
            )
        )
        + f"console.log(JSON.stringify((() => {{ {body} }})()));",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "body, after",
    [
        # A new set starts with the tick on its one row.
        ('const r = made("a");', "a+"),
        # Built row by row: the tick follows the last row.
        ('const r = made("a"); add(r, "b"); add(r, "c");', "a b c+"),
        # The same after a save and a reload: the tick in the file moves.
        ('const r = open(R("a"), R("b", true)); add(r, "c");', "a b c+"),
        # Taken off, it stays off: at once, and after a reload.
        (
            'const r = made("a"); add(r, "b"); user(1, false);' ' add(r, "c");',
            "a b c-",
        ),
        ('let r = open(R("a"), R("b", false)); r = reload(r); add(r, "c");', "a b c-"),
        # And on again when the user ticks it.
        (
            'const r = open(R("a"), R("b", false)); user(1, true); add(r, "c");',
            "a b c+",
        ),
        # A set from before, with nothing said: the new last row gets it.
        ('const r = open(R("a"), R("b")); add(r, "c");', "a b c+"),
        # The last row moved up, or deleted: the row that is last now has it.
        (
            'const r = open(R("a"), R("b"), R("c", true)); up(2); up(1);',
            "c a b+",
        ),
        ('const r = open(R("a"), R("b"), R("c", true)); remove(2);', "a b+"),
        ('const r = open(R("a"), R("b"), R("c", false)); remove(2);', "a b-"),
        # Another row moved or deleted: nothing changes, also in an old set.
        ('const r = open(R("a"), R("b"), R("c")); down(0);', "b a c"),
        ('const r = open(R("a", true), R("b"), R("c")); remove(1);', "a+ c"),
        # Emptied, then a row: as in a new set.
        ('const r = open(R("a")); remove(0); add(r, "b");', "b+"),
        # A row with a tick of its own keeps it, to the end and back.
        (
            'const r = open(R("a", true), R("b"), R("c", true)); moveItem(r, 0, 3);',
            "b c a+",
        ),
        (
            'const r = open(R("a", true), R("b"), R("c", true)); moveItem(r, 0, 3);'
            " moveItem(r, 2, 0);",
            "a+ b c+",
        ),
        # So does what the user said of the last place meanwhile.
        (
            'const r = open(R("a", true), R("b"), R("c", false)); moveItem(r, 0, 3);'
            " moveItem(r, 2, 0);",
            "a+ b c-",
        ),
        # A tick taken off further up says nothing in the file.
        ('const r = open(R("a", true), R("b", true)); user(0, false);', "a b+"),
    ],
)
def test_the_tick_belongs_to_the_last_place(tmp_path, body, after):
    assert run(tmp_path, body + " return seen(r);") == after


def test_stretch_sets_pools_and_the_list_of_sets_are_left_alone(tmp_path):
    body = """
    open(R("a"));
    const others = [{ name: "x" }, { name: "y" }];
    addRow(others, "+").on.click(); others.at(-1).name = "z";
    moveItem(others, 0, 3);
    button(rowShell(others, 2, []), (b) => b.attrs.title === "Remove").on.click();
    sets.push({ name: "B", rows: [] }); moveItem(sets, 0, 2);
    return [others, sets];
    """
    assert run(tmp_path, body) == [
        [{"name": "y"}, {"name": "z"}],
        [{"name": "B", "rows": []}, {"name": "A", "rows": [{"name": "a"}]}],
    ]


def test_a_tick_the_user_knew_says_that_it_moved(tmp_path):
    moved = "the tick moved to the last row"
    body = """
    let r = open(R("a"), R("b", true)); add(r, "c");
    const fromFile = notes();
    user(1, true);                             // set back
    const setBack = [notes(), seen(r)];
    r = made("a"); add(r, "b");    // a set being made: no note
    return [fromFile, setBack, notes()];
    """
    assert run(tmp_path, body) == [["", moved, ""], [["", "", ""], "a b+ c+"], ["", ""]]


def test_the_note_that_a_tick_moved_stays_through_other_changes(tmp_path):
    moved = "the tick moved to the last row"
    body = """
    const r = open(R("a"), R("b", true)); add(r, "c"); add(r, "d");
    const more = notes();
    const mine = sets; open(R("x"), R("y", true)); add(sets[0].rows, "z");
    sets = mine; render();                        // another set changed too
    const back = notes();
    remove(3); remove(2);                         // last again: it has its tick
    const last = [notes(), seen(r)];
    add(r, "e");                                  // and it moves once more
    return [more, back, last, notes()];
    """
    assert run(tmp_path, body) == [
        ["", moved, "", ""],
        ["", moved, "", ""],
        [["", ""], "a b+"],
        ["", moved, ""],
    ]


def test_a_set_that_is_only_opened_does_not_change(tmp_path):
    body = 'return ["b", "b"].map((n) => seen(open(R("a"), R(n))));'
    assert run(tmp_path, body) == ["a b", "a b"]


def test_an_empty_box_says_when_the_setting_already_stops_the_stretches(tmp_path):
    body = """
    const r = open(R("a"), R("b"));
    const on = notes();
    settingOn = false; render();
    const off = notes();
    user(1, true);
    return [on, off, notes()];
    """
    assert run(tmp_path, body) == [
        ["", ""],
        ["", "no stretching here: turned off in Settings"],
        ["", ""],
    ]


def test_a_tick_taken_off_reads_as_no_tick():
    def rows(*fields):
        return store.raw_sets(
            {
                "schema": 4,
                "tonight": {"exercise_set": "A", "stretch_set": "none"},
                "pools": {"exercises": [], "stretches": []},
                "exercise_sets": [
                    {"name": "A", "rows": [{"name": "a"} | f for f in fields]}
                ],
                "stretch_sets": [],
            }
        )[0]

    assert rows({"no_stretch_after": False}) == rows({})
    assert rows({"no_stretch_after": True}) != rows({})
