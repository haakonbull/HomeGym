"""Walks a :class:`~.merge.SessionPlan` out loud in real time.

The runner announces each exercise, waits its exercise time plus any silent rest,
then announces and holds each placed stretch, and ends the session with a spoken
finish. Silent rest is deliberately right after the exercise rather than after a
stretch, because otherwise the user would keep holding the last spoken stretch
through silence that was meant to be rest.

**No drift.** A 45-minute session must still line up with the clock at the end,
so the runner never sleeps for a segment's raw duration. Instead it tracks a
running *deadline* — the planned elapsed time since the session began — and each
wait sleeps only until the monotonic clock reaches that deadline. Time spent
speaking (or a sleep that overshoots) is absorbed into the very next wait rather
than accumulating, so the schedule stays pinned to wall-clock time.

Both moving parts sit behind seams the tests replace: speech is a
:class:`~.speech.Speaker` (already faked in the suite) and time is a
:class:`Clock`. The real clock is :class:`RealClock`; tests pass a fake that
advances instantly, so the suite asserts the announce/wait sequence without ever
sleeping for real.

**Skipping.** An optional :class:`Control` lets another thread —
the loopback session view — cut a wait short. When a control is present each
wait becomes interruptible: it sleeps on the control's wake event, and a
requested skip cuts short the current wait. A skip-*forward* advances to the
next spoken cue — the next stretch in the current exercise, or the next exercise
when there are no more stretches there. A skip-*back* drops back to re-run the
previous exercise. Because a forward-skipped exercise segment means the exercise
did not run exactly as planned, its ``on_exercise_complete`` seam does not fire,
so it is never logged. The planned time a skip moves is folded into the
control's signed ``net_skipped`` — positive when a forward skip shortens the
session (finish moves earlier), negative when a back skip lengthens it (finish
moves later) — so the view's finish time stays honest. A session nobody skips
runs the same with a control as without one.

**Restart.** The same control also carries a restart request. When
one arrives mid-wait the runner stops the whole run and returns ``True`` — it
speaks no finish and completes no in-flight exercise (so nothing half-done is
logged), leaving :mod:`main` to replace the session context (a fresh draw, a
reset clock and net-skipped) and call again. Restart is context replacement, not
a timeline edit, so it lives in the caller's loop rather than in the schedule.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .merge import PlannedExercise, PlannedStretch, SessionPlan
from .speech import Speaker

ZERO = dt.timedelta(0)

# What the runner says once the last exercise time is up.
FINISH_ANNOUNCEMENT = "finished, great work"


@dataclass(frozen=True)
class Announcement:
    """One spoken cue as the runner reaches it. It reports the item now being
    announced (``label``), whether it is an ``"exercise"`` or a ``"stretch"``
    (``kind``), the time until the next spoken cue (``length``), and the
    ``next_exercise`` coming up after this exercise (``None`` on the last one),
    and ``segment_start`` as the cue's planned offset from the beginning of the
    workout.

    Like the completion seam, it is a pure report the caller may print: it
    carries no clock and no schedule, so a terminal glance can show what is
    running and what comes next without the runner owning any I/O."""

    label: str
    kind: str
    length: dt.timedelta
    next_exercise: str | None
    segment_start: dt.timedelta = ZERO


class Clock(Protocol):
    """The slice of the clock the runner needs: read a monotonic time and
    sleep. A monotonic source is required (not wall-clock) so a system clock
    adjustment mid-session cannot make the runner sleep backwards."""

    def monotonic(self) -> float:
        """Seconds from an arbitrary fixed point, never going backwards."""
        ...

    def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
        """Block for ``seconds`` (a non-positive value returns at once).

        When ``wake`` is given the sleep is interruptible: it returns ``True`` as
        soon as ``wake`` is set (a skip arrived) or ``False`` after the full
        duration. Without ``wake`` it always returns ``False``."""
        ...


class RealClock:
    """The production clock: :func:`time.monotonic` and :func:`time.sleep`."""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
        if wake is not None:
            # Event.wait blocks up to the timeout and returns early the moment
            # the event is set, so a skip request never waits out the segment.
            return wake.wait(seconds if seconds > 0 else 0)
        if seconds > 0:
            time.sleep(seconds)
        return False


class ScaledClock:
    """A preview clock that makes time pass ``factor`` times faster.

    Sleeps shrink by the factor while the monotonic reading grows by it, so the
    runner's deadline arithmetic is untouched at any speed: one real second
    spent speaking still consumes ``factor`` planned seconds, absorbed into the
    next wait exactly as the drift-free schedule expects. Speech itself runs
    outside the clock and keeps its natural pace — which is the point: the
    announcements sound real while the silences between them collapse."""

    def __init__(self, inner: Clock, factor: float) -> None:
        self._inner = inner
        self._factor = factor

    def monotonic(self) -> float:
        return self._inner.monotonic() * self._factor

    def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
        return self._inner.sleep(seconds / self._factor, wake)


class Control:
    """A thread-safe seam between the session view's skip controls and the
    running session.

    The server thread calls :meth:`skip_forward` or :meth:`skip_back`; the runner
    thread, waiting out a segment, notices through the wake event, cuts the wait
    short and either moves to the next spoken cue (forward) or goes back to
    re-run the previous exercise (back). A fresh control has nothing pending and
    no skipped time, so a session that carries a control but is never skipped
    runs identically to one without.

    ``net_skipped`` is a single signed scalar: a forward skip drops planned
    time and *adds* to it (the session shortens, so the displayed finish moves
    earlier), while a back skip re-adds planned time and *subtracts* from it
    (the session lengthens, so the finish moves later). The view reads it and
    offsets the finish accordingly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._pending_forward = 0
        self._pending_back = 0
        self._pending_exercise_forward = 0
        self._pending_restart = False
        self._pending_stop = False
        self._stopped = False
        self._paused = False
        self._pause_started: dt.datetime | None = None
        self._paused_total = ZERO
        self._net_skipped = ZERO

    def skip_forward(self, now: dt.datetime | None = None) -> None:
        """Request that the current exercise be abandoned and the next one begun.
        Safe to call from any thread; the runner picks it up on its next (or
        current) wait. In a pause, this and the other two skips end the pause
        at ``now``, the time of the click (the clock's when not given)."""
        with self._lock:
            self._end_pause(now)
            self._pending_forward += 1
        self._wake.set()

    def skip_back(self, now: dt.datetime | None = None) -> None:
        """Request that the previous exercise be re-run. Safe to call from any
        thread; the runner picks it up on its next (or current) wait. Ends a
        pause, as :meth:`skip_forward` does."""
        with self._lock:
            self._end_pause(now)
            self._pending_back += 1
        self._wake.set()

    def skip_exercise_forward(self, now: dt.datetime | None = None) -> None:
        """Request a jump straight to the next exercise announcement,
        abandoning the rest of the current one — remaining exercise time,
        silent rest, and every stretch not yet spoken (the view's
        ``next ▸▸``). Safe to call from any thread; the runner picks it up on
        its next (or current) wait. Ends a pause, as :meth:`skip_forward`
        does."""
        with self._lock:
            self._end_pause(now)
            self._pending_exercise_forward += 1
        self._wake.set()

    def restart(self) -> None:
        """Request that the whole session be abandoned and re-run from the top
        with a fresh stretch draw. Safe to call from any thread; the runner
        picks it up on its next (or current) wait, stops the run, and hands
        control back so the caller can replace the session context."""
        with self._lock:
            self._pending_restart = True
        self._wake.set()

    def stop(self) -> None:
        """Request that the session process stop completely. Safe to call from
        any thread; the runner picks it up on its next (or current) wait."""
        with self._lock:
            self._pending_stop = True
            self._stopped = True
        self._wake.set()

    def toggle_pause(self, now: dt.datetime) -> None:
        """Pause if running, resume if paused. Safe to call from any thread."""
        with self._lock:
            if self._paused:
                self._end_pause(now)
            else:
                self._pause_started = now
                self._paused = True
        self._wake.set()

    def _end_pause(self, now: dt.datetime | None) -> None:
        """End the pause, if there is one, and count its time once. The caller
        holds the lock."""
        if self._paused and self._pause_started is not None:
            self._paused_total += (now or dt.datetime.now()) - self._pause_started
        self._pause_started = None
        self._paused = False

    @property
    def net_skipped(self) -> dt.timedelta:
        """Signed total of planned time skipped so far — positive for net
        forward, negative for net back. The view offsets the plan's finish time
        by it so the displayed finish stays honest."""
        with self._lock:
            return self._net_skipped

    @property
    def stopped(self) -> bool:
        """Whether a stop was requested for this whole session process."""
        with self._lock:
            return self._stopped

    @property
    def paused(self) -> bool:
        """Whether the runner is currently paused."""
        with self._lock:
            return self._paused

    def paused_elapsed(self, now: dt.datetime) -> dt.timedelta:
        """Total wall-clock time spent paused, including the current pause."""
        with self._lock:
            total = self._paused_total
            if self._paused and self._pause_started is not None:
                total += now - self._pause_started
            return total

    # --- runner-facing seam ---

    @property
    def wake_event(self) -> threading.Event:
        """The event the runner sleeps on so a skip request wakes it early."""
        return self._wake

    def take_forward(self) -> bool:
        """Consume one pending forward-skip, returning whether there was one.
        Clears the wake event once nothing at all is pending so the next wait
        blocks normally."""
        with self._lock:
            if self._pending_forward > 0:
                self._pending_forward -= 1
                self._clear_if_idle()
                return True
            self._clear_if_idle()
            return False

    def take_back(self) -> bool:
        """Consume one pending back-skip, returning whether there was one. Clears
        the wake event once nothing at all is pending so the next wait blocks
        normally."""
        with self._lock:
            if self._pending_back > 0:
                self._pending_back -= 1
                self._clear_if_idle()
                return True
            self._clear_if_idle()
            return False

    def take_exercise_forward(self) -> bool:
        """Consume one pending exercise-forward skip, returning whether there
        was one. Clears the wake event once nothing at all is pending so the
        next wait blocks normally."""
        with self._lock:
            if self._pending_exercise_forward > 0:
                self._pending_exercise_forward -= 1
                self._clear_if_idle()
                return True
            self._clear_if_idle()
            return False

    def take_restart(self) -> bool:
        """Consume a pending restart, returning whether one was requested.

        A restart takes priority over skips and replaces the whole session, so
        consuming it also drops any pending forward/back skip — the session those
        would have moved is being thrown away wholesale. Clears the wake event
        once nothing at all is pending so the next wait blocks normally."""
        with self._lock:
            if self._pending_restart:
                self._pending_restart = False
                self._pending_forward = 0
                self._pending_back = 0
                self._pending_exercise_forward = 0
                self._clear_if_idle()
                return True
            self._clear_if_idle()
            return False

    def take_stop(self) -> bool:
        """Consume a pending stop request, returning whether one was requested.

        Stop takes priority over restart and skips: the whole process is exiting,
        so no timeline edit or replacement session should run after it.
        """
        with self._lock:
            if self._pending_stop:
                self._pending_stop = False
                self._pending_restart = False
                self._pending_forward = 0
                self._pending_back = 0
                self._pending_exercise_forward = 0
                self._clear_if_idle()
                return True
            self._clear_if_idle()
            return False

    def reset_skipped(self) -> None:
        """Zero the signed net-skipped total. Called when a restart replaces the
        session context with a fresh draw, so the new session's finish time
        starts honest rather than carrying the abandoned run's offset."""
        with self._lock:
            self._net_skipped = ZERO

    def reset_for_restart(self) -> None:
        """Drop every pending forward, back and restart request and clear the
        wake event, so a control queued during the restart hand-off cannot leak
        into the fresh run.

        A restart replaces the whole session, so any skip or restart the server
        thread fires *after* the runner consumed the restart
        (:meth:`take_restart`) but *before* the new session starts belongs to a
        session that no longer exists. Without this, that stale request would
        still have its pending counter and wake event set, and the fresh
        session's very first wait would wake early and act on it. Clearing all
        three counters and the wake event means the new run's first wait blocks
        normally, exactly as if no control had ever been touched."""
        with self._lock:
            self._pending_forward = 0
            self._pending_back = 0
            self._pending_exercise_forward = 0
            self._pending_restart = False
            self._paused = False
            self._pause_started = None
            self._paused_total = ZERO
            self._clear_if_idle()

    def must_hold(self) -> bool:
        """Whether the runner is to hold still: paused, with no request waiting.

        When it is, the wake event is cleared in the same step as the look, so
        a click on resume is either seen here or wakes the sleep that follows,
        and is never lost in between."""
        with self._lock:
            if not self._paused or self._has_request():
                return False
            self._wake.clear()
            return True

    def _has_request(self) -> bool:
        """Whether a skip, a restart or a stop is waiting. The caller holds the
        lock."""
        return (
            self._pending_forward > 0
            or self._pending_back > 0
            or self._pending_exercise_forward > 0
            or self._pending_restart
            or self._pending_stop
        )

    def _clear_if_idle(self) -> None:
        """Clear the wake event only when nothing is pending, so a back request
        is not lost when a forward is consumed first (or vice versa), nor a
        restart when a skip is consumed first. The caller holds the lock."""
        if not self._has_request():
            self._wake.clear()

    def record_skipped(self, delta: dt.timedelta) -> None:
        """Adjust the signed net-skipped total by ``delta``, reported by the
        runner so the number the view reads is exact rather than a browser-side
        estimate. Positive shortens the session (forward), negative lengthens it
        (back)."""
        with self._lock:
            self._net_skipped += delta


class _SkipForward(Exception):
    """Internal: unwinds the rest of the current cue segment when a forward skip
    is requested mid-wait. Never escapes :func:`run_session`."""

    def __init__(self, dropped: float) -> None:
        self.dropped = dropped


class _SkipBack(Exception):
    """Internal: unwinds the current exercise's interval when a back skip is
    requested mid-wait, so the runner can drop back to the previous exercise.
    Never escapes :func:`run_session`."""


class _SkipToNextExercise(Exception):
    """Internal: unwinds the whole remainder of the current exercise — its
    wait and every stretch not yet spoken — when an exercise-forward skip is
    requested mid-wait, so the runner lands on the next exercise announcement
    in one step. Never escapes :func:`run_session`."""


class _Restart(Exception):
    """Internal: unwinds the whole session when a restart is requested mid-wait,
    so :func:`run_session` can stop the run and return control to the caller
    (which replaces the session context and re-runs). Never escapes
    :func:`run_session`."""


class _Stop(Exception):
    """Internal: unwinds the whole session when a stop is requested mid-wait, so
    :func:`run_session` can return without speaking the finish. Never escapes
    :func:`run_session`."""


def run_session(
    plan: SessionPlan,
    speaker: Speaker,
    clock: Clock,
    on_exercise_complete: Callable[[PlannedExercise], None] | None = None,
    control: Control | None = None,
    on_announce: Callable[[Announcement], None] | None = None,
    on_stretch_complete: Callable[[PlannedStretch], None] | None = None,
) -> bool:
    """Speak ``plan`` in real time against ``clock``.

    The order per exercise is: announce the exercise, wait its exercise time
    plus the leftover silent rest, then for each placed stretch announce it and
    hold for its time. After the last exercise (whose silent rest is zero) the
    finish is announced and the runner returns without waiting.

    ``on_exercise_complete`` — when given — is called with each exercise the
    moment its whole interval has elapsed, i.e. once it has genuinely run to
    completion. It is the seam the session log records through; it never fires
    for the finish announcement, which is not an exercise, nor for an exercise
    a forward skip abandoned before it finished.

    ``on_stretch_complete`` — when given — is called with each placed stretch
    the moment its whole hold has elapsed, the same way: never for a stretch a
    forward skip cut short, nor for one a restart, a stop or an exercise skip
    left unfinished. A stretch run again after a skip back fires again.

    ``control`` — when given — makes each wait interruptible: a skip-forward
    requested through it abandons the rest of the current cue segment and
    advances to the next spoken cue, and a skip-back re-runs the previous
    exercise. A **restart** requested through it stops the whole run at once:
    the function returns ``True`` without speaking the finish and without
    completing the in-flight exercise (so it is never logged), leaving the
    caller to replace the session context and call again. A **stop** requested
    through it also stops the run without finish/completion, but returns
    ``False``; callers that care can read ``control.stopped`` to terminate
    instead of finishing the log row. A normal run to the end returns
    ``False``. A control nobody uses changes nothing.

    ``on_announce`` — when given — is called with an :class:`Announcement` the
    moment each exercise or stretch is announced (never for the finish), so a
    caller can print a live line of what is running and what comes next. Like
    speech and the clock it is a pure seam: the runner owns no terminal output,
    it only reports through the callback.
    """
    start = clock.monotonic()
    # Planned elapsed seconds since ``start``; each wait extends it and then
    # sleeps only far enough to catch the clock up to it, so speaking time and
    # sleep overshoot are absorbed instead of accumulating into drift.
    deadline = 0.0

    def hold_while_paused() -> bool:
        """Hold still for as long as the session is paused, and move ``start``
        by that time, so the pause is no part of the schedule however it ends.
        Returns whether there was a pause."""
        nonlocal start
        if control is None or not control.must_hold():
            return False
        pause_start = clock.monotonic()
        while control.must_hold():
            clock.sleep(3600, control.wake_event)
        start += clock.monotonic() - pause_start
        return True

    def act_on_request(control: Control, remaining: float) -> None:
        """Unwind for the request that is waiting, if any. A skip snaps the
        schedule to now, which drops the abandoned remainder rather than
        catching it up on the next wait, so the session stays pinned to the
        clock (no drift)."""
        nonlocal deadline
        # Stop abandons the whole process, then restart abandons this run;
        # both take priority over skips that arrived in the same wait.
        if control.take_stop():
            raise _Stop()
        if control.take_restart():
            raise _Restart()
        if control.take_forward():
            deadline = clock.monotonic() - start
            raise _SkipForward(max(0.0, remaining))
        if control.take_back():
            deadline = clock.monotonic() - start
            raise _SkipBack()
        if control.take_exercise_forward():
            deadline = clock.monotonic() - start
            raise _SkipToNextExercise()

    def wait(duration: dt.timedelta) -> None:
        nonlocal deadline
        deadline += duration.total_seconds()
        while True:
            # Looked at before every sleep and not only after a wake: a pause
            # clicked right after a skip holds at the item the skip led to.
            held = hold_while_paused()
            remaining = deadline - (clock.monotonic() - start)
            if held and control is not None:
                act_on_request(control, remaining)
                continue
            # A zero-length segment (e.g. the last exercise's silent rest) or one
            # the schedule has already overrun needs no sleep; the deadline still
            # advanced, so the next real wait catches up. A click made meanwhile,
            # such as one while a slow voice spoke, is for this item all the same.
            if remaining <= 0:
                if control is not None:
                    act_on_request(control, 0.0)
                return
            if control is None:
                clock.sleep(remaining)
                return
            # Interruptible: a click cuts this wait short.
            if not clock.sleep(remaining, control.wake_event):
                # The time ran out, maybe just as a click came.
                act_on_request(control, 0.0)
                return
            act_on_request(control, remaining)

    def say(text: str) -> None:
        """Speak ``text``, unless a stop came since the last wait."""
        if control is not None and control.stopped:
            raise _Stop()
        speaker.say(text)

    exercises = plan.exercises
    index = 0
    while index < len(exercises):
        exercise = exercises[index]
        exercise_segment_start = sum(
            (_exercise_span(previous) for previous in exercises[:index]), ZERO
        )
        if on_announce is not None:
            on_announce(
                _announcement(
                    exercises,
                    index,
                    exercise.name,
                    "exercise",
                    exercise.exercise_time + exercise.silent_rest,
                    exercise_segment_start,
                )
            )
        # Planned elapsed time at this exercise's start, captured before its
        # first wait so a back skip can report exactly how much time it moves.
        started_at = deadline
        completed = True
        try:
            say(exercise.name)
            try:
                wait(exercise.exercise_time + exercise.silent_rest)
            except _SkipForward as skip:
                completed = False
                if control is not None and skip.dropped > 0:
                    control.record_skipped(dt.timedelta(seconds=skip.dropped))
            stretch_segment_start = (
                exercise_segment_start + exercise.exercise_time + exercise.silent_rest
            )
            for stretch in exercise.stretches:
                if on_announce is not None:
                    on_announce(
                        _announcement(
                            exercises,
                            index,
                            stretch.name,
                            "stretch",
                            stretch.time,
                            stretch_segment_start,
                        )
                    )
                say(stretch.name)
                try:
                    wait(stretch.time)
                except _SkipForward as skip:
                    completed = False
                    if control is not None and skip.dropped > 0:
                        control.record_skipped(dt.timedelta(seconds=skip.dropped))
                else:
                    if on_stretch_complete is not None:
                        on_stretch_complete(stretch)
                stretch_segment_start += stretch.time
        except _Restart:
            # The whole session is being replaced: stop here without speaking the
            # finish and without completing the in-flight exercise (so it is never
            # logged). The caller re-runs from a fresh context.
            return True
        except _Stop:
            # The whole process is exiting: stop here without speaking the finish
            # and without completing the in-flight exercise.
            return False
        except _SkipBack:
            # Go back and re-run the previous exercise. The current attempt did
            # not complete, so it is not recorded; the session grows by the
            # previous exercise's interval plus whatever of the current one had
            # already elapsed (both are now to be re-run), so net skipped falls
            # and the finish moves later. At the first exercise there is no
            # previous one, so the current exercise is simply re-run from the top.
            elapsed_here = (clock.monotonic() - start) - started_at
            target = index - 1 if index > 0 else 0
            previous_interval = (
                _exercise_span(exercises[index - 1]) if index > 0 else ZERO
            )
            added = previous_interval + dt.timedelta(seconds=max(0.0, elapsed_here))
            if control is not None and added > ZERO:
                control.record_skipped(-added)
            index = target
            continue
        except _SkipToNextExercise:
            # Jump straight to the next exercise announcement: everything left
            # of this exercise's window — remaining wait, silent rest, and
            # every stretch not yet spoken — is dropped in one step, so
            # reaching a late exercise never means clicking through each
            # stretch cue. The abandoned exercise did not complete and is not
            # recorded; the dropped remainder shortens the session, so the
            # displayed finish moves earlier to match.
            elapsed_here = (clock.monotonic() - start) - started_at
            dropped = _exercise_span(exercise) - dt.timedelta(
                seconds=max(0.0, elapsed_here)
            )
            if control is not None and dropped > ZERO:
                control.record_skipped(dropped)
            index += 1
            continue
        if completed and on_exercise_complete is not None:
            on_exercise_complete(exercise)
        index += 1

    if control is None or not control.stopped:
        speaker.say(FINISH_ANNOUNCEMENT)
    return False


def _announcement(
    exercises: tuple[PlannedExercise, ...],
    index: int,
    label: str,
    kind: str,
    length: dt.timedelta,
    segment_start: dt.timedelta = ZERO,
) -> Announcement:
    """Build the :class:`Announcement` for the item just announced, reading the
    next exercise (if any) off the plan the runner is walking — the exercise
    after the current one, whether an exercise or one of its stretches is being
    announced."""
    next_exercise = exercises[index + 1].name if index + 1 < len(exercises) else None
    return Announcement(
        label=label,
        kind=kind,
        length=length,
        next_exercise=next_exercise,
        segment_start=segment_start,
    )


def _exercise_span(exercise: PlannedExercise) -> dt.timedelta:
    """The waited length of an exercise's interval: its exercise time, its
    placed stretches, and its silent rest. Equals the interval for every
    exercise but the last, whose silent rest was cut to zero."""
    return (
        exercise.exercise_time
        + sum((s.time for s in exercise.stretches), ZERO)
        + exercise.silent_rest
    )
