"""Session logs for tests, always in tmp_path."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from homegym import data_files, log


def empty_log(path: Path) -> Path:
    """A session log at ``path`` with its tables and no session in it."""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(log._SCHEMA)
        conn.commit()
    finally:
        conn.close()
    return path


def empty_log_beside(workout_file: Path) -> Path:
    """An empty session log where a run on ``workout_file`` keeps its log
    (:func:`.data_files.log_file`)."""
    return empty_log(data_files.log_file(workout_file))
