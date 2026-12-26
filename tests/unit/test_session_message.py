"""The message a session leaves about its times for next time: what it holds,
that the editor of that workout file gives it out until it is read, and that
nothing about it disturbs a session or the editor."""

from __future__ import annotations

import datetime as dt
import json

import pytest

import homegym.main as main_module
from homegym import edit, session_message, store
from homegym.main import main
from homegym.next_time import WriteReport
from homegym.settings import PROJECT_ROOT, Settings
from tests.unit.test_edit import as_json, closed_port, request  # noqa: F401
from tests.unit.test_main_next_time import (  # noqa: F401
    FastClock,
    _quiet,
    click,
    workouts,
)

S = dt.timedelta(seconds=1)


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(main_module, "RealClock", FastClock)


@pytest.fixture
def server(workouts, closed_port):  # noqa: F811
    running = edit.EditServer(workouts, Settings(), port=0, session_port=closed_port)
    running.start()
    yield running
    running.stop()


def left(path):
    return session_message.read(path)


def post(server, body, **headers):
    sent = {
        "Origin": f"http://127.0.0.1:{server.port}",
        "X-Edit-Token": server.token,
        "Content-Type": "application/json",
    }
    sent.update(headers)
    return request(server, "POST", "/api/message-read", body, sent)


def shown(server):
    status, raw, _ = request(server, "GET", "/api/session")
    assert status == 200
    return as_json(raw)["message"]


def test_no_test_uses_the_real_file():
    assert not session_message.MESSAGE_FILE.is_relative_to(PROJECT_ROOT)


# --- What a session leaves ---------------------------------------------------


def test_a_session_leaves_what_it_changed(workouts, monkeypatch, fast):  # noqa: F811
    click(monkeypatch, (0, 5), (1, -20))
    before = edit.version_of(workouts.read_bytes())

    assert main(["--seed", "1"]) == 0

    message = left(workouts)
    assert message["changed"] == [
        {
            "name": "prepare",
            "where": message["changed"][0]["where"],
            "from": 10,
            "to": 15,
        },
        {
            "name": "squat",
            "where": message["changed"][1]["where"],
            "from": 180,
            "to": 160,
        },
    ]
    assert message["not_saved"] == [] and message["failure"] is None
    assert message["before"] == before
    # The very version the editor counts for the file as it now is.
    assert message["after"] == edit.version_of(workouts.read_bytes()) != before


def test_a_time_left_alone_is_named_with_the_reason(
    workouts, monkeypatch, fast  # noqa: F811
):
    def view(live, settings, now, control, speed):
        live.pending.nudge(live.targets.exercises[0], 5 * S)
        live.pending.nudge(live.targets.exercises[1], 5 * S)
        doc = store.loads(workouts.read_text("utf-8"))
        doc["exercise_sets"][0]["rows"][0]["time"] = "0:30"
        workouts.write_text(store.dumps(doc), encoding="utf-8", newline="\n")
        return None

    monkeypatch.setattr(main_module, "_start_session_view", view)

    assert main(["--seed", "1"]) == 0

    message = left(workouts)
    assert [c["name"] for c in message["changed"]] == ["squat"]
    (kept,) = message["not_saved"]
    assert kept["name"] == "prepare"
    assert "its time there is now 0:30" in kept["reason"]


def test_a_failed_write_names_every_lost_time(
    workouts, monkeypatch, fast  # noqa: F811
):
    def failing(path, pending, settings):
        raise OSError("disk full")

    monkeypatch.setattr(main_module, "write_pending", failing)
    click(monkeypatch, (0, 5), (1, 5))

    assert main(["--seed", "1"]) == 0

    message = left(workouts)
    assert message["failure"] == "disk full"
    assert message["changed"] == []
    assert [(c["name"], c["to"]) for c in message["not_saved"]] == [
        ("prepare", 15),
        ("squat", 185),
    ]
    assert message["before"] is None and message["after"] is None


def test_the_workout_file_is_written_before_the_message(
    workouts, monkeypatch, fast  # noqa: F811
):
    click(monkeypatch, (0, 5))
    seen = []
    real = session_message.leave

    def leave(message):
        seen.append(edit.version_of(workouts.read_bytes()) == message["after"])
        real(message)

    monkeypatch.setattr(session_message, "leave", leave)

    assert main(["--seed", "1"]) == 0

    assert seen == [True]


@pytest.mark.parametrize("clicks, args", [((), []), (((0, 5),), ["--speed", "4"])])
def test_no_changes_or_a_preview_leave_no_message(
    workouts, monkeypatch, fast, clicks, args  # noqa: F811
):
    click(monkeypatch, *clicks)

    assert main(["--seed", "1", *args]) == 0

    assert not session_message.MESSAGE_FILE.exists()


def test_a_message_that_cannot_be_left_is_only_a_note(
    workouts, monkeypatch, fast, capsys, tmp_path  # noqa: F811
):
    monkeypatch.setattr(session_message, "MESSAGE_FILE", tmp_path / "no" / "m.json")
    click(monkeypatch, (0, 5))

    assert main(["--seed", "1"]) == 0

    out = capsys.readouterr().out
    assert "note: the editor will not show what was saved: " in out
    assert "gets 0:15" in out  # the times are saved all the same


def test_a_newer_message_takes_the_place_of_one_not_read(
    workouts, monkeypatch, fast  # noqa: F811
):
    click(monkeypatch, (0, 5))
    assert main(["--seed", "1"]) == 0
    first = left(workouts)
    assert main(["--seed", "1"]) == 0
    second = left(workouts)

    assert first["id"] != second["id"]
    assert (second["changed"][0]["from"], second["changed"][0]["to"]) == (15, 20)
    # No temporary file and no backup of it stays behind.
    folder = session_message.MESSAGE_FILE.parent
    assert list(folder.iterdir()) == [session_message.MESSAGE_FILE]


# --- What the editor does with it ---------------------------------------------


@pytest.fixture
def message(workouts, monkeypatch, fast):  # noqa: F811
    click(monkeypatch, (0, 5))
    assert main(["--seed", "1"]) == 0
    return left(workouts)


def test_the_editor_gives_it_out_until_it_is_read(server, message):
    assert shown(server) == shown(server) == message

    status, raw, _ = post(server, {"id": message["id"]})

    assert (status, as_json(raw)) == (200, {"removed": True})
    assert shown(server) is None
    assert not session_message.MESSAGE_FILE.exists()
    assert as_json(post(server, {"id": message["id"]})[1]) == {"removed": False}


def test_reading_one_never_removes_a_later_one(server, message):
    later = {**message, "id": "later"}
    session_message.leave(later)

    assert as_json(post(server, {"id": message["id"]})[1]) == {"removed": False}
    assert shown(server) == later


def test_the_editor_of_another_file_does_not_show_or_remove_it(message, tmp_path):
    other = tmp_path / "other.json"

    assert session_message.read(other) is None
    assert session_message.remove(other, message["id"]) is False
    assert session_message.MESSAGE_FILE.exists()


@pytest.mark.parametrize(
    "headers", [{"X-Edit-Token": "wrong"}, {"Origin": "http://example.com"}]
)
def test_only_the_editors_own_page_removes_it(server, message, headers):
    assert post(server, {"id": message["id"]}, **headers)[0] == 403
    assert shown(server) == message


@pytest.mark.parametrize("body", [{}, {"id": 3}, {"id": "a", "more": 1}, []])
def test_a_request_that_is_not_one_is_refused(server, message, body):
    assert post(server, body)[0] == 400
    assert shown(server) == message


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        "{}",
        "[" * 100_000,
        '{"id": "a", "at": 1, "file": "x", "changed": [1]}',
    ],
    ids=["empty", "cut", "a list", "no fields", "deep", "a wrong change"],
)
def test_a_broken_file_is_no_message(server, text):
    session_message.MESSAGE_FILE.write_text(text, encoding="utf-8")
    assert shown(server) is None


def test_bytes_that_are_not_text_are_no_message(server):
    session_message.MESSAGE_FILE.write_bytes(b"\xff\xfe\x00")
    assert shown(server) is None


def test_a_message_without_a_part_the_page_reads_is_none(server, message):
    for key in ("changed", "not_saved", "remarks", "at", "id", "file"):
        broken = {k: v for k, v in message.items() if k != key}
        session_message.MESSAGE_FILE.write_text(json.dumps(broken), encoding="utf-8")
        assert shown(server) is None, key


@pytest.mark.parametrize("key", ["failure", "before", "after"])
def test_what_may_be_null_must_still_be_there(server, message, key):
    broken = {k: v for k, v in message.items() if k != key}
    session_message.MESSAGE_FILE.write_text(json.dumps(broken), encoding="utf-8")
    assert shown(server) is None


def test_the_log_is_a_text_or_not_there(server, message):
    old = {k: v for k, v in message.items() if k != "log"}  # from before it
    for left, is_one in ((old, True), ({**message, "log": 3}, False)):
        session_message.MESSAGE_FILE.write_text(json.dumps(left), encoding="utf-8")
        assert (shown(server) is not None) is is_one


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999", "9" * 400])
@pytest.mark.parametrize("key", ["at", "to"])
def test_a_number_the_page_cannot_read_is_no_message(server, message, number, key):
    broken = json.loads(json.dumps(message))
    (broken if key == "at" else broken["changed"][0])[key] = "HERE"
    text = json.dumps(broken).replace('"HERE"', number)
    session_message.MESSAGE_FILE.write_text(text, encoding="utf-8")
    assert shown(server) is None


def test_a_name_that_cannot_be_sent_is_no_message(server, message):
    message["changed"][0]["name"] = "\ud800"
    session_message.MESSAGE_FILE.write_text(json.dumps(message), encoding="utf-8")
    assert shown(server) is None


def test_a_file_held_open_for_a_moment_is_tried_again(message, monkeypatch):
    real, tries = session_message.os.replace, []

    def replace(a, b):
        tries.append(b)
        if len(tries) < 3:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(session_message.os, "replace", replace)
    monkeypatch.setattr(session_message, "_PAUSE", 0)

    session_message.leave({**message, "id": "new"})

    assert len(tries) == 3
    assert json.loads(session_message.MESSAGE_FILE.read_text("utf-8"))["id"] == "new"


def test_a_report_of_nothing_makes_an_empty_message(workouts):  # noqa: F811
    from homegym.next_time import Pending

    made = session_message.message(workouts, Pending(), WriteReport())
    assert made["changed"] == made["not_saved"] == made["remarks"] == []
