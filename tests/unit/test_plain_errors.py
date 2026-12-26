"""What the user reads when something is wrong: a sentence that says what to do,
never a traceback, and never nothing at all."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys

import pytest

import homegym.main as main_module
from homegym import (
    convert_schema4,
    edit,
    edit_workouts,
    first_run,
    import_xlsx,
    install,
    open_workbook,
    output,
    start,
    start_menu,
    store,
    tidy_workouts,
)
from homegym.content import MalformedWorkbookError
from homegym.merge import PlannedExercise, PlannedStretch, SessionPlan
from homegym.plan_report import render
from homegym.settings import PROJECT_ROOT, Settings, SettingsError, load_settings
from homegym.webview import session_plan_summary
from homegym.workbook import read_sheet_grids, read_workbook

MINUTE = dt.timedelta(minutes=1)
ENTRY_POINTS = (
    main_module,
    edit,
    edit_workouts,
    import_xlsx,
    convert_schema4,
    tidy_workouts,
    open_workbook,
    start_menu,
)


# --- Letters outside the code page --------------------------------------------


def _old_file():
    raw = io.BytesIO()
    return raw, io.TextIOWrapper(raw, encoding="cp1252")


def test_any_name_can_be_printed_to_a_file(monkeypatch):
    out, stdout = _old_file()
    err, stderr = _old_file()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)

    output.use_utf8()
    print("Łydki 💪 \ud800")
    print("Приседания", file=sys.stderr)
    stdout.flush()
    stderr.flush()

    assert out.getvalue().decode("utf-8").strip() == "Łydki 💪 \\ud800"
    assert err.getvalue().decode("utf-8").strip() == "Приседания"


@pytest.mark.parametrize("closed", [False, True])
def test_no_stream_or_a_closed_one_is_no_error(monkeypatch, closed):
    stream = None
    if closed:
        _, stream = _old_file()
        stream.close()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", stream)
    output.use_utf8()


@pytest.mark.parametrize("module", ENTRY_POINTS, ids=lambda m: m.__name__)
def test_every_entry_point_does_it_before_anything_else(module, monkeypatch):
    class First(Exception):
        pass

    def stop():
        raise First

    monkeypatch.setattr(module, "use_utf8", stop)
    with pytest.raises(First):
        module.main(["--no-such-option"])


@pytest.mark.parametrize("module", [install, start], ids=lambda m: m.__name__)
def test_the_installer_and_the_icon_do_it_first_too(module, monkeypatch):
    class First(Exception):
        pass

    def stop():
        raise First

    def too_early(*_args):
        raise AssertionError("something came before use_utf8()")

    # start.py loads it in main(), so it is looked up in output.py.
    monkeypatch.setattr(output if module is start else module, "use_utf8", stop)
    with pytest.raises(First):
        module.main(too_early)


def test_a_silent_plan_with_such_a_name_is_printed(tmp_path):
    # A process of its own, printing to a file with the code page of an older
    # PC, as «Start workout silent» does.
    doc = json.loads(first_run.EXAMPLE.read_text("utf-8"))
    doc["exercise_sets"][0]["name"] = "Łódź"
    doc["exercise_sets"][0]["rows"][0]["name"] = "Łydki 💪"
    doc["tonight"]["exercise_set"] = "Łódź"
    path = tmp_path / "Łódź.json"
    path.write_text(store.dumps(doc), encoding="utf-8")
    code = (
        "import sys; from pathlib import Path; from homegym import main as m; "
        "from homegym.settings import Settings; "
        "m._show_error_box = lambda message: None; "
        "m.load_settings = lambda: Settings(workouts_path=Path(sys.argv[1])); "
        "sys.exit(m.main(['--plan-only']))"
    )
    environment = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
    log = tmp_path / "out.log"
    with open(log, "wb") as out:
        done = subprocess.run(
            [sys.executable, "-c", code, str(path)],
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**environment, "PYTHONIOENCODING": "cp1252"},
            cwd=PROJECT_ROOT,
            timeout=60,
        )
    text = log.read_text("utf-8")
    assert done.returncode == 0, text
    assert "Łydki 💪" in text and "Łódź.json" in text


def test_the_box_comes_also_when_the_line_cannot_be_written(monkeypatch):
    class Broken:
        def write(self, text):
            raise UnicodeEncodeError("charmap", "Ł", 0, 1, "no such letter")

    boxes = []
    monkeypatch.setattr(sys, "stderr", Broken())
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    monkeypatch.setattr(main_module, "_show_error_box", boxes.append)

    main_module._report_startup_error("error: Łódź")

    assert boxes == ["error: Łódź"]


# --- The last exercise --------------------------------------------------------


def _last(interval, stretches=()):
    return PlannedExercise(
        "cycling", interval, MINUTE, tuple(stretches), dt.timedelta()
    )


def test_the_plan_shows_the_last_exercise_as_long_as_it_lasts():
    first = PlannedExercise("squats", 3 * MINUTE, MINUTE, (), 2 * MINUTE)
    plan = SessionPlan("Legs", (first, _last(10 * MINUTE)))

    lines = render(plan, None).splitlines()
    assert "Length:   4:00" in lines
    assert lines[-2].split()[1:] == ["3:00", "rest", "2:00"]
    assert lines[-1].split()[1:4] == ["1:00", "rest", "0:00"]
    assert lines[-1].endswith("(the last one: no rest after it)")
    page = session_plan_summary(plan).splitlines()
    assert [line.split() for line in page] == [["squats", "3:00"], ["cycling", "1:00"]]


def test_stretches_after_the_last_exercise_count():
    plan = SessionPlan(
        "Legs", (_last(10 * MINUTE, [PlannedStretch("hip", 2 * MINUTE, 1)]),)
    )
    assert session_plan_summary(plan).splitlines()[0].split() == ["cycling", "3:00"]
    # A rest follows it then, so the plan does not say there is none.
    text = render(plan, None)
    assert "rest   2:00" in text and "last one" not in text


def test_a_last_exercise_that_gets_all_its_time_has_no_remark():
    assert "last one" not in render(SessionPlan("Legs", (_last(MINUTE),)), None)


# --- A broken workout file ----------------------------------------------------


@pytest.mark.parametrize("data", [b"", b"{ oops", b'{"a": 1, "a": 2}', b"\xff\xfe{"])
def test_a_broken_file_names_its_folder_and_the_newest_backup(tmp_path, data):
    path = tmp_path / "workouts.json"
    path.write_bytes(data)
    for stamp in ("20261201-101500", "20261223-090000", "20251224-235959"):
        (tmp_path / f"workouts.backup-{stamp}.json").write_text("{}")
    (tmp_path / "workouts2.backup-20270101-000000.json").write_text("{}")

    with pytest.raises(MalformedWorkbookError) as raised:
        store.read_document(path)

    assert str(tmp_path) in str(raised.value)
    assert "a copy of workouts.backup-20261223-090000.json" in str(raised.value)
    assert "the name workouts.json" in str(raised.value)


def test_a_broken_file_says_what_each_way_out_costs(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text('{"schema": 4,,}')
    (tmp_path / "workouts.backup-20261223-180000.json").write_text("{}")
    with pytest.raises(MalformedWorkbookError) as raised:
        store.read_document(path)
    text = str(raised.value)
    mend = text.index("That line and column are often enough")
    assert text.index("line 1, column 14") < mend < text.index("rename the broken")
    assert "before the last save, so what that save changed is not in it" in text


def test_no_line_is_promised_where_the_message_has_none(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text('{"a": 1, "a": 2}')
    with pytest.raises(MalformedWorkbookError) as raised:
        store.read_document(path)
    assert "line and column" not in str(raised.value)


def test_the_newest_of_backups_from_the_same_second(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text("{")
    for end in ("175959-11", "180000", "180000-2", "180000-10", "180000-9"):
        (tmp_path / f"workouts.backup-20261223-{end}.json").write_text("{}")
    (tmp_path / "workouts.backup-mine.json").write_text("{}")
    assert "a copy of workouts.backup-20261223-180000-10.json" in store.way_back(path)


def test_a_new_users_broken_file_has_a_way_out():
    path = first_run.default_workouts()
    path.parent.mkdir(exist_ok=True)
    path.write_text("{")
    with pytest.raises(MalformedWorkbookError) as raised:
        store.read_document(path)
    text = str(raised.value)
    assert "such as workouts-broken.json: the next start then makes a new" in text

    # And that is what happens.
    path.rename(path.with_name("workouts-broken.json"))
    assert first_run.is_default(path)
    assert first_run.ensure_workout_file(Settings(workouts_path=path)) is not None
    store.read_document(path)


def test_a_broken_file_with_no_backup_promises_none(tmp_path):
    path = tmp_path / "workouts.json"
    path.write_text("{")
    with pytest.raises(
        MalformedWorkbookError, match=r"no backup of it in that folder\.$"
    ):
        store.read_document(path)


# --- A sentence, not a traceback ----------------------------------------------


@pytest.mark.parametrize("port", ["99999", "-1", "65536"])
def test_a_port_out_of_range(port, capsys):
    with pytest.raises(SystemExit) as raised:
        edit.main([f"--port={port}", "--no-browser"])
    assert raised.value.code == 2
    assert "--port must be a number from 0 to 65535" in capsys.readouterr().err


@pytest.mark.parametrize("speed", ["nan", "inf", "-inf", "1e-9", "1e300", "-1"])
def test_a_speed_that_cannot_be_used(speed, capsys):
    with pytest.raises(SystemExit) as raised:
        main_module.main([f"--speed={speed}"])
    assert raised.value.code == 2
    assert "--speed must be a number from 0.01 to 10000" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["README.md", "book.xlsx", "book.xls"])
def test_a_file_that_is_no_workbook(tmp_path, name, capsys):
    book = tmp_path / name
    book.write_text("# not a workbook", encoding="utf-8")
    for read in (read_workbook, read_sheet_grids):
        with pytest.raises(
            MalformedWorkbookError, match=r"as an Excel workbook.*\(\w+: .+\)$"
        ):
            read(book)

    out = tmp_path / "out.json"
    assert import_xlsx.main([str(book), str(out), "--per-week", "3"]) == 2
    assert f"error: {book} cannot be read as an Excel" in capsys.readouterr().err
    assert not out.exists()


def _settings_file(tmp_path, data):
    path = tmp_path / "settings-lines"
    path.write_bytes(data)
    return path


def test_settings_with_a_byte_order_mark_are_read(tmp_path):
    data = "# ø\nEDITOR_PORT=9001\n".encode("utf-8-sig")
    assert load_settings(_settings_file(tmp_path, data)).editor_port == 9001


@pytest.mark.parametrize("encoding", ["cp1252", "utf-16", "utf-16-le", "utf-16-be"])
def test_settings_in_another_encoding_say_what_to_do(tmp_path, encoding):
    path = _settings_file(tmp_path, "# ø\nEDITOR_PORT=9001\n".encode(encoding))
    with pytest.raises(SettingsError) as raised:
        load_settings(path)
    assert str(path) in str(raised.value)
    assert "pick UTF-8 under Encoding" in str(raised.value)


def test_a_silent_start_says_it_in_the_box(tmp_path, monkeypatch):
    path = _settings_file(tmp_path, "# ø\n".encode("cp1252"))
    boxes = []
    monkeypatch.setattr(main_module, "load_settings", lambda: load_settings(path))
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    monkeypatch.setattr(main_module, "_show_error_box", boxes.append)

    assert main_module.main([]) == 1

    (box,) = boxes
    assert "is not saved as UTF-8" in box
