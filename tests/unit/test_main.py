"""The console script and ``python -m`` share one ``main``.

pyproject binds ``homegym`` to ``homegym.main:main`` and ``__main__`` calls the
same function, so a run must return 0 and a failing startup must return 1
through that one entry point. The default run speaks and
records; ``--plan-only`` prints the plan and stops. Speech and the clock are
behind seams the test replaces, so nothing sounds and nothing sleeps.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import sqlite3

import pytest

import homegym.main as main_module
from homegym.main import main


@pytest.fixture(autouse=True)
def _no_real_error_boxes(monkeypatch):
    """A startup failure in a test must never raise a real, blocking Windows
    popup (pytest's console can read as invisible, and a MessageBox then waits
    forever for an OK nobody can click). Tests that assert on the popup patch
    this seam again with their own recorder."""
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)


from homegym.merge import PlannedExercise, SessionPlan
from homegym.webview import compute_view
from homegym.runner import FINISH_ANNOUNCEMENT, Announcement, Control
from homegym.stretch_history import EMPTY, StretchHistory
from homegym.content import StretchBlock, StretchRow
from homegym.log import SessionLog
from homegym.settings import (
    PROJECT_ROOT,
    Settings,
    SettingsError,
    load_settings,
)


class FakeSpeaker:
    """Records what was said instead of making a sound."""

    def __init__(self) -> None:
        self.said: list[str] = []

    def say(self, name: str) -> None:
        self.said.append(name)


class FastClock:
    """A clock that never sleeps for real: sleeping just advances its time."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake=None) -> bool:
        # A control is wired in every real run now, so the runner passes a wake
        # event; these tests never signal a skip, so the sleep just advances.
        if seconds > 0:
            self.now += seconds
        return False


class RecordingSpeaker:
    """A speaker that logs each spoken name into a shared events list."""

    def __init__(self, events: list) -> None:
        self.events = events

    def say(self, name: str) -> None:
        self.events.append(("say", name))


class RecordingPower:
    """A fake power request that logs into a shared events list."""

    def __init__(self, events: list) -> None:
        self.events = events

    def acquire(self) -> None:
        self.events.append("acquire")

    def release(self) -> None:
        self.events.append("release")


def test_main_module_is_the_console_script_target():
    # pyproject's [project.scripts] entry resolves to this exact callable.
    assert callable(main)


def test_plan_only_run_prints_the_plan_and_records_nothing(
    monkeypatch, capsys, tmp_path, workbook_path
):
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )

    # A speaker in plan-only mode would be a bug: fail loudly if one is built.
    def no_speaker(*_args, **_kwargs):
        raise AssertionError("make_speaker must not be called in --plan-only mode")

    monkeypatch.setattr(main_module, "make_speaker", no_speaker)

    assert main(["--plan-only", "--seed", "1"]) == 0
    out = capsys.readouterr().out
    assert str(workbook_path) in out
    assert not db.exists()  # nothing recorded in plan-only mode


def test_no_stretches_flag_plans_without_a_stretch_pool(
    monkeypatch, tmp_path, workbook_path
):
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(
            workbook_path=workbook_path, session_log_path=tmp_path / "log.sqlite3"
        ),
    )
    pools = []
    real_merge = main_module.merge

    def spy_merge(resolved, pool, settings, rng, history):
        pools.append(pool)
        return real_merge(resolved, pool, settings, rng, history)

    monkeypatch.setattr(main_module, "merge", spy_merge)

    assert main(["--plan-only", "--seed", "1"]) == 0
    assert pools[-1] is not None  # the fixture workbook does point at a pool
    assert main(["--plan-only", "--seed", "1", "--no-stretches"]) == 0
    assert pools[-1] is None


def test_default_run_speaks_the_session_and_records_completed_exercises(
    monkeypatch, tmp_path, workbook_path
):
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    speaker = FakeSpeaker()
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker)
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1"]) == 0

    # The session was actually spoken, ending with the finish announcement.
    assert speaker.said
    assert speaker.said[-1] == FINISH_ANNOUNCEMENT
    # The Monday workout's exercises were announced.
    for name in ("prepare", "deadlift", "15 pushups"):
        assert name in speaker.said

    # Every exercise ran to completion, so all three are recorded in order,
    # and the session is stamped with a start and an end.
    conn = sqlite3.connect(db)
    try:
        sessions = conn.execute(
            "SELECT workout, started_at, ended_at FROM sessions"
        ).fetchall()
        recorded = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM completed_exercises ORDER BY position"
            )
        ]
    finally:
        conn.close()
    assert len(sessions) == 1
    assert sessions[0][0] == "Monday"
    assert sessions[0][2] is not None  # ended_at set
    assert recorded == ["prepare", "deadlift", "15 pushups"]


@pytest.mark.parametrize("missing", [None, "the voice 'X' was not found"])
def test_a_session_says_when_its_voice_was_not_found(
    monkeypatch, tmp_path, workbook_path, capsys, missing
):
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(
            workbook_path=workbook_path, session_log_path=tmp_path / "log.sqlite3"
        ),
    )
    speaker = FakeSpeaker()
    speaker.missing_voice = missing
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker)
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines.count("note: the voice 'X' was not found") == (missing is not None)
    assert speaker.said[-1] == FINISH_ANNOUNCEMENT


def test_default_run_records_each_completed_stretch_with_its_set(
    monkeypatch, tmp_path, workbook_path
):
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    speaker = FakeSpeaker()
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker)
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1"]) == 0

    conn = sqlite3.connect(db)
    try:
        recorded = conn.execute(
            "SELECT session_id, position, stretch_set, stretch_row, name "
            "FROM completed_stretches ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    # Seed 1 places two stretches in Monday's rests; both ran to the end.
    assert recorded == [
        (1, 1, "Stretch1", "couch stretch", "couch stretch"),
        (1, 2, "Stretch1", "stretch left hip", "stretch left hip"),
    ]
    spoken = [s for s in speaker.said if s in ("couch stretch", "stretch left hip")]
    assert spoken == ["couch stretch", "stretch left hip"]


def test_speed_preview_speaks_the_session_but_records_nothing(
    monkeypatch, capsys, tmp_path, workbook_path
):
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    speaker = FakeSpeaker()
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker)
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1", "--speed", "100"]) == 0

    # The whole session was spoken, and the user was told it is a preview...
    assert speaker.said and speaker.said[-1] == FINISH_ANNOUNCEMENT
    assert "not recorded" in capsys.readouterr().out
    # ...but a preview is not training: nothing was written.
    assert not db.exists()


def test_preview_progress_prints_the_scaled_finish_time(capsys):
    # At --speed the whole session ends sooner and the printed line says so: a
    # 100-minute plan previewed at 100x finishes one minute after it starts.
    plan = SessionPlan(
        workout_heading="Monday",
        exercises=(
            PlannedExercise(
                name="deadlift",
                interval=dt.timedelta(minutes=100),
                exercise_time=dt.timedelta(minutes=100),
                stretches=(),
                silent_rest=dt.timedelta(0),
            ),
        ),
    )
    started = dt.datetime(2026, 8, 10, 12, 0)
    live = main_module._LiveSession(plan=plan, started=started, display_started=started)
    announcement = Announcement(
        label="deadlift",
        kind="exercise",
        length=dt.timedelta(minutes=100),
        next_exercise=None,
    )

    main_module._print_progress(announcement, live, Control(), speed=100.0)

    assert "finishes 12:01" in capsys.readouterr().out


def test_announcement_reanchors_browser_view_to_the_spoken_cue():
    plan = SessionPlan(
        workout_heading="Monday",
        exercises=(
            PlannedExercise(
                name="deadlift",
                interval=dt.timedelta(seconds=30),
                exercise_time=dt.timedelta(seconds=30),
                stretches=(),
                silent_rest=dt.timedelta(0),
            ),
            PlannedExercise(
                name="cooldown",
                interval=dt.timedelta(seconds=10),
                exercise_time=dt.timedelta(seconds=10),
                stretches=(),
                silent_rest=dt.timedelta(0),
            ),
        ),
    )
    original_start = dt.datetime(2026, 8, 10, 12, 0, 0)
    announced_at = dt.datetime(2026, 8, 10, 12, 0, 45)
    live = main_module._LiveSession(
        plan=plan, started=original_start, display_started=original_start
    )
    announcement = Announcement(
        label="cooldown",
        kind="exercise",
        length=dt.timedelta(seconds=10),
        next_exercise=None,
        segment_start=dt.timedelta(seconds=30),
    )

    main_module._handle_announcement(
        announcement, live, Control(), lambda: announced_at
    )

    view = compute_view(plan, live.display_started, announced_at)
    assert view.current_item == "cooldown"
    assert view.countdown == dt.timedelta(seconds=10)


def test_a_non_positive_speed_is_rejected(capsys):
    with pytest.raises(SystemExit):
        main(["--speed", "0"])
    assert "--speed must be a number from 0.01 to 10000" in capsys.readouterr().err


def test_default_run_prints_live_progress_during_the_session(
    monkeypatch, tmp_path, capsys, workbook_path
):
    # While the session runs the terminal shows a compact live line per
    # announced item — what is running, the next exercise, and the finish clock
    # time — none of which the pre-run plan prints.
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1"]) == 0

    out = capsys.readouterr().out
    # The live line's markers are unique to the in-session progress print.
    assert "now:" in out
    assert "next:" in out
    assert "finishes" in out
    # It names the exercises as they run and points at what comes next.
    assert "deadlift" in out


def test_default_run_keeps_windows_awake_around_the_whole_session(
    monkeypatch, tmp_path, workbook_path
):
    # The session survives being left alone: keep-awake is acquired before the
    # first announcement and released after the whole session, so the machine
    # cannot sleep the display into silence while the user is away.
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    events: list = []
    monkeypatch.setattr(
        main_module, "make_speaker", lambda settings: RecordingSpeaker(events)
    )
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(
        main_module, "default_power_request", lambda: RecordingPower(events)
    )
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1"]) == 0

    # Acquire came first of all, before anything was ever spoken.
    assert events[0] == "acquire"
    assert events.index("acquire") < events.index(("say", "prepare"))
    # Release came last of all, after the spoken finish — so it wraps the run.
    assert events[-1] == "release"
    assert events.index(("say", FINISH_ANNOUNCEMENT)) < events.index("release")


def test_default_run_opens_a_loopback_session_view_and_stops_it(
    monkeypatch, tmp_path, workbook_path
):
    # The view's wiring: a session view is started, its URL is handed to the
    # browser, and it is stopped when the session ends — without launching a
    # real browser or binding a real port here.
    from homegym.log import TrainingHistory
    from homegym.webview import SessionView

    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "RealClock", FastClock)

    class FakeServer:
        instances: list = []

        def __init__(
            self,
            view_provider,
            port,
            host="127.0.0.1",
            history_provider=None,
            open_workbook=None,
            skip_forward=None,
            skip_back=None,
            skip_exercise_forward=None,
            pause=None,
            restart=None,
            stop=None,
            next_times=None,
            nudge=None,
            next_time_note=None,
            history_note=None,
            ending=None,
            quit_all=None,
            editor_url=None,
        ):
            self.view_provider = view_provider
            self.ending = ending
            self.quit_all = quit_all
            self.editor_url = editor_url
            self.next_times = next_times
            self.nudge = nudge
            self.next_time_note = next_time_note
            self.port = port
            self.host = host
            self.history_provider = history_provider
            self.open_workbook = open_workbook
            self.skip_forward = skip_forward
            self.skip_back = skip_back
            self.skip_exercise_forward = skip_exercise_forward
            self.pause = pause
            self.restart = restart
            self.stop_callback = stop
            self.started = False
            self.stopped = False
            FakeServer.instances.append(self)

        def start(self):
            self.started = True
            return f"http://{self.host}:{self.port}/"

        def stop(self):
            self.stopped = True

        def page_is_open(self):
            return False

    opened: list[str] = []
    monkeypatch.setattr(main_module, "SessionServer", FakeServer)
    monkeypatch.setattr(main_module, "open_in_browser", lambda url: opened.append(url))

    assert main(["--seed", "1"]) == 0

    assert len(FakeServer.instances) == 1
    server = FakeServer.instances[0]
    assert server.host == "127.0.0.1"  # loopback only, no firewall prompt
    assert server.port == Settings().webview_port
    assert server.started and server.stopped  # started for the run, stopped after
    # The URL start() returned was the one handed to the browser.
    assert opened == [f"http://{server.host}:{server.port}/"]
    # A workbook session: no + and - for next time, only the faint line.
    assert server.nudge is None and server.next_times is None
    assert server.next_time_note == main_module.NEXT_TIME_NEEDS_THE_FILE
    # The provider the server was given computes a real view of the session.
    assert isinstance(server.view_provider(), SessionView)
    # The same server is wired to read the training history back, served from
    # the session log at /history alongside the live view.
    assert server.history_provider is not None
    assert isinstance(server.history_provider(), TrainingHistory)
    # The live page's open-workbook button is wired to a callback; the page
    # opens the workbook through the server, it never edits it itself.
    assert server.open_workbook is not None
    # The skip buttons are wired to the shared control the runner honours, so a
    # skip requested from the page moves the session.
    assert server.skip_forward is not None
    assert server.skip_back is not None
    assert server.pause is not None
    # The restart button is wired to the same control, so a restart from the
    # page starts the whole workout over.
    assert server.restart is not None
    # The stop button is wired too, so the page can terminate the session process.
    assert server.stop_callback is not None


def test_restart_leaves_the_first_run_unfinished_and_completes_the_second(
    monkeypatch, tmp_path, workbook_path
):
    # A restart through the real log seam: a restart during the first run
    # abandons it without finishing its log row (so it stays NULL-ended and the
    # mid-flight exercise is never recorded), then a fresh draw re-runs from the
    # top and that run is finished and recorded.
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    # Capture the shared control main builds so the fake clock can drive a
    # restart from the "browser" thread on the first wait.
    controls: list = []
    real_control = main_module.Control

    def capture_control():
        control = real_control()
        controls.append(control)
        return control

    monkeypatch.setattr(main_module, "Control", capture_control)

    class RestartOnceClock:
        """Fires a restart on the very first wait, then never again — so the
        first run is abandoned at its start and the re-run finishes cleanly."""

        def __init__(self) -> None:
            self.now = 0.0
            self.fired = False

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float, wake=None) -> bool:
            if not self.fired and controls:
                controls[-1].restart()
                self.fired = True
                return True  # woken by the restart request
            if seconds > 0:
                self.now += seconds
            return False

    monkeypatch.setattr(main_module, "RealClock", RestartOnceClock)

    assert main(["--seed", "1"]) == 0

    conn = sqlite3.connect(db)
    try:
        sessions = conn.execute(
            "SELECT id, ended_at FROM sessions ORDER BY id"
        ).fetchall()
        exercises = conn.execute(
            "SELECT session_id, name FROM completed_exercises ORDER BY id"
        ).fetchall()
    finally:
        conn.close()

    # Two session rows: the abandoned first run and the completed re-run.
    assert len(sessions) == 2
    first_id, first_ended = sessions[0]
    second_id, second_ended = sessions[1]
    # The restarted run was never finished — NULL ended_at, reads as unfinished —
    # and its mid-flight exercise was never recorded.
    assert first_ended is None
    assert [name for sid, name in exercises if sid == first_id] == []
    # The re-run completed: finished and its exercises recorded in order.
    assert second_ended is not None
    assert [name for sid, name in exercises if sid == second_id] == [
        "prepare",
        "deadlift",
        "15 pushups",
    ]


def test_stop_leaves_the_run_unfinished_and_exits(monkeypatch, tmp_path, workbook_path):
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    controls: list = []
    real_control = main_module.Control

    def capture_control():
        control = real_control()
        controls.append(control)
        return control

    monkeypatch.setattr(main_module, "Control", capture_control)

    class StopOnceClock:
        def __init__(self) -> None:
            self.now = 0.0
            self.fired = False

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float, wake=None) -> bool:
            if not self.fired and controls:
                controls[-1].stop()
                self.fired = True
                return True
            if seconds > 0:
                self.now += seconds
            return False

    monkeypatch.setattr(main_module, "RealClock", StopOnceClock)

    assert main(["--seed", "1"]) == 0

    conn = sqlite3.connect(db)
    try:
        sessions = conn.execute("SELECT id, ended_at FROM sessions").fetchall()
        exercises = conn.execute("SELECT name FROM completed_exercises").fetchall()
    finally:
        conn.close()

    assert len(sessions) == 1
    assert sessions[0][1] is None
    assert exercises == []


def test_log_failure_before_a_restart_is_still_reported(
    monkeypatch, tmp_path, capsys, workbook_path
):
    # A transient log failure during a run that is then abandoned by a restart
    # must not be lost: main reassigns session_log on each restart, so a failure
    # on the first run's instance would vanish if only the final instance were
    # inspected. The no-silent-errors invariant requires the first run's failure
    # to surface even though the re-run logged cleanly.
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    class FirstRunFailsLog:
        """A fake session log whose first *started* run reports a write failure
        and every later run succeeds — so the abandoned first run degrades while
        the re-run records cleanly. Keyed on start()-call order, not instance
        order, since main builds a throwaway instance before the loop."""

        instances: list = []
        starts: list = []

        def __init__(self, _path, must_exist=False) -> None:
            self.failure = self.trouble = None
            FirstRunFailsLog.instances.append(self)

        def start(self, _workout, _started_at, _stretch_set=None) -> None:
            FirstRunFailsLog.starts.append(self)
            if len(FirstRunFailsLog.starts) == 1:
                self.failure = (
                    "session log unavailable, training not recorded: disk full"
                )

        def record_exercise(self, _name, _when) -> None:
            pass

        def record_stretch(self, _name, _row, _when) -> None:
            pass

        def finish(self, _when) -> None:
            pass

    monkeypatch.setattr(main_module, "SessionLog", FirstRunFailsLog)

    # Drive a single restart on the first wait, then run to the end (mirrors the
    # restart test's clock and control capture).
    controls: list = []
    real_control = main_module.Control

    def capture_control():
        control = real_control()
        controls.append(control)
        return control

    monkeypatch.setattr(main_module, "Control", capture_control)

    class RestartOnceClock:
        def __init__(self) -> None:
            self.now = 0.0
            self.fired = False

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float, wake=None) -> bool:
            if not self.fired and controls:
                controls[-1].restart()
                self.fired = True
                return True
            if seconds > 0:
                self.now += seconds
            return False

    monkeypatch.setattr(main_module, "RealClock", RestartOnceClock)

    assert main(["--seed", "1"]) == 0

    # Two runs started: the abandoned first and the completed re-run. The first
    # recorded the failure; the second (the final one main inspects) saw none —
    # so a naive "inspect only the last run" would miss it.
    assert len(FirstRunFailsLog.starts) == 2
    assert FirstRunFailsLog.starts[0].failure is not None
    assert FirstRunFailsLog.starts[-1].failure is None
    # Yet the abandoned run's failure is still reported — retained across the
    # restart, not lost.
    out = capsys.readouterr().out
    assert "disk full" in out


def test_random_pointer_runs_a_picked_workout_end_to_end(monkeypatch, tmp_path, capsys):
    # The random pointer through the whole entry point: a workbook whose
    # exercises pointer says "random" runs a workout the program picked, with a
    # fixed --seed making the pick reproducible — no CLI flag, no prompt.
    from tests.conftest import build_workbook, default_exercise_blocks

    workbook_path = build_workbook(
        tmp_path / "wb.xlsx", exercises=("random", default_exercise_blocks())
    )
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "3"]) == 0

    conn = sqlite3.connect(db)
    try:
        workout = conn.execute("SELECT workout FROM sessions").fetchone()[0]
    finally:
        conn.close()
    # The program chose one of the sheet's real workouts, never the lookup table.
    assert workout in {"Monday", "Tuesday"}


def test_a_marked_exercise_is_recorded_under_its_stripped_name(monkeypatch, tmp_path):
    # The stretch marker is stripped before the name is used for anything, the
    # session log included — `deadlift _x_` is spoken and recorded as
    # `deadlift`. This is the whole log seam end to end (resolve → merge →
    # runner → SessionLog); the existing recording test only covers unmarked
    # names.
    import datetime as dt

    from tests.conftest import build_workbook, default_stretch_blocks

    workbook_path = build_workbook(
        tmp_path / "wb.xlsx",
        exercises=(
            "W",
            [
                (
                    "W",
                    ["Name", "Time"],
                    [
                        ("prepare", dt.time(0, 0, 30)),
                        ("deadlift _x_", dt.time(0, 1, 0)),
                        ("15 pushups", dt.time(0, 0, 30)),
                    ],
                )
            ],
        ),
        stretches=("none", default_stretch_blocks()),
    )
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    speaker = FakeSpeaker()
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker)
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    assert main(["--seed", "1"]) == 0

    # Spoken under the stripped name, never with the marker still attached.
    assert "deadlift" in speaker.said
    assert "deadlift _x_" not in speaker.said

    # And recorded under the stripped name in the session log.
    conn = sqlite3.connect(db)
    try:
        recorded = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM completed_exercises ORDER BY position"
            )
        ]
    finally:
        conn.close()
    assert recorded == ["prepare", "deadlift", "15 pushups"]


def test_seeded_restarts_draw_fresh_stretches(monkeypatch, tmp_path):
    # A restart re-draws stretches. Under a fixed --seed the *first* plan stays
    # reproducible, but each restart must advance one shared stretch RNG so it
    # draws a genuinely fresh plan — not the identical plan a freshly re-seeded
    # RNG would produce. Two seeded restarts drawing the same stretch plan is
    # the bug this pins.
    import datetime as dt

    from tests.conftest import build_workbook

    # A scarce pool: 60 s of rest fits exactly one 40 s stretch, and four equal
    # candidates compete for that one slot, so which one is drawn depends on the
    # RNG stream — a fresh draw picks differently, an identical draw does not.
    workbook_path = build_workbook(
        tmp_path / "wb.xlsx",
        exercises=(
            "W",
            [
                (
                    "W",
                    ["Name", "Time"],
                    [
                        ("warm", dt.time(0, 2, 0)),  # 120 s − 60 s ex time = 60 s rest
                        ("last", dt.time(0, 0, 30)),  # last: cut short, no gap
                    ],
                )
            ],
        ),
        stretches=(
            "Pool",
            [
                (
                    "Pool",
                    ["Name", "Time", "Probability", "Effort"],
                    [
                        ("stretch a", dt.time(0, 0, 40), 0.5, 2),
                        ("stretch b", dt.time(0, 0, 40), 0.5, 2),
                        ("stretch c", dt.time(0, 0, 40), 0.5, 2),
                        ("stretch d", dt.time(0, 0, 40), 0.5, 2),
                    ],
                )
            ],
        ),
    )
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)

    # Record the drawn stretches of each plan main builds (initial + each restart).
    drawn: list[tuple[str, ...]] = []
    real_merge = main_module.merge
    # Each read of the stretch history hands out a new one, so the test can
    # see which read each plan used.
    reads: list[StretchHistory] = []

    def fake_history(settings, pool):
        reads.append(StretchHistory(sessions_per_week=len(reads) + 1))
        return reads[-1]

    monkeypatch.setattr(main_module, "_stretch_history", fake_history)
    used: list[StretchHistory] = []

    def spy_merge(resolved, pool, settings, rng, history):
        used.append(history)
        plan = real_merge(resolved, pool, settings, rng, history)
        drawn.append(tuple(s.name for e in plan.exercises for s in e.stretches))
        return plan

    monkeypatch.setattr(main_module, "merge", spy_merge)

    # Capture the shared control so the clock can drive restarts from the
    # "browser" thread (mirrors the restart tests above).
    controls: list = []
    real_control = main_module.Control

    def capture_control():
        control = real_control()
        controls.append(control)
        return control

    monkeypatch.setattr(main_module, "Control", capture_control)

    class RestartTwiceClock:
        """Fire a restart on the first two runs' first wait, then run clean — so
        main draws three plans (the initial one plus two restart re-draws)."""

        def __init__(self) -> None:
            self.now = 0.0
            self.fires_left = 2

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float, wake=None) -> bool:
            if self.fires_left > 0 and controls:
                controls[-1].restart()
                self.fires_left -= 1
                return True
            if seconds > 0:
                self.now += seconds
            return False

    monkeypatch.setattr(main_module, "RealClock", RestartTwiceClock)

    assert main(["--seed", "7"]) == 0

    # Three plans were drawn from one shared, --seed-pinned stretch RNG.
    assert len(drawn) == 3
    # The restarts drew fresh stretches. With the bug (a fresh Random(seed) per
    # draw) all three draws would be the identical plan, so this set collapses to
    # one; a shared advancing RNG makes at least two of them differ.
    assert len(set(drawn)) > 1
    # The calibration and the first plan share one read at startup; every
    # restart reads afresh, so it plans with what the log holds after the
    # run it threw away.
    assert len(reads) == 3
    assert [h.sessions_per_week for h in used] == [1, 2, 3]


def test_error_path_returns_one(monkeypatch, capsys):
    def boom():
        raise SettingsError("bad .env, line 3")

    monkeypatch.setattr(main_module, "load_settings", boom)
    assert main([]) == 1
    err = capsys.readouterr().err
    assert "bad .env" in err


def test_startup_error_pops_a_box_when_no_console_is_visible(monkeypatch, capsys):
    # Launched hidden, a stderr line lands in a hidden console — a silent error
    # in practice. The same message must surface as a popup, or the launcher
    # just looks dead.
    def boom():
        raise SettingsError("bad .env, line 3")

    boxes: list[str] = []
    monkeypatch.setattr(main_module, "load_settings", boom)
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    monkeypatch.setattr(main_module, "_show_error_box", boxes.append)

    assert main([]) == 1

    assert "bad .env" in capsys.readouterr().err  # the terminal line still written
    assert boxes == ["error: bad .env, line 3"]


def test_startup_error_stays_in_the_terminal_when_it_is_visible(monkeypatch, capsys):
    # Run from a real terminal the error is already visible; a popup on top of
    # it would just nag.
    def boom():
        raise SettingsError("bad .env, line 3")

    boxes: list[str] = []
    monkeypatch.setattr(main_module, "load_settings", boom)
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: True)
    monkeypatch.setattr(main_module, "_show_error_box", boxes.append)

    assert main([]) == 1

    assert "bad .env" in capsys.readouterr().err
    assert boxes == []


def test_a_workout_cell_expression_error_takes_the_reported_path(
    monkeypatch, capsys, tmp_path
):
    # resolve_workout validates the exercises sheet's name-cell expressions; its
    # failure must land in the same reported path as every other
    # malformed-workbook error — a message and exit 1, never a traceback.
    from tests.conftest import build_workbook

    path = build_workbook(
        tmp_path / "wb.xlsx",
        exercises=("Monday", [("Monday", ["Name"], [("deadlift //",)])]),
    )
    env = tmp_path / ".env"
    env.write_text(f"WORKBOOK_PATH={path}\n", encoding="utf-8")
    monkeypatch.setattr(
        main_module, "load_settings", lambda: load_settings(env_file=env)
    )
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: True)

    assert main([]) == 1

    err = capsys.readouterr().err
    assert "empty '//' alternative" in err
    assert "block 'Monday'" in err


class TestWorkoutsSource:
    """WORKOUTS_PATH wins over WORKBOOK_PATH, and its ending picks the reader."""

    def first_lines(self, monkeypatch, capsys, settings):
        monkeypatch.setattr(main_module, "load_settings", lambda: settings)
        assert main(["--plan-only", "--seed", "1"]) == 0
        return capsys.readouterr().out.splitlines()[:3]

    def test_a_json_workout_file_is_read(self, monkeypatch, capsys, tmp_path):
        source = PROJECT_ROOT / "examples" / "example_workouts.json"
        settings = Settings(workouts_path=source, session_log_path=tmp_path / "l")
        assert self.first_lines(monkeypatch, capsys, settings)[:2] == [
            f"Workouts: {source}",
            "",
        ]

    def test_a_workbook_may_be_named_there_too(
        self, monkeypatch, capsys, tmp_path, workbook_path
    ):
        settings = Settings(
            workouts_path=workbook_path, session_log_path=tmp_path / "l"
        )
        assert self.first_lines(monkeypatch, capsys, settings)[0] == (
            f"Workbook: {workbook_path}"
        )

    def test_with_both_set_startup_says_the_workbook_is_not_read(
        self, monkeypatch, capsys, tmp_path, workbook_path
    ):
        source = PROJECT_ROOT / "examples" / "example_workouts.json"
        settings = Settings(
            workbook_path=workbook_path,
            workouts_path=source,
            session_log_path=tmp_path / "l",
        )
        assert self.first_lines(monkeypatch, capsys, settings)[:3] == [
            f"Workouts: {source}",
            f"note: WORKOUTS_PATH is set, so WORKBOOK_PATH ({workbook_path}) "
            f"is not read",
            "",
        ]

    def test_the_note_shows_also_when_the_workbook_is_set_to_its_default(
        self, monkeypatch, capsys, tmp_path
    ):
        source = PROJECT_ROOT / "examples" / "example_workouts.json"
        settings_file = tmp_path / "machine-settings.txt"
        settings_file.write_text(
            f"WORKBOOK_PATH=examples/example_workouts.xlsx\n"
            f"WORKOUTS_PATH={source}\n"
            f"SESSION_LOG_PATH={tmp_path / 'l'}\n",
            encoding="utf-8",
        )
        settings = load_settings(env_file=settings_file)
        assert settings.workbook_path == Settings().workbook_path
        assert self.first_lines(monkeypatch, capsys, settings)[1].startswith(
            "note: WORKOUTS_PATH is set, so WORKBOOK_PATH"
        )


# --- Weekly frequency: main plans with the stretch history -------------------------


def _frequency_pool():
    return StretchBlock(
        heading="Pool",
        place="stretch pool 'Pool'",
        stretches=(
            StretchRow(
                name="neck rolls",
                time=dt.timedelta(seconds=30),
                probability=None,
                effort=2,
                row=3,
                frequency=1.0,
            ),
        ),
    )


def test_a_pool_with_no_frequency_row_never_opens_the_log(monkeypatch, tmp_path):
    def no_read(*_args, **_kwargs):
        raise AssertionError("the log must not be read")

    monkeypatch.setattr(main_module, "read_stretch_history", no_read)
    settings = Settings(session_log_path=tmp_path / "log.sqlite3")
    assert main_module._stretch_history(settings, None) is EMPTY
    probability_pool = dataclasses.replace(
        _frequency_pool(),
        stretches=(
            dataclasses.replace(
                _frequency_pool().stretches[0], probability=0.5, frequency=None
            ),
        ),
    )
    assert main_module._stretch_history(settings, probability_pool) is EMPTY


def test_a_pool_with_a_frequency_row_reads_the_log_as_of_now(monkeypatch, tmp_path):
    db = tmp_path / "log.sqlite3"
    calls = []
    monkeypatch.setattr(
        main_module,
        "read_stretch_history",
        lambda path, now: calls.append((path, now)) or EMPTY,
    )
    when = dt.datetime(2026, 12, 22, 18, 0)
    settings = Settings(session_log_path=db)
    main_module._stretch_history(settings, _frequency_pool(), now=lambda: when)
    assert calls == [(db, when)]


def test_a_real_log_read_for_a_plan_is_left_unchanged(tmp_path):
    # Read only: the reader never creates a missing log, and leaves an
    # existing one byte for byte as it was.
    db = tmp_path / "log.sqlite3"
    settings = Settings(session_log_path=db)
    assert main_module._stretch_history(settings, _frequency_pool()) == EMPTY
    assert not db.exists()
    log = SessionLog(db)
    log.start("Monday", dt.datetime.now() - dt.timedelta(days=1), "Pool")
    log.record_exercise("prepare", dt.datetime.now() - dt.timedelta(days=1))
    log.record_stretch("neck rolls", "neck rolls", dt.datetime.now())
    before = db.read_bytes()
    history = main_module._stretch_history(settings, _frequency_pool())
    assert history.done_within("neck rolls", dt.timedelta(days=7)) == 1
    assert db.read_bytes() == before


def test_plan_only_plans_with_the_history_and_records_nothing(
    monkeypatch, tmp_path, workbook_path
):
    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    marker = StretchHistory(sessions_per_week=2.5)
    monkeypatch.setattr(main_module, "_stretch_history", lambda s, p: marker)
    seen = []
    real_merge = main_module.merge
    real_calibration = main_module.probability_calibration

    def spy_merge(resolved, pool, settings, rng, history):
        seen.append(("merge", history))
        return real_merge(resolved, pool, settings, rng, history)

    def spy_calibration(pool, resolved, allow, history):
        seen.append(("calibration", history))
        return real_calibration(pool, resolved, allow, history)

    monkeypatch.setattr(main_module, "merge", spy_merge)
    monkeypatch.setattr(main_module, "probability_calibration", spy_calibration)
    assert main(["--plan-only", "--seed", "1"]) == 0
    assert seen == [("calibration", marker), ("merge", marker)]
    assert not db.exists()


# --- The start lock: one workout at a time ------------------------------------


def _quiet_run(monkeypatch, workbook_path, db):
    """A real run with no sound, no clock and no session view."""
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=workbook_path, session_log_path=db),
    )
    speaker = FakeSpeaker()
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: speaker)
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    monkeypatch.setattr(main_module, "_start_session_view", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "START_LOCK_WAIT", 0.1)
    return speaker


def test_a_second_session_is_refused_while_one_holds_the_start_lock(
    monkeypatch, tmp_path, workbook_path, capsys
):
    from homegym.session_lock import ALREADY, SessionLock, lock_path

    db = tmp_path / "log.sqlite3"
    speaker = _quiet_run(monkeypatch, workbook_path, db)
    boxes = []
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    monkeypatch.setattr(main_module, "_show_error_box", boxes.append)
    with SessionLock(lock_path(db)) as other:
        assert other.acquire()
        assert main(["--seed", "1"]) == 1
    assert boxes == [f"error: {ALREADY}"]
    assert ALREADY in capsys.readouterr().err
    assert speaker.said == []
    assert not db.exists()


def test_plan_only_and_a_speed_preview_take_no_lock(
    monkeypatch, tmp_path, workbook_path
):
    from homegym.session_lock import SessionLock, lock_path

    db = tmp_path / "log.sqlite3"
    speaker = _quiet_run(monkeypatch, workbook_path, db)
    with SessionLock(lock_path(db)) as other:
        assert other.acquire()
        assert main(["--plan-only", "--seed", "1"]) == 0
        assert main(["--seed", "1", "--speed", "4"]) == 0
    assert speaker.said[-1] == FINISH_ANNOUNCEMENT


def test_a_session_holds_the_lock_while_it_runs_and_lets_it_go_after(
    monkeypatch, tmp_path, workbook_path
):
    from homegym.session_lock import is_free, lock_path

    db = tmp_path / "log.sqlite3"
    speaker = _quiet_run(monkeypatch, workbook_path, db)
    free_while_speaking = []
    say = speaker.say

    def say_and_look(name):
        free_while_speaking.append(is_free(lock_path(db)))
        say(name)

    monkeypatch.setattr(speaker, "say", say_and_look)
    assert main(["--seed", "1"]) == 0
    assert free_while_speaking and not any(free_while_speaking)
    assert is_free(lock_path(db))


def test_a_lock_that_cannot_be_used_starts_the_session_with_a_note(
    monkeypatch, tmp_path, workbook_path, capsys
):
    db = tmp_path / "log.sqlite3"
    speaker = _quiet_run(monkeypatch, workbook_path, db)
    monkeypatch.setattr(
        main_module, "lock_path", lambda log: tmp_path / "no such folder" / "x.lock"
    )
    assert main(["--seed", "1"]) == 0
    assert (
        "note: starting without the start lock: cannot open" in capsys.readouterr().out
    )
    assert speaker.said[-1] == FINISH_ANNOUNCEMENT


def test_a_startup_error_after_the_lock_lets_it_go(monkeypatch, tmp_path):
    from homegym.session_lock import is_free, lock_path

    db = tmp_path / "log.sqlite3"
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workbook_path=tmp_path / "missing.xlsx", session_log_path=db),
    )
    assert main(["--seed", "1"]) == 1
    assert is_free(lock_path(db))


@pytest.mark.parametrize(
    "unplanned",
    [PermissionError(13, "the workbook is open in Excel"), ValueError("odd cell")],
)
def test_an_unplanned_startup_exception_lets_the_lock_go(
    monkeypatch, tmp_path, workbook_path, unplanned
):
    from homegym.session_lock import is_free, lock_path

    db = tmp_path / "log.sqlite3"
    _quiet_run(monkeypatch, workbook_path, db)
    taken = []

    def read_content(path):
        taken.append(not is_free(lock_path(db)))
        raise unplanned

    monkeypatch.setattr(main_module, "read_content", read_content)
    with pytest.raises(type(unplanned)):
        main(["--seed", "1"])
    assert taken == [True]  # it was held when the exception came
    assert is_free(lock_path(db))


@pytest.mark.parametrize(
    "error",
    [SettingsError("WEBVIEW_PORT: not a port"), FileNotFoundError("missing.xlsx")],
)
def test_a_startup_error_lets_the_lock_go_before_its_box(
    monkeypatch, tmp_path, workbook_path, error
):
    from homegym.session_lock import SessionLock, lock_path

    db = tmp_path / "log.sqlite3"
    _quiet_run(monkeypatch, workbook_path, db)

    def read_content(path):
        raise error

    monkeypatch.setattr(main_module, "read_content", read_content)
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    free_under_the_box = []

    def box(message):
        # While the box is up, another start can take the lock.
        with SessionLock(lock_path(db)) as other:
            free_under_the_box.append(other.acquire() and other.held)

    monkeypatch.setattr(main_module, "_show_error_box", box)
    assert main(["--seed", "1"]) == 1
    assert free_under_the_box == [True]


def test_a_refused_start_shows_its_box_without_touching_the_others_lock(
    monkeypatch, tmp_path, workbook_path
):
    from homegym.session_lock import SessionLock, is_free, lock_path

    db = tmp_path / "log.sqlite3"
    _quiet_run(monkeypatch, workbook_path, db)
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    held_under_the_box = []
    monkeypatch.setattr(
        main_module,
        "_show_error_box",
        lambda message: held_under_the_box.append(not is_free(lock_path(db))),
    )
    with SessionLock(lock_path(db)) as other:
        assert other.acquire()
        # The refused run lets go of a lock it never held: no error, and the
        # other session keeps its lock.
        assert main(["--seed", "1"]) == 1
        assert other.held
    assert held_under_the_box == [True]
    assert is_free(lock_path(db))
