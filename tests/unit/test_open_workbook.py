"""The ``Edit workouts`` launcher opens the *configured* workbook.

``open_configured_workbook`` resolves the path through settings — so a
``WORKBOOK_PATH`` override is honoured — and hands it to an opener seam the
tests replace, so nothing here launches Excel. It reports and returns a non-zero
code instead of raising when the workbook is missing, because a
double-click entry point has no terminal to show a traceback in.
"""

from __future__ import annotations

from dataclasses import replace

from homegym.open_workbook import open_configured_workbook
from homegym.settings import Settings


def test_opens_the_configured_workbook_path(tmp_path):
    workbook = tmp_path / "my_workouts.xlsx"
    workbook.write_bytes(b"")  # existence is all the opener checks
    settings = replace(Settings(), workbook_path=workbook)
    opened: list = []

    code = open_configured_workbook(settings, opener=opened.append)

    assert code == 0
    # Honours the configured path exactly, so a .env WORKBOOK_PATH override
    # reaches Excel rather than the shipped default.
    assert opened == [workbook]


def test_missing_workbook_reports_and_does_not_open(tmp_path, capsys):
    settings = replace(Settings(), workbook_path=tmp_path / "not_there.xlsx")
    opened: list = []

    code = open_configured_workbook(settings, opener=opened.append)

    assert code == 1
    assert opened == []  # nothing handed to the OS when the file is absent
    assert "not found" in capsys.readouterr().err


def test_opener_failure_reports_and_returns_nonzero(tmp_path, capsys):
    # The file exists but the OS refuses to open it (no app registered, a locked
    # file, a failed launch). The double-click 'Edit workouts' user has no
    # terminal to read a traceback in, so this is reported plainly and returns a
    # non-zero exit code rather than raising.
    workbook = tmp_path / "my_workouts.xlsx"
    workbook.write_bytes(b"")

    def failing_opener(_path):
        raise OSError("no application is associated with .xlsx")

    settings = replace(Settings(), workbook_path=workbook)

    code = open_configured_workbook(settings, opener=failing_opener)

    assert code == 1
    err = capsys.readouterr().err
    assert "could not open" in err
    assert "no application is associated" in err
