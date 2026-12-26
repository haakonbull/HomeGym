"""A guard that keeps every test away from the user's own workout files.

The user's real workout file is ``user/workouts.json`` in the project, or
``workouts.json`` in the project root, where it lay before (and whatever
``WORKOUTS_PATH`` in the settings file names). A test must never read that
setting, nor write, replace or remove that file or what is kept beside it:
its backups, the session log and the settings with their backups.
:func:`guard_user_files` does two things for the length of a test:

- every ``load_settings`` in the package, called without a file of its own,
  reads a settings file that does not exist, so it gives the defaults and no
  ``WORKOUTS_PATH``;
- every way the standard library has to change a file (open for writing,
  ``io.FileIO``, ``os.open`` with a write flag, replace, rename, link,
  remove, truncate, ``utime``, ``chmod``, ``shutil`` copies and moves,
  ``sqlite3``) raises :class:`UserFileTouched` for a guarded path before
  the file system is touched.

When the settings file cannot be read, the guard fails closed: it refuses
any write outside the temp folder, whatever the name, since the file it
would name could be called anything.

A refusal never prints the path the settings file names: it says «the
user's workout file (from the settings file)». A refusal of the closed
guard prints no path at all.

The guard is built for a given set of files, so a test can show it on files
in ``tmp_path``: the same write goes through without it and is refused with it.
"""

from __future__ import annotations

import builtins
import dataclasses
import fnmatch
import functools
import importlib
import io
import os
import pkgutil
import shutil
import sqlite3
import tempfile
import urllib.parse
from pathlib import Path

import homegym
from homegym import data_files, first_run
from homegym import settings as settings_module
from homegym import store

WRITE_MODES = set("wax+")
_WRITE_FLAGS = (
    os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC | os.O_EXCL
)


class UserFileTouched(AssertionError):
    """A test tried to change one of the user's own files."""


@dataclasses.dataclass(frozen=True)
class UserFiles:
    """The files to guard. ``from_settings`` are never named in a refusal;
    ``fail_closed`` is set when the settings file could not be read."""

    files: tuple[Path, ...]
    from_settings: tuple[Path, ...] = ()
    fail_closed: bool = False


def guarded_patterns(workout_file: Path) -> list[str]:
    """The names beside ``workout_file`` that are the user's: the file, its
    backups (store's timestamped ones, the schema 3 and the tidy backups)
    and the temporary file a write starts with; the session log with its
    lock and SQLite's own files; and the settings with their backups. A
    workbook has no settings, and no log by its name."""
    name, stem, suffix = workout_file.name, workout_file.stem, workout_file.suffix
    patterns = [
        name,
        f"{stem}.backup-*{suffix}",
        f"{name}.schema3*.bak",
        f"{name}.before-tidy*.bak",
        f"{name}.*.tmp",
    ]
    settings = data_files.settings_file(workout_file)
    if settings is not None:
        patterns += [
            f"{data_files.log_file(workout_file).name}*",
            settings.name,
            f"{settings.stem}.backup-*{settings.suffix}",
            f"{settings.name}.*.tmp",
        ]
    return patterns


def user_workout_files() -> UserFiles:
    """The workout files a real run would use on this machine: the
    project's own, in ``user/`` and in the root, and the one the settings
    file names, if it names one. A settings file that cannot be read makes
    the guard fail closed."""
    own = (first_run.PROJECT_WORKOUTS, first_run.ROOT_WORKOUTS)
    try:
        named = settings_module.load_settings().workouts_path
    except Exception:
        return UserFiles(own, fail_closed=True)
    if named is None:
        return UserFiles(own)
    return UserFiles(own + (Path(named),), from_settings=(Path(named),))


def guard_user_files(monkeypatch, user_files, no_settings_file: Path) -> None:
    """Guard the files in ``user_files`` (a :class:`UserFiles`, or a list of
    paths) and their backups, and point every ``load_settings`` at
    ``no_settings_file`` (which must not exist)."""
    if not isinstance(user_files, UserFiles):
        user_files = UserFiles(tuple(Path(f) for f in user_files))
    guarded: dict[str, list[tuple[str, bool]]] = {}
    for file in user_files.files:
        secret = file in user_files.from_settings
        folder = os.path.normcase(str(Path(file).resolve().parent))
        guarded.setdefault(folder, []).extend(
            (pattern, secret) for pattern in guarded_patterns(Path(file))
        )
    temp = os.path.normcase(str(Path(tempfile.gettempdir()).resolve()))

    def why_guarded(path) -> str | None:
        """None for a path a test may change, else how to name it."""
        if isinstance(path, int):
            return None
        try:
            target = Path(os.fsdecode(path))
        except TypeError:
            return None
        name = target.name.lower()
        # The name first, which is cheap; the folder only for a name that
        # could be guarded.
        hits = [
            (folder, secret)
            for folder, patterns in guarded.items()
            for pattern, secret in patterns
            if fnmatch.fnmatch(name, pattern.lower())
        ]
        closed = user_files.fail_closed
        if not hits and not closed:
            return None
        parent = os.path.normcase(str(target.resolve().parent))
        for folder, secret in hits:
            if parent == folder:
                if secret:
                    return "the user's workout file (from the settings file)"
                return os.fsdecode(path)
        if closed and not _inside(target, temp):
            return (
                "a file outside the temp folder (the settings file could not "
                "be read, so the guard is closed and any such file could be "
                "the user's)"
            )
        return None

    def check(what: str, *paths) -> None:
        for path in paths:
            named = why_guarded(path)
            if named is not None:
                raise UserFileTouched(
                    f"a test tried to {what} {named}, one of the user's own "
                    f"workout files or a backup beside it: use tmp_path"
                )

    real_open = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if WRITE_MODES & set(mode):
            check("write", file)
        return real_open(file, mode, *args, **kwargs)

    real_file_io = io.FileIO

    class GuardedFileIO(real_file_io):
        def __init__(self, file, mode="r", *args, **kwargs):
            if WRITE_MODES & set(mode):
                check("write", file)
            super().__init__(file, mode, *args, **kwargs)

    real_os_open = os.open

    def guarded_os_open(path, flags, *args, **kwargs):
        if flags & _WRITE_FLAGS:
            check("write", path)
        return real_os_open(path, flags, *args, **kwargs)

    def paths(what, real, count):
        def guarded_call(*args, **kwargs):
            check(what, *args[:count])
            return real(*args, **kwargs)

        return guarded_call

    real_connect = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        check("open as a database", *(_uri_path(database) or [database]))
        return real_connect(database, *args, **kwargs)

    real_write = store.write_atomically
    guarded_write = paths("write", real_write, 1)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(io, "FileIO", GuardedFileIO)
    monkeypatch.setattr(os, "open", guarded_os_open)
    for name, count in (
        ("replace", 2),
        ("rename", 2),
        ("link", 2),
        ("symlink", 2),
        ("remove", 1),
        ("unlink", 1),
        ("truncate", 1),
        ("utime", 1),
        ("chmod", 1),
    ):
        monkeypatch.setattr(os, name, paths(name, getattr(os, name), count))
    for name in ("copyfile", "copy", "copy2"):
        monkeypatch.setattr(
            shutil, name, _target_only(name, getattr(shutil, name), check)
        )
    # A move changes its source too.
    monkeypatch.setattr(shutil, "move", paths("move", shutil.move, 2))
    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    monkeypatch.setattr(store, "write_atomically", guarded_write)

    real_load = settings_module.load_settings

    def guarded_load(env_file=None):
        return real_load(no_settings_file if env_file is None else env_file)

    for module in _package_modules():
        if getattr(module, "load_settings", None) is real_load:
            monkeypatch.setattr(module, "load_settings", guarded_load)
        if getattr(module, "write_atomically", None) is real_write:
            monkeypatch.setattr(module, "write_atomically", guarded_write)


def _inside(target: Path, temp: str) -> bool:
    """Whether ``target`` is the temp folder, in it, or the null device."""
    if os.path.normcase(str(target)) == os.path.normcase(os.devnull):
        return True
    full = os.path.normcase(str(target.resolve()))
    return full == temp or full.startswith(temp + os.sep)


def _uri_path(database) -> list[str]:
    """The file a sqlite ``file:`` URI names, percent-decoded, with the
    ``localhost`` and ``//host/share`` forms: [] for anything else."""
    if not isinstance(database, str) or not database[:5].lower() == "file:":
        return []
    parts = urllib.parse.urlsplit(database)
    path = urllib.parse.unquote(parts.path)
    if parts.netloc and parts.netloc.lower() != "localhost":
        return [f"//{urllib.parse.unquote(parts.netloc)}{path}"]
    if len(path) > 2 and path[0] == "/" and path[2] == ":":  # /C:/…
        path = path[1:]
    return [path]


def _target_only(name, real, check):
    """A copy: it changes its target, a file in the folder ``dst`` names."""

    def guarded_call(src, dst, *args, **kwargs):
        target = dst
        if os.path.isdir(dst):
            target = os.path.join(dst, os.path.basename(os.fsdecode(src)))
        check(name, target)
        return real(src, dst, *args, **kwargs)

    return guarded_call


@functools.cache
def _package_modules():
    modules = [homegym]
    for info in pkgutil.iter_modules(homegym.__path__):
        if info.name == "__main__":
            continue
        modules.append(importlib.import_module(f"{homegym.__name__}.{info.name}"))
    return tuple(modules)
