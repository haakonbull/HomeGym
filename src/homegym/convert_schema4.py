"""Convert a schema 3 workout file to schema 4, once, in place.

Usage::

    uv run python -m homegym.convert_schema4 [FILE] [--per-week N]

``FILE`` is the workout file; when it is left out, ``WORKOUTS_PATH``, else
``user/workouts.json``. Schema 3 wrote a probability on each stretch set row;
schema 4 writes a frequency, the times a week the stretch should come. Each
probability p becomes f = p x N, with N the sessions a week the session log
shows today (read only), or the number given with ``--per-week``: the import's
conversion, so on this day every stretch has the chance it had. A probability
of 1, or none, becomes no frequency (every session). Nothing else in the file
changes.

Before it writes, the command copies the file byte for byte to
``FILE.schema3.bak`` and refuses when that backup exists already, unless
``--overwrite-backup`` is given: then an earlier backup with other bytes is
kept under a name with the time, never truncated. It refuses a file that is not schema 3, and
a session log it cannot read when ``--per-week`` is not given, since a
guessed N would make every frequency too small or too large for good. The
new file is written atomically; the old one also gets the usual
``FILE.backup-<time>.json`` copy that every write keeps.

It prints N, where it came from, and what each probability became.
"""

from __future__ import annotations

import argparse
import dataclasses
import math
import os
import sys
from pathlib import Path

from . import data_files, store
from .first_run import workouts_file
from .content import MalformedWorkbookError
from .frequency import Converted, convert_stretch_sets
from .frequency import report as conversion_report
from .import_xlsx import log_per_week
from .output import use_utf8
from .settings import Settings, SettingsError, load_settings

FROM_SCHEMA = 3
BACKUP_SUFFIX = ".schema3.bak"


class ConvertError(Exception):
    """The file is not converted; the message says why."""


@dataclasses.dataclass(frozen=True)
class Converted4:
    path: Path
    backup: Path
    per_week: float
    per_week_source: str
    converted: list[Converted]
    warnings: list[str]  # what the editor and a session will report as before
    moved: Path | None = None  # an earlier, different backup, set aside


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + BACKUP_SUFFIX)


def convert_file(
    path: Path,
    settings: Settings,
    per_week: float | None = None,
    overwrite_backup: bool = False,
) -> Converted4:
    """Convert the schema 3 file at ``path`` to schema 4 in place, after a
    byte-for-byte backup next to it. Raises :class:`ConvertError`,
    :class:`SettingsError` (no N) or :class:`MalformedWorkbookError` (a file
    that does not read), and then writes nothing."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise ConvertError(f"workout file not found: {path}") from exc
    except OSError as exc:
        raise ConvertError(f"{path}: cannot be read — {exc.strerror or exc}") from exc
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConvertError(
            f"{path}: not UTF-8 text (byte {exc.start}) — not a workout file"
        ) from exc
    document = store.loads(text, path.name)
    schema = document.get("schema") if isinstance(document, dict) else None
    if type(schema) is not int or schema != FROM_SCHEMA:
        if type(schema) is int and schema == store.SCHEMA:
            raise ConvertError(
                f"{path} is schema {store.SCHEMA} already: nothing to do"
            )
        raise ConvertError(
            f"{path}: only a schema {FROM_SCHEMA} file is converted, and this "
            f"one has 'schema' {schema!r}"
        )

    backup = backup_path(path)
    if per_week is None:
        per_week, source = log_per_week(
            settings,
            run_again=f"put {backup.name} back as {path.name} and run "
            f"convert_schema4 again with --per-week N",
        )
    else:
        source = "as given with --per-week"

    converted_document = dict(document)
    converted_document["schema"] = store.SCHEMA
    stretch_sets = document.get("stretch_sets")
    converted: list[Converted] = []
    if isinstance(stretch_sets, list):
        # A row that is no object, has no name, holds both fields or gives a
        # frequency too large is refused here, by its place.
        converted_document["stretch_sets"], converted = convert_stretch_sets(
            stretch_sets, per_week
        )
    # The new file must load (the editor and a session read it this way);
    # what it reports beyond that, a schema 3 file reported too.
    store.raw_sets(converted_document)
    warnings = _warnings(converted_document, settings)
    new_text = store.dumps(converted_document)

    moved = None
    created = False
    if backup.exists():
        if not overwrite_backup:
            raise ConvertError(
                f"{backup} exists already — a file was converted from here "
                f"before. Move it away, or pass --overwrite-backup to replace it"
            )
        if backup.read_bytes() != data:
            moved = _set_aside(backup, path)  # never truncated: kept by a time
    if not backup.exists():
        try:
            _write_new(backup, data)
        except BaseException as exc:
            note = _restore(backup, moved, created=False)
            if isinstance(exc, FileExistsError):
                raise ConvertError(
                    f"{backup} appeared meanwhile; {path} is not converted"
                    + _also(note)
                ) from exc
            _stopped(exc, note)
            raise
        created = True
    try:
        store.write_atomically(path, new_text, expected=data)
    except BaseException as exc:
        # Nothing was replaced: take back what this run did to the backups,
        # so a rerun meets them as they were.
        note = _restore(backup, moved, created)
        if isinstance(exc, store.FileChanged):
            raise ConvertError(
                f"{path} changed while it was converted, so it is not "
                f"converted — run the command again" + _also(note)
            ) from exc
        if isinstance(exc, OSError):
            raise ConvertError(
                f"{path} cannot be replaced — {exc.strerror or exc}; it is not "
                f"converted (is it open in another program, or read-only?)"
                + _also(note)
            ) from exc
        _stopped(exc, note)
        raise
    return Converted4(path, backup, per_week, source, converted, warnings, moved)


def _write_new(target: Path, data: bytes) -> None:
    """``data`` in a new file, flushed; FileExistsError when it exists."""
    with open(target, "xb") as handle:
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            target.unlink(missing_ok=True)
            raise


def _set_aside(backup: Path, path: Path) -> Path:
    """Move an earlier backup to a name with the time, never over a file."""
    stamp = store._stamp()
    for n in range(1, 1000):
        suffix = "" if n == 1 else f"-{n}"
        target = backup.with_name(f"{path.name}.schema3-{stamp}{suffix}.bak")
        if not target.exists():
            os.rename(backup, target)
            return target
    raise ConvertError(f"no free name to keep the earlier {backup} under")


def _restore(backup: Path, moved: Path | None, created: bool) -> str:
    """Take back what this run did to the backups: remove the one it wrote
    and put an earlier one it set aside back. "" when that worked, else what
    is left where, so the error the run stops with can say it too. Never
    raises: the first error is the one to report."""
    notes = []
    if created:
        try:
            backup.unlink(missing_ok=True)
        except OSError as exc:
            notes.append(
                f"the new backup {backup} could not be removed "
                f"({exc.strerror or exc})"
            )
            return "; ".join(
                notes + ([f"the earlier backup is at {moved}"] if moved else [])
            )
    if moved is not None:
        if backup.exists():
            notes.append(
                f"the earlier backup is at {moved}, since {backup.name} exists"
            )
        else:
            try:
                os.rename(moved, backup)
            except OSError as exc:
                notes.append(
                    f"the earlier backup is at {moved}: it could not be renamed "
                    f"back to {backup.name} ({exc.strerror or exc})"
                )
    return "; ".join(notes)


def _also(note: str) -> str:
    return f". Also: {note}" if note else ""


def _stopped(exc: BaseException, note: str) -> None:
    """For a stop that is no error of ours (Ctrl+C, say): say what is left
    where before it goes on up."""
    if note:
        print(f"note: {note}", file=sys.stderr)


def _warnings(document, settings: Settings) -> list[str]:
    from .edit import validate  # the editor's full check, as it shows it

    return [
        f"{p['where']}: {p['message']}" if p["where"] else p["message"]
        for p in validate(document, settings)
    ]


def format_result(result: Converted4) -> str:
    lines = []
    if result.moved is not None:
        lines.append(f"Kept the earlier backup as {result.moved}")
    lines += [
        f"Kept the schema {FROM_SCHEMA} file as {result.backup}",
        f"Converted {result.path} to schema {store.SCHEMA}: probability became "
        f"frequency (times a week):",
    ]
    lines += [
        f"  - {line}"
        for line in conversion_report(
            result.per_week, result.per_week_source, result.converted
        )
    ]
    if result.warnings:
        lines.append("The file has problems it had before, which the editor shows too:")
        lines += [f"  - {warning}" for warning in result.warnings]
    lines.append(f"Wrote {result.path}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    parser = argparse.ArgumentParser(
        prog="python -m homegym.convert_schema4",
        description="Convert a schema 3 workout file to schema 4, once, in "
        "place: each stretch set row's probability p becomes the frequency "
        "p x N. The old file is kept as FILE.schema3.bak.",
    )
    parser.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=None,
        help="the workout file (default: WORKOUTS_PATH, else user/workouts.json)",
    )
    parser.add_argument(
        "--per-week",
        type=float,
        default=None,
        metavar="N",
        help="the sessions a week to convert with (default: what the session "
        "log shows today, read only)",
    )
    parser.add_argument(
        "--overwrite-backup",
        action="store_true",
        help=f"replace an existing FILE{BACKUP_SUFFIX}",
    )
    args = parser.parse_args(argv)
    if args.per_week is not None and not (
        math.isfinite(args.per_week) and args.per_week >= 1
    ):
        parser.error("--per-week must be a number from 1")
    try:
        settings = load_settings()
        path = args.file if args.file is not None else workouts_file(settings)
        # N from the log of the file it converts (data_files). The note
        # first: with no log there the conversion may stop on N.
        log_note = data_files.log_note(settings, path)
        settings = data_files.for_file(settings, path)
        if log_note is not None:
            print(f"note: {log_note}")
        result = convert_file(path, settings, args.per_week, args.overwrite_backup)
    except (ConvertError, SettingsError, MalformedWorkbookError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc.filename or ''}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    print(format_result(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
