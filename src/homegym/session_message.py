"""What a session's + and − changed, and a training that was not recorded,
left for the editor to say.

A session writes its times for next time when it is over, and by then its page
has stopped and its window may be hidden or closed. So it leaves one small
file, ``last_session.json`` in the project folder, and the editor shows it: at
once when it is open, or the next time it is. The file is a passing message,
not one of the user's own files: each session with something to say writes over it, and
the editor removes it when the user has read it.

The message names the workout file it is about, and the editor of any other
file does not show it. ``before`` and ``after`` are the versions of the workout
file around the session's write (the sha256 of its bytes, as the editor counts
versions; both null when nothing was written), so the page can tell a change by
the session from one by another program.
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from pathlib import Path

from . import first_run, store
from .next_time import Pending, Target, WriteReport
from .settings import PROJECT_ROOT

# Read at call time, never bound as a default argument, so the tests' guard can
# put it in a temporary folder.
MESSAGE_FILE = PROJECT_ROOT / "last_session.json"

# A reader that has the file open for a moment stops a replace on Windows.
_TRIES = 5
_PAUSE = 0.05


def message(
    source: Path, pending: Pending, report: WriteReport, log: str | None = None
) -> dict:
    """The message about ``report``, what writing ``pending`` into the workout
    file ``source`` did. ``changed`` are the times the file now holds; a
    failure names every time that was lost, so the user can put it in. ``log``
    says what the training log did not record, and what to do about it."""
    asked = pending.changes()
    times = dict(asked)

    def entry(target: Target, **more) -> dict:
        return {
            "name": target.name,
            "where": target.short_where,
            "from": int(target.used.total_seconds()),
            "to": int(times[target].total_seconds()),
            **more,
        }

    if report.failure is not None:
        changed, not_saved = [], [entry(t, reason=None) for t, _ in asked]
    else:
        done = {target for target, _ in report.written + report.already}
        changed = [entry(target) for target, _ in asked if target in done]
        not_saved = [entry(target, reason=why) for target, why in report.skipped]
    return {
        "id": uuid.uuid4().hex,
        "at": time.time(),
        "file": str(Path(source).resolve()),
        "changed": changed,
        "remarks": [
            {"name": target.name, "remark": remark} for target, remark in report.remarks
        ],
        "not_saved": not_saved,
        "failure": report.failure,
        "log": log,
        "before": report.before,
        "after": report.after,
    }


def leave(left: dict) -> None:
    """Put ``left`` where the editor finds it, in place of the one before.
    Raises :class:`OSError` when it cannot be written."""
    path = MESSAGE_FILE
    temporary = store.write_temporary(path, json.dumps(left, ensure_ascii=False))
    try:
        for tries_left in reversed(range(_TRIES)):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if not tries_left:
                    raise
                time.sleep(_PAUSE)
    finally:
        temporary.unlink(missing_ok=True)


def read(source: Path) -> dict | None:
    """The message about the workout file ``source``, or None: there is none,
    it is about another file, or it cannot be read as one. A message is never
    worth an error in the editor."""
    try:
        left = json.loads(MESSAGE_FILE.read_text(encoding="utf-8"))
        # Half a surrogate pair is text to Python, but cannot be sent.
        json.dumps(left, ensure_ascii=False).encode("utf-8")
        if _is_message(left) and first_run.same_file(Path(left["file"]), source):
            return left
    except (OSError, ValueError, OverflowError, RecursionError):
        pass
    return None


def remove(source: Path, identity: str) -> bool:
    """Remove the message about ``source`` the user has read; whether it was
    there. One a later session has left meanwhile stays."""
    left = read(source)
    if left is None or left["id"] != identity:
        return False
    try:
        MESSAGE_FILE.unlink(missing_ok=True)
    except OSError:
        return False  # held open by a reader: shown again at the next load
    return True


def _is_message(left) -> bool:
    def text(value) -> bool:
        return isinstance(value, str)

    def text_or_none(value) -> bool:
        return value is None or text(value)

    def number(value) -> bool:
        # NaN and Infinity, which Python reads, are not JSON for the page.
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )

    def entries(value, **fields) -> bool:
        return isinstance(value, list) and all(
            isinstance(item, dict)
            and all(ok(item.get(name)) for name, ok in fields.items())
            for item in value
        )

    line = {"name": text, "where": text, "from": number, "to": number}
    return (
        isinstance(left, dict)
        and text(left.get("id"))
        and number(left.get("at"))
        and text(left.get("file"))
        and entries(left.get("changed"), **line)
        and entries(left.get("not_saved"), **line, reason=text_or_none)
        and entries(left.get("remarks"), name=text, remark=text)
        and text_or_none(left.get("log"))  # not in a message from before it
        and all(
            key in left and text_or_none(left[key])
            for key in ("failure", "before", "after")
        )
    )
