"""The workout editor's server: edit the workout file in a browser page.

    python -m homegym.edit [--path FILE] [--port N] [--no-browser]

A loopback-only ``ThreadingHTTPServer`` on ``127.0.0.1:EDITOR_PORT`` (8232),
apart from the session view, so the editor and a session can be up at the
same time. It edits one schema 4 workout file: ``--path``, else
``WORKOUTS_PATH``. It never writes a workbook. It asks the session view
whether a session is running, and can start a new one when none is. The only
thing it ever sends a session is that all of HomeGym stops (``/api/quit``).

The API the page uses:

- ``GET /`` — the page, with this run's token in
  ``<meta name="edit-token" content="...">``. Beside it, ``edit-file`` is the
  workout file this editor has and ``edit-folder`` the HomeGym folder it runs
  from, both as full paths: whoever finds an editor on the port can see
  whether it is theirs (:func:`.edit_workouts.editor_running`).
- ``GET /api/doc`` — ``{"version", "doc", "path",
  "sessions_per_week", "sessions_counted", "log_note", "settings",
  "settings_version",
  "settings_path", "settings_error", "settings_defaults",
  "settings_locked"}``; the
  version is the sha256 of the file's bytes.
  ``sessions_per_week`` is how often you train (``N``), read from the
  session log without writing to it; ``null`` when no log can be read,
  and then ``N`` is 1. ``sessions_counted`` is the sessions in the log's
  last 28 days that ``N`` is counted from: 0 when there were none (``N``
  is then 1), ``null`` with no log. ``log_note`` says that another log holds
  the history from before (:func:`.data_files.two_logs_note`), else ``null``.
  ``settings`` is what ``settings.json`` beside
  the workout file holds (:mod:`.settings_json`), as written; ``{}`` when
  there is no such file, and then ``settings_version`` is ``null``.
  ``settings_error`` says why that file cannot be read, and it is then
  never written. ``settings_defaults`` holds this machine's value of each
  of the five settings, and ``settings_locked`` the ones `.env` sets on
  this machine, which win over ``settings.json``; durations in seconds.
  422 or 404 with ``{"errors": [...]}``
  when the file cannot be read as a schema 4 workout file.
- ``PUT /api/settings`` — body ``{"version": "<sha256 or null>",
  "settings": {...}}``, same headers as ``PUT /api/doc`` below. Writes
  ``settings.json`` beside the workout file, under the same guard: 200
  ``{"version"}``; 409 ``{"error": "stale", "version"}`` when the file is
  not the one the page read (``null``: there is none); 409 ``{"error"}``
  when the file there cannot be read, which is never written over, or when
  the workout file is gone or the user's files lie in two places; 422
  ``{"errors": [...]}`` when a value is not valid. No settings and no
  file: nothing is written.
- ``GET /api/voices`` — ``{"voices": [names]}``: the voices installed on
  this PC, read once per run from Windows without a sound; ``{"voices":
  null}`` when they cannot be read, and the page then takes a typed name.
- ``POST /api/voice-check`` — body ``{"voice", "speech_rate"}``, each left out
  when it is blank on the page, header ``X-Edit-Token``, ``Content-Type:
  application/json``. Says one fixed sentence out loud on this PC with those
  two, as a session would (:mod:`.voice_check`), and answers when it is
  spoken: 200 ``{"voice", "installed", "spoke"}``, the voice asked for
  (``null``: the PC's own), whether it was found on this PC, and the name of
  the one that spoke: the PC's own when it was not found. 409 ``{"error"}``
  while the voice speaks already, or a session runs or is starting; 422
  ``{"error"}`` for a value that is not valid; 503 ``{"error"}`` when nothing
  could be spoken. It is the only sound the editor makes, and nothing is
  saved.
- ``GET /api/download`` — header ``X-Edit-Token``. The workout file's bytes
  as they stand on disk, as an attachment named like the file, so the page
  can hand you a copy (to give to a friend, say). Nothing is sent anywhere:
  the browser writes the copy on this machine. 404 when the file is gone.
- ``PUT /api/doc`` — body ``{"version", "doc"}``, header ``X-Edit-Token``,
  ``Content-Type: application/json``, at most 2 MB. 200 ``{"version"}``;
  409 ``{"error": "stale", "version"}`` when the file changed since it was
  loaded; 422 ``{"errors": [{"where", "message"}]}`` when the document is
  not valid, and then nothing is written.
- ``POST /api/stretch-unit`` — body ``{"version", "unit"}`` and an optional
  ``"per_week"`` (N, a number from 1), header ``X-Edit-Token``,
  ``Content-Type: application/json``. Switches the stretch numbers' unit,
  ``"week"`` or ``"session"``, converting every number with N, read only
  from the session log unless the body gives it (:mod:`.stretch_unit`).
  The file must be valid as it stands. 200 ``{"version", "doc",
  "stretch_unit", "report"}``, written as a save is, with a backup; 409
  ``{"error": "stale", "version"}`` as for a save; 422 ``{"errors"}`` when
  the file or a number cannot be converted, or ``{"error", "needs":
  "per_week"}`` when no log can be read for N; nothing is written then.
- ``GET /api/stats`` — what the Stats page shows, read from the session log
  without writing to it: :func:`.stats.read_stats`. 200 also when there is no
  log or it cannot be read; ``state`` then says so.
- ``GET /history`` — the training-history page (:mod:`.history_page`), read
  from the same log without writing to it; *Stats* links to it.
- ``GET /api/session`` — ``{"running": bool, "message": {...}}``: ``running``
  from the session view's ``/state``, and what a session's + and − changed in
  this file, or that its training was not recorded (:mod:`.session_message`), ``null`` when there is nothing to say.
- ``POST /api/message-read`` — body ``{"id"}``, the message's own, with the
  header ``X-Edit-Token`` and ``Content-Type: application/json``. The user has
  read the message, so it is removed. 200 ``{"removed": bool}``: false when it
  was gone, or a later session has left another.
- ``POST /api/quit`` — no body, header ``X-Edit-Token``. Stops HomeGym: tells
  the session to stop, if there is one, and ends this editor once the answer
  is sent. 200 ``{"stopped": true, "all": bool}``, where ``all`` is false for
  an editor that is not on ``EDITOR_PORT``, which stops only itself; 409 or
  502 ``{"error"}`` when the session cannot be told, and then nothing stops.
- ``POST /api/start`` — no body, header ``X-Edit-Token``. Starts
  ``python -m homegym`` on its own, as the «Start workout»
  launcher does, when that session reads this very file (``WORKOUTS_PATH``).
  200 ``{"started": true}``; 422 ``{"errors"}`` when the file as it stands is
  not valid; 409 ``{"error"}`` when a session runs or is starting (it
  holds the start lock, :mod:`.session_lock`), another program has the
  session view's port, a session started from here is still running, or a session would
  read another file. While the voice check speaks,
  the start waits for the sentence to end, at most :data:`VOICE_WAIT` seconds.
- ``GET /favicon.ico`` — 204, no body: there is no icon.

Every request must name this server in ``Host`` (against DNS rebinding), and
an ``Origin``, when sent, must be this server; a ``PUT`` and a ``POST`` must
send one, and the token. A save validates the whole document as a run would read it,
writes a temporary file, keeps the old file as a backup and replaces it in
one step (:func:`~.store.write_atomically`). Saving an unchanged document
writes nothing.
"""

import argparse
import dataclasses
import datetime as dt
import hashlib
import hmac
import importlib
import html
import http.client
import json
import math
import random
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from . import data_files, first_run, installed_voices
from . import settings_json
from . import store, stretch_unit
from .content import (
    NO_STRETCHES,
    MalformedWorkbookError,
    build_content,
    selected_stretch_block,
    selected_workout,
)
from .exclusive_server import ExclusiveServer, read_in_time
from .history_page import render_history_page
from .log import TrainingHistory, read_history
from .resolve import resolve_workout
from . import session_lock, session_message
from .session_lock import lock_path
from .output import use_utf8
from .settings import (
    FILE_SETTINGS,
    PROJECT_ROOT,
    Settings,
    SettingsError,
    load_settings,
    with_file_settings,
)
from .stats import read_stats
from .stretch_history import read_stretch_history, read_stretch_history_checked

# How long a start waits for the voice check to finish its sentence. A voice
# that never ends must not stop a workout: the session then starts anyway.
VOICE_WAIT = 10.0
VOICE_BUSY = "The voice is speaking already, or a workout is starting."
VOICE_IN_SESSION = "A session is running. Try the voice when it is done."

MAX_BODY = 2 * 1024 * 1024
TOKEN_HEADER = "X-Edit-Token"


def how_to_get_one() -> str:
    """How to get a workout file: from the example first, which needs no
    Excel; from a workbook only for whoever has one. No copy command: a copy
    by hand could land on a file that is there."""
    return (
        f"Start from the example: with no --path and no WORKOUTS_PATH the "
        f"editor makes {first_run.default_name()} from it the first time — or, "
        f"with an Excel workbook of your own: {first_run.import_command()}"
    )


# What «Start workout» runs: the session exactly as the launchers start it,
# with no arguments, so it reads WORKOUTS_PATH like any other session.
SESSION_COMMAND = [sys.executable, "-m", "homegym"]
SESSION_RUNNING = "A session is running"
# The process this editor started is there, but it neither holds the lock nor
# shows a page: it is on its way in, or waits for its message box.
SESSION_MESSAGE = (
    "The workout started from here is starting, or has ended with a message. "
    "If a HomeGym box is open, press OK in it and try again"
)
# No page answers, so nothing can be told to stop.
CANNOT_TELL = (
    "A workout is starting or ending. Try again in a moment. If it runs in a "
    "black window, without its page, press Ctrl+C there to stop it"
)
# Where a session started from the editor prints, as the silent launcher's do.
SESSION_OUTPUT = PROJECT_ROOT / "last_silent_workout.log"


def start_detached(command: list[str], output_path: Path | None = None):
    """Start ``command`` on its own, with no window, so it lives on when the
    editor stops; what it prints goes to ``output_path``, by default
    :data:`SESSION_OUTPUT`. With no console, the session shows a startup
    error in a message box."""
    output_path = SESSION_OUTPUT if output_path is None else output_path
    flags = {}
    if sys.platform == "win32":
        flags["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        flags["start_new_session"] = True
    with open(output_path, "wb") as output:
        return subprocess.Popen(
            command,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            **flags,
        )


# No proxy: a machine's proxy setting must not route a loopback ask.
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _session_state(port: int) -> dict | None:
    """What a session view on ``port`` says of itself; None when nothing
    answers there, or something that is not the session view."""
    try:
        with _LOCAL.open(f"http://127.0.0.1:{port}/state", timeout=0.5) as response:
            state = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return state if isinstance(state, dict) else None


def session_running(port: int) -> bool:
    """Whether a session view answers on ``port`` and says it has not
    finished. One that was told to stop says it has, at once. Only reads."""
    state = _session_state(port)
    return state is not None and state.get("finished") is False


def session_ending(port: int) -> bool:
    """Whether a session view answers on ``port`` and says it is stopping or
    over: it lets go of its port and its lock in a moment. Only reads."""
    state = _session_state(port)
    return state is not None and isinstance(state.get("ending"), dict)


_SESSION_TOKEN = re.compile(r'const (?:NEXT_TIME|CONTROL)_TOKEN = "([^"]+)";')


def quit_session(port: int) -> bool:
    """Tell the session on ``port`` that all of HomeGym stops: it saves as at
    any stop, and opens no editor. It is told as its own page would tell it,
    behind the same guard. True when it took it."""
    here = f"http://127.0.0.1:{port}"
    try:
        # «?quit»: only the token is read, so this counts as no open page.
        with _LOCAL.open(f"{here}/?quit", timeout=2) as response:
            token = _SESSION_TOKEN.search(response.read().decode("utf-8"))
        if token is None:
            return False
        ask = urllib.request.Request(
            f"{here}/quit",
            data=b"",
            method="POST",
            headers={"Origin": here, "X-Next-Time-Token": token[1]},
        )
        with _LOCAL.open(ask, timeout=2) as response:
            return response.status == 200
    except (OSError, ValueError, http.client.HTTPException):
        return False


# Where an error from the reader points, as store.py and content.py word it:
# a part of the file, then maybe a row, then maybe a field.
_NAME = r"(?:\d+|'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
_WHERE = re.compile(
    r"((?:the workout file|tonight|pools|exercise_sets|stretch_sets|settings"
    r"|(?:exercise|stretch) pool"
    rf"|(?:exercise|stretch) set {_NAME})"
    r"(?:, row \d+)?(?:, [a-z_]+)?): (.*)",
    re.S,
)


# --- The file to edit ----------------------------------------------------------


def first_workout_file(
    path: Path | None, settings: Settings
) -> tuple[Path, str | None]:
    """The workout file to edit: ``path`` (``--path``), else
    ``WORKOUTS_PATH``, else the default (:func:`.first_run.default_workouts`);
    and the line to show when this start made it from the example. The user's
    files in two places are refused before anything is made. As a session
    does, the editor makes only the default file, and only when nothing is
    there (:func:`.first_run.ensure_workout_file`); any other missing file
    is refused by :func:`workout_file`. With WORKBOOK_PATH alone, sessions
    read the workbook, so nothing is made: the refusal then names the import
    of that workbook, which a copy of the example would stand in the way of
    (the import never writes over a file)."""
    chosen = Path(path) if path is not None else first_run.workouts_file(settings)
    if chosen.suffix.lower() == ".json":  # workout_file refuses any other
        first_run.check_places(settings, chosen)
    if (
        chosen.suffix.lower() != ".json"
        or chosen.exists()
        or not first_run.is_default(chosen)
        or (settings.workouts_path is None and first_run.workbook_set(settings))
    ):
        return chosen, None
    try:
        made = first_run.ensure_workout_file(
            dataclasses.replace(settings, workouts_path=chosen)
        )
    except OSError as exc:
        raise SettingsError(
            f"could not make {chosen} from the example — {exc.strerror or exc}"
        ) from exc
    return chosen, made


def workout_file(path: Path | None, settings: Settings) -> Path:
    """The workout file the editor edits: ``path`` (``--path``), else
    ``WORKOUTS_PATH``, else the default workout file. Refused
    unless it is an existing ``.json`` file, so the editor never writes to a
    workbook."""
    chosen = Path(path) if path is not None else first_run.workouts_file(settings)
    if chosen.suffix.lower() != ".json":
        raise SettingsError(
            f"{chosen} is not a .json workout file — the editor edits the "
            f"workout file only and never writes to a workbook. {how_to_get_one()}"
        )
    if chosen.is_dir():
        raise SettingsError(f"{chosen} is a folder — name a .json workout file")
    if not chosen.exists():
        if settings.workouts_path is None and first_run.workbook_set(settings):
            # WORKBOOK_PATH alone: the workout file comes from that workbook.
            raise SettingsError(
                f"{chosen} does not exist. Your sessions read the workbook "
                f"{settings.workbook_path}; make the workout file from it with: "
                f"{first_run.import_command(settings.workbook_path)}"
            )
        raise SettingsError(f"{chosen} does not exist. {how_to_get_one()}")
    return chosen.resolve()


def version_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_UNREADABLE = object()


def _parsed(data: bytes):
    """The file's bytes parsed as the editor reads them, or a marker equal
    to nothing when they cannot be."""
    try:
        return store.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, MalformedWorkbookError):
        return _UNREADABLE


def _same_values(mine, theirs) -> bool:
    """Whether two parsed documents hold the same values: ``2.0`` is ``2``,
    but ``true`` is not ``1``, key order in an object does not count, and
    the order of a list does."""
    if isinstance(mine, bool) or isinstance(theirs, bool):
        return type(mine) is type(theirs) and mine == theirs
    if isinstance(mine, (int, float)) and isinstance(theirs, (int, float)):
        return mine == theirs
    if isinstance(mine, dict) and isinstance(theirs, dict):
        return mine.keys() == theirs.keys() and all(
            _same_values(mine[key], theirs[key]) for key in mine
        )
    if isinstance(mine, list) and isinstance(theirs, list):
        return len(mine) == len(theirs) and all(
            _same_values(a, b) for a, b in zip(mine, theirs)
        )
    if isinstance(mine, str) and isinstance(theirs, str):
        return mine == theirs
    return False


# --- Validation ----------------------------------------------------------------


def validate(document, settings: Settings) -> list[dict]:
    """Every problem a run would meet in ``document``, as
    ``{"where", "message"}``: its shape, each stretch set, each exercise set
    with the expressions in its names, and tonight's pick. Empty when the
    document is valid."""
    try:
        raw, scale = store.raw_sets(document)
        shared = build_content(dataclasses.replace(raw, stretch_pointer=NO_STRETCHES))
    except MalformedWorkbookError as exc:
        return [problem(exc)]

    errors: list[dict] = []

    def check(action) -> None:
        try:
            action()
        except MalformedWorkbookError as exc:
            found = problem(exc)
            if found not in errors:
                errors.append(found)

    for block in raw.stretch_blocks:
        check(
            lambda block=block: build_content(
                dataclasses.replace(raw, stretch_pointer=block.heading)
            )
        )
    for workout in shared.workouts:
        check(
            lambda workout=workout: resolve_workout(
                workout, shared.default_values, settings, rng=random.Random(0)
            )
        )

    def tonight() -> None:
        content = build_content(store.with_stretch_scale(raw, scale))
        selected_workout(content, random.Random(0))
        selected_stretch_block(content)

    check(tonight)
    return errors


def problem(exc: MalformedWorkbookError) -> dict:
    """A reader error as ``{"where", "message"}``; ``where`` is "" when the
    error names no place."""
    text = str(exc)
    match = _WHERE.fullmatch(text)
    if match is None:
        return {"where": "", "message": text}
    return {"where": match.group(1), "message": match.group(2)}


# --- The page -------------------------------------------------------------------


def render_page(token: str, file: Path) -> str:
    """The editor page, from ``editor_page`` when it is there, else a
    placeholder that says so. In its head it names ``file``, the workout file
    it edits, and this HomeGym folder."""
    tags = "".join(
        f'<meta name="{name}" content="{html.escape(str(path))}">\n'
        for name, path in (("edit-file", file), ("edit-folder", PROJECT_ROOT))
    )
    return _bare_page(token).replace("<title>", f"{tags}<title>", 1)


def _bare_page(token: str) -> str:
    try:
        module = importlib.import_module(f"{__package__}.editor_page")
    except ModuleNotFoundError as exc:
        if exc.name != f"{__package__}.editor_page":
            raise
        return _placeholder_page(token)
    return module.render_editor_page(token)


def _placeholder_page(token: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta name="edit-token" content="{html.escape(token)}">\n'
        "<title>Edit workouts</title>\n</head>\n<body>\n"
        "<h1>Edit workouts</h1>\n"
        "<p>The editor page is not installed yet. The workout file is served "
        'at <a href="/api/doc">/api/doc</a>.</p>\n</body>\n</html>\n'
    )


# --- The server -----------------------------------------------------------------


class _Refused(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(status)
        self.status = status
        self.body = body


def _make_handler(server: "EditServer") -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # A read on the connection that waits longer than this fails, so a
        # client that promises a body it never sends cannot hold a thread.
        timeout = server.request_timeout

        def parse_request(self) -> bool:
            # Any request counts as a page still open (--idle-exit).
            server.touch()
            return super().parse_request()

        def do_GET(self) -> None:  # noqa: N802 (http.server's required name)
            self._answer(self._get)

        def do_PUT(self) -> None:  # noqa: N802 (http.server's required name)
            self._answer(self._put)

        def do_POST(self) -> None:  # noqa: N802 (http.server's required name)
            self._answer(self._post)

        def send_error(self, code, message=None, explain=None) -> None:
            # http.server's own answer to a method with no handler, or to a
            # request line that made no sense: that one has no headers.
            self._body_read = getattr(self, "headers", None) is None or not (
                self.headers.get("Content-Length")
                or self.headers.get("Transfer-Encoding")
            )
            self._linger = False
            self._settle_body()
            super().send_error(code, message, explain)
            if self._linger:
                self._close_gently()

        def _answer(self, action) -> None:
            self._body_read = False
            self._linger = False
            try:
                self._check_host_and_origin()
                action(self.path.split("?", 1)[0])
            except _Refused as refused:
                self._settle_body()
                self._json(refused.status, refused.body)
            except Exception as exc:  # noqa: BLE001
                # One bad request must not end the editor.
                print(f"error: {self.command} {self.path}: {exc}", file=sys.stderr)
                self._settle_body()
                self._json(500, {"error": str(exc)})
            if self._linger:
                self._close_gently()

        # A refusal comes before the body is read. If the connection is then
        # closed with the body unread, or with the body still on its way,
        # Windows resets it, and the client can get the reset instead of the
        # answer. So the body is read and dropped first, and one too large
        # or of no known length gets a gentle close after the answer.

        def _settle_body(self) -> None:
            if self._body_read:
                return
            self._body_read = True
            length = self.headers.get("Content-Length")
            try:
                size = 0 if length is None else int(length)
            except ValueError:
                size = -1
            if self.headers.get("Transfer-Encoding") or not 0 <= size <= MAX_BODY:
                self.close_connection = True
                self._linger = True
                return
            try:
                read_in_time(self, size, server.request_timeout)
            except OSError:  # it did not arrive in time; nothing to answer it
                self.close_connection = True

        def _finish_sending(self) -> None:
            try:
                self.connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        def _close_gently(self) -> None:
            """Stop sending, then drop what the client still sends for a
            short while, so the answer reaches it before the connection
            closes."""
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.5)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if not self.connection.recv(65536):
                        break
            except OSError:
                pass

        def _check_host_and_origin(self) -> None:
            if self.headers.get("Host") not in server.hosts():
                raise _Refused(403, {"error": "forbidden"})
            origin = self.headers.get("Origin")
            if origin is not None and origin not in server.origins():
                raise _Refused(403, {"error": "forbidden"})

        def _get(self, path: str) -> None:
            if path in ("/", "/index.html"):
                page = render_page(server.token, server.path)
                body = page.encode("utf-8", "backslashreplace")
                self._send(200, "text/html; charset=utf-8", body)
            elif path == "/api/doc":
                self._json(200, server.load())
            elif path == "/api/voices":
                self._json(200, {"voices": server.voices()})
            elif path == "/api/download":
                # The token and not an Origin, which a browser leaves out of
                # its own page's GET: without the token, a link on another
                # site could make the browser download the file.
                self._check_token()
                self._send(
                    200,
                    "application/json; charset=utf-8",
                    server.file_bytes(),
                    {"Content-Disposition": _attachment(server.path.name)},
                )
            elif path == "/api/stats":
                self._json(200, server.stats())
            elif path == "/history":
                page = render_history_page(server.history(), in_editor=True)
                self._send(200, "text/html; charset=utf-8", page.encode("utf-8"))
            elif path == "/api/session":
                # The message last: one left while the session view was asked
                # is then in this answer.
                running = server.session_running()
                left = session_message.read(server.path)
                self._json(200, {"running": running, "message": left})
            elif path == "/favicon.ico":
                # Browsers ask for it on their own; there is no icon, and an
                # empty answer keeps a 404 out of the console.
                self._send(204, None, b"")
            else:
                raise _Refused(404, {"error": "not found"})

        def _check_origin_and_token(self) -> None:
            if self.headers.get("Origin") is None:
                raise _Refused(403, {"error": "forbidden"})
            self._check_token()

        def _check_token(self) -> None:
            if not hmac.compare_digest(
                self.headers.get(TOKEN_HEADER, "").encode("utf-8"),
                server.token.encode("utf-8"),
            ):
                raise _Refused(403, {"error": "forbidden"})

        def _post(self, path: str) -> None:
            if path == "/api/stretch-unit":
                self._check_origin_and_token()
                request = self._json_body(
                    ("version", "unit"), ("per_week",), '{"version", "unit"}'
                )
                if not isinstance(request["version"], str):
                    raise _Refused(400, {"error": "'version' must be text"})
                if "per_week" in request and request["per_week"] is None:
                    # null is not «read it from the log»: leave the key out.
                    raise _Refused(
                        400,
                        {
                            "error": "N, your sessions a week, must be a number "
                            f"from 1 to {stretch_unit.MAX_PER_WEEK}, got None"
                        },
                    )
                self._json(
                    200,
                    server.switch_unit(
                        request["version"], request["unit"], request.get("per_week")
                    ),
                )
                return
            if path == "/api/quit":
                self._check_origin_and_token()
                if self._body() != b"":
                    raise _Refused(400, {"error": "the stop takes no body"})
                stopped = server.quit()
                try:
                    # The page has its answer first; then nothing answers here.
                    self._json(200, stopped)
                    self._finish_sending()
                finally:
                    # Also when the page is gone: the session is told by now.
                    server.quit_asked.set()
                return
            if path == "/api/voice-check":
                self._check_origin_and_token()
                request = self._json_body(
                    (), ("voice", "speech_rate"), '{"voice", "speech_rate"}'
                )
                self._json(200, server.check_voice(request))
                return
            if path == "/api/message-read":
                self._check_origin_and_token()
                request = self._json_body(("id",), (), '{"id": "..."}')
                if not isinstance(request["id"], str):
                    raise _Refused(400, {"error": "'id' must be text"})
                removed = session_message.remove(server.path, request["id"])
                self._json(200, {"removed": removed})
                return
            if path != "/api/start":
                raise _Refused(404, {"error": "not found"})
            self._check_origin_and_token()
            # The start takes nothing from the request: no body at all.
            if self._body() != b"":
                raise _Refused(400, {"error": "the start takes no body"})
            self._json(200, server.start_session())

        def _put(self, path: str) -> None:
            if path not in ("/api/doc", "/api/settings"):
                raise _Refused(404, {"error": "not found"})
            self._check_origin_and_token()
            content_type = self.headers.get("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise _Refused(
                    415, {"error": "expected Content-Type: application/json"}
                )
            body = self._body()
            try:
                request = store.loads(body.decode("utf-8"), "the request")
            except (UnicodeDecodeError, MalformedWorkbookError) as exc:
                raise _Refused(400, {"error": str(exc)}) from exc
            if path == "/api/settings":
                if (
                    not isinstance(request, dict)
                    or set(request) != {"version", "settings"}
                    or not isinstance(request["version"], (str, type(None)))
                ):
                    raise _Refused(
                        400,
                        {
                            "error": 'expected {"version": "..." or null, '
                            '"settings": {...}}'
                        },
                    )
                self._json(
                    200, server.save_settings(request["version"], request["settings"])
                )
                return
            if (
                not isinstance(request, dict)
                or set(request) != {"version", "doc"}
                or not isinstance(request["version"], str)
            ):
                raise _Refused(
                    400, {"error": 'expected {"version": "...", "doc": {...}}'}
                )
            self._json(200, server.save(request["version"], request["doc"]))

        def _json_body(self, required, optional, shape: str) -> dict:
            """The request's JSON object, with exactly ``required`` and any of
            ``optional`` as keys."""
            content_type = self.headers.get("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise _Refused(
                    415, {"error": "expected Content-Type: application/json"}
                )
            body = self._body()
            try:
                request = store.loads(body.decode("utf-8"), "the request")
            except (UnicodeDecodeError, MalformedWorkbookError) as exc:
                raise _Refused(400, {"error": str(exc)}) from exc
            if (
                not isinstance(request, dict)
                or not set(required) <= set(request)
                or not set(request) <= set(required) | set(optional)
            ):
                raise _Refused(400, {"error": f"expected {shape}"})
            return request

        def _body(self) -> bytes:
            length = self.headers.get("Content-Length")
            if length is None or self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                raise _Refused(411, {"error": "a Content-Length is required"})
            try:
                size = int(length)
            except ValueError as exc:
                self.close_connection = True
                raise _Refused(400, {"error": "a bad Content-Length"}) from exc
            if size < 0 or size > MAX_BODY:
                self.close_connection = True
                raise _Refused(
                    413, {"error": f"the body is over {MAX_BODY // (1024 * 1024)} MB"}
                )
            self._body_read = True
            try:
                body = read_in_time(self, size, server.request_timeout)
            except TimeoutError as exc:
                self.close_connection = True
                raise _Refused(408, {"error": "the body did not arrive"}) from exc
            if len(body) != size:
                self.close_connection = True
                raise _Refused(400, {"error": "the body is shorter than promised"})
            return body

        def _json(self, status: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self._send(status, "application/json; charset=utf-8", data)

        def _send(
            self,
            status: int,
            content_type: str | None,
            body: bytes,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            # A 204 carries no body, so it names neither a type nor a length.
            if status != 204:
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            pass

    return Handler


class EditServer:
    """The editor's loopback server for one workout file. ``session_port``
    is where the session view would answer. It is only read from, but for
    :meth:`quit`. ``main_editor`` says whether this is the one editor that
    stops the session too: by default the one on ``EDITOR_PORT``."""

    def __init__(
        self,
        path: Path,
        settings: Settings,
        port: int | None = None,
        session_port: int | None = None,
        host: str = "127.0.0.1",
        request_timeout: float = 10.0,
        starter: Callable[[list[str]], object] | None = None,
        session_settings: Callable[[], Settings] | None = None,
        voice_names: Callable[[], list[str] | None] | None = None,
        main_editor: bool | None = None,
        end_wait: float = 6.0,
        voice_player: Callable[[Settings], tuple[str, bool]] | None = None,
        voice_wait: float = VOICE_WAIT,
    ) -> None:
        # Set once the page has asked for the end: main stops the server.
        self.quit_asked = threading.Event()
        self._main_editor = main_editor
        # Held for the moment a session is started, so a stop that comes at
        # the same time either sees that session or keeps it from starting.
        self._start_gate = threading.Lock()
        self._quitting = False
        # How long a start or a stop waits for a session on its way in or out.
        self._end_wait = end_wait
        self.path = Path(path)
        # The settings of this workout file: settings.json in its folder.
        self.settings_path = settings_json.beside(self.path)
        # How the installed voices are read: Windows itself, unless a test
        # says otherwise. Read at most once per run.
        self._voice_names = voice_names
        self._voices: list[str] | None = None
        self._voices_read = False
        self._voices_lock = threading.Lock()
        # How the voice check speaks: voice_check.play, unless a test says
        # otherwise. The lock is held while it speaks, and while a session is
        # being started, so the editor never has two voices at once. It is
        # always taken before _lock, never after.
        self._voice_player = voice_player
        self._voice_wait = voice_wait
        self._voice_lock = threading.Lock()
        self._starting = False  # a session is being started right now
        # With the session log of this workout file (data_files): N and the
        # unit switch read that one.
        self.settings = data_files.for_file(settings, self.path)
        # As they were read, before the log was bound: what check_places and
        # log_note look at.
        self._read_settings = settings
        self.request_timeout = request_timeout
        # How a session is started, and how the settings it will read are
        # found; tests put fakes here, so they never start a real session.
        self._starter = start_detached if starter is None else starter
        self._session_settings = (
            load_settings if session_settings is None else session_settings
        )
        self._started = None  # the last session this editor started
        # When a request last came: an open page asks /api/session every
        # 30 seconds, so a long quiet means no page is open (--idle-exit).
        self.last_request = time.monotonic()
        self.token = secrets.token_urlsafe(32)
        self._port = settings.editor_port if port is None else port
        self._session_port = (
            settings.webview_port if session_port is None else session_port
        )
        self._host = host
        self._lock = threading.Lock()
        self._httpd: ExclusiveServer | None = None
        self._thread: threading.Thread | None = None

    def touch(self) -> None:
        self.last_request = time.monotonic()

    def idle_for(self) -> float:
        """Seconds since the last request."""
        return time.monotonic() - self.last_request

    # --- What the API does -------------------------------------------------

    def load(self) -> dict:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError as exc:
            raise _Refused(
                404,
                {"errors": [{"where": "", "message": f"{self.path} is gone"}]},
            ) from exc
        try:
            document = store.loads_file(data.decode("utf-8-sig"), self.path)
            store.raw_sets(document)
        except UnicodeDecodeError as exc:
            raise _Refused(
                422,
                {
                    "errors": [
                        {
                            "where": "",
                            "message": f"{self.path}: not UTF-8 text. "
                            f"{store.way_back(self.path)}",
                        }
                    ]
                },
            ) from exc
        except MalformedWorkbookError as exc:
            raise _Refused(422, {"errors": [problem(exc)]}) from exc
        return {
            "version": version_of(data),
            "doc": document,
            "path": str(self.path),
            **self._sessions(),
            "log_note": data_files.two_logs_note(self._read_settings, self.path),
            **self._settings_state(),
            # What holds here when settings.json says nothing, and the
            # values `.env` sets on this machine, which win over it: so the
            # page shows the value a session really uses. Durations in
            # seconds.
            "settings_defaults": _settings_values(self.settings, FILE_SETTINGS),
            "settings_locked": _settings_values(
                self.settings,
                [
                    name
                    for name, key in FILE_SETTINGS.items()
                    if key in self.settings.env_keys
                ],
            ),
        }

    def _settings_state(self) -> dict:
        """What ``settings.json`` holds, for the page: as written, with the
        version a save of it must name. An error instead when the file
        cannot be read; it is then left alone."""
        path = self.settings_path
        state = {
            "settings": {},
            "settings_version": None,
            "settings_path": None if path is None else str(path),
            "settings_error": None,
        }
        if path is None:
            state["settings_error"] = (
                f"{self.path.name} has no settings file beside it: it would "
                f"have its own name"
            )
            return state
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return state
        except OSError as exc:
            state["settings_error"] = f"{path}: {exc.strerror or exc}"
            return state
        try:
            written = settings_json.parse(data, str(path))
            settings_json.check(written, str(path))
        except MalformedWorkbookError as exc:
            state["settings_error"] = str(exc)
            return state
        state["settings"] = written
        state["settings_version"] = version_of(data)
        return state

    def run_settings(self) -> Settings:
        """The settings a session on this file uses: this machine's, with
        ``settings.json`` applied. This machine's alone while that file
        cannot be read: no session starts then, and the page says why."""
        try:
            values = settings_json.read_values(self.settings_path)
        except (MalformedWorkbookError, OSError):
            return self.settings
        return with_file_settings(self.settings, values)[0]

    def save_settings(self, version: str | None, written) -> dict:
        """Write ``settings.json`` the way the workout file is written: only
        over the bytes the page read, atomically, with a backup."""
        path = self.settings_path
        with self._lock:
            if path is None:
                raise _Refused(409, {"error": self._settings_state()["settings_error"]})
            # The user's files may have been moved while this editor was open:
            # a settings file made here now would be left behind in the old
            # place, and every start would then be refused.
            try:
                first_run.check_places(self._read_settings, self.path)
            except SettingsError as exc:
                raise _Refused(409, {"error": str(exc)}) from exc
            if not self.path.exists():
                raise _Refused(
                    409,
                    {
                        "error": f"{self.path} is gone, so no settings are saved "
                        f"beside it. If you moved it, start the editor again"
                    },
                )
            try:
                current = path.read_bytes()
            except FileNotFoundError:
                current = None
            except OSError as exc:
                raise _Refused(
                    500, {"error": f"could not read {path} — {exc.strerror or exc}"}
                ) from exc
            on_disk = None
            if current is not None:
                try:
                    on_disk = settings_json.parse(current, str(path))
                    settings_json.check(on_disk, str(path))
                except MalformedWorkbookError as exc:
                    raise _Refused(
                        409,
                        {
                            "error": f"{exc}. The editor does not write over a "
                            f"settings file it cannot read: fix it by hand, or "
                            f"move it away"
                        },
                    ) from exc
            now = None if current is None else version_of(current)
            if version != now:
                raise _Refused(409, {"error": "stale", "version": now})
            try:
                settings_json.check(written, "settings")
            except MalformedWorkbookError as exc:
                raise _Refused(422, {"errors": [problem(exc)]}) from exc
            if current is None and not written:
                # No settings and no file: none is made.
                return {"version": None}
            if on_disk is not None and _same_values(written, on_disk):
                return {"version": now}
            text = settings_json.dumps(written)
            try:
                # With no file read, the write must make it: one that
                # appeared meanwhile is never replaced.
                store.write_atomically(
                    path, text, expected=current, absent=current is None
                )
            except store.FileChanged as exc:
                changed = None if exc.current is None else version_of(exc.current)
                raise _Refused(409, {"error": "stale", "version": changed}) from exc
            except OSError as exc:
                raise _Refused(
                    500,
                    {
                        "error": f"could not write {path} — "
                        f"{exc.strerror or exc}; the file there is unchanged"
                    },
                ) from exc
            return {"version": version_of(text.encode("utf-8"))}

    def voices(self) -> list[str] | None:
        """The names of the voices installed on this PC, read once and kept
        for the editor's run; None when they cannot be read."""
        with self._voices_lock:
            if not self._voices_read:
                read = self._voice_names or installed_voices.installed_voice_names
                try:
                    self._voices = read()
                except Exception:  # noqa: BLE001 (no list, never a failed page)
                    self._voices = None
                self._voices_read = True
            return self._voices

    def check_voice(self, written: dict) -> dict:
        """Say one sentence with the voice and the speed in ``written``, as a
        session with those settings would: a value the settings file of this
        PC sets wins here too. Returns when it is spoken. Refused while it
        speaks already and while a session runs or starts."""
        try:
            values = settings_json.check(written)
        except MalformedWorkbookError as exc:
            # Named as the page names them, not as the file does.
            said = str(exc).replace("settings, voice: ", "Voice: ")
            said = said.replace("settings, speech_rate: ", "Speech rate: ")
            raise _Refused(422, {"error": said}) from exc
        settings, _ = with_file_settings(self.settings, values)
        if not self._voice_lock.acquire(blocking=False):
            raise _Refused(409, {"error": VOICE_BUSY})
        try:
            # Also when that start has given up waiting for the voice.
            if self._starting:
                raise _Refused(409, {"error": VOICE_BUSY})
            if self.session_running() or not session_lock.is_free(
                lock_path(data_files.lock_log(self._read_settings))
            ):
                raise _Refused(409, {"error": VOICE_IN_SESSION})
            if self._started_is_there():
                raise _Refused(409, {"error": f"{SESSION_MESSAGE}."})
            # Only now, so an editor nobody asks to speak loads no speech.
            from . import voice_check

            try:
                spoke, installed = (self._voice_player or voice_check.play)(settings)
            except voice_check.VoiceCheckError as exc:
                raise _Refused(503, {"error": str(exc)}) from exc
        finally:
            self._voice_lock.release()
        return {"voice": settings.voice, "installed": installed, "spoke": spoke}

    def file_bytes(self) -> bytes:
        """The workout file as it stands on disk, for a download."""
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            raise _Refused(404, {"error": f"{self.path} is gone"}) from None
        except OSError as exc:
            raise _Refused(
                500,
                {"error": f"could not read {self.path} — {exc.strerror or exc}"},
            ) from exc

    def stats(self) -> dict:
        """What the Stats page shows, read from this workout file's own log."""
        return read_stats(self.settings.session_log_path, dt.datetime.now())

    def history(self) -> TrainingHistory:
        """Every session in this workout file's own log, for ``/history``."""
        return read_history(self.settings.session_log_path)

    def sessions_per_week(self) -> float | None:
        """How often you train (``N``), as a session plans with it: read from
        the session log, which is opened read-only. None when there is no log
        to read, or no session in it; a session then counts 1 a week."""
        return self._sessions()["sessions_per_week"]

    def _sessions(self) -> dict:
        """``sessions_per_week`` (:meth:`sessions_per_week`) and
        ``sessions_counted``, the sessions in the log's last 28 days that N
        is counted from: 0 when N is 1 for want of any, None with no log."""
        history = read_stretch_history(
            self.settings.session_log_path, dt.datetime.now()
        )
        if history.as_of is None:
            return {"sessions_per_week": None, "sessions_counted": None}
        return {
            "sessions_per_week": history.sessions_per_week,
            "sessions_counted": history.counted,
        }

    def save(self, version: str, document) -> dict:
        with self._lock:
            try:
                current = self.path.read_bytes()
            except FileNotFoundError:
                raise _Refused(409, {"error": "stale", "version": None}) from None
            if version != version_of(current):
                raise _Refused(409, {"error": "stale", "version": version_of(current)})
            errors = validate(document, self.run_settings())
            if errors:
                raise _Refused(422, {"errors": errors})
            text = store.dumps(document)
            data = text.encode("utf-8")
            if data == current or self._same_valid_file(document, current):
                # Unchanged, also when only the spelling of a number differs:
                # the page cannot tell 2.0 from 2, so a hand-written 2.0 must
                # not be rewritten, with a backup, by a save that changed
                # nothing.
                return {"version": version_of(current)}
            try:
                # The backup is the bytes checked above, and the write is
                # refused if the file no longer holds them.
                store.write_atomically(self.path, text, expected=current)
            except store.FileChanged as exc:
                now = None if exc.current is None else version_of(exc.current)
                raise _Refused(409, {"error": "stale", "version": now}) from exc
            except OSError as exc:
                raise _Refused(
                    500,
                    {
                        "error": f"could not write {self.path} — "
                        f"{exc.strerror or exc}; the file there is unchanged"
                    },
                ) from exc
            return {"version": version_of(data)}

    def switch_unit(self, version: str, unit, per_week) -> dict:
        """Switch the file's stretch unit and convert every number with N
        (:func:`.stretch_unit.switch_unit`), under the same checks as a save:
        the version, the whole document valid before and after, an atomic
        write checked against the bytes read, and a backup. N is never
        assumed: with no session in the log's last 28 days, or no log to
        read, the answer asks for it."""
        if per_week is not None:
            try:
                per_week = stretch_unit.check_per_week(per_week)
            except MalformedWorkbookError as exc:
                raise _Refused(400, {"error": str(exc)}) from exc
        with self._lock:
            try:
                current = self.path.read_bytes()
            except FileNotFoundError:
                raise _Refused(409, {"error": "stale", "version": None}) from None
            if version != version_of(current):
                raise _Refused(409, {"error": "stale", "version": version_of(current)})
            try:
                document = store.loads_file(current.decode("utf-8-sig"), self.path)
            except (UnicodeDecodeError, MalformedWorkbookError) as exc:
                raise _Refused(
                    422, {"errors": [{"where": "", "message": str(exc)}]}
                ) from exc
            errors = validate(document, self.settings)
            if errors:
                raise _Refused(422, {"errors": errors})
            try:
                # A bad unit, or the one the file has, before the log is read.
                stretch_unit.check_switch(document, unit)
            except MalformedWorkbookError as exc:
                raise _Refused(422, {"errors": [problem(exc)]}) from exc
            if per_week is None:
                per_week, source = self._per_week_for_a_switch()
            else:
                source = "as you gave it"
            try:
                converted, switched = stretch_unit.switch_unit(document, unit, per_week)
            except MalformedWorkbookError as exc:
                raise _Refused(422, {"errors": [problem(exc)]}) from exc
            errors = validate(converted, self.settings)
            if errors:
                raise _Refused(422, {"errors": errors})
            text = store.dumps(converted)
            try:
                store.write_atomically(self.path, text, expected=current)
            except store.FileChanged as exc:
                now = None if exc.current is None else version_of(exc.current)
                raise _Refused(409, {"error": "stale", "version": now}) from exc
            except OSError as exc:
                raise _Refused(
                    500,
                    {
                        "error": f"could not write {self.path} — "
                        f"{exc.strerror or exc}; the file there is unchanged"
                    },
                ) from exc
            return {
                "version": version_of(text.encode("utf-8")),
                "doc": converted,
                "stretch_unit": unit,
                "report": stretch_unit.report(unit, per_week, source, switched),
            }

    def _per_week_for_a_switch(self) -> tuple[float, str]:
        """N from the session log, read only, when it counted a session in
        the last 28 days. Else a 422 that asks for N: a switch converts every
        number for good, and an assumed 1 would make every chance too high
        one way and every frequency too low the other."""
        history, problem = read_stretch_history_checked(
            self.settings.session_log_path, dt.datetime.now()
        )
        if problem is None and history.counted > 0:
            return history.sessions_per_week, (
                "from the session log (sessions in the last 28 days, never " "below 1)"
            )
        if problem is None:
            problem = (
                "the session log holds no session yet"
                if history.as_of is None
                else "the session log shows no session in the last 28 days"
            )
        raise _Refused(
            422,
            {
                "error": f"{problem}, so how many times a week you train is "
                f"unknown — give it to switch the unit",
                "needs": "per_week",
            },
        )

    def _same_valid_file(self, document, current: bytes) -> bool:
        """Whether the file already holds ``document``'s values and is valid
        as it stands. A duration is the one place where 240.0 is not 240, so
        a file with ``"time": 240.0`` is invalid though its values equal a
        valid document; such a save must write the fixed file."""
        parsed = _parsed(current)
        return _same_values(document, parsed) and not validate(
            parsed, self.run_settings()
        )

    def start_session(self) -> dict:
        """Start a session on this file, as the «Start workout» launcher
        would: ``python -m homegym``, with nothing from the
        request. Refused while a session runs; a running session is not
        stopped or sent anything. One that is over but not yet gone is waited
        for: its page comes here a moment before it ends. A voice check that speaks is let finish
        first, so two voices never speak at once; one that does not end in
        ``voice_wait`` seconds is not waited for any longer."""
        self._starting = True
        quiet = self._voice_lock.acquire(timeout=self._voice_wait)
        try:
            return self._start_session()
        finally:
            self._starting = False
            if quiet:
                self._voice_lock.release()

    def _start_session(self) -> dict:
        with self._lock:
            try:
                settings = self._session_settings()
            except SettingsError as exc:
                raise _Refused(
                    409, {"error": f"The settings cannot be read: {exc}"}
                ) from exc
            source = first_run.source(settings)
            try:
                # First of all: with the files in two places, or moved while
                # this editor was open, the advice below would be wrong. The
                # session would refuse too, with no window to say it in.
                first_run.check_places(settings, source)
                first_run.check_places(settings, self.path)
            except SettingsError as exc:
                raise _Refused(409, {"error": str(exc)}) from exc
            if not first_run.same_file(source, self.path):
                if (
                    settings.workouts_path is None
                    and first_run.workbook_set(settings)
                    and first_run.is_default(self.path)
                ):
                    # With WORKBOOK_PATH alone a session reads the workbook:
                    # give the line that switches to this file, word for word.
                    how = (
                        f"add this line to {first_run.SETTINGS_FILE} in the "
                        f"project folder: {first_run.workouts_line()}"
                    )
                else:
                    how = "set WORKOUTS_PATH to this file"
                raise _Refused(
                    409,
                    {
                        "error": f"A session reads {source}, not "
                        f"{self.path}; {how} to start it from here"
                    },
                )
            try:
                # As a session reads them: settings.json beside the file.
                settings, _ = with_file_settings(
                    settings, settings_json.read_values(self.settings_path)
                )
            except (MalformedWorkbookError, OSError) as exc:
                raise _Refused(
                    409, {"error": f"The settings cannot be read: {exc}"}
                ) from exc
            try:
                current = self.path.read_bytes()
            except FileNotFoundError:
                raise _Refused(409, {"error": f"{self.path} is gone"}) from None
            parsed = _parsed(current)
            if parsed is _UNREADABLE:
                errors = [{"where": "", "message": f"{self.path.name} cannot be read"}]
            else:
                errors = validate(parsed, settings)
            if errors:
                raise _Refused(422, {"errors": errors})
            self._wait_while_on_its_way()
            if self.session_running():
                raise _Refused(409, {"error": SESSION_RUNNING})
            # One try at the session's start lock, let go again at once so
            # the session can take it; the session's own lock in main closes
            # the moment between this try and its start.
            if not session_lock.is_free(lock_path(data_files.lock_log(settings))):
                raise _Refused(409, {"error": session_lock.ALREADY})
            if self._started_is_there():
                raise _Refused(409, {"error": f"{SESSION_MESSAGE}."})
            if not self._session_port_free():
                # The session has no window, and without its page nobody
                # could stop it: main refuses it too.
                raise _Refused(
                    409, {"error": first_run.session_port_taken(self._session_port)}
                )
            try:
                with self._start_gate:
                    if self._quitting:
                        raise _Refused(409, {"error": "HomeGym is being stopped"})
                    self._started = self._starter(SESSION_COMMAND)
            except OSError as exc:
                raise _Refused(
                    500,
                    {"error": f"could not start a session — {exc.strerror or exc}"},
                ) from exc
            return {"started": True}

    def _started_is_there(self) -> bool:
        """Whether the process this editor started last still lives."""
        return self._started is not None and self._started.poll() is None

    def _lock_held(self) -> bool:
        """Whether a session holds the start lock, whoever started it."""
        try:
            log = data_files.lock_log(self._session_settings())
        except SettingsError:
            return False
        return not session_lock.is_free(lock_path(log))

    def _session_held(self) -> bool:
        """Whether a session is there, whoever started it: the process this
        editor started, or the start lock."""
        return self._started_is_there() or self._lock_held()

    def _wait_while_on_its_way(self) -> None:
        """Wait, for a short while, until a session runs or none is there."""
        deadline = time.monotonic() + self._end_wait
        while (
            not self.session_running()
            and (self._session_held() or not self._session_port_free())
            and time.monotonic() < deadline
        ):
            time.sleep(0.1)

    def quit(self) -> dict:
        """Stop HomeGym: tell the session to stop, if there is one, and let
        the caller end this editor. The session saves and ends by itself. When
        it cannot be told, nothing is stopped. An editor beside the main one
        stops only itself."""
        main_editor = self._main_editor
        if main_editor is None:
            main_editor = self.port == self._read_settings.editor_port
        if not main_editor:
            return {"stopped": True, "all": False}
        with self._start_gate:
            self._quitting = True  # from here, Start starts nothing
        try:
            self._tell_the_session()
        except Exception:
            self._quitting = False
            raise
        return {"stopped": True, "all": True}

    def _tell_the_session(self) -> None:
        """Tell the session to stop for good, and return when it knows or
        when none is there. One that is starting is waited for until it can
        be told, and so is one that is ending, since it would open an editor
        again. Refused when that takes too long."""
        deadline = time.monotonic() + self._end_wait
        answered = False
        while True:
            state = _session_state(self._session_port) or {}
            if "run_id" in state or state.get("finished") is False:
                if quit_session(self._session_port):
                    return
                ending = state.get("ending")
                if isinstance(ending, dict) and ending.get("settled"):
                    return  # it opens nothing any more, and ends by itself
                answered = True
            elif not self._session_held():
                return
            if time.monotonic() >= deadline:
                raise _Refused(
                    502 if answered else 409,
                    {
                        "error": (
                            "The workout could not be stopped. Use «cancel "
                            "workout» on its page first"
                            if answered
                            else CANNOT_TELL if self._lock_held() else SESSION_MESSAGE
                        )
                    },
                )
            time.sleep(0.1)

    def _session_port_free(self) -> bool:
        """Whether the session view's port can be had, checked the way the
        session view binds it: alone. A session that holds it, or anything
        else that does, means a new session would have no view."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", self._session_port))
        except OSError:
            return False
        finally:
            probe.close()
        return True

    def session_running(self) -> bool:
        return session_running(self._session_port)

    # --- Serving -------------------------------------------------------------

    def start(self) -> str:
        """Bind, serve on a background thread, and return the page's URL.
        Raises :class:`OSError` when the port cannot be bound."""
        self._httpd = ExclusiveServer((self._host, self._port), _make_handler(self))
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            # A short poll lets stop() return quickly.
            kwargs={"poll_interval": 0.05},
            name="workout-editor",
            daemon=True,
        )
        self._thread.start()
        return self.url

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self._port
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def origins(self) -> set[str]:
        return {f"http://{host}" for host in self.hosts()}

    def stop(self) -> None:
        """Stop serving. It does not wait for a request on its way: a voice
        check that still speaks ends with the process."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def _attachment(name: str) -> str:
    """A ``Content-Disposition`` value that names the download ``name``:
    a plain ASCII name for every browser, and the real name (RFC 5987) when
    it has other letters."""
    plain = re.sub(r"[^A-Za-z0-9._ -]", "_", name) or "workouts.json"
    value = f'attachment; filename="{plain}"'
    if plain != name:
        value += f"; filename*=UTF-8''{urllib.parse.quote(name, safe='')}"
    return value


def _settings_values(settings: Settings, names) -> dict:
    """The named settings as the page reads them: a duration in seconds."""
    values = {}
    for name in names:
        value = getattr(settings, name)
        values[name] = _seconds(value) if isinstance(value, dt.timedelta) else value
    return values


def _seconds(duration: dt.timedelta) -> int | float:
    """A duration in seconds, whole when it is whole."""
    seconds = duration.total_seconds()
    return int(seconds) if seconds.is_integer() else seconds


# --- Command line -----------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    parser = argparse.ArgumentParser(
        prog="python -m homegym.edit",
        description="Edit the workout file in a browser page on this machine.",
    )
    parser.add_argument(
        "--path",
        type=Path,
        default=None,
        help=(
            "the workout file to edit (default: WORKOUTS_PATH, else "
            "user/workouts.json, made from the example the first time)"
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="the port to serve on (default: EDITOR_PORT, 8232; 0 picks a free one)",
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="do not open the page in a browser"
    )
    parser.add_argument(
        "--idle-exit",
        type=float,
        default=None,
        metavar="MINUTES",
        help=(
            "stop when no page has asked for this many minutes (an editor "
            "started with no window has no Ctrl+C); default: run until Ctrl+C"
        ),
    )
    args = parser.parse_args(argv)
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("--port must be a number from 0 to 65535")
    if args.idle_exit is not None and not (
        math.isfinite(args.idle_exit) and args.idle_exit > 0
    ):
        parser.error("--idle-exit must be a number of minutes above 0")

    try:
        settings = load_settings()
        chosen, made = first_workout_file(args.path, settings)
        path = workout_file(chosen, settings)
        server = EditServer(path, settings, port=args.port)
    except (SettingsError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if server.port == settings.webview_port:
        print(
            f"error: port {server.port} is the session view's (WEBVIEW_PORT) — "
            f"pick another for the editor",
            file=sys.stderr,
        )
        return 2
    try:
        url = server.start()
    except OSError as exc:
        print(
            f"error: cannot serve the editor on port {server.port} — "
            f"{exc.strerror or exc}. Is the editor open already?",
            file=sys.stderr,
        )
        return 2
    if made:
        print(made)
    print(f"Editing {path}")
    print(f"The editor is at {url} — press Ctrl+C here to stop it.")
    if not args.no_browser:
        _open_browser(url)
    try:
        wait_until_idle(server, args.idle_exit, sleep=server.quit_asked.wait)
        if server.quit_asked.is_set():
            print("Stopped from the page.")
        else:
            print(
                f"No page has asked for {args.idle_exit:g} minutes: the editor stops."
            )
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


# A longer gap than this between two looks means the PC slept.
SLEPT = 30.0


def wait_until_idle(
    server: EditServer,
    minutes: float | None,
    sleep: Callable[[float], object] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Return when the page asked for the end, or when no page has asked for
    anything for ``minutes``; never for that when it is None.
    Time the PC slept does not count: an open page could not ask then, and it
    gets the whole wait again once the PC is awake."""
    looked = clock()
    while True:
        sleep(0.5)
        if server.quit_asked.is_set():
            return
        now = clock()
        if now - looked > SLEPT:
            server.touch()
        looked = now
        if minutes is not None and server.idle_for() > minutes * 60:
            return


def _open_browser(url: str) -> None:
    try:
        opened = webbrowser.open(url)
    except Exception as exc:  # noqa: BLE001 - the address is printed anyway
        print(f"note: could not open a browser: {exc}", file=sys.stderr)
        return
    if not opened:
        print("note: could not open a browser; open the address above", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
