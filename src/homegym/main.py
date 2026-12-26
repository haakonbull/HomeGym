"""Top-level orchestration: plan the workout, speak it, and record it.

By default this reads the workout file (or an Excel workbook, for a user who
has one), plans the session picked there, prints the plan, then speaks it in
real time while recording each completed exercise to the session log.
``--plan-only`` (alias ``--dry-run``) stops after printing the plan, so the
user can see what the merge decided without sitting through — or making any
sound from — the session. ``--speed N`` previews it out loud instead: the
silences pass N times faster while speech keeps its natural pace, and nothing
is recorded, so a whole workout can be *heard* in a minute without inflating
the training history. ``--no-stretches`` runs the workout without stretches, as
if tonight's stretch set were ``none``.

This is the module the console script and ``python -m homegym``
both call, so both entry points run exactly the same code path.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import os
import random
import sys
import threading
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .content import (
    MalformedWorkbookError,
    StretchBlock,
    WorkbookContent,
    build_content,
    selected_stretch_block,
    selected_workout,
)
from .keep_awake import default_power_request, keep_awake
from .log import SessionLog, read_history
from .merge import SessionPlan, merge, probability_calibration
from .next_time import (
    Pending,
    PlanTargets,
    WriteReport,
    line_state,
    plan_targets,
    write_pending,
)
from . import session_message
from .stretch_history import EMPTY, StretchHistory, read_stretch_history
from .edit import session_ending
from .edit_workouts import (
    AnotherEditor,
    editor_running,
    editor_url,
    start_editor,
)
from .open_workbook import open_configured_workbook
from .plan_report import clock as format_duration
from .plan_report import render, startup_notes
from .resolve import resolve_workout
from .runner import FINISH_ANNOUNCEMENT, Control, RealClock, ScaledClock, run_session
from .session_lock import AlreadyStarting, SessionLock, lock_path
from . import data_files, first_run, settings_json
from .output import use_utf8
from .settings import Settings, SettingsError, load_settings, with_file_settings
from .speech import VoiceError, make_speaker, voice_failed
from .store import raw_content, raw_sets, read_document, read_workouts
from .webview import (
    EDITOR_FAILED,
    EDITOR_NONE,
    EDITOR_OPENING,
    EDITOR_READY,
    Ending,
    SessionOver,
    SessionServer,
    StalePlan,
    compute_view,
    open_in_browser,
    session_line_targets,
    session_plan_summary,
)
from .workbook import read_workbook


def _console_is_visible() -> bool:
    """Whether a console window is attached and actually shown on screen.

    Launched from a terminal this is True. Launched hidden — a silent launcher
    hides the window, and ``pythonw`` attaches no console at all — it is
    False, and anything printed to stderr has nowhere to be seen. Windows
    Terminal and an editor's terminal draw the console themselves: Windows
    then gives a stand-in window of a class of its own, which may say it is
    not shown."""
    import ctypes

    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    if not hwnd:
        return False
    name = ctypes.create_unicode_buffer(64)
    ctypes.windll.user32.GetClassNameW(hwnd, name, len(name))
    return name.value == "PseudoConsoleWindow" or bool(
        ctypes.windll.user32.IsWindowVisible(hwnd)
    )


# How long a session waits for the start lock before it refuses: long
# enough to ride out the editor's one-try probe, short enough to feel
# immediate when another session really holds it.
START_LOCK_WAIT = 1.0
# A session that is over holds the lock while it opens the editor again: a
# new one waits for it. Longer than EDITOR_WAIT, EDITOR_GRACE and PAGE_WAIT.
ENDING_LOCK_WAIT = 30.0
# At the end: how long the editor may take to answer, how much longer the
# whole search for it may take, and how long the page has to read the way.
EDITOR_WAIT = 15.0
EDITOR_GRACE = 5.0
PAGE_WAIT = 3.0


class NoPage(Exception):
    """A session with no window cannot have its page either: nobody could
    stop it, so it does not start."""


def _show_error_box(message: str) -> None:
    """A blocking Windows error popup — the last-resort surface that exists
    even when no console does."""
    import ctypes

    mb_iconerror = 0x10
    # In front of the browser, which has the focus when a session has a page.
    mb_setforeground, mb_topmost = 0x10000, 0x40000
    style = mb_iconerror | mb_setforeground | mb_topmost
    ctypes.windll.user32.MessageBoxW(None, message, "HomeGym", style)


def _report_startup_error(message: str) -> None:
    """Report a startup failure where the user can actually see it.

    The terminal line is always written. But a session may be launched with
    the terminal hidden, and an error printed into a hidden console goes
    unseen: the launcher simply appears to do nothing. So when no visible
    console exists, the same message is raised as a popup box instead, also
    when the line could not be written."""
    try:
        print(message, file=sys.stderr)
    except (OSError, ValueError):  # a full disk, a closed or missing stream
        pass
    if not _console_is_visible():
        _show_error_box(message)


def workouts_source(settings: Settings) -> Path:
    """The file the workouts are read from: ``WORKOUTS_PATH`` when it is
    set, which always wins; the workbook when ``WORKBOOK_PATH`` alone is
    set; otherwise the default, ``workouts.json`` in ``user/``
    (:func:`.first_run.source`)."""
    return first_run.source(settings)


def first_start(
    settings: Settings, source: Path, writes: bool
) -> tuple[Path, list[str]]:
    """The file to read and the lines to say, for a workout file that is not
    there yet. A session makes the default one from the example
    (:func:`.first_run.ensure_workout_file`); a plan or a preview writes
    nothing and reads the example as it is. A workout file named elsewhere
    that is missing is left to the reader, which says it is not found."""
    if (
        source.suffix.lower() != ".json"
        or source.exists()
        or not first_run.is_default(source)
    ):
        return source, []
    if not writes:
        return first_run.EXAMPLE, [
            f"note: {source} is not there yet, so this plan is from the "
            f"example; the first session makes your workout file from it"
        ]
    try:
        made = first_run.ensure_workout_file(
            dataclasses.replace(settings, workouts_path=source)
        )
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise SettingsError(
            f"could not make {source} from the example — {exc.strerror or exc}"
        ) from exc
    return source, [made] if made else []


def read_content(path: Path) -> WorkbookContent:
    """The workout content of one file; its ending picks the reader: a
    ``.json`` workout file, or else an Excel workbook."""
    if path.suffix.lower() == ".json":
        return read_workouts(path)
    return read_workbook(path)


def settings_with_file(settings: Settings, source: Path) -> tuple[Settings, list[str]]:
    """The settings with those of ``settings.json`` beside the workout file
    applied, and the startup lines about them. A workbook has no such file,
    and a workout file need not have one: the settings then come back as
    they are."""
    path = settings_json.beside(source)
    if path is None:
        return settings, []
    return with_file_settings(settings, settings_json.read_values(path), path)


def read_source(path: Path) -> tuple[WorkbookContent, dict | None]:
    """The workout content of one file, and for a workout file also the
    document it was read from: the times for next time are found in that
    very document, so the session and its targets come from one read. A
    workbook has no document (None): nothing is ever written to it."""
    if path.suffix.lower() == ".json":
        document = read_document(path)
        return build_content(raw_content(document)), document
    return read_content(path), None


def _source_lines(settings: Settings, source: Path) -> list[str]:
    """The startup lines that say where the workouts come from. With both
    paths set, one more line says the workbook is not read, so there is
    never doubt about where the session came from."""
    label = "Workouts" if source.suffix.lower() == ".json" else "Workbook"
    lines = [f"{label}: {source}"]
    if settings.workouts_path is not None and first_run.workbook_set(settings):
        lines.append(
            f"note: WORKOUTS_PATH is set, so WORKBOOK_PATH "
            f"({settings.workbook_path}) is not read"
        )
    # With WORKBOOK_PATH alone the workbook is read: say how to switch.
    return lines + first_run.workbook_lines(settings)


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    # The start lock (session_lock) is let go however the run ends: a normal
    # end, a refused start, or an exception nobody planned for, such as a
    # workbook Excel holds open.
    with ExitStack() as cleanup:
        return _main(argv, cleanup)


def _main(argv: list[str] | None, cleanup: ExitStack) -> int:
    parser = argparse.ArgumentParser(
        prog="homegym",
        description="Plan, speak and record the workout picked for tonight.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="fix the random draws, so the same workout file and training "
        "history plan the same session",
    )
    parser.add_argument(
        "--plan-only",
        "--dry-run",
        dest="plan_only",
        action="store_true",
        help="print the planned session and exit without speaking or recording",
    )
    parser.add_argument(
        "--no-stretches",
        dest="no_stretches",
        action="store_true",
        help=(
            "run the workout without stretches, whatever stretch set is picked "
            "for tonight"
        ),
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        metavar="N",
        help=(
            "preview the session with silences passing N times faster; speech "
            "keeps its natural pace, nothing is recorded to the training "
            "history, and the countdown and finish time follow the preview pace"
        ),
    )
    args = parser.parse_args(argv)
    # Far outside this the clock's arithmetic breaks down; NaN is in no range.
    if not 0.01 <= args.speed <= 10_000:
        parser.error("--speed must be a number from 0.01 to 10000")

    # One workout at a time (session_lock): a session that speaks and records
    # takes the lock first; --plan-only and a --speed preview take none.
    try:
        settings = load_settings()
        if not args.plan_only and args.speed == 1:
            start_lock = SessionLock(lock_path(data_files.lock_log(settings)))
            cleanup.callback(start_lock.release)
            if not start_lock.acquire(wait=START_LOCK_WAIT) and not (
                session_ending(settings.webview_port)
                and start_lock.acquire(wait=ENDING_LOCK_WAIT)
            ):
                raise AlreadyStarting()
            if start_lock.broken:
                print(f"note: starting without the start lock: {start_lock.broken}")
        source = workouts_source(settings)
        # The log beside the workout file (data_files): the plan, the record
        # and the view's history all read this one. The start lock above
        # stays in the project root, one per machine. The user's files in two
        # places are refused here, before the example is copied.
        log_note = data_files.log_note(settings, source)
        settings = data_files.for_file(settings, source)
        own_file = source
        # A fresh clone's first session makes user/workouts.json from the
        # example; a plan or a preview writes nothing and reads the example.
        source, first_lines = first_start(
            settings, source, writes=not args.plan_only and args.speed == 1
        )
        if log_note is not None:
            first_lines = [*first_lines, f"note: {log_note}"]
        # The five values settings.json beside the workout file may set;
        # the start lock above is taken first, on a path that file cannot
        # set. They are those of the file the session is for, also when a
        # plan reads the example in its place.
        settings, settings_notes = settings_with_file(settings, own_file)
        content, document = read_source(source)
        # The workout is chosen once at startup and held across restarts (a
        # restart re-draws stretches, never the workout). A random pointer
        # draws with this rng; a fixed ``--seed`` makes that pick, like the
        # stretch draw, reproducible.
        selection_rng = (
            random.Random(args.seed) if args.seed is not None else random.Random()
        )
        workout = selected_workout(content, selection_rng)
        # ``--no-stretches`` overrides the stretches pointer, as the reserved
        # word ``none`` would; the pointer is then not looked up at all.
        pool = None if args.no_stretches else selected_stretch_block(content)
        # The workout's own `//` variants are rolled here, once per program run
        # on the same rng that picked a random workout — so a restart keeps the
        # same exercises while stretches re-draw, and --seed pins both.
        # Resolution also validates the workout rows' name-cell expressions, so
        # it belongs inside this reported-failure path.
        resolved = resolve_workout(
            workout, content.default_values, settings, rng=selection_rng
        )
    except (
        SettingsError,
        MalformedWorkbookError,
        FileNotFoundError,
        AlreadyStarting,
    ) as exc:
        # Let go of the lock before the error box: the box blocks until it is
        # dismissed, and a start made meanwhile, once the cause is fixed,
        # must not be told a workout is already starting.
        cleanup.close()
        _report_startup_error(f"error: {exc}")
        return 1

    # Weekly frequency: the stretch history decides a frequency row's chance
    # and cap. It is read before the first plan and again before each restart's
    # replan, so a stretch done before a restart counts. --plan-only and a
    # --speed preview read it too, so they show the plan a real run would make
    # now; reading never writes the log. The calibration and the first plan
    # share one read.
    startup_history = _stretch_history(settings, pool)
    calibration = probability_calibration(
        pool,
        resolved,
        settings.allow_stretches_after_last_exercise,
        startup_history,
    )

    # One stretch RNG for the whole program run, shared by the initial draw and
    # every restart's replan. It is drawn from once per plan and its stream
    # carries across restarts, so each replan is a *genuinely fresh* draw while
    # a fixed ``--seed`` still pins the whole reproducible sequence. A new
    # ``random.Random(args.seed)`` per call would reset the stream every time,
    # and a seeded restart would draw the very same stretches again. This RNG is
    # deliberately separate from the workout ``selection_rng`` above, which is
    # drawn once and never re-drawn, so a restart keeps the same workout but
    # gets new stretches.
    stretch_rng = random.Random(args.seed) if args.seed is not None else random.Random()

    def make_plan(history: StretchHistory | None = None) -> SessionPlan:
        if history is None:
            history = _stretch_history(settings, pool)
        return merge(resolved, pool, settings, stretch_rng, history)

    plan = make_plan(startup_history)

    pool_heading = pool.heading if pool else None
    # Tonight's stretch scale, for the session view only: a workout file's
    # tonight.stretch_scale; a workbook has none of its own.
    stretch_scale = (
        raw_sets(document)[1] if pool is not None and document is not None else 1.0
    )

    # Times for next time: where each line's + and − land, found again for
    # every plan a restart makes. Only a workout file has any.
    def targets_for(session_plan: SessionPlan) -> PlanTargets:
        if document is None:
            return PlanTargets.none(session_plan)
        return plan_targets(document, resolved, session_plan, pool_heading)

    save_next_times = (
        None
        if document is None
        else lambda pending: write_pending(source, pending, settings)
    )

    def tell_the_editor(pending: Pending, report: WriteReport, log: str | None) -> None:
        session_message.leave(session_message.message(source, pending, report, log))

    for line in first_lines + _source_lines(settings, source) + settings_notes:
        print(line)
    print()
    for note in startup_notes(
        resolved, pool_heading, calibration, in_editor=document is not None
    ):
        print(f"note: {note}")
    print(render(plan, pool_heading))
    print()

    if args.plan_only:
        print("This is the plan only — not speaking or recording this run.")
        return 0

    if args.speed != 1:
        print(f"note: preview at {args.speed:g}x speed — this session is not recorded")
    try:
        failure = _speak_and_record(
            plan,
            settings,
            make_plan,
            pool_heading=pool_heading,
            stretch_scale=stretch_scale,
            speed=args.speed,
            targets_for=targets_for,
            save_next_times=save_next_times,
            # Sessions that read a workbook have no editor to tell.
            tell_the_editor=None if document is None else tell_the_editor,
            history_note=log_note,
        )
    except (VoiceError, NoPage) as exc:  # nothing was spoken or recorded
        failure = str(exc)
    if failure is None:
        return 0
    cleanup.close()  # before the box, as above
    _report_startup_error(f"error: {failure}")
    return 1


def _stretch_history(
    settings: Settings, pool: StretchBlock | None, now=dt.datetime.now
) -> StretchHistory:
    """The stretch history as of now, read only. A pool with no frequency row
    plans the same with any history, so the log is not even opened for it."""
    if pool is None or all(s.frequency is None for s in pool.stretches):
        return EMPTY
    return read_stretch_history(settings.session_log_path, now())


@dataclass
class _LiveSession:
    """The mutable session context the browser view reads and a restart replaces.

    The view provider closes over this object rather than over a fixed plan and
    start instant, so when a restart swaps in a fresh draw and a reset start time
    the page's countdown and finish follow the new session naturally, with
    nothing special-cased in :func:`~.webview.compute_view`."""

    plan: SessionPlan
    started: dt.datetime
    display_started: dt.datetime
    stretch_pool_heading: str | None = None
    # Tonight's stretch scale, for the view only; the log keeps the set's
    # name.
    stretch_scale: float = 1.0
    # Where each line's time for next time lands, for the current plan, and
    # the times the clicks have set so far. A restart finds the targets of
    # its new plan again and keeps the clicks.
    targets: PlanTargets | None = None
    pending: Pending = field(default_factory=Pending)
    # Whether the view offers + and -, and the faint line under its plan.
    # ``version`` counts the plans, so a click on a line of a plan a restart
    # replaced is refused; ``lock`` keeps the plan, its targets, its version
    # and the clicks in step between the view's thread and the session's.
    next_time_on: bool = False
    next_time_note: str | None = None
    # Another log holds the history from before (data_files.log_note): said in
    # the view too, since a normal start has no console to read it in.
    history_note: str | None = None
    version: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Set, under the lock, when the session is over: a click that comes
    # after it is refused, so none can land while the times are written.
    closed: bool = False
    # Whether it came to its end, by itself or by a stop: false after Ctrl+C
    # or an error, and then no editor is opened.
    ended: bool = False
    # Whether that was by a stop, and whether every exercise finished since the
    # start, at least one, is in the log. Settled when it is closed: a click on
    # «cancel workout» after that is too late to cancel anything.
    stopped: bool = False
    saved: bool = False
    # Set when «Stop HomeGym» in the editor stopped the session: it opens no
    # editor again.
    quit: bool = False
    # Whether the session has an editor to go back to, and how it ended, once
    # that is settled (:func:`_open_the_editor`).
    has_editor: bool = False
    ending: Ending | None = None
    # Why the voice was lost, in plain words, when it was.
    voice_lost: str | None = None


STAND_IN = "The next name could not be spoken."
STOPPED_FOR_THE_VOICE = "The session was stopped, as if you had pressed cancel workout."


class _SteadyVoice:
    """The session's speaker, made to stand a word it cannot say.

    A name that fails is followed at once by :data:`STAND_IN`. When that is
    heard, the voice works and only the name was at fault: the session goes
    on, on time, since the runner's waits follow the clock and not the
    speech. When it fails too, the voice is gone, and the session is stopped
    as by its button, rather than left to run in silence. At the finish there
    is nothing left to stop: the session is whole, and only the fault is
    told."""

    def __init__(self, speaker, live: _LiveSession, control: Control) -> None:
        self._speaker = speaker
        self._live = live
        self._control = control

    def say(self, name: str) -> None:
        try:
            self._speaker.say(name)
            return
        except Exception as exc:  # noqa: BLE001 (any COM failure)
            why = voice_failed(exc)
        print(f"note: «{name}» was not spoken. {why}")
        try:
            self._speaker.say(STAND_IN)
            return
        except Exception:  # noqa: BLE001 (the first fault is the one told)
            pass
        if self._control.stopped:
            return
        if name == FINISH_ANNOUNCEMENT:
            self._live.voice_lost = why
        else:
            self._live.voice_lost = f"{why} {STOPPED_FOR_THE_VOICE}"
            self._control.stop()


class _PreviewLog:
    """Stands in for :class:`SessionLog` on a ``--speed`` preview run.

    The log records what was actually trained, and a session whose clock is
    scaled was not actually trained — so a preview writes nothing at all and the
    training history stays honest."""

    failure: str | None = None
    trouble: str | None = None

    def start(
        self, workout: str, started_at: dt.datetime, stretch_set: str | None = None
    ) -> None:
        return None

    def record_exercise(self, name: str, completed_at: dt.datetime) -> None:
        return None

    def record_stretch(self, name: str, row: str, completed_at: dt.datetime) -> None:
        return None

    def finish(self, ended_at: dt.datetime) -> None:
        return None


def _speak_and_record(
    plan: SessionPlan,
    settings: Settings,
    make_plan: Callable[[], SessionPlan],
    now=dt.datetime.now,
    pool_heading: str | None = None,
    stretch_scale: float = 1.0,
    speed: float = 1.0,
    targets_for: Callable[[SessionPlan], PlanTargets] | None = None,
    save_next_times: Callable[[Pending], WriteReport] | None = None,
    tell_the_editor: Callable[[Pending, WriteReport, str | None], None] | None = None,
    history_note: str | None = None,
) -> str | None:
    """Speak ``plan`` in real time, record each completed exercise, and honour a
    restart from the browser.

    The runner owns the schedule and the speech; the log records a completed
    exercise as the runner finishes it. A log that cannot write degrades
    quietly and is reported here after the session, never during it: in the
    message the editor shows, when the page is sent there, and else in what
    this returns, since the last lines printed are seldom seen.

    The whole run is wrapped in :func:`keep_awake` so the machine and display
    stay awake for its full length; normal power behavior is restored on
    completion or on error.

    A live browser session view is opened alongside the run. It is
    display-only for audio and best-effort: if its port cannot be bound the
    session still speaks, because speech is owned by this process and never by
    the browser. The view's skip buttons drive a shared :class:`Control` that the
    runner honours (skipping forward/back) and whose signed net-skipped total the
    view reads so its displayed finish time stays honest.

    **Restart.** The view's restart button drives the same control. When the
    runner reports a restart it returns without finishing that run's log row —
    so the abandoned session keeps its NULL ``ended_at`` and reads as unfinished,
    and the exercise that was mid-flight (never completed) is never recorded —
    then a fresh plan (``make_plan``), a reset start time and a zeroed
    net-skipped replace the live context and the session re-runs from the top.
    Only a run that reaches the end is finished in the log. A log that was
    there, or was made in this run, is not made again after a restart: when it
    has been moved away meanwhile the session goes on, records no more and says
    so at the end.

    **Preview.** A ``speed`` other than 1 wraps the clock in
    :class:`~.runner.ScaledClock` — silences pass that many times faster while
    speech keeps its natural pace — and swaps the session log for
    :class:`_PreviewLog`, so a sped-through session is heard but never recorded.

    **Times for next time.** The clicks of the session view collect in
    ``live.pending`` and are written once, when the session is over for any
    reason: it ended, it was stopped, Ctrl+C, or an error (``save_next_times``,
    in the ``finally``). Nothing of the running session changes. A preview
    writes none, and a hard kill loses them. What was done is then left for the
    editor to show (``tell_the_editor``), since this process's last lines are
    seldom seen.

    **Back to the editor.** A session that ended or was stopped, and whose
    page is open, sees to it that the editor answers and sends the page there
    (:func:`_open_the_editor`). That is after the log and the times are
    written, and the session ends whatever comes of it.

    **The voice.** One that cannot be opened raises :class:`VoiceError` before
    anything is recorded or shown. One that is lost on the way stops the
    session (:class:`_SteadyVoice`).

    Returns what went wrong and the user has not been shown, or None.
    """
    try:
        speaker = make_speaker(settings)
    except Exception as exc:  # noqa: BLE001 (any COM failure: no voice)
        raise VoiceError(voice_failed(exc)) from exc
    # Said here and not with the notes above: a plan or a preview of the plan
    # opens no voice, and only an open one knows what the PC has.
    if getattr(speaker, "missing_voice", None):
        print(f"note: {speaker.missing_voice}")
    clock = RealClock() if speed == 1 else ScaledClock(RealClock(), speed)
    control = Control()

    started = now()
    live = _LiveSession(
        plan=plan,
        started=started,
        display_started=started,
        stretch_pool_heading=pool_heading,
        stretch_scale=stretch_scale,
        targets=_targets(targets_for, plan),
        history_note=history_note,
    )
    if targets_for is not None:
        if save_next_times is None:
            live.next_time_note = NEXT_TIME_NEEDS_THE_FILE
        elif speed != 1:
            live.next_time_note = NEXT_TIME_NOT_IN_A_PREVIEW
        else:
            live.next_time_on = True
            live.next_time_note = NEXT_TIME_SAVED_AT_THE_END
    voice = _SteadyVoice(speaker, live, control)
    server = _start_session_view(live, settings, now, control, speed)
    # A sped-up preview is not training: any speed other than 1 swaps the real
    # log for a silent stand-in, so the history records only sessions that ran
    # in real time.
    log_was_there = False

    def look_for_the_log() -> None:
        # os.path.exists never raises: a log must never stop a session.
        nonlocal log_was_there
        log_was_there = log_was_there or os.path.exists(settings.session_log_path)

    def make_log() -> SessionLog | _PreviewLog:
        if speed != 1:
            return _PreviewLog()
        look_for_the_log()
        return SessionLog(settings.session_log_path, must_exist=log_was_there)

    # Assigned on the first loop pass and reassigned on every restart; the run
    # that finally reaches the end is the one finished below the loop.
    session_log = make_log()
    # A restart discards the previous run's ``session_log`` instance, so any
    # logging failure it recorded would be lost if only the final instance were
    # inspected. Retain each abandoned run's failure as it is replaced, so a
    # transient log failure before a restart is still reported, not just the
    # last run's.
    log_failures: list[str] = []
    ended_at = None  # set when the last run reaches its end
    exercises_done = 0

    def record_exercise(exercise) -> None:
        nonlocal exercises_done
        session_log.record_exercise(exercise.name, now())
        exercises_done += 1

    try:
        with keep_awake(default_power_request()):
            while True:
                session_log = make_log()
                session_log.start(
                    live.plan.workout_heading, live.started, live.stretch_pool_heading
                )
                look_for_the_log()  # the start above may have made it
                restarted = run_session(
                    live.plan,
                    voice,
                    clock,
                    on_exercise_complete=record_exercise,
                    control=control,
                    on_announce=lambda announcement: _handle_announcement(
                        announcement, live, control, now, speed
                    ),
                    on_stretch_complete=lambda stretch: session_log.record_stretch(
                        stretch.name, stretch.row or stretch.name, now()
                    ),
                )
                if not restarted:
                    ended_at = now()
                    break
                # Restarted: do NOT finish this run's log row, so it stays
                # NULL-ended and unfinished. Retain its logging failure (if
                # any) before it is replaced, then swap in a fresh draw and
                # re-run from the top.
                if session_log.failure is not None:
                    log_failures.append(session_log.failure)
                new_plan = make_plan()
                new_targets = _targets(targets_for, new_plan)
                with live.lock:
                    live.plan = new_plan
                    live.targets = new_targets
                    live.version += 1
                live.started = now()
                live.display_started = live.started
                control.reset_skipped()
                # Drop any skip/restart the view fired during the hand-off: it
                # belongs to the session just thrown away and must not leak into
                # the fresh run.
                control.reset_for_restart()
    finally:
        # No click is taken from here, so none comes in during the write; a
        # session that reached its end is finished in the log before the
        # times for next time are written, so a Ctrl+C or an error in the
        # write cannot leave it unfinished; and the write is reached
        # whatever happens before it. Only then the page is sent to the
        # editor, which shows the new times, and the view stops last.
        with live.lock:
            live.ended = ended_at is not None
            # As it is now: a click on stop during the write is too late.
            live.stopped = stopped = control.stopped
            live.saved = (
                speed == 1  # a preview is never recorded
                and exercises_done > 0
                and session_log.failure is None
                and not log_failures
            )
            live.closed = True
        told = sent = False

        def tell(pending: Pending, report: WriteReport) -> None:
            nonlocal told
            tell_the_editor(pending, report, session_log.trouble)
            told = True

        try:
            try:
                if ended_at is not None and not stopped:
                    session_log.finish(ended_at)
            finally:
                _save_next_times(
                    live.pending,
                    save_next_times,
                    speed,
                    None if tell_the_editor is None else tell,
                    tell_anyway=session_log.trouble is not None,
                )
            if ended_at is not None and server is not None:
                sent = _open_the_editor(live, server, settings)
        finally:
            if server is not None:
                server.stop()
    if session_log.failure is not None:
        log_failures.append(session_log.failure)
    for failure in log_failures:
        print(f"note: {failure}")
    # The page stays where it is when it has a lost voice to tell of.
    in_the_editor = told and sent and live.voice_lost is None and not live.quit
    untold = [live.voice_lost, None if in_the_editor else session_log.trouble]
    return "\n".join(text for text in untold if text) or None


NEXT_TIME_SAVED_AT_THE_END = (
    "+ and \u2212 change the time for next time, never this session's; "
    "they are saved when the session ends."
)
NEXT_TIME_NEEDS_THE_FILE = (
    "+ and \u2212 for next time need the workout file (WORKOUTS_PATH); "
    "this session reads the workbook."
)
NEXT_TIME_NOT_IN_A_PREVIEW = (
    "A preview saves no times for next time, so + and \u2212 are off."
)


def _next_time_view(live: _LiveSession) -> dict:
    """Each line's time for next time, for the view's ``/state``, with the
    summary of the plan they belong to, read under the same lock: the page
    shows buttons only when that is the summary it shows. ``closed`` says
    the session is over and takes no more clicks."""
    with live.lock:
        lines = session_line_targets(live.plan, live.targets)
        return {
            "version": live.version,
            "closed": live.closed,
            "summary": session_plan_summary(live.plan),
            "lines": [
                None if target is None else line_state(live.pending, target)
                for target in lines
            ],
        }


def _nudge(live: _LiveSession, line: int, delta: int, version: int) -> dict | None:
    """A click on line ``line`` of plan ``version``: move its time for next
    time by ``delta`` seconds, in memory only. None when the line takes no
    time for next time; :class:`StalePlan` when a restart replaced the plan;
    :class:`SessionOver` when the session is over."""
    with live.lock:
        if live.closed:
            raise SessionOver()
        if version != live.version:
            raise StalePlan()
        lines = session_line_targets(live.plan, live.targets)
        if not 0 <= line < len(lines) or lines[line] is None:
            return None
        target = lines[line]
        live.pending.nudge(target, dt.timedelta(seconds=delta))
        return line_state(live.pending, target)


def _targets(
    targets_for: Callable[[SessionPlan], PlanTargets] | None, plan: SessionPlan
) -> PlanTargets | None:
    """The targets of ``plan``'s lines for next time. Never raises: a fault
    in finding them turns + and - off for this plan, and the workout goes
    on; clicks made before it are still written at the end."""
    if targets_for is None:
        return None
    try:
        return targets_for(plan)
    except Exception as exc:  # noqa: BLE001 - reported, the session goes on
        print(f"note: + and - for next time are off for this plan: {exc}")
        return PlanTargets.none(plan)


def _ending(live: _LiveSession, control: Control) -> Ending | None:
    """How the session ended, for its page: None while it runs. A stop shows
    at once, also while the voice finishes its sentence. A voice that was
    lost is told with it."""
    ending = _how_it_ended(live, control)
    if ending is None or ending.quit or live.voice_lost is None:
        return ending
    return dataclasses.replace(ending, why=live.voice_lost)


def _how_it_ended(live: _LiveSession, control: Control) -> Ending | None:
    if live.quit:
        return Ending(stopped=True, quit=True)
    if live.ending is not None:
        return live.ending
    editor = EDITOR_OPENING if live.has_editor else EDITOR_NONE
    if not live.closed:
        # What is saved is told once the log is written to the end.
        return Ending(True, editor, cancelled=True) if control.stopped else None
    if not live.ended:
        return Ending(True)  # Ctrl+C, or an error
    return _over(live, editor)


def _over(
    live: _LiveSession, editor: str, url: str | None = None, failed: str | None = None
) -> Ending:
    """The ending of a session that came to its end or was cancelled."""
    return Ending(
        live.stopped,
        editor,
        url,
        failed=failed,
        cancelled=live.stopped,
        saved=live.saved,
    )


def _open_the_editor(
    live: _LiveSession, server: SessionServer, settings: Settings
) -> bool:
    """Send the open page to the editor, started first when none answers.
    Whether a page was sent: one in the background may not ask in time. With
    no page open nothing is started: no editor out of nowhere. Never raises,
    and never takes longer than its waits together."""
    if not server.page_is_open():
        live.ending = _over(live, EDITOR_NONE)
        return False
    if live.quit or not live.has_editor:
        live.ending = _over(live, EDITOR_NONE)
    else:
        url, failed = _editor_page(live, settings)
        live.ending = _over(
            live,
            EDITOR_FAILED if url is None else EDITOR_READY,
            url,
            failed,
        )
    told = server.wait_until_told(PAGE_WAIT)
    return told and live.ending.editor == EDITOR_READY


def _editor_page(
    live: _LiveSession, settings: Settings
) -> tuple[str | None, str | None]:
    """The address of an editor that answers, or None; and then what the page
    says of it, when it is another HomeGym's editor that is open. On a thread
    of its own, so nothing that hangs there can keep the session from ending."""
    found: list[str] = []
    others: list[str] = []

    def find() -> None:
        try:
            if editor_running(settings):
                found.append(editor_url(settings))
            elif not live.quit:
                # Read after the look, not before: «Stop HomeGym» tells the
                # session first and closes its editor then, so an editor that
                # is gone because of it is never started again.
                found.append(start_editor(settings, timeout=EDITOR_WAIT))
        except Exception as exc:  # noqa: BLE001 - said, and the session ends
            print(f"note: the editor was not opened: {exc}")
            if isinstance(exc, AnotherEditor):
                others.append(exc.brief)

    finder = threading.Thread(target=find, name="find-editor", daemon=True)
    finder.start()
    finder.join(EDITOR_WAIT + EDITOR_GRACE)
    if found:
        return found[0], None
    return None, others[0] if others else None


def _save_next_times(
    pending: Pending,
    save: Callable[[Pending], WriteReport] | None,
    speed: float,
    tell_the_editor: Callable[[Pending, WriteReport], None] | None = None,
    tell_anyway: bool = False,
) -> None:
    """Write the session's times for next time, once, and say what was
    done, here and to the editor; with ``tell_anyway`` the editor is told also
    when there was nothing to write. Never raises: it runs in a ``finally``,
    where an error of its own must not hide the one that ended the session."""
    report = WriteReport()
    if pending and save is not None:
        if speed != 1:
            print("note: preview — the times for next time are not saved")
            return
        try:
            report = save(pending)
        except Exception as exc:  # noqa: BLE001 - reported, never raised here
            print(f"note: times for next time were not saved: {exc}")
            report = WriteReport(failure=str(exc) or type(exc).__name__)
        else:
            for line in report.lines():
                print(f"note: {line}")
    elif not tell_anyway:
        return
    if tell_the_editor is None:
        return
    try:
        tell_the_editor(pending, report)
    except Exception as exc:  # noqa: BLE001 - reported, never raised here
        print(f"note: the editor will not show what was saved: {exc}")


def _print_progress(
    announcement, live: _LiveSession, control: Control, speed: float = 1.0
) -> None:
    """Print a compact live line as each exercise or stretch is announced:
    what is running now and how long it lasts, the next exercise, and the
    clock time the whole session finishes.

    Best-effort terminal output layered on the runner's pure announce seam — the
    runner owns the schedule and the speech, this only reports. The finish time
    is read from the *current* live plan and the control's signed net-skipped
    total — divided by the ``--speed`` factor on a preview run — so a skip, a
    restart, or a preview keeps the displayed finish honest, exactly like the
    browser view."""
    finish = live.started + (live.plan.total_duration - control.net_skipped) / speed
    next_item = announcement.next_exercise or "—"
    print(
        f"now: {announcement.label} ({format_duration(announcement.length)})"
        f"  |  next: {next_item}  |  finishes {finish:%H:%M}"
    )


def _handle_announcement(
    announcement, live: _LiveSession, control: Control, now, speed: float = 1.0
) -> None:
    """Keep the browser's current item aligned with the cue the runner reached.

    The view is still derived from clock time, but its clock origin is re-anchored
    at every spoken cue. That prevents setup delay, speech time, and skip jumps
    from making the browser show a different item than the voice is announcing.
    """
    announced_at = now()
    live.display_started = (
        announced_at
        - control.paused_elapsed(announced_at)
        - (announcement.segment_start - control.net_skipped) / speed
    )
    _print_progress(announcement, live, control, speed)


def _start_session_view(
    live: _LiveSession,
    settings: Settings,
    now,
    control: Control,
    speed: float = 1.0,
) -> SessionServer | None:
    """Spin up the loopback session view and open it in the browser.

    The view is computed fresh from the *current* live plan, the wall clock, and
    the control's signed net-skipped total on every request, so the page's
    countdown and finish time track the same schedule the runner does even after
    a skip — and follow a fresh session after a restart, because both the plan
    and the start instant live on the mutable ``live`` context the provider
    reads. A bind failure is reported and swallowed rather than raised: the
    browser is a convenience on top of a session that speaks for itself. Only
    a session with no window is refused then (:class:`NoPage`): with neither
    page nor window, nobody could stop it.

    The page's skip and restart buttons POST to the server, which forwards them
    to the shared control; the runner honours them. The stop button posts to
    the same control too, but exits instead of replacing the session. A
    session that reads a workbook also gets «configure workouts with Excel» and
    the read-only training history at ``/history``, since that user has no
    editor: with a workout file, the editor has both.
    """

    def view():
        viewed_at = now()
        return compute_view(
            live.plan,
            live.display_started,
            viewed_at,
            control.net_skipped,
            speed,
            control.paused_elapsed(viewed_at),
            control.paused,
            live.stretch_pool_heading,
            live.stretch_scale,
        )

    def quit_all() -> None:
        live.quit = True
        control.stop()

    source = workouts_source(settings)
    live.has_editor = source.suffix.lower() == ".json"
    server = SessionServer(
        view,
        port=settings.webview_port,
        history_provider=(
            None if live.has_editor else lambda: read_history(settings.session_log_path)
        ),
        # «configure workouts with Excel» only when the session reads the
        # workbook: with the workout file it would open a file this session
        # does not read, and a user without Excel has nothing to open it with.
        open_workbook=(
            None
            if live.has_editor
            # The one this session reads: WORKOUTS_PATH may name it too.
            else lambda: open_configured_workbook(
                dataclasses.replace(settings, workbook_path=source)
            )
        ),
        skip_forward=lambda: control.skip_forward(now()),
        skip_back=lambda: control.skip_back(now()),
        skip_exercise_forward=lambda: control.skip_exercise_forward(now()),
        pause=lambda: control.toggle_pause(now()),
        restart=control.restart,
        stop=control.stop,
        next_times=(lambda: _next_time_view(live)) if live.next_time_on else None,
        nudge=(
            (lambda line, delta, version: _nudge(live, line, delta, version))
            if live.next_time_on
            else None
        ),
        next_time_note=live.next_time_note,
        history_note=live.history_note,
        ending=lambda: _ending(live, control),
        quit_all=quit_all,
        editor_url=editor_url(settings) if live.has_editor else None,
    )
    try:
        url = server.start()
    except OSError as exc:
        if not _console_is_visible():
            raise NoPage(first_run.session_port_taken(settings.webview_port)) from exc
        print(f"note: session view unavailable ({exc}); the session still runs")
        return None
    open_in_browser(url)
    return server
