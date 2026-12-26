"""The runner walks a SessionPlan, announcing and waiting.

The clock and the speaker are the same fake ``Timeline`` object: it records an
interleaved log of every ``say`` and ``sleep`` in the order they happen and
advances an in-memory clock so nothing ever sleeps for real. That lets the
suite assert the announce/wait sequence exactly, and — by charging speech a
cost or overshooting each sleep — prove the runner measures elapsed time against
the monotonic clock instead of summing sleeps (so a long session does not
drift).
"""

from __future__ import annotations

import datetime as dt
import threading

from homegym.merge import (
    PlannedExercise,
    PlannedStretch,
    SessionPlan,
)
from homegym.log import SessionLog, read_history
from homegym.runner import (
    Control,
    FINISH_ANNOUNCEMENT,
    ScaledClock,
    run_session,
)

SEC = dt.timedelta(seconds=1)
ZERO = dt.timedelta(0)


class Timeline:
    """A fake that is both the clock and the speaker.

    ``speech_cost`` is how many seconds each ``say`` consumes; ``overshoot`` is
    how far each ``sleep`` runs past what it was asked for. Both default to zero
    (an ideal, instant, exact machine). The clock never moves backwards.

    To drive a skip deterministically without a second thread, ``arm_skip``
    schedules a control's ``skip_forward`` to fire just before a chosen sleep;
    an interruptible sleep whose wake event is set returns "woken" at once
    without advancing the clock, standing in for a skip that arrived mid-wait.
    """

    def __init__(self, speech_cost: float = 0.0, overshoot: float = 0.0) -> None:
        self.now = 0.0
        self.speech_cost = speech_cost
        self.overshoot = overshoot
        self.events: list[tuple] = []
        self._sleep_count = 0
        self._skip_at: tuple[Control, int, str] | None = None

    def arm_skip(self, control: Control, before_sleep: int) -> None:
        """Fire ``control.skip_forward()`` right before the ``before_sleep``-th
        interruptible sleep (0-indexed), simulating a skip requested from the
        server thread while that segment is being waited out."""
        self._skip_at = (control, before_sleep, "forward")

    def arm_skip_back(self, control: Control, before_sleep: int) -> None:
        """Like :meth:`arm_skip`, but fires ``control.skip_back()`` — a skip-back
        requested from the server thread mid-wait."""
        self._skip_at = (control, before_sleep, "back")

    def arm_skip_exercise(self, control: Control, before_sleep: int) -> None:
        """Like :meth:`arm_skip`, but fires ``control.skip_exercise_forward()``
        — a jump to the next exercise requested from the server thread
        mid-wait."""
        self._skip_at = (control, before_sleep, "exercise")

    # --- clock seam ---
    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
        if self._skip_at is not None:
            control, index, direction = self._skip_at
            if self._sleep_count == index:
                if direction == "back":
                    control.skip_back()
                elif direction == "exercise":
                    control.skip_exercise_forward()
                else:
                    control.skip_forward()
        self._sleep_count += 1
        self.events.append(("sleep", round(seconds, 9), round(self.now, 9)))
        if wake is not None and wake.is_set():
            # A skip is pending: the wait is cut short, so the clock does not
            # advance the full segment.
            return True
        if seconds > 0:
            self.now += seconds + self.overshoot
        return False

    # --- speaker seam ---
    def say(self, text: str) -> None:
        self.events.append(("say", text, round(self.now, 9)))
        self.now += self.speech_cost

    # --- helpers for assertions ---
    def script(self) -> list[tuple]:
        """Just the kind+payload of each event, dropping timestamps."""
        return [(kind, payload) for kind, payload, _at in self.events]

    def positive_sleeps(self) -> list[float]:
        return [p for kind, p, _at in self.events if kind == "sleep" and p > 0]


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


def test_announces_each_exercise_then_waits_until_the_next_spoken_cue():
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    run_session(plan, tl, tl)

    assert tl.script() == [
        ("say", "prepare"),
        ("sleep", 7.0),  # exercise time + silent rest
        ("say", "deadlift"),
        ("sleep", 3.0),  # last exercise's time
        ("say", FINISH_ANNOUNCEMENT),
    ]


def test_silent_rest_happens_before_placed_stretches():
    stretches = (
        PlannedStretch(name="neck rolls", time=40 * SEC, effort=1),
        PlannedStretch(name="couch stretch", time=120 * SEC, effort=4),
    )
    plan = _plan(
        _exercise("deadlift", 80 * SEC, stretches=stretches, silent_rest=30 * SEC),
        _exercise("cooldown", 10 * SEC),
    )
    tl = Timeline()
    run_session(plan, tl, tl)

    assert tl.script() == [
        ("say", "deadlift"),
        ("sleep", 110.0),  # exercise time + silent rest before any stretch
        ("say", "neck rolls"),
        ("sleep", 40.0),
        ("say", "couch stretch"),
        ("sleep", 120.0),
        ("say", "cooldown"),
        ("sleep", 10.0),
        ("say", FINISH_ANNOUNCEMENT),
    ]


def test_a_scaled_clock_compresses_the_waits_and_leaves_speech_alone():
    # --speed preview: the same plan runs with every wait divided by the factor
    # while the spoken sequence stays identical, so a whole workout can be
    # heard in a fraction of its length. The factor is a power of two so the
    # divided sleeps stay exact in float arithmetic and the script compares
    # with plain equality.
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    run_session(plan, tl, ScaledClock(tl, 4.0))

    assert tl.script() == [
        ("say", "prepare"),
        ("sleep", 1.75),  # 7s until the next spoken cue, at 4x
        ("say", "deadlift"),
        ("sleep", 0.75),  # 3s last exercise time at 4x
        ("say", FINISH_ANNOUNCEMENT),
    ]


def test_finish_spoken_with_no_wait_after_the_last_exercise():
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    run_session(plan, tl, tl)

    # The final event is the spoken finish, and nothing is waited after the
    # last exercise's time (its silent rest is zero).
    assert tl.events[-1][:2] == ("say", FINISH_ANNOUNCEMENT)
    assert tl.script()[-3:] == [
        ("say", "deadlift"),
        ("sleep", 3.0),
        ("say", FINISH_ANNOUNCEMENT),
    ]


def test_empty_plan_only_speaks_the_finish():
    tl = Timeline()
    run_session(_plan(), tl, tl)
    assert tl.script() == [("say", FINISH_ANNOUNCEMENT)]


def test_calls_back_after_each_exercise_runs_to_completion():
    # The completion seam fires once per exercise, in order, only after that
    # exercise's whole interval has elapsed — never for the finish.
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    completed: list[tuple[str, float]] = []
    run_session(
        plan, tl, tl, on_exercise_complete=lambda e: completed.append((e.name, tl.now))
    )

    # prepare completes at 7s (5s exercise + 2s rest); deadlift at 10s. The
    # timestamps prove the callback fires only once the interval is fully spent.
    assert completed == [("prepare", 7.0), ("deadlift", 10.0)]


def test_exact_schedule_when_nothing_costs_time():
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    run_session(plan, tl, tl)
    # total_duration = first interval (7s) + last exercise time (3s) = 10s.
    assert tl.now == plan.total_duration.total_seconds() == 10.0


def test_speech_time_is_absorbed_so_the_session_does_not_drift():
    # Each announcement eats 2 real seconds. A naive runner that slept each
    # segment's full duration would finish 2s late per announcement; measuring
    # against the clock instead pins the schedule so only the very last (post-
    # schedule) finish announcement is left uncompensated.
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=4 * SEC),
        _exercise("deadlift", 6 * SEC),
    )
    cost = 2.0
    tl = Timeline(speech_cost=cost)
    run_session(plan, tl, tl)

    total = plan.total_duration.total_seconds()  # 9 + 6 = 15s
    # Session-body waits caught the clock back up to the plan exactly; only the
    # trailing finish announcement (spoken after the schedule) adds its cost.
    assert tl.now == total + cost
    # Compensation really happened: the waits that followed an announcement
    # were shortened by the speech cost rather than sleeping the full duration.
    assert 7.0 in tl.positive_sleeps()  # prepare's 9s cue interval shortened by 2s
    assert 4.0 in tl.positive_sleeps()  # deadlift 6s shortened by 2s


def test_sleep_overshoot_is_absorbed_so_the_session_does_not_drift():
    # Every sleep runs 0.5s long. Summing sleeps would drift further behind
    # with each segment; catching up to the deadline bounds the error to a
    # single overshoot no matter how many segments there are.
    plan = _plan(
        _exercise("a", 10 * SEC, silent_rest=10 * SEC),
        _exercise("b", 10 * SEC, silent_rest=10 * SEC),
        _exercise("c", 10 * SEC),
    )
    overshoot = 0.5
    tl = Timeline(overshoot=overshoot)
    run_session(plan, tl, tl)

    total = plan.total_duration.total_seconds()  # 20 + 20 + 10 = 50s
    # Three waits ran, but drift stayed at one overshoot, not three.
    assert tl.now == total + overshoot


# --- Announce seam -----------------------------------------------------------


def test_on_announce_fires_for_each_exercise_and_stretch_with_labels():
    # The announce seam fires the moment each exercise or stretch is announced
    # (never for the finish), carrying its label, kind, length until the next
    # spoken cue, and the next exercise — enough for a live progress line.
    stretches = (PlannedStretch(name="neck rolls", time=40 * SEC, effort=1),)
    plan = _plan(
        _exercise("deadlift", 80 * SEC, stretches=stretches, silent_rest=30 * SEC),
        _exercise("cooldown", 10 * SEC),
    )
    tl = Timeline()
    seen: list[tuple] = []
    run_session(
        plan,
        tl,
        tl,
        on_announce=lambda a: seen.append(
            (a.label, a.kind, a.length, a.next_exercise, a.segment_start)
        ),
    )

    assert seen == [
        ("deadlift", "exercise", 110 * SEC, "cooldown", ZERO),
        ("neck rolls", "stretch", 40 * SEC, "cooldown", 110 * SEC),
        # last exercise: nothing next
        ("cooldown", "exercise", 10 * SEC, None, 150 * SEC),
    ]


def test_on_announce_fires_before_the_speaker_starts_the_cue():
    # The browser uses this seam to show the current item. It must update before
    # the blocking TTS call starts, otherwise the user can hear one cue while the
    # page still shows the previous one.
    plan = _plan(_exercise("prepare", 5 * SEC), _exercise("deadlift", 3 * SEC))
    tl = Timeline(speech_cost=1)

    run_session(
        plan,
        tl,
        tl,
        on_announce=lambda a: tl.events.append(("announce", a.label, round(tl.now, 9))),
    )

    assert tl.events[:2] == [
        ("announce", "prepare", 0.0),
        ("say", "prepare", 0.0),
    ]


def test_no_announce_seam_runs_identically_and_never_fires_for_the_finish():
    # Without the seam the runner is unchanged; with it, the finish announcement
    # is never reported through it (it is not an exercise or a stretch).
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    bare = Timeline()
    run_session(plan, bare, bare)

    announced = Timeline()
    labels: list[str] = []
    run_session(
        plan, announced, announced, on_announce=lambda a: labels.append(a.label)
    )

    assert announced.script() == bare.script()  # the seam changes no behavior
    assert labels == ["prepare", "deadlift"]  # exercises only, no FINISH


# --- Skip control seam -------------------------------------------------------


def test_forward_skip_abandons_current_exercise_and_stays_pinned():
    # A skip requested during the first exercise's opening wait cuts that wait
    # short, drops the rest of the exercise, and advances to the next one. The
    # skipped exercise never completes (so it is never logged), the finish stays
    # pinned to the clock, and the dropped time is recorded.
    plan = _plan(
        _exercise("prepare", 10 * SEC, silent_rest=10 * SEC),  # interval 20s
        _exercise("deadlift", 10 * SEC, silent_rest=10 * SEC),  # interval 20s
        _exercise("cooldown", 10 * SEC),  # last: interval is its 10s exercise time
    )
    tl = Timeline()
    control = Control()
    control.skip_forward()  # pending before the run: fires on the first wait
    completed: list[str] = []
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    # The opening cue-to-cue wait was cut short and the runner moved straight on.
    assert tl.script()[:3] == [
        ("say", "prepare"),
        ("sleep", 20.0),  # the full cue interval, woken early by the skip
        ("say", "deadlift"),
    ]
    # Skipped past ⇒ not completed; the exercises that ran in full are.
    assert completed == ["deadlift", "cooldown"]
    # prepare's whole 20s interval was dropped from the schedule.
    assert control.net_skipped == 20 * SEC
    # deadlift (20s) + cooldown's exercise time (10s) actually elapsed; the
    # skipped 20s never did, so no drift crept in.
    assert tl.now == 30.0


def test_forward_skip_during_the_final_exercise_finishes_without_completing_it():
    # Edge timing: a forward skip on the *last* exercise has no next exercise to
    # advance to, so it just ends the session — the finish is spoken, the
    # skipped final exercise never completes (so it is never logged), and its
    # unspent remainder is folded into net_skipped so the finish stays honest.
    plan = _plan(
        _exercise("a", 10 * SEC, silent_rest=10 * SEC),  # interval 20s
        _exercise("cooldown", 10 * SEC),  # last: interval is its 10s exercise time
    )
    tl = Timeline()
    control = Control()
    # sleep 0 is a's full cue interval; sleep 1 is cooldown's exercise time —
    # fire the skip there, during the final exercise.
    tl.arm_skip(control, before_sleep=1)
    completed: list[str] = []
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    # The final exercise's opening wait was cut short and the loop ended, so the
    # finish is spoken with no next exercise announced.
    assert tl.script()[-3:] == [
        ("say", "cooldown"),
        ("sleep", 10.0),  # the final cue interval, woken early by the skip
        ("say", FINISH_ANNOUNCEMENT),
    ]
    # a ran to completion; the skipped-past final exercise did not, so it is not
    # logged.
    assert completed == ["a"]
    # Only cooldown's whole 10s interval was dropped from the schedule.
    assert control.net_skipped == 10 * SEC
    # a's 20s interval elapsed; the dropped 10s never did, so no drift crept in.
    assert tl.now == 20.0


def test_forward_skip_mid_exercise_still_suppresses_its_completion():
    # A skip that arrives after some of an exercise has been waited out (here
    # during a placed stretch) still abandons the whole exercise: its completion
    # does not fire, and only the interval time not yet spent is dropped.
    stretch = PlannedStretch(name="couch stretch", time=40 * SEC, effort=4)
    plan = _plan(
        # interval = 10 (exercise) + 40 (stretch) + 30 (rest) = 80s
        _exercise("deadlift", 10 * SEC, stretches=(stretch,), silent_rest=30 * SEC),
        _exercise("cooldown", 10 * SEC),
    )
    tl = Timeline()
    control = Control()
    tl.arm_skip(control, before_sleep=1)  # fire during the stretch's wait
    completed: list[str] = []
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    # The exercise time plus silent rest and the stretch announcement happened;
    # the stretch's wait was cut short and the runner advanced to the next exercise.
    assert tl.script()[:4] == [
        ("say", "deadlift"),
        ("sleep", 40.0),  # exercise time + silent rest, waited in full
        ("say", "couch stretch"),
        ("sleep", 40.0),  # the stretch wait, woken early by the skip
    ]
    assert completed == ["cooldown"]  # deadlift was skipped past, never logged
    # 40s of the 80s interval was already spent, so 40s was dropped.
    assert control.net_skipped == 40 * SEC


def test_forward_skip_moves_to_the_next_spoken_stretch_not_next_exercise():
    stretches = (
        PlannedStretch(name="neck rolls", time=5 * SEC, effort=1),
        PlannedStretch(name="couch stretch", time=7 * SEC, effort=4),
    )
    plan = _plan(
        _exercise("deadlift", 10 * SEC, stretches=stretches, silent_rest=10 * SEC),
        _exercise("cooldown", 10 * SEC),
    )
    tl = Timeline()
    control = Control()
    control.skip_forward()
    completed: list[str] = []

    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    assert tl.script()[:5] == [
        ("say", "deadlift"),
        ("sleep", 20.0),
        ("say", "neck rolls"),
        ("sleep", 5.0),
        ("say", "couch stretch"),
    ]
    assert completed == ["cooldown"]
    assert control.net_skipped == 20 * SEC


def test_forward_skip_during_a_stretch_moves_to_the_next_spoken_stretch():
    stretches = (
        PlannedStretch(name="neck rolls", time=5 * SEC, effort=1),
        PlannedStretch(name="couch stretch", time=7 * SEC, effort=4),
    )
    plan = _plan(
        _exercise("deadlift", 10 * SEC, stretches=stretches, silent_rest=10 * SEC),
        _exercise("cooldown", 10 * SEC),
    )
    tl = Timeline()
    control = Control()
    tl.arm_skip(control, before_sleep=1)

    run_session(plan, tl, tl, control=control)

    assert tl.script()[:5] == [
        ("say", "deadlift"),
        ("sleep", 20.0),
        ("say", "neck rolls"),
        ("sleep", 5.0),
        ("say", "couch stretch"),
    ]
    assert control.net_skipped == 5 * SEC


def test_control_with_no_skip_runs_identically_to_no_control():
    # Carrying a control that is never signalled must not change a thing: an
    # un-skipped session sounds exactly like one run without a control at all.
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    bare = Timeline()
    run_session(plan, bare, bare)

    controlled = Timeline()
    run_session(plan, controlled, controlled, control=Control())

    assert controlled.script() == bare.script()
    assert controlled.now == bare.now
    assert Control().net_skipped == ZERO


def test_control_hands_out_each_forward_skip_once():
    # The runner-facing seam: each requested skip is consumed exactly once, and
    # a fresh control has nothing pending and no skipped time.
    control = Control()
    assert control.take_forward() is False
    assert control.net_skipped == ZERO

    control.skip_forward()
    control.skip_forward()
    assert control.take_forward() is True
    assert control.take_forward() is True
    assert control.take_forward() is False


def test_back_skip_reruns_previous_exercise_and_moves_finish_later():
    # A skip-back requested while the second exercise is running abandons that
    # attempt (so it is not logged) and drops back to re-run the previous
    # exercise from the top. The session genuinely gets longer, so net_skipped
    # goes negative by the re-added exercise's interval and the finish moves
    # later — the signed-scalar mirror of a forward skip.
    plan = _plan(
        _exercise("a", 10 * SEC, silent_rest=10 * SEC),  # interval 20s
        _exercise("b", 10 * SEC, silent_rest=10 * SEC),  # interval 20s
        _exercise("c", 10 * SEC),  # last: interval is its 10s exercise time
    )
    tl = Timeline()
    control = Control()
    # Fire during b's opening cue interval: sleep 0 is a, sleep 1 is b.
    tl.arm_skip_back(control, before_sleep=1)
    completed: list[str] = []
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    # a ran, then b was abandoned at its start and a was re-run, then b and c
    # ran in full. b's abandoned first attempt never completed, so it is logged
    # only once; a is logged twice because it truly ran twice.
    assert completed == ["a", "a", "b", "c"]
    # One whole a-interval (20s) was re-added, so net skipped is -20s: the
    # finish moves 20s later, not earlier.
    assert control.net_skipped == -20 * SEC
    # No drift: a(20) twice + b(20) + c(10) = 70s actually elapsed.
    assert tl.now == 70.0


def test_back_skip_after_partial_elapsed_subtracts_previous_interval_plus_partial():
    # Edge timing: a skip-back that arrives *after* part of the current exercise
    # has already elapsed (here during a placed stretch, after its exercise time
    # and silent rest are spent) re-adds two things to the schedule — the whole
    # previous exercise's interval *and* the partial time already spent on this
    # attempt, which is also re-run. net_skipped therefore falls by (previous
    # interval + elapsed partial), pinning the elapsed_here term.
    stretch = PlannedStretch(name="neck rolls", time=5 * SEC, effort=1)
    plan = _plan(
        _exercise("a", 10 * SEC, silent_rest=10 * SEC),  # interval 20s
        _exercise("b", 10 * SEC, stretches=(stretch,), silent_rest=10 * SEC),
        _exercise("c", 10 * SEC),  # last: interval is its 10s exercise time
    )
    tl = Timeline()
    control = Control()
    # sleep 0 is a; sleep 1 is b's exercise+silent-rest cue interval; sleep 2 is
    # b's stretch — fire there, after 20s of b has already elapsed.
    tl.arm_skip_back(control, before_sleep=2)
    completed: list[str] = []
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    # a ran, b's exercise+silent rest elapsed then the stretch was cut short and
    # a was re-run, then b and c ran in full. b's abandoned attempt never completed.
    assert completed == ["a", "a", "b", "c"]
    # Previous interval a (20s) + the 20s already spent on b = 40s re-added.
    assert control.net_skipped == -40 * SEC
    # No drift: a(20) + partial b(20) + a(20) + b(25) + c(10) = 95s elapsed.
    assert tl.now == 95.0


def test_back_skip_at_the_first_exercise_reruns_it_from_the_top():
    # There is no exercise before the first, so a skip-back there simply re-runs
    # the current one from the top rather than falling off the front.
    plan = _plan(
        _exercise("a", 10 * SEC),
        _exercise("b", 10 * SEC),
    )
    tl = Timeline()
    control = Control()
    control.skip_back()  # pending before the run: fires on the very first wait
    completed: list[str] = []
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    # a's first attempt was abandoned at its start and re-run; then a and b ran.
    assert completed == ["a", "b"]
    # Nothing before a to re-add and none of a had elapsed, so the finish is
    # unmoved.
    assert control.net_skipped == ZERO


def test_control_hands_out_each_back_skip_once():
    # The back-skip seam mirrors the forward one: each request is consumed once,
    # and consuming a forward skip does not swallow a pending back skip.
    control = Control()
    assert control.take_back() is False

    control.skip_back()
    control.skip_back()
    assert control.take_back() is True
    assert control.take_back() is True
    assert control.take_back() is False

    # A forward and a back pending together: taking the forward leaves the back.
    control.skip_forward()
    control.skip_back()
    assert control.take_forward() is True
    assert control.take_back() is True
    assert control.take_forward() is False
    assert control.take_back() is False


# --- Restart control seam ----------------------------------------------------


def test_run_session_returns_false_when_it_runs_to_the_end():
    # The normal outcome: a session that reaches its finish reports "not
    # restarted", so the caller finishes its log row.
    tl = Timeline()
    assert run_session(_plan(_exercise("a", 3 * SEC)), tl, tl) is False


def test_restart_stops_the_session_without_finishing_or_completing():
    # A restart requested during the first exercise stops the whole run at once:
    # run_session returns True, speaks no finish, and completes no exercise (the
    # in-flight one never ran to the end, so it is never logged).
    plan = _plan(
        _exercise("a", 10 * SEC, silent_rest=10 * SEC),
        _exercise("b", 10 * SEC),
    )
    tl = Timeline()
    control = Control()
    control.restart()  # pending before the run: fires on the very first wait
    completed: list[str] = []
    restarted = run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    assert restarted is True
    assert completed == []  # nothing ran to completion, so nothing is recorded
    # The finish is never spoken on a restart — the session did not finish.
    assert ("say", FINISH_ANNOUNCEMENT) not in tl.script()
    # It got as far as announcing "a" and cutting its opening wait short.
    assert tl.script()[:2] == [("say", "a"), ("sleep", 20.0)]


def test_control_hands_out_each_restart_once():
    # The runner-facing seam: a fresh control has no restart pending, and each
    # request is consumed exactly once.
    control = Control()
    assert control.take_restart() is False

    control.restart()
    assert control.take_restart() is True
    assert control.take_restart() is False


def test_stop_stops_the_session_without_finishing_or_completing():
    plan = _plan(
        _exercise("a", 10 * SEC, silent_rest=10 * SEC),
        _exercise("b", 10 * SEC),
    )
    control = Control()
    tl = _StopsAt(control, index=0, action="stop")  # in the very first wait
    completed: list[str] = []

    restarted = run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    assert restarted is False
    assert control.stopped is True
    assert completed == []
    assert ("say", FINISH_ANNOUNCEMENT) not in tl.script()
    assert tl.script() == [("say", "a"), ("sleep", 20.0)]


def test_a_stop_before_the_first_name_says_nothing():
    control = Control()
    control.stop()
    tl = Timeline()

    assert run_session(_plan(_exercise("a", 10 * SEC)), tl, tl, control=control) is (
        False
    )
    assert tl.script() == []


def test_stop_takes_priority_over_restart_and_skips():
    control = Control()
    control.skip_forward()
    control.skip_back()
    control.restart()
    control.stop()

    assert control.take_stop() is True
    assert control.take_restart() is False
    assert control.take_forward() is False
    assert control.take_back() is False
    assert control.stopped is True


def test_pause_freezes_the_runner_schedule_until_resume():
    class PauseClock:
        def __init__(self, control: Control) -> None:
            self.now = 0.0
            self.control = control
            self.sleeps: list[float] = []

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
            self.sleeps.append(round(seconds, 9))
            if len(self.sleeps) == 1:
                self.control.toggle_pause(dt.datetime(2026, 8, 10, 13, 0, 0))
                return True
            if len(self.sleeps) == 2:
                self.now += 100
                self.control.toggle_pause(dt.datetime(2026, 8, 10, 13, 1, 40))
                return True
            if seconds > 0:
                self.now += seconds
            return False

    plan = _plan(_exercise("a", 10 * SEC))
    control = Control()
    clock = PauseClock(control)
    speaker = Timeline()

    run_session(plan, speaker, clock, control=control)

    assert clock.sleeps == [10.0, 3600, 10.0]
    assert clock.now == 110.0
    assert speaker.script() == [("say", "a"), ("say", FINISH_ANNOUNCEMENT)]


def test_restart_takes_priority_over_a_pending_skip():
    # A restart replaces the whole session, so consuming it drops any pending
    # skip — the session those would have moved is being thrown away wholesale.
    control = Control()
    control.skip_forward()
    control.skip_back()
    control.restart()

    assert control.take_restart() is True
    assert control.take_forward() is False
    assert control.take_back() is False


def test_reset_skipped_zeroes_the_offset():
    # A restart resets the net-skipped total so the fresh session's finish time
    # starts honest rather than carrying the abandoned run's offset.
    control = Control()
    control.record_skipped(30 * SEC)
    assert control.net_skipped == 30 * SEC
    control.reset_skipped()
    assert control.net_skipped == ZERO


def test_reset_for_restart_drops_controls_queued_during_the_handoff():
    # The restart race: after the runner consumes the restart (take_restart) but
    # before the fresh session starts, the server thread fires more controls.
    # Those belong to the session being thrown away, so reset_for_restart must
    # clear every pending request and the wake event; otherwise the new run's
    # first wait would wake early and act on a stale skip/restart.
    control = Control()
    control.restart()
    assert control.take_restart() is True  # the runner consumed the restart

    # Between take_restart() and the new session starting, more controls arrive.
    control.skip_forward()
    control.restart()
    control.skip_back()
    assert control.wake_event.is_set()  # the queued controls set the wake event

    control.reset_for_restart()

    # Nothing leaks into the fresh run: no pending skip/restart and the wake
    # event is clear, so the new session's first wait blocks normally.
    assert control.take_forward() is False
    assert control.take_back() is False
    assert control.take_restart() is False
    assert control.wake_event.is_set() is False


def test_reset_for_restart_leaves_a_clean_control_running_identically():
    # Resetting a control that had nothing queued is a no-op: a session carrying
    # it still runs exactly like one with a fresh control and no skips.
    plan = _plan(
        _exercise("prepare", 5 * SEC, silent_rest=2 * SEC),
        _exercise("deadlift", 3 * SEC),
    )
    control = Control()
    control.reset_for_restart()
    controlled = Timeline()
    run_session(plan, controlled, controlled, control=control)

    bare = Timeline()
    run_session(plan, bare, bare)
    assert controlled.script() == bare.script()


def test_skipped_past_exercise_is_not_written_to_the_session_log(tmp_path):
    # End-to-end through the real log seam: the runner records an exercise only
    # when its completion seam fires, and a forward skip suppresses that seam,
    # so a skipped-past exercise never reaches the SQLite log.
    plan = _plan(
        _exercise("prepare", 10 * SEC, silent_rest=10 * SEC),
        _exercise("deadlift", 10 * SEC, silent_rest=10 * SEC),
        _exercise("cooldown", 10 * SEC),
    )
    tl = Timeline()
    control = Control()
    control.skip_forward()  # abandons "prepare" on its first wait

    db = tmp_path / "log.sqlite3"
    log = SessionLog(db)
    log.start(plan.workout_heading, dt.datetime(2026, 8, 9, 18, 0, 0))
    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: log.record_exercise(
            e.name, dt.datetime(2026, 8, 9, 18, 0, 0)
        ),
        control=control,
    )
    log.finish(dt.datetime(2026, 8, 9, 18, 5, 0))

    recorded = {t.name for t in read_history(db).exercise_totals}
    assert "prepare" not in recorded  # skipped past ⇒ never happened ⇒ never logged
    assert recorded == {"deadlift", "cooldown"}


def test_exercise_skip_jumps_to_the_next_exercise_ignoring_stretches():
    # next ▸▸: one click lands on the next exercise announcement, dropping the
    # current exercise's remaining wait, silent rest and every stretch not yet
    # spoken — no clicking through stretch cues.
    plan = _plan(
        _exercise(
            "warmup",
            5 * SEC,
            stretches=[
                PlannedStretch(name="neck rolls", time=3 * SEC, effort=2),
                PlannedStretch(name="hip opener", time=4 * SEC, effort=2),
            ],
            silent_rest=2 * SEC,
        ),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    control = Control()
    control.skip_exercise_forward()  # pending before the run: fires on the first wait
    completed: list[str] = []

    run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    spoken = [payload for kind, payload in tl.script() if kind == "say"]
    assert spoken == ["warmup", "deadlift", FINISH_ANNOUNCEMENT]
    # The whole 14 s window (5 work + 2 silent + 3 + 4 stretches) was dropped.
    assert control.net_skipped == 14 * SEC
    # The abandoned exercise never completed, so it is never logged.
    assert completed == ["deadlift"]


def test_exercise_skip_during_a_stretch_drops_only_the_remaining_stretches():
    plan = _plan(
        _exercise(
            "warmup",
            5 * SEC,
            stretches=[
                PlannedStretch(name="neck rolls", time=3 * SEC, effort=2),
                PlannedStretch(name="hip opener", time=4 * SEC, effort=2),
            ],
            silent_rest=2 * SEC,
        ),
        _exercise("deadlift", 3 * SEC),
    )
    tl = Timeline()
    control = Control()
    # Sleeps: 0 = the 7 s exercise wait, 1 = neck rolls; fire during hip opener.
    tl.arm_skip_exercise(control, before_sleep=2)

    run_session(plan, tl, tl, control=control)

    spoken = [payload for kind, payload in tl.script() if kind == "say"]
    # hip opener was announced, then cut; nothing else of warmup's window ran.
    assert spoken == [
        "warmup",
        "neck rolls",
        "hip opener",
        "deadlift",
        FINISH_ANNOUNCEMENT,
    ]
    # 10 s had elapsed (7 wait + 3 neck rolls) of the 14 s window: 4 s dropped.
    assert control.net_skipped == 4 * SEC


def test_exercise_skip_on_the_final_exercise_speaks_the_finish():
    plan = _plan(
        _exercise(
            "only",
            5 * SEC,
            stretches=[PlannedStretch(name="neck rolls", time=3 * SEC, effort=2)],
        )
    )
    tl = Timeline()
    control = Control()
    control.skip_exercise_forward()
    completed: list[str] = []

    restarted = run_session(
        plan,
        tl,
        tl,
        on_exercise_complete=lambda e: completed.append(e.name),
        control=control,
    )

    spoken = [payload for kind, payload in tl.script() if kind == "say"]
    assert spoken == ["only", FINISH_ANNOUNCEMENT]
    assert restarted is False
    assert completed == []  # skipped, so never logged


def test_control_hands_out_each_exercise_skip_once():
    control = Control()
    assert control.take_exercise_forward() is False
    control.skip_exercise_forward()
    control.skip_exercise_forward()
    assert control.take_exercise_forward() is True
    assert control.take_exercise_forward() is True
    assert control.take_exercise_forward() is False


def test_restart_and_stop_drop_a_pending_exercise_skip():
    # The session an exercise skip would have moved is being replaced or
    # abandoned wholesale, so the pending jump must not leak into what follows.
    control = Control()
    control.skip_exercise_forward()
    control.restart()
    assert control.take_restart() is True
    assert control.take_exercise_forward() is False

    control = Control()
    control.skip_exercise_forward()
    control.stop()
    assert control.take_stop() is True
    assert control.take_exercise_forward() is False


# --- on_stretch_complete: the seam the log records stretches through --------------


def _stretch_plan():
    return _plan(
        _exercise(
            "prepare",
            2 * SEC,
            stretches=(
                PlannedStretch(
                    name="neck rolls", time=1 * SEC, effort=1, row="neck rolls"
                ),
                PlannedStretch(
                    name="calf", time=1 * SEC, effort=2, row="calf // [left && right]"
                ),
            ),
        ),
        _exercise("deadlift", 3 * SEC),
    )


class _StopsAt(Timeline):
    """A Timeline that asks ``control`` to restart or stop right before the
    ``index``-th sleep, as the server thread would mid-wait."""

    def __init__(self, control: Control, index: int, action: str) -> None:
        super().__init__()
        self._control, self._index, self._action = control, index, action

    def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
        if self._sleep_count == self._index:
            getattr(self._control, self._action)()
        return super().sleep(seconds, wake)


def _completed(plan, tl, control=None):
    done: list = []
    returned = run_session(
        plan, tl, tl, control=control, on_stretch_complete=done.append
    )
    return returned, [(s.name, s.row) for s in done]


def test_each_stretch_held_to_the_end_is_reported_with_its_row():
    tl = Timeline()
    assert _completed(_stretch_plan(), tl) == (
        False,
        [("neck rolls", "neck rolls"), ("calf", "calf // [left && right]")],
    )


def test_a_stretch_skipped_forward_is_not_reported():
    # Sleeps: 0 prepare, 1 neck rolls, 2 calf, 3 deadlift.
    control = Control()
    tl = Timeline()
    tl.arm_skip(control, before_sleep=1)
    assert _completed(_stretch_plan(), tl, control)[1] == [
        ("calf", "calf // [left && right]")
    ]


def test_skipping_to_the_next_exercise_reports_none_of_the_rest():
    control = Control()
    tl = Timeline()
    tl.arm_skip_exercise(control, before_sleep=1)
    assert _completed(_stretch_plan(), tl, control)[1] == []


def test_a_stretch_run_again_after_a_skip_back_is_reported_again():
    control = Control()
    tl = Timeline()
    tl.arm_skip_back(control, before_sleep=3)
    names = [name for name, _row in _completed(_stretch_plan(), tl, control)[1]]
    assert names == ["neck rolls", "calf", "neck rolls", "calf"]


def test_a_restart_or_a_stop_mid_stretch_reports_only_what_finished():
    for action, returned in (("restart", True), ("stop", False)):
        control = Control()
        tl = _StopsAt(control, index=2, action=action)
        assert _completed(_stretch_plan(), tl, control) == (
            returned,
            [("neck rolls", "neck rolls")],
        )
