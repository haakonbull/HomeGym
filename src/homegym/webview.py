"""The live session view in the browser, with its controls.

While a session runs, the program serves a small local HTML page and opens it
in the browser by itself, so a glance at the screen answers what the user might
wonder about mid-session:

- a **countdown** for the item currently running,
- the **next exercise**,
- the **next stretches** coming up,
- the **clock time the whole workout will finish** — an actual time of day
  (e.g. ``18:42``), not a remaining duration.

**The page displays; it does not speak.** All audio stays in the Python
process: a backgrounded tab or a closed window must never be able to silence
the workout. This module therefore only reports state — it owns no schedule
and makes no sound.

**Loopback only.** The server binds to ``127.0.0.1`` so the page is unreachable
from other devices and, crucially, raises no firewall prompt on a stock Windows
machine.

**State is derived, not pushed.** :func:`compute_view` is a pure function of the
plan, the wall-clock instant the session started, and "now"; the server simply
computes it afresh on each request. That makes the countdown honest to about a
percent — it tracks the same clock the runner's schedule is pinned to — and it
makes the whole thing testable against a fake clock without launching a browser.

The skip, pause, restart, stop and open-workbook *controls* POST to this same
loopback server, which forwards each to an injected callback (the runner's
control or Excel) — the page itself never edits state or speaks. For a session
that reads a workbook, whose user has no editor, the read-only **training
history** (:mod:`.history_page`) is served by this same loopback server at ``/history`` — a separate page that answers "what have I been doing?"
rather than "what now?", so a glance between sessions shows the sessions
trained and the per-exercise totals over time. Its state comes from the log, so
a missing or empty database renders an empty history rather than an error, and
reading it never touches the running session.

**Times for next time.** Each line of the plan that can take a time for next
time gets a small + and −. A click POSTs to ``/next-time``, which changes only
what the session holds in memory (written to the workout file when the session
ends, in ``main``); the running session never changes. That endpoint has the
editor's guard, so no other page in the browser can use it: the Host must be
this server, an Origin is required and must be this server, and a token made
for this run, which the page gets in its HTML and sends in a header, must
match. The button that starts a program, «configure workouts with Excel»
(``/open-workbook``), has the very same guard: it sends the token in the same
header, and a page without it does not show it. The other controls are plain form buttons and need no token.
"""

from __future__ import annotations

import datetime as dt
import hmac
import html
import json
import secrets
import socket
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from typing import Callable

from .exclusive_server import ExclusiveServer, read_in_time
from .history_page import render_history_page
from .log import TrainingHistory
from .merge import SessionPlan
from .next_time import PlanTargets, Target
from .plan_report import clock

ZERO = dt.timedelta(0)

# What the server says when a request arrives after the session has ended.
FINISHED_ITEM = "Session finished"
# The header the page sends the run's token in, on a click for next time.
NEXT_TIME_TOKEN_HEADER = "X-Next-Time-Token"
# The control that starts a program: behind the /next-time guard.
GUARDED_CONTROLS = frozenset({"/open-workbook"})
# The largest body a click may carry.
NEXT_TIME_MAX_BODY = 1024
# The largest single step a click may ask for, in seconds.
NEXT_TIME_MAX_STEP = 3600


# How long after a page last asked it counts as open: a browser slows the
# timers of a tab in the background to about once a minute.
PAGE_OPEN_SECONDS = 90.0

# After «cancel workout», when it is so.
EXERCISES_SAVED = "The exercises you finished are saved."

# Where the way back to the editor stands, once a session is over.
EDITOR_OPENING = "opening"
EDITOR_READY = "ready"
EDITOR_FAILED = "failed"
EDITOR_NONE = "none"  # nowhere to go: a workbook, or HomeGym was stopped


@dataclass(frozen=True)
class Ending:
    """What the page says from the moment a session is stopping or over, and
    where it goes: ``url`` is the editor's page, once that is ready."""

    # Before its end: by its button, by Ctrl+C, by an error or a lost voice.
    stopped: bool
    editor: str = EDITOR_NONE
    url: str | None = None
    # The whole of HomeGym was stopped, from the editor.
    quit: bool = False
    # A fault that ended it, in plain words. The page then stays and says so,
    # with a link to the editor, and does not go there by itself.
    why: str | None = None
    # What to say in place of the usual words when the editor failed.
    failed: str | None = None
    # Stopped by «cancel workout»; and whether every exercise finished in it,
    # at least one, is known to be in the log.
    cancelled: bool = False
    saved: bool = False

    @property
    def settled(self) -> bool:
        """Whether the page has nothing more to wait for."""
        return self.editor != EDITOR_OPENING

    @property
    def heading(self) -> str:
        if self.quit:
            return "HomeGym is stopped"
        # A lost voice presses the button too, but it is not the user's doing.
        if self.cancelled and self.why is None:
            return "Workout cancelled"
        return "Session stopped" if self.stopped else FINISHED_ITEM

    @property
    def text(self) -> str:
        if self.why is None:
            told = self.cancelled and self.saved and not self.quit
            return f"{EXERCISES_SAVED} {self._way_on}" if told else self._way_on
        if self.editor == EDITOR_READY:
            return self.why
        return f"{self.why} {self._way_on}"

    @property
    def _way_on(self) -> str:
        if self.editor in (EDITOR_OPENING, EDITOR_READY):
            return "Opening the editor\u2026"
        if self.editor == EDITOR_FAILED:
            return self.failed or (
                "The editor could not be opened. Double-click Edit workouts "
                "in the HomeGym folder."
            )
        return "You can close this tab."

    def to_dict(self) -> dict:
        return {
            "stopped": self.stopped,
            "editor": self.editor,
            "url": self.url,
            "stay": self.why is not None,
            "settled": self.settled,
            "heading": self.heading,
            "text": self.text,
        }


class StalePlan(Exception):
    """A click names a plan that a restart has since replaced."""


class SessionOver(Exception):
    """A click comes after the session is over: its times are being
    written, or are written, and no click is taken any more."""


@dataclass(frozen=True)
class Segment:
    """One stretch of silence the user lives through, between two
    announcements. ``kind`` is ``exercise``, ``stretch`` or ``rest``; ``label``
    is what to show for it. Silent rest is folded into the exercise segment, so
    each segment's duration is exactly the time until the next spoken cue."""

    label: str
    kind: str
    duration: dt.timedelta
    plan_line_index: int


@dataclass(frozen=True)
class SessionView:
    """The whole of what the page shows at one instant, derived from the plan
    and how far into the session the clock has moved."""

    current_item: str | None
    workout_heading: str
    stretch_pool_heading: str | None
    countdown: dt.timedelta
    next_exercise: str | None
    upcoming_stretches: tuple[str, ...]
    plan_summary: str
    current_plan_line: int | None
    finish_time: dt.datetime
    total_workout_duration: dt.timedelta
    total_stretch_time: dt.timedelta
    finished: bool
    paused: bool = False
    speed: float = 1.0
    # Tonight's stretch scale; the page shows it only when it is not 1.
    stretch_scale: float = 1.0

    def to_dict(self) -> dict:
        """A JSON-friendly view, with the countdown as both seconds (for the
        page's own ticking) and a formatted string, and the finish time as an
        actual ``HH:MM`` clock time. ``speed`` rides along so the page can tick
        the countdown at the ``--speed`` preview pace — every session second
        shown, just faster — instead of jumping a whole poll interval's worth
        at each re-sync."""
        return {
            "current_item": self.current_item,
            "workout_heading": self.workout_heading,
            "stretch_pool_heading": self.stretch_pool_heading,
            "countdown_seconds": max(0, int(self.countdown.total_seconds())),
            "countdown": clock(self.countdown if self.countdown > ZERO else ZERO),
            "next_exercise": self.next_exercise,
            "upcoming_stretches": list(self.upcoming_stretches),
            "plan_summary": self.plan_summary,
            "current_plan_line": self.current_plan_line,
            "finish_time": self.finish_time.strftime("%H:%M"),
            "total_workout_duration": clock(self.total_workout_duration),
            "total_stretch_time": clock(self.total_stretch_time),
            "finished": self.finished,
            "paused": self.paused,
            "speed": self.speed,
            "stretch_scale": self.stretch_scale,
            "stretch_scale_text": scale_text(self.stretch_scale),
        }


def scale_text(scale: float) -> str | None:
    """Tonight's scale as the editor writes it (1/3, 0.25, 2), or None when
    it is 1 and changes nothing."""
    if abs(scale - 1) < 1e-9:
        return None
    for d in (2, 3, 4, 5, 10):
        n = round(scale * d)
        if abs(scale * d - n) < 1e-6 and 0 < n < d:
            return f"{n}/{d}"
    return f"{scale:.3f}".rstrip("0").rstrip(".")


def session_segments(plan: SessionPlan) -> list[Segment]:
    """The plan flattened into the ordered silences the runner walks: each
    exercise's own time plus any silent rest, then each placed stretch. Their
    durations sum to :attr:`SessionPlan.total_duration`, because the last
    exercise carries neither stretches nor a silent rest. This mirrors the
    spoken-cue rule: the countdown always runs from one announcement to the next.
    """
    segments: list[Segment] = []
    line_index = 0
    for exercise in plan.exercises:
        exercise_line = line_index
        segments.append(
            Segment(
                exercise.name,
                "exercise",
                exercise.exercise_time + exercise.silent_rest,
                exercise_line,
            )
        )
        line_index += 1
        if exercise.stretches and exercise.silent_rest:
            line_index += 1
        for stretch in exercise.stretches:
            segments.append(Segment(stretch.name, "stretch", stretch.time, line_index))
            line_index += 1
    return segments


def compute_view(
    plan: SessionPlan,
    started: dt.datetime,
    now: dt.datetime,
    net_skipped: dt.timedelta = ZERO,
    speed: float = 1.0,
    paused_elapsed: dt.timedelta = ZERO,
    paused: bool = False,
    stretch_pool_heading: str | None = None,
    stretch_scale: float = 1.0,
) -> SessionView:
    """The page's state at ``now`` for a session that began at ``started``.

    Pure: no clock, no socket. The current item is whichever segment the
    *effective* elapsed time falls inside; its countdown is the time left in
    that segment. The next exercise and the upcoming stretches are read from the
    segments still ahead. Once the effective elapsed time reaches the end, the
    view is marked finished.

    ``net_skipped`` is the single signed offset the skip controls maintain: a
    forward skip drops planned time (a positive value, so the session is
    shorter and the finish moves *earlier*), a back skip re-adds it (a negative
    value, finish moves *later*). It threads through as one scalar so the view
    stays a pure function of its inputs:

    - ``effective_elapsed = (now - started) + net_skipped`` — a forward skip
      jumps the cursor ahead by the time it dropped; a back skip pulls it back.
    - ``finish_time = started + plan.total_duration - net_skipped`` — the
      displayed finish always tells the truth about when *this* session ends,
      not about the original plan.

    With ``net_skipped == 0`` this is identical to the un-skipped model.

    ``speed`` is the ``--speed`` preview factor: session time passes that many
    times faster than the wall clock, so real elapsed time is multiplied by it
    and the time still to run is divided by it. At the default 1.0 both are
    no-ops, so a real session's model is untouched — and the displayed finish
    keeps telling the truth about when *this* run ends, previewed or not.
    """
    total_workout_duration = plan.total_duration - net_skipped
    finish_time = started + paused_elapsed + total_workout_duration / speed
    total_stretch_time = _total_stretch_time(plan)
    elapsed = (now - started - paused_elapsed) * speed + net_skipped
    if elapsed < ZERO:
        elapsed = ZERO

    segments = session_segments(plan)
    plan_summary = session_plan_summary(plan)
    cursor = ZERO
    for index, segment in enumerate(segments):
        segment_end = cursor + segment.duration
        if elapsed < segment_end:
            ahead = segments[index + 1 :]
            next_exercise = next((s.label for s in ahead if s.kind == "exercise"), None)
            upcoming_stretches = tuple(s.label for s in ahead if s.kind == "stretch")
            return SessionView(
                current_item=segment.label,
                workout_heading=plan.workout_heading,
                stretch_pool_heading=stretch_pool_heading,
                countdown=segment_end - elapsed,
                next_exercise=next_exercise,
                upcoming_stretches=upcoming_stretches,
                plan_summary=plan_summary,
                current_plan_line=segment.plan_line_index,
                finish_time=finish_time,
                total_workout_duration=total_workout_duration,
                total_stretch_time=total_stretch_time,
                finished=False,
                paused=paused,
                speed=speed,
                stretch_scale=stretch_scale,
            )
        cursor = segment_end

    return SessionView(
        current_item=None,
        workout_heading=plan.workout_heading,
        stretch_pool_heading=stretch_pool_heading,
        countdown=ZERO,
        next_exercise=None,
        upcoming_stretches=(),
        plan_summary=plan_summary,
        current_plan_line=None,
        finish_time=finish_time,
        total_workout_duration=total_workout_duration,
        total_stretch_time=total_stretch_time,
        finished=True,
        paused=paused,
        speed=speed,
        stretch_scale=stretch_scale,
    )


def session_plan_summary(plan: SessionPlan) -> str:
    """A compact monospaced version of the planned sequence for the live page."""
    width = max(
        [len(e.name) for e in plan.exercises]
        + [
            len(s.name) + len("   (stretch) ")
            for e in plan.exercises
            for s in e.stretches
        ]
        + [len("   (silent rest)"), 12],
    )
    lines: list[str] = []
    for exercise in plan.exercises:
        lines.append(f"{exercise.name:<{width}}  {clock(exercise.span):>7}")
        if exercise.stretches and exercise.silent_rest:
            label = "   (silent rest)"
            lines.append(f"{label:<{width}}  {clock(exercise.silent_rest):>7}")
        for stretch in exercise.stretches:
            label = f"   (stretch) {stretch.name}"
            lines.append(f"{label:<{width}}  {clock(stretch.time):>7}")
    return "\n".join(lines)


def session_line_targets(
    plan: SessionPlan, targets: PlanTargets | None
) -> list[Target | None]:
    """The target of each line of :func:`session_plan_summary`, in its order:
    an exercise's, None for a silent rest, then each placed stretch's."""
    lines: list[Target | None] = []
    for index, exercise in enumerate(plan.exercises):
        lines.append(None if targets is None else targets.exercises[index])
        if exercise.stretches and exercise.silent_rest:
            lines.append(None)
        for number, _ in enumerate(exercise.stretches):
            lines.append(None if targets is None else targets.stretches[index][number])
    return lines


def _total_stretch_time(plan: SessionPlan) -> dt.timedelta:
    return sum(
        (stretch.time for exercise in plan.exercises for stretch in exercise.stretches),
        ZERO,
    )


def _split_time(line: str) -> tuple[str, str]:
    """A plan line as its name and its time, the padding in front of the time
    with it: the page colours the time alone."""
    start = min(line.rfind(" ") + 1, max(0, len(line) - 7))
    return line[:start], line[start:]


def _render_plan_summary(
    plan_summary: str, current_plan_line: int | None, finished: bool = False
) -> str:
    rows: list[str] = []
    for index, line in enumerate(plan_summary.splitlines()):
        marker_class = (
            "plan-marker plan-marker-active"
            if index == current_plan_line
            else "plan-marker"
        )
        done = finished or (current_plan_line is not None and index < current_plan_line)
        name, time_text = _split_time(line)
        rows.append(
            f'    <div class="plan-row{" done" if done else ""}">'
            f'<span class="{marker_class}"></span>'
            f'<span class="plan-text">{html.escape(name)}'
            f'<span class="plan-time">{html.escape(time_text)}</span></span></div>'
        )
    return "\n".join(rows)


def _render_controls(
    *,
    skip_forward: bool,
    skip_back: bool,
    skip_exercise_forward: bool,
    pause: bool,
    paused: bool,
    restart: bool,
    stop: bool,
    open_workbook: bool,
    history: bool,
) -> str:
    """Build only the control markup whose endpoints the server actually serves.

    The skip, restart and stop buttons share one group, deliberately small and
    faint; the group's wrapper is emitted only when at least one of them is
    available, so a display-only view carries no empty box. Open-workbook and
    the history link share the plain controls group on the same all-or-nothing
    basis. A control whose callback/provider was not supplied is omitted
    entirely rather than left to 404 on click."""
    left: list[str] = []
    right: list[str] = []
    if skip_back:
        # Double arrows: a back skip already jumps a whole exercise, never a
        # single stretch cue, so the label says so.
        left.append(
            '    <form id="skip-back-form" method="post" action="/skip-back">\n'
            '      <button type="submit">&#9666;&#9666; back</button>\n'
            "    </form>"
        )
    if skip_forward:
        left.append(
            '    <form id="skip-forward-form" method="post" action="/skip-forward">\n'
            '      <button type="submit">next &#9656;</button>\n'
            "    </form>"
        )
    if skip_exercise_forward:
        left.append(
            '    <form id="skip-exercise-forward-form" method="post"'
            ' action="/skip-exercise-forward">\n'
            '      <button type="submit">next &#9656;&#9656;</button>\n'
            "    </form>"
        )
    if pause:
        label = "resume" if paused else "pause"
        left.append(
            '    <form id="pause-form" method="post" action="/pause">\n'
            f'      <button type="submit">{label}</button>\n'
            "    </form>"
        )
    if restart:
        left.append(
            '    <form id="restart-form" method="post" action="/restart">\n'
            '      <button type="submit">restart</button>\n'
            "    </form>"
        )
    if history:
        left.append(
            '    <form id="history-form" method="get" action="/history">\n'
            '      <button id="history-link" type="submit">view history</button>\n'
            "    </form>"
        )
    # The one that starts a program is sent by the page's script, with the
    # run's token (GUARDED_CONTROLS): a form alone cannot send a header.
    if open_workbook:
        right.append(
            '    <form id="open-workbook-form" data-guarded="/open-workbook">\n'
            '      <button type="submit">configure workouts with Excel</button>\n'
            "    </form>"
        )
    if stop:
        right.append(
            '    <form id="stop-form" method="post" action="/stop">\n'
            '      <button type="submit">cancel workout</button>\n'
            "    </form>"
        )

    blocks: list[str] = []
    if left or right:
        left_inner = "\n".join(left)
        right_inner = "\n".join(right)
        blocks.append(
            '  <div id="skip-controls" class="anti-affordance">\n'
            f'  <div id="left-controls">\n{left_inner}\n  </div>\n'
            f'  <div id="right-controls">\n{right_inner}\n  </div>\n'
            "  </div>"
        )
    if open_workbook:
        # Why the guarded button did nothing, such as a tab from an earlier
        # session whose token the server no longer takes.
        blocks.append('  <div id="control-status" class="faint" hidden></div>')
    return "\n".join(blocks)


def render_page(
    view: SessionView,
    *,
    skip_forward: bool = True,
    skip_back: bool = True,
    skip_exercise_forward: bool = True,
    pause: bool = True,
    restart: bool = True,
    stop: bool = True,
    open_workbook: bool = True,
    history: bool = True,
    control_token: str | None = None,
    next_time_token: str | None = None,
    next_time_note: str | None = None,
    run_id: str | None = None,
    history_note: str | None = None,
    ending: Ending | None = None,
    editor_url: str | None = None,
) -> str:
    """The read-only HTML page for ``view``.

    Server-rendered so a plain fetch already shows the right state, plus a small
    script that re-reads ``/state`` each second and ticks the countdown down
    between reads — one session second at a time, at the pace the state's
    ``speed`` says session time actually passes — keeping the page honest to
    about a percent. It never plays audio: speech lives in the Python process,
    never in the browser.

    The controls live here: skip-forward and skip-back buttons that POST to
    ``/skip-forward`` and ``/skip-back``, a ``next ▸▸`` button that POSTs to
    ``/skip-exercise-forward`` and jumps straight to the next exercise
    announcement (dropping the current one's remaining stretches, so a late
    exercise is a few clicks away instead of one per stretch cue), and a
    restart button that POSTs to ``/restart``, and «cancel workout», that POSTs to
    ``/stop`` (all deliberately small and unappealing: skipping, restarting and
    stopping are rare escape hatches, not how the session is meant to be used),
    a button that POSTs to ``/open-workbook`` (the server opens the configured
    workbook in Excel behind an injected callback — the page never edits the
    workbook itself), and a plain link to the already-served ``/history`` page.
    The last two are for a session that reads a workbook: with a workout file,
    the page has the session's own controls only.

    **Capability-aware.** Each control is rendered only when its backing endpoint
    actually exists — i.e. its callback/provider was supplied to the server. The
    flags default to ``True`` so a bare ``render_page(view)`` shows every control
    (the fully wired ``main`` page), but a display-only view that was wired with,
    say, no ``restart`` callback omits the restart button rather than offering a
    button that would 404 on click. The endpoints were already capability-aware
    (an unsupplied callback yields a 404); this keeps the page honest to match.

    **Next time.** With ``next_time_token`` the lines that can take a time for
    next time get + and − (the token goes in the page's script, never in a
    URL); without it there are none. ``next_time_note`` is one faint line
    under the plan, and ``history_note`` another, when the training history
    lies in another log. ``run_id`` names the session the page was served by; a
    tab left open from an earlier session sees another one in ``/state`` and
    hides its buttons.

    **Guarded controls.** The open-workbook button starts a program, so the
    page shows it only with ``control_token`` (the run's token), and its script
    sends it with each click (GUARDED_CONTROLS). The page carries the token
    without the button too: the editor's «Stop HomeGym» reads it there.

    **The end.** With ``ending`` the session is stopping or over: the page
    says so in place of the countdown and the buttons, and goes to the editor
    when it is ready. ``editor_url`` is the way back the page offers when the
    session is gone before the page heard how it ended.
    """
    current = html.escape(
        ending.heading
        if ending is not None
        else FINISHED_ITEM if view.finished else (view.current_item or "—")
    )
    over_class = "" if ending is None else ' class="over"'
    ending_hidden = " hidden" if ending is None else ""
    ending_text = "" if ending is None else html.escape(ending.text)
    ending_link = (
        " hidden"
        if ending is None or ending.url is None
        else f' href="{html.escape(ending.url)}"'
    )
    # Without scripts the page asks again by itself until it is sent on.
    ask_again = (
        '<noscript><meta http-equiv="refresh" content="1"></noscript>\n'
        if ending is not None and not ending.settled
        else ""
    )
    workout_heading = html.escape(view.workout_heading)
    stretch_pool_heading = html.escape(view.stretch_pool_heading or "none")
    scale = scale_text(view.stretch_scale)
    scale_hidden = "" if scale else " hidden"
    scale = html.escape(scale or "")
    plan_summary = _render_plan_summary(
        view.plan_summary, view.current_plan_line, view.finished
    )
    finish = html.escape(view.finish_time.strftime("%H:%M"))
    total_workout_duration = html.escape(clock(view.total_workout_duration))
    total_stretch_time = html.escape(clock(view.total_stretch_time))
    countdown = html.escape(view.to_dict()["countdown"])
    token = json.dumps(next_time_token)
    page_run = json.dumps(run_id)
    note = (
        ""
        if next_time_note is None
        else f'  <div id="next-time-note" class="faint">{html.escape(next_time_note)}</div>\n'
    )
    if history_note is not None:
        note = (
            f'  <div id="history-note" class="faint">Note: '
            f"{html.escape(history_note)}</div>\n{note}"
        )
    if next_time_token:
        note += '  <div id="next-time-status" class="faint" hidden></div>\n'
    plan_class = ' class="with-next"' if next_time_token else ""
    controls = _render_controls(
        skip_forward=skip_forward,
        skip_back=skip_back,
        skip_exercise_forward=skip_exercise_forward,
        pause=pause,
        paused=view.paused,
        restart=restart,
        stop=stop,
        open_workbook=open_workbook and control_token is not None,
        history=history,
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>HomeGym</title>
{ask_again}<style>
  body {{
    font-family: sans-serif; margin: 0; min-height: 100vh; text-align: center;
    color: #f7f7f7; background: linear-gradient(#16181c, #0a0b0d) fixed;
  }}
  main {{ padding: 2rem; }}
  /* The session is over: its clock and its buttons have nothing to do. */
  .over #countdown, .over #skip-controls {{ display: none; }}
  #ending {{ font-size: 1.4rem; margin: 0.8rem 0; }}
  #ending[hidden], #ending-link[hidden] {{ display: none; }}
  #ending a {{ color: #ffd68a; }}
  #countdown, #current {{ font-size: 6rem; font-weight: bold; line-height: 0.95; }}
  #session-sets {{ font-size: 0.8rem; margin-bottom: 0.35rem; }}
  .muted {{ color: #ddd; }}
  h2 {{ margin-bottom: 0.2rem; }}
  #plan-summary {{
    display: inline-block; text-align: left; font-family: ui-monospace, monospace;
    margin-top: 0; max-width: 100%; overflow-x: auto;
  }}
  .plan-row {{
    display: grid; grid-template-columns: 1.2em max-content; column-gap: 0.35rem;
    align-items: center; line-height: 1.2;
  }}
  .with-next .plan-row {{ grid-template-columns: 1.2em max-content 3.2rem 20rem; }}
  /* + and − for next time: small and quiet, as the other rare controls. */
  .next-time {{ display: flex; gap: 0.15rem; }}
  .next-time button {{
    width: 1.3rem; height: 1.3rem; padding: 0; border-radius: 50%; line-height: 1;
    font-size: 0.8rem; color: #ddd; background: rgba(0, 0, 0, 0.25);
    border: 1px solid rgba(255, 255, 255, 0.35); cursor: pointer;
  }}
  .next-time button:hover {{ border-color: #fff; color: #fff; }}
  .next-note {{
    font-family: sans-serif; font-size: 0.75rem; color: #bbb; white-space: nowrap;
    overflow: hidden; text-overflow: ellipsis;
  }}
  .faint {{ color: #aaa; font-size: 0.8rem; margin-top: 0.4rem; }}
  .plan-marker {{
    justify-self: center; width: 0; height: 0;
    border-top: 0.36em solid transparent; border-bottom: 0.36em solid transparent;
  }}
  .plan-marker-active {{ border-left: 0.62em solid #fff; }}
  .plan-text {{ white-space: pre; line-height: 1.2; }}
  .plan-row.done {{ opacity: 0.45; }}
  .plan-time.next {{ color: #ffd68a; }}
  #finish-line {{ margin-top: 0.6rem; }}
  #workout-total-line {{ margin-top: 0.15rem; }}
  #stretch-total-line {{ margin-top: 0.15rem; }}
  /* Skipping, restarting and stopping are rare escape hatches, not the intended
     use, so the controls are deliberately small. */
  .anti-affordance {{
    display: flex; justify-content: space-between; align-items: flex-start;
    gap: 1rem; margin-bottom: 1rem;
  }}
  #left-controls, #right-controls {{ display: flex; flex-wrap: wrap; gap: 0.25rem; }}
  #right-controls {{ justify-content: flex-end; }}
  .anti-affordance form {{ display: inline; }}
  .anti-affordance button {{
    font-size: 0.95832rem; padding: 0 0.39996rem; color: #fff;
    background: rgba(0, 0, 0, 0.25); border: 1px solid rgba(255, 255, 255, 0.85);
  }}
  #control-status {{ text-align: right; margin: -0.6rem 0 1rem; }}
</style>
</head>
<body{over_class}>
<main>
{controls}
  <div id="session-sets" class="muted">exercise set: <span id="workout-set">{workout_heading}</span> · stretch set: <span id="stretch-set">{stretch_pool_heading}</span><span id="stretch-scale"{scale_hidden}> · Scale: <span id="scale-value">{scale}</span></span></div>
  <div id="current">{current}</div>
  <div id="countdown">{countdown}</div>
  <div id="ending"{ending_hidden}><span id="ending-text">{ending_text}</span> <a id="ending-link"{ending_link}>Back to the editor</a></div>
  <div id="plan-summary"{plan_class}>{plan_summary}</div>
{note}  <div id="finish-line"><span class="muted">Finishes at</span> <span id="finish">{finish}</span></div>
  <div id="workout-total-line"><span class="muted">Total workout duration</span> <span id="total-workout-duration">{total_workout_duration}</span></div>
  <div id="stretch-total-line"><span class="muted">Total stretch time</span> <span id="total-stretch-time">{total_stretch_time}</span></div>
<script>
const NEXT_TIME_TOKEN = {token};
const RUN_ID = {page_run};
const CONTROL_TOKEN = {json.dumps(control_token)};
const EDITOR_URL = {json.dumps(editor_url)};
// The end of the session. The page says how it ended and goes to the editor
// once that is ready. ``over`` holds for good: there is nothing more to ask.
let over = false;
function showEnding(heading, text, url, label) {{
  document.body.classList.add("over");
  document.getElementById("current").textContent = heading;
  document.getElementById("ending-text").textContent = text;
  const link = document.getElementById("ending-link");
  link.hidden = !url;
  if (url) link.href = url;
  link.textContent = label || "Back to the editor";
  document.getElementById("ending").hidden = false;
}}
// The session is gone and never said how it ended: a tab in the background
// may miss the last seconds. It may also be a hiccup, so this goes again when
// the session answers.
let lost = false;
function showLost(now) {{
  if (lost === now || !EDITOR_URL) return;
  lost = now;
  if (now) {{
    // Nobody has looked at who has the editor's address now.
    showEnding("The session does not answer",
      "It may have ended. If you have more than one HomeGym folder, the editor that is open may be another one's.",
      EDITOR_URL, "Go to the editor that is open");
  }} else {{
    document.body.classList.remove("over");
    document.getElementById("ending").hidden = true;
  }}
}}
// «cancel workout» stops the session at the first click. The script only keeps the page
// where it is; when its request fails, the form is sent as without a script.
const stopForm = document.getElementById("stop-form");
if (stopForm) stopForm.addEventListener("submit", async (event) => {{
  event.preventDefault();
  stopForm.querySelector("button").disabled = true;
  try {{
    const res = await fetch("/stop", {{ method: "POST", redirect: "manual", signal: AbortSignal.timeout(3000) }});
    if (res.type !== "opaqueredirect" && !res.ok) throw new Error("not stopped");
    refresh();
  }} catch (e) {{
    stopForm.submit();
  }}
}});
// A button that starts a program sends the run's token in a header; the
// server refuses them without it. A refusal is said on the page, never
// silent: a 403 means the tab is from an earlier session.
const EARLIER_SESSION = "This page is from an earlier session. Reload the page to use these buttons.";
const CONTROL_REFUSED = {{
  403: EARLIER_SESSION,
  500: "It could not be started. The session's window says why.",
}};
function controlStatus(text) {{
  const status = document.getElementById("control-status");
  if (!status) return;
  status.textContent = text || "";
  status.hidden = !text;
}}
for (const form of document.querySelectorAll("form[data-guarded]")) {{
  form.addEventListener("submit", async (event) => {{
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    try {{
      const res = await fetch(form.dataset.guarded, {{
        method: "POST",
        headers: {{ "X-Next-Time-Token": CONTROL_TOKEN }},
      }});
      button.title = res.ok ? "" : "not done (" + res.status + ")";
      controlStatus(res.ok ? "" : CONTROL_REFUSED[res.status] || "It was not done (" + res.status + ").");
    }} catch (e) {{
      button.title = "the session did not answer";
      controlStatus("The session could not be reached.");
    }} finally {{
      setTimeout(() => {{ button.disabled = false; }}, 2000);
    }}
  }});
}}
let remaining = null;
let paused = false;
let planKey = null, nextTime = null;
let nudge = {{ line: null, dir: 0, at: 0, streak: 0 }};
let tickTimer = null, tickMs = null;
function fmt(total) {{
  total = Math.max(0, Math.round(total));
  const m = Math.floor(total / 60), s = total % 60;
  return m + ":" + String(s).padStart(2, "0");
}}
// The countdown ticks one session second at a time, at the pace session time
// actually passes: 1000ms at normal speed, 1000/N ms on a --speed N preview
// (floored at 25ms — beyond that the poll re-sync carries the pace), so every
// second is seen counting down instead of jumping a poll interval at once.
function setTickRate(speed) {{
  const ms = Math.max(25, 1000 / (speed || 1));
  if (ms === tickMs) return;
  tickMs = ms;
  if (tickTimer !== null) clearInterval(tickTimer);
  tickTimer = setInterval(tick, ms);
}}
// Next time: a click moves the time the *next* session gets, never this one.
// One click is 1 second; quick clicks on the same line go 5, 5, then 10.
function nudgeStep(line, dir) {{
  const now = Date.now();
  const quick = nudge.line === line && nudge.dir === dir && now - nudge.at < 700;
  nudge = {{ line, dir, at: now, streak: quick ? nudge.streak + 1 : 0 }};
  return nudge.streak === 0 ? 1 : nudge.streak < 3 ? 5 : 10;
}}
// A time as the plan writes it: with hours once it passes one.
function planClock(total) {{
  const h = Math.floor(total / 3600);
  return h ? h + ":" + fmt(total % 3600).padStart(5, "0") : fmt(total);
}}
// A line's time for next time: in the time column, in its own colour, and
// beside it what changed and where. With none, the line's own time.
function showNextTime(row, info) {{
  const time = row.querySelector(".plan-time");
  const changed = !!info && info.delta !== 0;
  const text = changed ? planClock(info.seconds).padStart(7) : time._own;
  if (time.textContent !== text) time.textContent = text;
  time.classList.toggle("next", changed);
  time.title = changed ? "This session: " + time._own.trim() + ". Next time: " + text.trim() + "." : "";
  const note = row.querySelector(".next-note");
  if (note) note.textContent = noteText(info);
}}
function noteText(info) {{
  if (!info || info.delta === 0) return "";
  const sign = info.delta > 0 ? "+" : "\u2212";
  return sign + fmt(Math.abs(info.delta)) + " next time \u00b7 " + info.where;
}}
// Why a click was not saved, by the answer's status. A click is never lost
// in silence: the line stays its five seconds, also through more clicks; a
// newer failure takes its place. Once the session has ended, that line wins.
const CLICK_REFUSED = {{
  403: "this page is from an earlier session. Reload it to use + and \u2212.",
  409: "the plan changed. Click again.",
  410: "the session has ended.",
  404: "this line takes no time for next time.",
  400: "the session did not understand it. Reload the page.",
}};
const CLICK_NOTE_MS = 5000;
const CLICK_TIMEOUT_MS = 5000;
const SESSION_ENDED = "The session has ended: + and \u2212 are off.";
// Polls failing may be a hiccup: the buttons come back when it answers.
const UNREACHABLE = "The session cannot be reached: + and \u2212 come back when it answers.";
// ``ended`` holds for good: the session said so (a 410, or closed in
// /state). ``unreachable`` is polls failing in a row, and clears on the next
// good one, so a short hiccup gives the buttons back.
let clickNote = null, stateNote = "", failedPolls = 0, lastPlan = null;
let ended = false, unreachable = false;
function buttonsOff() {{
  // No click can be saved now: the buttons go, and the line says so.
  showStatus();
  if (lastPlan) renderPlan(lastPlan[0], lastPlan[1], null);
}}
function sessionEnded() {{
  ended = true;
  buttonsOff();
}}
function clickNotSaved(why) {{
  clickNote = {{ text: "The click was not saved: " + why, until: Date.now() + CLICK_NOTE_MS }};
  showStatus();
}}
async function sendNudge(index, dir) {{
  const delta = dir * nudgeStep(index, dir);
  // A click that hangs is given up after a while, and says so.
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), CLICK_TIMEOUT_MS);
  let res;
  try {{
    res = await fetch("/next-time", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", "X-Next-Time-Token": NEXT_TIME_TOKEN }},
      body: JSON.stringify({{ line: index, delta, version: nextTime ? nextTime.version : -1 }}),
      signal: abort.signal,
    }});
  }} catch (e) {{
    clickNotSaved(abort.signal.aborted ? "the session did not answer." : "the session could not be reached.");
    return;
  }} finally {{
    clearTimeout(timer);
  }}
  if (res.status === 410) {{ clickNotSaved(CLICK_REFUSED[410]); sessionEnded(); return; }}
  if (!res.ok) {{
    clickNotSaved(CLICK_REFUSED[res.status] || "the session could not take it (" + res.status + ").");
    refresh();
    return;
  }}
  try {{
    const info = await res.json();
    if (!nextTime) return;
    nextTime.lines[index] = info;
    const row = document.querySelector(`.plan-row[data-line="${{index}}"]`);
    if (row) showNextTime(row, info);
  }} catch (e) {{ /* saved; the next poll shows it */ }}
}}
function nextTimeStatus(text) {{
  const status = document.getElementById("next-time-status");
  if (!status) return;
  status.textContent = text || "";
  status.hidden = !text;
}}
function showStatus() {{
  if (clickNote && Date.now() >= clickNote.until) clickNote = null;
  if (NEXT_TIME_TOKEN) nextTimeStatus(ended ? SESSION_ENDED : unreachable ? UNREACHABLE : clickNote ? clickNote.text : stateNote);
}}
function renderPlan(summary, currentLine, next) {{
  const plan = document.getElementById("plan-summary");
  // The next-time lines belong to the plan they were read with; while a
  // restart is under way the two may differ for a poll, and then the rows
  // show no buttons rather than another plan's.
  if (next && next.summary !== summary) next = null;
  const key = (summary || "") + "|" + (next ? next.version : "");
  nextTime = next;
  if (key !== planKey) {{
    // Built again only when the plan changes, so a click never lands on a
    // button that a poll just replaced.
    planKey = key;
    plan.replaceChildren();
    for (const [index, line] of (summary || "").split("\\n").entries()) {{
      const row = document.createElement("div");
      row.className = "plan-row";
      row.dataset.line = index;
      const marker = document.createElement("span");
      marker.className = "plan-marker";
      const text = document.createElement("span");
      text.className = "plan-text";
      // The time is the line's last word, with the padding in front of it.
      const cut = Math.min(line.lastIndexOf(" ") + 1, Math.max(0, line.length - 7));
      const time = document.createElement("span");
      time.className = "plan-time";
      time._own = line.slice(cut);
      time.textContent = time._own;
      text.append(line.slice(0, cut), time);
      row.append(marker, text);
      if (NEXT_TIME_TOKEN) {{
        const buttons = document.createElement("span");
        const note = document.createElement("span");
        note.className = "next-note";
        row.append(buttons, note);
        if (!next || !next.lines[index]) {{ plan.append(row); continue; }}
        buttons.className = "next-time";
        for (const [label, dir, verb] of [["+", 1, "Add"], ["\u2212", -1, "Take"]]) {{
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = label;
          b.title = verb + " time for next time (" + next.lines[index].where + "). This session is not changed. One click: 1 second. Quick clicks: 5, 5, then 10 seconds each.";
          b.addEventListener("click", () => sendNudge(index, dir));
          buttons.append(b);
        }}
      }}
      plan.append(row);
    }}
  }}
  for (const row of plan.children) {{
    const index = Number(row.dataset.line);
    row.firstChild.classList.toggle("plan-marker-active", index === currentLine);
    row.classList.toggle("done", index < currentLine);
    showNextTime(row, next ? next.lines[index] : null);
  }}
}}
async function refresh() {{
  if (over) return;
  try {{
    const state = await (await fetch("/state?page=" + RUN_ID)).json();
    if (over) return;
    failedPolls = 0;
    showLost(false);
    unreachable = false;
    remaining = state.countdown_seconds;
    paused = state.paused;
    setTickRate(state.speed);
    document.getElementById("current").textContent =
      state.finished ? "{FINISHED_ITEM}" : (state.current_item || "—");
    document.getElementById("workout-set").textContent = state.workout_heading || "—";
    document.getElementById("stretch-set").textContent = state.stretch_pool_heading || "none";
    document.getElementById("stretch-scale").hidden = !state.stretch_scale_text;
    document.getElementById("scale-value").textContent = state.stretch_scale_text || "";
    document.getElementById("finish").textContent = state.finish_time;
    document.getElementById("total-workout-duration").textContent = state.total_workout_duration;
    document.getElementById("total-stretch-time").textContent = state.total_stretch_time;
    // A tab left open from an earlier session: its token is not this
    // server's, so it shows no buttons, and says why.
    const sameRun = state.run_id === RUN_ID;
    stateNote = sameRun ? "" : "This page is from an earlier session. Reload it to use + and \u2212.";
    if (!sameRun) controlStatus(EARLIER_SESSION);
    showStatus();
    // Past every line once the session is finished: all of them are done.
    // One that was stopped stays where it was.
    const stopped = state.ending && state.ending.stopped;
    const at = state.finished && !stopped ? Infinity : state.current_plan_line;
    lastPlan = [state.plan_summary, at];
    if (sameRun && state.next_time && state.next_time.closed) ended = true;
    showStatus();
    renderPlan(state.plan_summary, at, sameRun && !ended ? state.next_time || null : null);
    if (sameRun && state.ending) {{
      over = state.ending.settled;
      showEnding(state.ending.heading, state.ending.text, state.ending.url);
      if (state.ending.url && !state.ending.stay) location.replace(state.ending.url);
    }}
  }} catch (e) {{
    // A missed poll is harmless; several in a row mean the session is gone,
    // and then + and \u2212 go, since no click could be saved.
    failedPolls += 1;
    if (failedPolls >= 3) showLost(true);
    if (NEXT_TIME_TOKEN && failedPolls >= 3 && !unreachable) {{
      unreachable = true;
      buttonsOff();
    }}
  }}
}}
function tick() {{
  if (!paused && remaining !== null && remaining > 0) {{ remaining -= 1; }}
  if (remaining !== null) {{
    document.getElementById("countdown").textContent = fmt(remaining);
    if (remaining <= 0) refresh();
  }}
}}
refresh();
setInterval(refresh, 250);
setTickRate(1);
</script>
</main>
</body>
</html>"""


def _make_handler(
    view_provider: Callable[[], SessionView],
    history_provider: Callable[[], TrainingHistory] | None = None,
    open_workbook: Callable[[], object] | None = None,
    skip_forward: Callable[[], object] | None = None,
    skip_back: Callable[[], object] | None = None,
    skip_exercise_forward: Callable[[], object] | None = None,
    pause: Callable[[], object] | None = None,
    restart: Callable[[], object] | None = None,
    stop: Callable[[], object] | None = None,
    next_times: Callable[[], dict] | None = None,
    nudge: Callable[[int, int, int], dict | None] | None = None,
    next_time_token: str | None = None,
    next_time_note: str | None = None,
    run_id: str | None = None,
    history_note: str | None = None,
    ending: Callable[[], Ending | None] = lambda: None,
    quit_all: Callable[[], object] | None = None,
    editor_url: str | None = None,
    watch: _Watch | None = None,
) -> type[BaseHTTPRequestHandler]:
    watch = _Watch() if watch is None else watch
    # Each POST path maps to the injected callback that performs it. A path whose
    # callback was not supplied is simply absent (404), so a view wired without a
    # given control does not offer that endpoint.
    post_actions = {
        "/open-workbook": open_workbook,
        "/skip-forward": skip_forward,
        "/skip-back": skip_back,
        "/skip-exercise-forward": skip_exercise_forward,
        "/pause": pause,
        "/restart": restart,
        "/stop": stop,
    }

    class Handler(BaseHTTPRequestHandler):
        # A connection that asks nothing for this long is closed.
        timeout = 10
        # One request per connection, so these hold for the whole handler.
        _body_read = False
        _linger = False

        def send_error(self, code, message=None, explain=None) -> None:
            # Also http.server's own answer to a method with no handler.
            self._drop_body()
            super().send_error(code, message, explain)
            if self._linger:
                self._close_gently()

        def do_POST(self) -> None:  # noqa: N802 (http.server's required name)
            path = self.path.split("?", 1)[0]
            if path == "/next-time" and nudge is not None:
                self._next_time()
                return
            if path == "/quit" and quit_all is not None:
                self._guarded_control(path, quit_all)
                return
            if path not in post_actions:
                self.send_error(404)
                return
            action = post_actions[path]
            if action is None:
                self.send_error(404)
                return
            if path in GUARDED_CONTROLS:
                self._guarded_control(path, action)
                return
            if path == "/stop" and self._from_another_site():
                # A stop leads to the start of a program, the editor.
                self._drop_body()
                self._json(403, {"error": "forbidden"})
                if self._linger:
                    self._close_gently()
                return
            # A control only asks the server to act (open Excel, request a skip);
            # the page itself never edits state, and a failure to act must never
            # break the running session. But a failure is not swallowed
            # silently: it is reported to stderr, then the page still redirects
            # so the workout keeps running.
            try:
                action()
            except Exception as exc:  # noqa: BLE001 - a control must not crash the view
                print(f"note: control {path} failed: {exc}", file=sys.stderr)
            self._drop_body()
            self._redirect("/")
            if self._linger:
                self._close_gently()

        def do_GET(self) -> None:  # noqa: N802 (http.server's required name)
            self._drop_body()
            path, _, query = self.path.partition("?")
            if path in ("/", "/index.html"):
                # «?quit»: the editor reads the token here, and is no page.
                from_page = query != "quit"
                if from_page:
                    watch.page_asked()
                over = ending()
                if (
                    from_page
                    and over is not None
                    and over.url is not None
                    and over.why is None
                ):
                    self._redirect(over.url)
                    watch.told.set()
                    return
                # The page shows only the controls whose endpoints exist, so a
                # view wired without a given callback/provider never offers a
                # button that would 404 on click. The page carries the run's
                # token, so no cache keeps it (no-store).
                self._send(
                    "text/html; charset=utf-8",
                    render_page(
                        view_provider(),
                        skip_forward=skip_forward is not None,
                        skip_back=skip_back is not None,
                        skip_exercise_forward=skip_exercise_forward is not None,
                        pause=pause is not None,
                        restart=restart is not None,
                        stop=stop is not None,
                        open_workbook=open_workbook is not None,
                        # Only on a page asked for under this server's own
                        # Host, like + and −: for the guarded button, and
                        # for the editor, which reads it to use /quit.
                        control_token=(
                            next_time_token
                            if self._own_host()
                            and (open_workbook is not None or quit_all is not None)
                            else None
                        ),
                        history=history_provider is not None,
                        # The token goes only to a page asked for under
                        # this server's own Host (a rebound name gets the
                        # page without it, and so without buttons).
                        next_time_token=(
                            next_time_token
                            if nudge is not None and self._own_host()
                            else None
                        ),
                        next_time_note=next_time_note if self._own_host() else None,
                        run_id=run_id,
                        # It names files on this machine.
                        history_note=history_note if self._own_host() else None,
                        ending=over,
                        editor_url=editor_url,
                    ).encode("utf-8"),
                    no_store=True,
                )
                if from_page and over is not None and over.settled:
                    watch.told.set()
            elif path in ("/state", "/state.json"):
                # The page's own poll names its run: the editor asks without
                # it, and a tab from an earlier session names another one.
                from_page = query == f"page={run_id}"
                if from_page:
                    watch.page_asked()
                over = ending()
                state = view_provider().to_dict()
                state["run_id"] = run_id
                state["ending"] = None if over is None else over.to_dict()
                if over is not None:
                    # At once, also while the voice finishes its sentence:
                    # whoever asks if a session runs reads this.
                    state["finished"] = True
                if next_times is not None and self._own_host():
                    try:
                        state["next_time"] = next_times()
                    except Exception as exc:  # noqa: BLE001 - the view goes on
                        print(f"note: next time view failed: {exc}", file=sys.stderr)
                self._send("application/json", json.dumps(state).encode("utf-8"))
                if from_page and over is not None and over.settled:
                    watch.told.set()
            elif path in ("/history", "/history.html"):
                if history_provider is None:
                    self.send_error(404)
                    return
                self._send(
                    "text/html; charset=utf-8",
                    render_history_page(history_provider()).encode("utf-8"),
                )
            elif path in ("/history.json",):
                if history_provider is None:
                    self.send_error(404)
                    return
                self._send(
                    "application/json",
                    json.dumps(history_provider().to_dict()).encode("utf-8"),
                )
            else:
                self.send_error(404)

        # --- /next-time: the editor's guard ----------------------------------

        def _hosts(self) -> set[str]:
            port = self.server.server_address[1]
            return {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _own_host(self) -> bool:
            return self.headers.get("Host") in self._hosts()

        def _from_another_site(self) -> bool:
            """Whether the request names another Host than this server, or
            another Origin. A form without scripts sends no token, and a
            browser may leave the Origin out, so neither is asked for."""
            origin = self.headers.get("Origin")
            own = {f"http://{host}" for host in self._hosts()}
            return not self._own_host() or (origin is not None and origin not in own)

        def _next_time(self) -> None:
            self._body_read = False
            self._linger = False
            try:
                self._answer_click()
            finally:
                if self._linger:
                    self._close_gently()

        def _guarded(self) -> bool:
            """The /next-time guard: this server's Host, its Origin, and the
            run's token in the header. /open-workbook and /quit use it as it
            is."""
            hosts = self._hosts()
            origins = {f"http://{host}" for host in hosts}
            return not (
                self.headers.get("Host") not in hosts
                or self.headers.get("Origin") not in origins
                or not hmac.compare_digest(
                    self.headers.get(NEXT_TIME_TOKEN_HEADER, "").encode("utf-8"),
                    (next_time_token or "").encode("utf-8"),
                )
                or not next_time_token
            )

        def _guarded_control(self, path: str, action: Callable[[], object]) -> None:
            """A control that starts a program: refused with nothing done
            unless :meth:`_guarded` lets it through. It asks for no body."""
            self._body_read = False
            self._linger = False
            try:
                if not self._guarded():
                    self._settle_body()
                    self._json(403, {"error": "forbidden"})
                    return
                self._settle_body()
                try:
                    done = action()
                except (
                    Exception
                ) as exc:  # noqa: BLE001 - a control must not crash the view
                    print(f"note: control {path} failed: {exc}", file=sys.stderr)
                    self._json(500, {"error": "failed"})
                    return
                if isinstance(done, str):
                    print(f"note: {done}")
                self._json(200, {"ok": True})
            finally:
                if self._linger:
                    self._close_gently()

        def _answer_click(self) -> None:
            if not self._guarded():
                self._settle_body()
                self._json(403, {"error": "forbidden"})
                return
            click = self._click()
            if click is None:
                self._settle_body()
                self._json(400, {"error": "a bad click"})
                return
            line, delta, version = click
            try:
                info = nudge(line, delta, version)
            except StalePlan:
                self._json(409, {"error": "the plan changed"})
                return
            except SessionOver:
                self._json(410, {"error": "the session has ended"})
                return
            except Exception as exc:  # noqa: BLE001 - a control must not crash the view
                print(f"note: control /next-time failed: {exc}", file=sys.stderr)
                self._json(500, {"error": "failed"})
                return
            if info is None:
                self._json(404, {"error": "this line takes no time for next time"})
                return
            self._json(200, info)

        def _click(self) -> tuple[int, int, int] | None:
            """The click's line, step and plan version, or None when the
            body is not exactly that."""
            content_type = self.headers.get("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                return None
            raw = self._settle_body()
            if not raw:
                return None
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                return None
            if not isinstance(body, dict) or set(body) != {"line", "delta", "version"}:
                return None
            values = (body["line"], body["delta"], body["version"])
            if not all(type(v) is int for v in values):
                return None
            line, delta, version = values
            if line < 0 or delta == 0 or abs(delta) > NEXT_TIME_MAX_STEP:
                return None
            return line, delta, version

        # A refusal must not close the connection with the body unread, or on
        # its way: Windows then resets it, and the client can get the reset
        # instead of the answer. So, as in the editor, the body is read
        # first, and one too large or of no known length gets a gentle close
        # after the answer.

        def _drop_body(self) -> None:
            """Read away a body that nobody asked for, when the request has
            one. A request line that made no sense has no headers yet."""
            headers = getattr(self, "headers", None)
            if headers is not None and (
                headers.get("Content-Length") or headers.get("Transfer-Encoding")
            ):
                self._settle_body()

        def _settle_body(self) -> bytes | None:
            """The click's body, read once; None when there is none to
            read, and then the connection is closed gently."""
            if self._body_read:
                return None
            self._body_read = True
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                size = -1
            if (
                self.headers.get("Transfer-Encoding")
                or not 0 <= size <= NEXT_TIME_MAX_BODY
            ):
                self.close_connection = True
                self._linger = True
                return None
            try:
                return read_in_time(self, size, 5)  # a body may never come
            except OSError:
                self.close_connection = True
                return None

        def _close_gently(self) -> None:
            """Stop sending, then drop what the client still sends for a
            short while, so the answer reaches it before the connection
            closes."""
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.5)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if not self.connection.recv(65536):
                        break
            except OSError:
                pass

        def _json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send(
            self, content_type: str, body: bytes, *, no_store: bool = False
        ) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if no_store:
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, location: str) -> None:
            # Post/redirect/get: the button POST lands back on the live page.
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args) -> None:
            # The page is a silent by-product of a session; it must not spam the
            # terminal the user is watching the plan on.
            pass

    return Handler


class _Watch:
    """What the server knows of the page: when it last asked, and whether it
    has been told how the session ended."""

    def __init__(self) -> None:
        self.asked_at: float | None = None
        self.told = threading.Event()

    def page_asked(self) -> None:
        self.asked_at = time.monotonic()


class SessionServer:
    """A loopback-only HTTP server that serves the live session view.

    Binds to ``127.0.0.1`` (never a routable interface) so it is unreachable
    from other devices and raises no firewall prompt. ``view_provider`` is
    called once per request to compute the current live state, so the page
    always reflects the clock at the moment it is fetched. An optional
    ``history_provider`` (called per request too) serves the read-only training
    history at ``/history``; when omitted, that endpoint is simply absent. An
    optional ``open_workbook`` callback backs the page's "open workbook" button
    (a POST to ``/open-workbook``); when omitted, that control is absent. It
    is behind the /next-time guard.
    Optional ``skip_forward``, ``skip_back`` and ``skip_exercise_forward``
    callbacks back the page's skip buttons (POSTs to ``/skip-forward`` /
    ``/skip-back`` / ``/skip-exercise-forward``); when omitted, those
    endpoints are absent, so a display-only view offers no skipping. Optional
    ``restart`` and ``stop`` callbacks back «restart» and «cancel workout»
    (POSTs to ``/restart`` and ``/stop``); when omitted, those endpoints are
    absent too.

    ``nudge(line, delta, version)`` backs the + and − for next time (a POST to
    ``/next-time``, behind the guard above, with a token made for this
    server); ``next_times()`` adds each line's time for next time to
    ``/state``; ``next_time_note`` is one faint line under the plan. Without
    ``nudge`` there is no endpoint and no button. ``history_note`` is one more
    faint line there.

    ``ending()`` says how the session ended, or None while it runs; the page
    and ``/state`` show it. ``quit_all`` backs ``/quit``, which the editor's
    «Stop HomeGym» sends, behind the same guard. ``editor_url`` is the
    editor's page, when the session has one to go back to.
    """

    def __init__(
        self,
        view_provider: Callable[[], SessionView],
        port: int,
        host: str = "127.0.0.1",
        history_provider: Callable[[], TrainingHistory] | None = None,
        open_workbook: Callable[[], object] | None = None,
        skip_forward: Callable[[], object] | None = None,
        skip_back: Callable[[], object] | None = None,
        skip_exercise_forward: Callable[[], object] | None = None,
        pause: Callable[[], object] | None = None,
        restart: Callable[[], object] | None = None,
        stop: Callable[[], object] | None = None,
        next_times: Callable[[], dict] | None = None,
        nudge: Callable[[int, int, int], dict | None] | None = None,
        next_time_note: str | None = None,
        history_note: str | None = None,
        ending: Callable[[], Ending | None] | None = None,
        quit_all: Callable[[], object] | None = None,
        editor_url: str | None = None,
    ) -> None:
        self._view_provider = view_provider
        self._ending = ending if ending is not None else lambda: None
        self._quit_all = quit_all
        self._editor_url = editor_url
        self._watch = _Watch()
        self._history_note = history_note
        self._next_times = next_times
        self._nudge = nudge
        self._next_time_note = next_time_note
        # Made for this run; the page gets it in its HTML, never in a URL.
        self.next_time_token = secrets.token_urlsafe(32)
        # Names this run, and is no secret: a page from an earlier session,
        # still open, sees another in /state and hides its buttons.
        self.run_id = secrets.token_hex(8)
        self._port = port
        self._host = host
        self._history_provider = history_provider
        self._open_workbook = open_workbook
        self._skip_forward = skip_forward
        self._skip_back = skip_back
        self._skip_exercise_forward = skip_exercise_forward
        self._pause = pause
        self._restart = restart
        self._stop = stop
        self._httpd: ExclusiveServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        """Bind, serve on a background thread, and return the page's URL.

        Raises :class:`OSError` if the port cannot be bound; the caller decides
        whether that is fatal (a session must still speak even if the view
        cannot come up)."""
        self._httpd = ExclusiveServer(
            (self._host, self._port),
            _make_handler(
                self._view_provider,
                self._history_provider,
                self._open_workbook,
                self._skip_forward,
                self._skip_back,
                self._skip_exercise_forward,
                self._pause,
                self._restart,
                self._stop,
                self._next_times,
                self._nudge,
                self.next_time_token,
                self._next_time_note,
                self.run_id,
                self._history_note,
                self._ending,
                self._quit_all,
                self._editor_url,
                self._watch,
            ),
        )
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="session-view", daemon=True
        )
        self._thread.start()
        return self.url

    @property
    def url(self) -> str:
        host, port = self._bound_address()
        return f"http://{host}:{port}/"

    def _bound_address(self) -> tuple[str, int]:
        if self._httpd is None:
            return self._host, self._port
        host, port = self._httpd.server_address[:2]
        return host, port

    def page_is_open(self) -> bool:
        """Whether a page has asked lately, and so is most likely open."""
        asked_at = self._watch.asked_at
        return asked_at is not None and time.monotonic() - asked_at < PAGE_OPEN_SECONDS

    def wait_until_told(self, seconds: float) -> bool:
        """Wait until a page has read how the session ended and where to go,
        for at most ``seconds``. True when one has."""
        told = self._watch.told.wait(seconds)
        if told:
            time.sleep(0.1)  # the answer is on its way: let it out
        return told

    def stop(self) -> None:
        """Stop serving and free the port. Safe to call if never started."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def open_in_browser(url: str) -> None:
    """Open ``url`` in the user's browser, best-effort.

    It never raises: the browser is a convenience on top of a session that
    speaks for itself, so a machine with no browser, or a headless test host,
    must not turn a failure to open a tab into a failure to train.

    But best-effort is not silent: a failure to open the tab is reported to
    stderr (as a ``note:``), as for a failed POST control above. Both the
    exception path and a falsy return from :func:`webbrowser.open` (no browser
    was launched) are reported; the session still runs regardless."""
    try:
        opened = webbrowser.open(url)
    except Exception as exc:  # noqa: BLE001 - the view must never break the session
        print(f"note: could not open the session view at {url}: {exc}", file=sys.stderr)
        return
    if not opened:
        print(
            f"note: could not open the session view at {url}: no browser was launched",
            file=sys.stderr,
        )
