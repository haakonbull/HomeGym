"""A skip in a pause ends the pause: the voice, the log and the page agree.

A whole session runs here on a fake clock with a fake voice, and a real session
page on a free port. The clicks are real POSTs, made at set times on the fake
clock, so what is read from ``/state`` is what the page gets.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import sqlite3
import threading
import urllib.request

import pytest

import homegym.main as main_module
from homegym.merge import PlannedExercise, PlannedStretch, SessionPlan
from homegym.runner import FINISH_ANNOUNCEMENT, Control, run_session
from homegym.settings import Settings

SEC = dt.timedelta(seconds=1)
ZERO = dt.timedelta(0)
START = dt.datetime(2026, 1, 5, 12, 0, 0)


def plan() -> SessionPlan:
    """Three minutes: a (40 s) with a stretch (20 s), b (60 s), c (60 s)."""
    return SessionPlan(
        workout_heading="Legs",
        exercises=(
            PlannedExercise(
                name="a",
                interval=60 * SEC,
                exercise_time=40 * SEC,
                stretches=(PlannedStretch("calf", 20 * SEC, 1.0),),
                silent_rest=ZERO,
            ),
            PlannedExercise("b", 60 * SEC, 60 * SEC, (), ZERO),
            PlannedExercise("c", 60 * SEC, 60 * SEC, (), ZERO),
        ),
    )


class Clock:
    """A fake clock that does ``at[t]`` when it gets to ``t`` seconds."""

    def __init__(self, at: dict) -> None:
        self.now = 0.0
        self.at = dict(at)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake=None) -> bool:
        end = self.now + seconds
        while not wake.is_set():
            due = min(self.at, default=None)
            if due is None or due > end:
                break
            self.now = max(self.now, due)
            self.at.pop(due)()
        else:
            return True
        # Only a pause sleeps for longer than an item, and here every pause ends.
        assert seconds <= 60, "still paused, with no click left"
        self.now = end
        return False


class Session:
    """What one session said and showed, and the clicks for it."""

    def __init__(self) -> None:
        self.url = ""
        self.clock: Clock | None = None
        self.said: list[tuple[str, float]] = []
        self.states: list[dict] = []
        self.pages: list[str] = []

    def say(self, text: str) -> None:
        self.said.append((text, self.clock.now))

    def click(self, *paths: str):
        def post() -> None:
            for path in paths:
                request = urllib.request.Request(self.url + path, method="POST")
                with urllib.request.urlopen(request, timeout=5) as answer:
                    self.pages.append(answer.read().decode("utf-8"))

        return post

    def look(self) -> None:
        with urllib.request.urlopen(self.url + "state", timeout=5) as answer:
            self.states.append(json.loads(answer.read()))

    def run(self, monkeypatch, tmp_path, at: dict) -> list[str]:
        """Run the session, and return the exercises its last run logged."""
        self.clock = Clock(at)
        log = tmp_path / "log.sqlite3"
        monkeypatch.setattr(main_module, "RealClock", lambda: self.clock)
        monkeypatch.setattr(main_module, "make_speaker", lambda settings: self)
        monkeypatch.setattr(
            main_module, "open_in_browser", lambda url: setattr(self, "url", url)
        )
        monkeypatch.setattr(main_module, "_open_the_editor", lambda *a: None)
        main_module._speak_and_record(
            plan(),
            Settings(
                workbook_path=tmp_path / "none.xlsx",
                session_log_path=log,
                webview_port=0,
            ),
            plan,
            now=lambda: START + self.clock.now * SEC,
        )
        assert not self.clock.at, "a click or a look was never reached"
        with contextlib.closing(sqlite3.connect(log)) as rows:
            return [
                name
                for (name,) in rows.execute(
                    "SELECT name FROM completed_exercises WHERE session_id ="
                    " (SELECT max(id) FROM sessions) ORDER BY id"
                )
            ]


def shown(state: dict) -> tuple:
    return (
        state["paused"],
        state["current_item"],
        state["countdown_seconds"],
        state["finish_time"],
        state["total_workout_duration"],
    )


# Paused at 70 s, 10 s into b, and clicked 90 s later, at 160 s.
@pytest.mark.parametrize(
    "path, said, logged, state",
    [
        (
            "skip-forward",
            [("c", 160), (FINISH_ANNOUNCEMENT, 220)],
            ["a", "c"],
            (False, "c", 55, "12:03", "2:10"),
        ),
        (
            "skip-exercise-forward",
            [("c", 160), (FINISH_ANNOUNCEMENT, 220)],
            ["a", "c"],
            (False, "c", 55, "12:03", "2:10"),
        ),
        (
            "skip-back",
            [
                ("a", 160),
                ("calf", 200),
                ("b", 220),
                ("c", 280),
                (FINISH_ANNOUNCEMENT, 340),
            ],
            ["a", "a", "b", "c"],
            (False, "a", 35, "12:05", "4:10"),
        ),
    ],
)
def test_a_skip_ends_the_pause(monkeypatch, tmp_path, path, said, logged, state):
    session = Session()
    log = session.run(
        monkeypatch,
        tmp_path,
        {70: session.click("pause"), 159: session.look, 160: session.click(path)}
        | {165: session.look},
    )

    assert session.said == [("a", 0), ("calf", 40), ("b", 60), *said]
    assert log == logged
    paused, after = session.states
    assert shown(paused)[:3] == (True, "b", 50)
    assert shown(after) == state
    # The page that comes back after each click has the right button.
    assert ">resume</button>" in session.pages[0]
    assert ">pause</button>" in session.pages[1]


def test_next_in_a_pause_goes_to_the_stretch_and_next_exercise_past_it(
    monkeypatch, tmp_path
):
    for path, said in (
        ("skip-forward", [("calf", 30), ("b", 50), ("c", 110)]),
        ("skip-exercise-forward", [("b", 30), ("c", 90)]),
    ):
        session = Session()
        folder = tmp_path / path
        folder.mkdir()
        log = session.run(
            monkeypatch, folder, {10: session.click("pause"), 30: session.click(path)}
        )
        end = said[-1][1] + 60
        assert session.said == [("a", 0), *said, (FINISH_ANNOUNCEMENT, end)]
        assert log == ["b", "c"]


def test_two_pauses_each_count_once_in_the_finish_time(monkeypatch, tmp_path):
    # The first pause (10 to 100 s) ends by a skip, the second (110 to 200 s)
    # by resume: b starts at 100 s and gets its 60 s, less the 90 s held.
    session = Session()
    session.run(
        monkeypatch,
        tmp_path,
        {
            10: session.click("pause"),
            100: session.click("skip-exercise-forward"),
            110: session.click("pause"),
            200: session.click("pause"),
            205: session.look,
        },
    )
    assert session.said == [
        ("a", 0),
        ("b", 100),
        ("c", 250),
        (FINISH_ANNOUNCEMENT, 310),
    ]
    assert shown(session.states[0]) == (False, "b", 45, "12:05", "2:10")


def test_two_quick_skips_in_a_pause_both_count(monkeypatch, tmp_path):
    session = Session()
    skip = "skip-exercise-forward"
    log = session.run(
        monkeypatch,
        tmp_path,
        {10: session.click("pause"), 30: session.click(skip, skip)},
    )
    assert session.said == [
        ("a", 0),
        ("b", 30),
        ("c", 30),
        (FINISH_ANNOUNCEMENT, 90),
    ]
    assert log == ["c"]


@pytest.mark.parametrize("before", [(), ("pause",)])
def test_a_pause_right_after_a_skip_holds_at_the_new_exercise(
    monkeypatch, tmp_path, before
):
    # Skip and then pause, both before the voice has moved on: the page says
    # paused, so the voice says the new name and then holds.
    session = Session()
    at = {30: session.click("skip-exercise-forward", "pause"), 50: session.look}
    if before:
        at[10] = session.click(*before)
    session.run(monkeypatch, tmp_path, at | {90: session.click("pause")})
    assert session.said == [
        ("a", 0),
        ("b", 30),
        ("c", 150),
        (FINISH_ANNOUNCEMENT, 210),
    ]
    assert shown(session.states[0])[:3] == (True, "b", 60)


def test_a_restart_after_a_pause_ended_by_a_skip_starts_clean(monkeypatch, tmp_path):
    session = Session()
    log = session.run(
        monkeypatch,
        tmp_path,
        {
            10: session.click("pause"),
            100: session.click("skip-exercise-forward"),
            110: session.click("restart"),
            115: session.look,
        },
    )
    assert session.said[2:] == [
        ("a", 110),
        ("calf", 150),
        ("b", 170),
        ("c", 230),
        (FINISH_ANNOUNCEMENT, 290),
    ]
    assert log == ["a", "b", "c"]
    assert shown(session.states[0]) == (False, "a", 35, "12:04", "3:00")


@pytest.mark.parametrize("path", ["restart", "stop"])
def test_restart_and_stop_in_a_pause_are_as_before(monkeypatch, tmp_path, path):
    session = Session()
    log = session.run(
        monkeypatch, tmp_path, {10: session.click("pause"), 30: session.click(path)}
    )
    if path == "stop":
        assert session.said == [("a", 0)]
        assert log == []
    else:
        assert session.said[1:3] == [("a", 30), ("calf", 70)]
        assert session.said[-1] == (FINISH_ANNOUNCEMENT, 210)
        assert log == ["a", "b", "c"]


class GapLock:
    """The control's lock, which runs ``click`` right after the runner lets go
    of it for the ``gap``-th time since ``count`` was started: a click from the
    page's thread in the gap between two of the runner's looks."""

    def __init__(self, gap: int, click) -> None:
        self._lock = threading.Lock()
        self._left: int | None = None
        self._gap, self._click = gap, click

    def count(self) -> None:
        self._left = self._gap

    def __enter__(self):
        self._lock.acquire()

    def __exit__(self, *exc) -> None:
        self._lock.release()
        if self._left is not None:
            self._left -= 1
            if self._left < 0:
                self._left = None
                self._click()


class Voice:
    def __init__(self) -> None:
        self.said: list[str] = []

    def say(self, text: str) -> None:
        self.said.append(text)


@pytest.mark.parametrize("gap", range(1, 8))
def test_a_resume_in_any_gap_is_not_lost(gap):
    # Paused at 10 s. The resume comes after the gap-th look, or, when the
    # runner sleeps before that, 5 s later.
    control = Control()
    resumed = []

    def resume() -> None:
        if not resumed:
            resumed.append(clock.now)
            control.toggle_pause(START + clock.now * SEC)

    lock = control._lock = GapLock(gap, resume)

    def pause() -> None:
        control.toggle_pause(START + clock.now * SEC)
        lock.count()

    clock = Clock({10: pause, 15: resume})
    voice = Voice()
    run_session(plan(), voice, clock, control=control)
    assert clock.now == 180 + resumed[0] - 10
    assert voice.said == ["a", "calf", "b", "c", FINISH_ANNOUNCEMENT]


@pytest.mark.parametrize("gap", range(0, 8))
def test_a_pause_in_any_gap_is_not_lost(gap):
    # A skip at 10 s, and a pause in a gap after it: the voice holds until
    # the resume, 100 s after the pause.
    control = Control()
    paused = []

    def pause() -> None:
        paused.append(clock.now)
        clock.at[clock.now + 100] = lambda: control.toggle_pause(START)
        control.toggle_pause(START)

    lock = control._lock = GapLock(gap, pause)

    def skip() -> None:
        control.skip_exercise_forward()
        lock.count()

    clock = Clock({10: skip})
    voice = Voice()
    run_session(plan(), voice, clock, control=control)
    assert paused
    assert clock.now == 10 + 120 + 100
    assert voice.said == ["a", "b", "c", FINISH_ANNOUNCEMENT]


class SlowVoice(Voice):
    """A voice that takes ``cost`` seconds for each name, and does ``at[name]``
    while it says it: a click made before the runner waits again."""

    def __init__(self, clock: Clock, cost: float, at: dict) -> None:
        super().__init__()
        self._clock, self._cost, self._at = clock, cost, dict(at)

    def say(self, text: str) -> None:
        super().say(text)
        self._clock.now += self._cost
        self._at.pop(text, lambda: None)()


def slow_run(name: str, click: str, cost: float = 100) -> tuple:
    """Run the plan with a voice slower than every item, and click while it says
    ``name``. Returns the answer, what was said, and what was held to its end."""
    control = Control()
    clock = Clock({})
    voice = SlowVoice(clock, cost, {name: getattr(control, click)})
    done: list[str] = []
    restarted = run_session(
        plan(),
        voice,
        clock,
        control=control,
        on_exercise_complete=lambda exercise: done.append(exercise.name),
        on_stretch_complete=lambda stretch: done.append(stretch.name),
    )
    return restarted, voice.said, done


@pytest.mark.parametrize("click, answer", [("stop", False), ("restart", True)])
@pytest.mark.parametrize(
    "name, said, done",
    [
        ("a", ["a"], []),
        ("calf", ["a", "calf"], []),
        ("c", ["a", "calf", "b", "c"], ["calf", "a", "b"]),
    ],
)
def test_a_stop_or_restart_holds_when_the_time_has_run_out(
    name, said, done, click, answer
):
    assert slow_run(name, click) == (answer, said, done)


@pytest.mark.parametrize(
    "click, said, done",
    [
        ("skip_forward", ["a", "calf", "b", "c"], ["calf", "a", "c"]),
        ("skip_exercise_forward", ["a", "calf", "b", "c"], ["calf", "a", "c"]),
        (
            "skip_back",
            ["a", "calf", "b", "a", "calf", "b", "c"],
            ["calf", "a", "calf", "a", "b", "c"],
        ),
    ],
)
def test_a_skip_is_for_the_item_it_was_made_in_when_its_time_has_run_out(
    click, said, done
):
    # Clicked while b is said: b is the one skipped, and not c after it.
    assert slow_run("b", click) == (False, [*said, FINISH_ANNOUNCEMENT], done)


def test_a_pause_holds_when_the_time_has_run_out():
    control = Control()
    clock = Clock({150: lambda: control.toggle_pause(START)})
    voice = SlowVoice(clock, 100, {"a": lambda: control.toggle_pause(START)})
    spoken_at = []
    run_session(
        plan(),
        voice,
        clock,
        control=control,
        on_announce=lambda cue: spoken_at.append((cue.label, clock.now)),
    )
    assert spoken_at[:2] == [("a", 0), ("calf", 150)]


@pytest.mark.parametrize("seam", ["on_exercise_complete", "on_announce"])
def test_a_stop_between_two_items_says_nothing_more(seam):
    # The log is written there, and that may take a while.
    control = Control()
    clock = Clock({})
    voice = Voice()

    def stop_after_a(item) -> None:
        if getattr(item, "name", None) == "a" or getattr(item, "label", None) == "b":
            control.stop()

    run_session(plan(), voice, clock, control=control, **{seam: stop_after_a})
    assert voice.said == ["a", "calf"]
    assert control.stopped


def test_a_stop_while_the_last_exercise_is_logged_says_no_finish():
    control = Control()
    voice = Voice()
    run_session(
        plan(),
        voice,
        Clock({}),
        control=control,
        on_exercise_complete=lambda item: item.name == "c" and control.stop(),
    )
    assert voice.said == ["a", "calf", "b", "c"]


@pytest.mark.parametrize("click", ["stop", "skip_back"])
def test_a_click_just_as_the_time_runs_out_is_for_that_item(click):
    # The sleep ends by itself, and the click comes before the runner goes on.
    control = Control()

    class LateClick(Clock):
        def sleep(self, seconds: float, wake=None) -> bool:
            woken = super().sleep(seconds, wake)
            if self.now == 120 and not woken and not clicked:
                clicked.append(click)
                getattr(control, click)()
            return woken

    clicked: list[str] = []
    voice = Voice()
    done: list[str] = []
    run_session(
        plan(),
        voice,
        LateClick({}),
        control=control,
        on_exercise_complete=lambda exercise: done.append(exercise.name),
    )
    if click == "stop":
        assert voice.said == ["a", "calf", "b"]
        assert done == ["a"]
    else:
        assert voice.said[:4] == ["a", "calf", "b", "a"]
        assert done == ["a", "a", "b", "c"]
