"""The session writes its times for next time once, when it is over: at the
end, on stop, on Ctrl+C and on an error, never on a preview and never to a
workbook. The clicks are made on ``live.pending`` directly, as the session
view will; nothing speaks, nothing listens on a port, and every file is in
``tmp_path``."""

from __future__ import annotations

import datetime as dt
import json

import pytest

import homegym.main as main_module
from homegym import store
from homegym.main import main
from homegym.settings import Settings

S = dt.timedelta(seconds=1)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """No real error box, no sound."""
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)
    monkeypatch.setattr(main_module, "make_speaker", lambda settings: FakeSpeaker())


class FakeSpeaker:
    def say(self, name: str) -> None:
        pass


class FastClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake=None) -> bool:
        if seconds > 0:
            self.now += seconds
        return False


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
                    {"name": "prepare", "time": "0:10"},
                    {"name": "squat"},
                    {"name": "wall sit"},
                    # The last exercise takes no clicks.
                    {"name": "bow", "time": "0:10"},
                ],
            }
        ],
        "stretch_sets": [],
    }


@pytest.fixture
def workouts(tmp_path, monkeypatch):
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8")
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workouts_path=path, session_log_path=tmp_path / "log.sqlite3"),
    )
    return path


def click(monkeypatch, *nudges):
    """Stand in for the session view: when the session starts, click the
    exercise lines named in ``nudges`` (index, seconds). Returns the live
    sessions seen."""
    seen = []

    def view(live, settings, now, control, speed):
        seen.append(live)
        for index, seconds in nudges:
            live.pending.nudge(live.targets.exercises[index], seconds * S)
        return None

    monkeypatch.setattr(main_module, "_start_session_view", view)
    return seen


def rows(path):
    return json.loads(path.read_text(encoding="utf-8"))["exercise_sets"][0]["rows"]


def pool(path):
    return json.loads(path.read_text(encoding="utf-8"))["pools"]["exercises"]


def backups(path):
    return sorted(path.parent.glob("workouts.backup-*.json"))


def test_the_clicks_are_written_when_the_session_ends(workouts, monkeypatch, capsys):
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    click(monkeypatch, (0, 5), (1, -20), (2, 6))

    assert main(["--seed", "1"]) == 0

    assert rows(workouts)[0]["time"] == "0:15"
    assert pool(workouts)[0]["time"] == "2:40"
    assert rows(workouts)[2] == {"name": "wall sit", "time": "5:06"}
    assert len(backups(workouts)) == 1
    out = capsys.readouterr().out
    assert (
        "note: next time: exercise set 'Legs', row 1 (prepare) gets 0:15 "
        "(this session had 0:10)"
    ) in out


def test_no_clicks_leave_the_file_alone(workouts, monkeypatch):
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    click(monkeypatch)
    before = workouts.read_bytes()

    assert main(["--seed", "1"]) == 0

    assert workouts.read_bytes() == before
    assert backups(workouts) == []


def test_a_stopped_session_writes_them_too(workouts, monkeypatch):
    controls = []
    real_control = main_module.Control

    def capture_control():
        controls.append(real_control())
        return controls[-1]

    monkeypatch.setattr(main_module, "Control", capture_control)

    class StopClock(FastClock):
        def sleep(self, seconds, wake=None):
            controls[-1].stop()
            return True

    monkeypatch.setattr(main_module, "RealClock", StopClock)
    click(monkeypatch, (0, 5))

    assert main(["--seed", "1"]) == 0

    assert rows(workouts)[0]["time"] == "0:15"


def test_ctrl_c_writes_them_and_still_ends_the_program(workouts, monkeypatch):
    class InterruptedClock(FastClock):
        def sleep(self, seconds, wake=None):
            raise KeyboardInterrupt

    monkeypatch.setattr(main_module, "RealClock", InterruptedClock)
    click(monkeypatch, (0, 5))

    with pytest.raises(KeyboardInterrupt):
        main(["--seed", "1"])

    assert rows(workouts)[0]["time"] == "0:15"


def test_a_failed_write_is_reported_and_hides_nothing(workouts, monkeypatch, capsys):
    class BrokenClock(FastClock):
        def sleep(self, seconds, wake=None):
            raise RuntimeError("the clock broke")

    def failing(path, pending, settings):
        raise OSError("disk full")

    monkeypatch.setattr(main_module, "RealClock", BrokenClock)
    monkeypatch.setattr(main_module, "write_pending", failing)
    click(monkeypatch, (0, 5))

    with pytest.raises(RuntimeError, match="the clock broke"):
        main(["--seed", "1"])

    assert "times for next time were not saved: disk full" in capsys.readouterr().out


def test_a_file_gone_before_the_end_is_reported(workouts, monkeypatch, capsys):
    monkeypatch.setattr(main_module, "RealClock", FastClock)

    def view(live, settings, now, control, speed):
        live.pending.nudge(live.targets.exercises[0], 5 * S)
        workouts.unlink()  # removed while the session runs
        return None

    monkeypatch.setattr(main_module, "_start_session_view", view)

    assert main(["--seed", "1"]) == 0

    out = capsys.readouterr().out
    assert "note: times for next time were not saved: " in out
    assert "is gone; the workout file is unchanged" in out
    assert not workouts.exists() and backups(workouts) == []


def test_the_log_is_finished_before_the_write(workouts, monkeypatch):
    # The training's end goes in the log first; the write comes after, so
    # nothing in it can delay the end time or leave the session unfinished.
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    click(monkeypatch, (0, 5))
    order = []
    real_write = main_module.write_pending
    real_finish = main_module.SessionLog.finish

    def write(path, pending, settings):
        order.append("write")
        return real_write(path, pending, settings)

    def finish(self, ended_at):
        order.append("finish")
        return real_finish(self, ended_at)

    monkeypatch.setattr(main_module, "write_pending", write)
    monkeypatch.setattr(main_module.SessionLog, "finish", finish)

    assert main(["--seed", "1"]) == 0

    assert order == ["finish", "write"]


def test_a_restart_keeps_the_clicks_and_writes_them_once(workouts, monkeypatch):
    controls = []
    real_control = main_module.Control

    def capture_control():
        controls.append(real_control())
        return controls[-1]

    monkeypatch.setattr(main_module, "Control", capture_control)

    class RestartOnceClock(FastClock):
        fired = False

        def sleep(self, seconds, wake=None):
            if not RestartOnceClock.fired:
                RestartOnceClock.fired = True
                controls[-1].restart()
                return True
            return super().sleep(seconds, wake)

    monkeypatch.setattr(main_module, "RealClock", RestartOnceClock)
    seen = click(monkeypatch, (0, 5))
    builds, built = [], []
    real_plan_targets = main_module.plan_targets

    def counting_targets(document, resolved, plan, stretch_set):
        builds.append(plan)
        built.append(real_plan_targets(document, resolved, plan, stretch_set))
        return built[-1]

    monkeypatch.setattr(main_module, "plan_targets", counting_targets)

    writes = []
    real_write = main_module.write_pending

    def counting(path, pending, settings):
        writes.append(1)
        return real_write(path, pending, settings)

    monkeypatch.setattr(main_module, "write_pending", counting)

    assert main(["--seed", "1"]) == 0

    assert writes == [1]
    assert rows(workouts)[0]["time"] == "0:15"
    # Built again for the restart's new plan, and that is what the view sees.
    assert len(builds) == 2 and builds[1] is not builds[0]
    assert builds[1] is seen[0].plan
    assert seen[0].targets is built[1]


def test_a_preview_saves_nothing(workouts, monkeypatch, capsys):
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    click(monkeypatch, (0, 5))
    before = workouts.read_bytes()

    assert main(["--seed", "1", "--speed", "4"]) == 0

    assert workouts.read_bytes() == before
    assert "preview — the times for next time are not saved" in capsys.readouterr().out


def test_a_workbook_session_has_no_targets_and_is_never_written(
    tmp_path, monkeypatch, workbook_path
):
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(
            workbook_path=workbook_path, session_log_path=tmp_path / "log.sqlite3"
        ),
    )
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    seen = click(monkeypatch)
    before = workbook_path.read_bytes()

    assert main(["--seed", "1"]) == 0

    assert all(t is None for t in seen[0].targets.exercises)
    assert workbook_path.read_bytes() == before


class Boom(Exception):
    pass


def test_a_fault_finding_targets_at_start_never_stops_the_workout(
    workouts, monkeypatch, capsys
):
    monkeypatch.setattr(main_module, "RealClock", FastClock)

    def broken(*args):
        raise Boom("odd row")

    monkeypatch.setattr(main_module, "plan_targets", broken)
    seen = click(monkeypatch)
    before = workouts.read_bytes()

    assert main(["--seed", "1"]) == 0

    assert all(t is None for t in seen[0].targets.exercises)
    assert "+ and - for next time are off for this plan: odd row" in (
        capsys.readouterr().out
    )
    assert workouts.read_bytes() == before


def test_a_fault_finding_targets_at_restart_keeps_the_earlier_clicks(
    workouts, monkeypatch, capsys
):
    controls = []
    real_control = main_module.Control

    def capture_control():
        controls.append(real_control())
        return controls[-1]

    monkeypatch.setattr(main_module, "Control", capture_control)

    class RestartOnceClock(FastClock):
        fired = False

        def sleep(self, seconds, wake=None):
            if not RestartOnceClock.fired:
                RestartOnceClock.fired = True
                controls[-1].restart()
                return True
            return super().sleep(seconds, wake)

    monkeypatch.setattr(main_module, "RealClock", RestartOnceClock)
    real_plan_targets = main_module.plan_targets
    calls = []

    def fails_the_second_time(*args):
        calls.append(1)
        if len(calls) > 1:
            raise Boom("odd row")
        return real_plan_targets(*args)

    monkeypatch.setattr(main_module, "plan_targets", fails_the_second_time)
    seen = click(monkeypatch, (0, 5))

    assert main(["--seed", "1"]) == 0

    assert all(t is None for t in seen[0].targets.exercises)
    assert rows(workouts)[0]["time"] == "0:15"
    assert "are off for this plan: odd row" in capsys.readouterr().out


def test_ctrl_c_in_the_write_still_finishes_the_log(workouts, monkeypatch, tmp_path):
    import sqlite3

    monkeypatch.setattr(main_module, "RealClock", FastClock)
    click(monkeypatch, (0, 5))

    def interrupted(path, pending, settings):
        raise KeyboardInterrupt

    monkeypatch.setattr(main_module, "write_pending", interrupted)

    with pytest.raises(KeyboardInterrupt):
        main(["--seed", "1"])

    conn = sqlite3.connect(tmp_path / "log.sqlite3")
    try:
        ((ended_at,),) = conn.execute("SELECT ended_at FROM sessions").fetchall()
    finally:
        conn.close()
    assert ended_at is not None


# --- The view's + and -, wired to the live session ----------------------------


def test_a_workout_file_session_offers_the_buttons(workouts, monkeypatch):
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    seen = []

    def view(live, settings, now, control, speed):
        seen.append((live.next_time_on, live.next_time_note))
        state = main_module._next_time_view(live)
        seen.append(state)
        seen.append(main_module._nudge(live, 0, 5, state["version"]))
        seen.append(main_module._next_time_view(live)["lines"][0])
        return None

    monkeypatch.setattr(main_module, "_start_session_view", view)

    assert main(["--seed", "1"]) == 0

    (on, note), state, answer, after = seen
    assert on and note == main_module.NEXT_TIME_SAVED_AT_THE_END
    assert state["version"] == 0
    assert state["summary"].splitlines()[0].startswith("prepare")
    assert state["lines"][0] == {"seconds": 10, "delta": 0, "where": "exercise set row"}
    assert answer == after == {"seconds": 15, "delta": 5, "where": "exercise set row"}
    assert rows(workouts)[0]["time"] == "0:15"  # written when it ended


def test_a_click_on_a_line_with_no_target_or_an_old_plan_changes_nothing(
    workouts, monkeypatch
):
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    found = []

    def view(live, settings, now, control, speed):
        lines = main_module._next_time_view(live)["lines"]
        found.append(main_module._nudge(live, len(lines), 5, 0))  # past the end
        with pytest.raises(main_module.StalePlan):
            main_module._nudge(live, 0, 5, 1)
        found.append(bool(live.pending))
        return None

    monkeypatch.setattr(main_module, "_start_session_view", view)
    before = workouts.read_bytes()

    assert main(["--seed", "1"]) == 0

    assert found == [None, False]
    assert workouts.read_bytes() == before


def test_a_preview_offers_no_buttons(workouts, monkeypatch):
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    seen = []
    monkeypatch.setattr(
        main_module,
        "_start_session_view",
        lambda live, *a: seen.append((live.next_time_on, live.next_time_note)),
    )

    assert main(["--seed", "1", "--speed", "4"]) == 0

    assert seen == [(False, main_module.NEXT_TIME_NOT_IN_A_PREVIEW)]


def test_a_restart_counts_a_new_plan_version(workouts, monkeypatch):
    controls = []
    real_control = main_module.Control

    def capture_control():
        controls.append(real_control())
        return controls[-1]

    monkeypatch.setattr(main_module, "Control", capture_control)

    class RestartOnceClock(FastClock):
        fired = False

        def sleep(self, seconds, wake=None):
            if not RestartOnceClock.fired:
                RestartOnceClock.fired = True
                controls[-1].restart()
                return True
            return super().sleep(seconds, wake)

    monkeypatch.setattr(main_module, "RealClock", RestartOnceClock)
    seen = click(monkeypatch)

    assert main(["--seed", "1"]) == 0

    assert seen[0].version == 1


def test_a_click_after_the_session_is_over_is_refused(workouts, monkeypatch):
    # The session closes under the lock before it writes, so a late click
    # can never land in the clicks while they are written.
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    seen = click(monkeypatch, (0, 5))
    writes = []
    real_write = main_module.write_pending

    def write(path, pending, settings):
        live = seen[0]
        writes.append(live.closed)
        with pytest.raises(main_module.SessionOver):
            main_module._nudge(live, 0, 5, live.version)
        assert main_module._next_time_view(live)["closed"]
        return real_write(path, pending, settings)

    monkeypatch.setattr(main_module, "write_pending", write)

    assert main(["--seed", "1"]) == 0

    assert writes == [True]
    assert rows(workouts)[0]["time"] == "0:15"  # the click before it counts


# --- Tonight's scale in the session view --------------------------------------


@pytest.mark.parametrize(
    "tonight, shown",
    [
        ({"stretch_set": "Hips", "stretch_scale": 1 / 3}, 1 / 3),
        ({"stretch_set": "Hips"}, 1.0),
        ({"stretch_set": "none", "stretch_scale": 0.5}, 1.0),  # no stretches tonight
    ],
)
def test_the_view_gets_tonights_scale_and_the_log_only_the_set(
    workouts, monkeypatch, tonight, shown
):
    doc = document()
    doc["tonight"].update(tonight)
    doc["pools"]["stretches"] = [{"name": "hip", "time": "0:20"}]
    doc["stretch_sets"] = [{"name": "Hips", "rows": [{"name": "hip", "frequency": 7}]}]
    workouts.write_text(store.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    seen = click(monkeypatch)
    started = []
    real_log = main_module.SessionLog

    class Log(real_log):
        def start(self, *args):
            started.append(args)
            return super().start(*args)

    monkeypatch.setattr(main_module, "SessionLog", Log)

    assert main(["--seed", "1"]) == 0

    (live,) = seen
    assert live.stretch_scale == pytest.approx(shown)
    sets = "Hips" if tonight["stretch_set"] == "Hips" else None
    assert [args[0] for args in started] == ["Legs"]
    assert [args[2] for args in started] == [sets]  # the set's name, as before


def test_a_workout_file_session_has_only_its_own_controls(workouts, monkeypatch):
    # «configure workouts with Excel» would open a file this session does not
    # read, and a user without Excel has nothing to open it with. The training
    # history is in the editor, where the page goes when the session is over.
    monkeypatch.setattr(main_module, "RealClock", FastClock)
    made = []

    class Recorder:
        def __init__(self, view_provider, port, **kwargs):
            self.kwargs = kwargs
            self.port = port
            made.append(self)

        def start(self):
            return f"http://127.0.0.1:{self.port}/"

        def stop(self):
            pass

        def page_is_open(self):
            return False

    monkeypatch.setattr(main_module, "SessionServer", Recorder)
    monkeypatch.setattr(main_module, "open_in_browser", lambda url: None)

    assert main(["--seed", "1"]) == 0

    assert len(made) == 1
    assert made[0].kwargs["open_workbook"] is None
    assert made[0].kwargs["history_provider"] is None
    for own in ("skip_back", "skip_forward", "pause", "restart", "stop", "nudge"):
        assert made[0].kwargs[own] is not None
