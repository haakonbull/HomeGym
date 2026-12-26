"""Tidy a schema 4 workout file once, in place, as a fresh import would.

Usage::

    uv run python -m homegym.tidy_workouts [FILE]

``FILE`` is the workout file; when it is left out, ``WORKOUTS_PATH``, else
``user/workouts.json``. Two things the import does are done to a file that was
imported before it did them:

- a time on a row of an exercise set or a stretch set that only repeats its
  pool default (the same whole seconds, on a plain name) is left out, so the
  row inherits it and follows a later change to the default;
- a leading ``___`` and the spaces after it are taken off every name.

Everything else in the file stays as it is, the editor's edits included. A
cleaned name that clashes (it meets a pool name the row did not read before,
or another name in the same list) is handled as the import handles it
(:func:`~.import_xlsx.clean_names`): when every value the row runs with stays
the same it is cleaned and noted; when a value would change, it is listed
loudly and nothing is written, so it is decided by hand first.

Before it writes, the command copies the file byte for byte to
``FILE.before-tidy.bak``, and refuses when that backup exists already. The
new file is written atomically, checked against the bytes it read, and the
old one also gets the usual ``FILE.backup-<time>.json``. On any error nothing
is written, and a backup this run made is taken away again. When there is
nothing to tidy, it says so and writes nothing.
"""

from __future__ import annotations

import argparse
import dataclasses
import math
import os
import sys
from pathlib import Path

from . import store
from .first_run import check_places, workouts_file
from .content import MalformedWorkbookError
from .import_xlsx import (
    Blanked,
    Cleaned,
    NameClash,
    blank_all_default_times,
    blanked_report,
    clean_names,
    cleaned_report,
)
from .output import use_utf8
from .settings import Settings, SettingsError, load_settings

BACKUP_SUFFIX = ".before-tidy.bak"


class TidyError(Exception):
    """The file is not tidied; the message says why."""


@dataclasses.dataclass(frozen=True)
class Tidied:
    path: Path
    backup: Path | None  # None when there was nothing to tidy
    cleaned: list[Cleaned]
    blanked: list[Blanked]
    blanked_stretches: list[Blanked]

    @property
    def changed(self) -> bool:
        return bool(self.cleaned or self.blanked or self.blanked_stretches)


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + BACKUP_SUFFIX)


def tidy_document(document: dict, settings: Settings | None = None):
    """The tidied document, and what was cleaned and blanked: names first,
    then times, as the import does."""
    document, cleaned = clean_names(document, settings)
    document, blanked, blanked_stretches = blank_all_default_times(document)
    return document, cleaned, blanked, blanked_stretches


def tidy_file(path: Path, settings: Settings | None = None) -> Tidied:
    """Tidy the schema 4 file at ``path`` in place, after a byte-for-byte
    backup beside it. Raises :class:`TidyError` or
    :class:`MalformedWorkbookError`, and then nothing is written."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise TidyError(f"workout file not found: {path}") from exc
    except OSError as exc:
        raise TidyError(f"{path}: cannot be read — {exc.strerror or exc}") from exc
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TidyError(
            f"{path}: not UTF-8 text (byte {exc.start}) — not a workout file"
        ) from exc
    document = store.loads(text, path.name)
    schema = document.get("schema") if isinstance(document, dict) else None
    if type(schema) is not int or schema != store.SCHEMA:
        raise TidyError(
            f"{path}: only a schema {store.SCHEMA} file is tidied, and this one "
            f"has 'schema' {schema!r}"
        )
    _refuse_non_finite(document, path.name)
    store.raw_sets(document)  # the shape a session reads, before anything

    tidied, cleaned, blanked, blanked_stretches = tidy_document(document, settings)
    result = Tidied(path, None, cleaned, blanked, blanked_stretches)
    if not result.changed:
        return result
    if any(c.stops for c in cleaned):
        raise TidyError(str(NameClash(cleaned)))
    _refuse_non_finite(tidied, path.name)
    store.raw_sets(tidied)  # the new file must load as the old one did
    new_text = store.dumps(tidied)

    backup = backup_path(path)
    try:
        _write_new(backup, data)
    except FileExistsError as exc:
        raise TidyError(
            f"{backup} exists already — a file was tidied from here before. "
            f"Move it away and run the command again"
        ) from exc
    stamped_before = set(_stamped_backups(path))
    try:
        store.write_atomically(path, new_text, expected=data)
    except BaseException as exc:
        # A FileChanged comes before the replace; anything else may come
        # after it (Ctrl+C, say), so the backups go only when the file still
        # holds what was read.
        note, kept = _take_back(
            path, data, backup, stamped_before, isinstance(exc, store.FileChanged)
        )
        if isinstance(exc, store.FileChanged):
            raise TidyError(
                f"{path} changed while it was tidied; nothing is written — run "
                f"the command again" + _also(note)
            ) from exc
        if isinstance(exc, OSError) and kept:
            raise TidyError(
                f"the tidy of {path} stopped — {exc.strerror or exc}. " + note
            ) from exc
        if isinstance(exc, OSError):
            raise TidyError(
                f"{path} cannot be replaced — {exc.strerror or exc}; nothing is "
                f"written (is it open in another program, or read-only?)" + _also(note)
            ) from exc
        if note:
            print(f"note: {note}", file=sys.stderr)
        raise
    return dataclasses.replace(result, backup=backup)


def _refuse_non_finite(value, name: str, where: str = "") -> None:
    """A number that is not finite (1e999 reads as infinity) is no value a
    workout file may hold: refused before anything is written."""
    if isinstance(value, float) and not math.isfinite(value):
        raise TidyError(f"{name}: {where or 'a value'} is not a finite number")
    if isinstance(value, dict):
        for key, item in value.items():
            _refuse_non_finite(item, name, f"{where}.{key}" if where else key)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _refuse_non_finite(item, name, f"{where}[{i}]")


def _take_back(
    path: Path, data: bytes, backup: Path, stamped_before: set, not_replaced: bool
) -> tuple[str, bool]:
    """Remove the backups this run made, but only when the file is surely
    not replaced: ``not_replaced``, or the file still holds ``data``.
    Returns what to say ("" when it all went), and whether the backups were
    kept because the file may be replaced. Never raises: the first error is
    the one to report."""
    try:
        new = [p for p in _stamped_backups(path) if p not in stamped_before]
    except OSError:
        new = []
    if not not_replaced:
        try:
            still = path.read_bytes() == data
        except OSError:
            still = False
        if not still:
            kept = ", ".join(str(p) for p in [backup, *new])
            return (
                f"{path} may be tidied already, so the file as it was is kept "
                f"in {kept}",
                True,
            )
    notes = []
    for target in [backup, *new]:
        try:
            if target is backup or target.read_bytes() == data:
                target.unlink(missing_ok=True)
        except OSError as exc:
            notes.append(
                f"the backup {target} could not be removed "
                f"({exc.strerror or exc}); it holds the file as it was"
            )
    return "; ".join(notes), False


def _also(note: str) -> str:
    return f". Also: {note}" if note else ""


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


def _stamped_backups(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.stem}.backup-*{path.suffix}"))


def format_result(result: Tidied) -> str:
    if not result.changed:
        return f"Nothing to tidy in {result.path}: nothing is written."
    lines = [f"Kept the file as it was in {result.backup}", "Tidied:"]
    lines += [f"  - {line}" for line in blanked_report(result.blanked)]
    lines += [
        f"  - {line}" for line in blanked_report(result.blanked_stretches, "Stretches")
    ]
    lines += [f"  - {line}" for line in cleaned_report(result.cleaned)]
    lines.append(f"Wrote {result.path}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    parser = argparse.ArgumentParser(
        prog="python -m homegym.tidy_workouts",
        description="Tidy a schema 4 workout file once, in place, as a fresh "
        "import would: leave out times that only repeat the pool default, and "
        "take a leading ___ off names. The old file is kept as "
        f"FILE{BACKUP_SUFFIX}.",
    )
    parser.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=None,
        help="the workout file (default: WORKOUTS_PATH, else user/workouts.json)",
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        path = args.file if args.file is not None else workouts_file(settings)
        if path.suffix.lower() == ".json":  # tidy_file refuses any other
            check_places(settings, path)
        result = tidy_file(path, settings)
    except (TidyError, SettingsError, MalformedWorkbookError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc.filename or ''}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    print(format_result(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
