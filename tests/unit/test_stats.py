"""The Stats page's numbers: the days trained, the sessions of each week, and
N, all from made-up logs in tmp_path."""

from __future__ import annotations

import datetime as dt
import hashlib

import pytest

from homegym.log import SessionLog
from homegym.stats import read_stats
from homegym.stretch_history import read_stretch_history

NOW = dt.datetime(2026, 12, 23, 12, 0)  # a Wednesday
DAY = dt.timedelta(days=1)
HOUR = dt.timedelta(hours=1)


def session(db, start, exercises=1):
    log = SessionLog(db)
    log.start("Legs", start)
    for n in range(exercises):
        log.record_exercise("squats", start + n * dt.timedelta(minutes=5))
    assert log.failure is None


def trained(stats):
    return {
        day["date"]: day["sessions"]
        for week in stats["weeks"]
        for day in week["days"]
        if day["sessions"]
    }


def test_the_days_the_weeks_and_n(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 40 * DAY)  # too old to count
    session(db, NOW - 9 * DAY)  # Mon 14 Dec
    session(db, NOW - 8 * DAY)  # Tue 15 Dec
    session(db, NOW - DAY)  # Tue 22 Dec
    session(db, NOW - DAY + 5 * HOUR)  # the same day, a session of its own
    session(db, NOW - 2 * HOUR)  # today
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    stats = read_stats(db, NOW)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert stats["state"] == "read" and stats["problem"] is None
    assert trained(stats) == {
        "2026-12-14": 1,
        "2026-12-15": 1,
        "2026-12-22": 2,
        "2026-12-23": 1,
    }
    assert [week["sessions"] for week in stats["weeks"]] == [0, 0, 0, 2, 3]
    assert (stats["sessions_counted"], stats["days_trained"]) == (5, 4)
    assert stats["sessions_per_week"] == 1.25


def test_the_numbers_are_the_ones_a_session_plans_with(tmp_path):
    db = tmp_path / "log.sqlite3"
    for days in range(1, 28, 2):
        session(db, NOW - days * DAY)
    session(db, NOW - 2 * DAY, exercises=0)  # nothing finished
    session(db, NOW - 3 * DAY + HOUR)  # a restart, not a session of its own
    stats, history = read_stats(db, NOW), read_stretch_history(db, NOW)
    assert stats["sessions_per_week"] == history.sessions_per_week
    assert stats["sessions_counted"] == history.counted == 14
    assert sum(week["sessions"] for week in stats["weeks"]) == 14
    assert "2026-12-21" not in trained(stats)


def test_the_weeks_start_on_monday_and_cover_28_days(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 40 * DAY)
    days = [day for week in read_stats(db, NOW)["weeks"] for day in week["days"]]
    assert days[0]["date"] == "2026-11-23"
    inside = [day["date"] for day in days if day["inside"]]
    assert (inside[0], inside[-1], len(inside)) == ("2026-11-26", "2026-12-23", 28)
    assert [day["date"] for day in days if day["today"]] == ["2026-12-23"]


def test_the_days_before_a_new_logs_first_session_are_outside(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 5 * DAY, exercises=0)  # it opens the log, trained or not
    session(db, NOW - DAY)
    stats = read_stats(db, NOW)
    assert stats["log_from"] == "2026-12-18"
    days = [day for week in stats["weeks"] for day in week["days"]]
    assert days[0]["date"] == "2026-12-14"
    inside = [day["date"][-2:] for day in days if day["inside"]]
    assert inside == ["18", "19", "20", "21", "22", "23"]


@pytest.mark.parametrize("age, young", [(27, True), (28, False), (40, False)])
def test_only_a_log_younger_than_28_days_is_new(tmp_path, age, young):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - age * DAY)
    assert (read_stats(db, NOW)["log_from"] is not None) is young


def test_a_session_restarted_across_midnight_is_one_on_the_day_it_began(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 40 * DAY)
    session(db, dt.datetime(2026, 12, 20, 23, 30))
    session(db, dt.datetime(2026, 12, 21, 0, 30))
    stats = read_stats(db, NOW)
    assert trained(stats) == {"2026-12-20": 1}
    assert (stats["sessions_counted"], stats["days_trained"]) == (1, 1)


def test_a_session_begun_just_before_the_28_days_is_left_out_whole(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 28 * DAY - HOUR)
    session(db, NOW - 28 * DAY + HOUR)  # its restart, inside
    stats, history = read_stats(db, NOW), read_stretch_history(db, NOW)
    assert (stats["sessions_counted"], history.counted) == (0, 0)
    assert trained(stats) == {}


def test_a_counted_session_on_the_29th_day_is_shown(tmp_path):
    # Later in the day than now, 28 days ago: N counts it, so it is shown.
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 40 * DAY)
    session(db, NOW - 28 * DAY + HOUR)
    stats = read_stats(db, NOW)
    assert stats["sessions_counted"] == 1
    assert trained(stats) == {"2026-11-25": 1}
    assert sum(day["inside"] for week in stats["weeks"] for day in week["days"]) == 29


def test_only_old_sessions(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW - 40 * DAY)
    stats = read_stats(db, NOW)
    assert (stats["state"], stats["sessions_counted"]) == ("read", 0)


def test_no_log_is_not_made(tmp_path):
    db = tmp_path / "log.sqlite3"
    stats = read_stats(db, NOW)
    assert (stats["state"], stats["problem"], stats["weeks"]) == ("none", None, [])
    assert stats["sessions_per_week"] is None and stats["sessions_counted"] is None
    assert not db.exists()


def test_a_log_with_no_session(tmp_path):
    db = tmp_path / "log.sqlite3"
    session(db, NOW + DAY)  # only a row after now
    assert read_stats(db, NOW)["state"] == "empty"


@pytest.mark.parametrize("damaged", ["text", "cut short", "a folder"])
def test_a_damaged_log_says_why_and_is_left_alone(tmp_path, damaged):
    db = tmp_path / "log.sqlite3"
    if damaged == "a folder":
        db.mkdir()
    elif damaged == "text":
        db.write_bytes(b"not a database at all, just some bytes" * 100)
    else:
        session(db, NOW - DAY)
        db.write_bytes(db.read_bytes()[:5000])
    before = None if db.is_dir() else db.read_bytes()
    stats = read_stats(db, NOW)
    assert stats["state"] == "unreadable"
    assert "cannot be read" in stats["problem"]
    assert stats["weeks"] == []
    assert before is None or db.read_bytes() == before
