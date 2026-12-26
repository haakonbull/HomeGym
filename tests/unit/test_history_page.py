"""The training-history page, as the editor and the session view serve it. Made-up
histories only; no server and no browser."""

from __future__ import annotations

import datetime as dt
import re

import pytest

from homegym import editor_page
from homegym.history_page import (
    EXERCISES_SHOWN,
    SESSIONS_SHOWN,
    WEEKS_SHOWN,
    render_history_page,
)
from homegym.log import ExerciseTotal, SessionSummary, TrainingHistory, VolumePoint
from homegym.page_look import LOOK_CSS


TODAY = dt.date(2026, 12, 23)  # a Wednesday


def shown(history, today=TODAY, **how):
    return render_history_page(history, today=today, **how)


def session(workout="Legs", started="2026-12-22T18:00:00", ended=None, count=0):
    return SessionSummary(workout, started, ended, count)


def history(sessions=(), totals=(), volume=()):
    return TrainingHistory(
        tuple(sessions),
        tuple(ExerciseTotal(name, count) for name, count in totals),
        tuple(VolumePoint(day, count) for day, count in volume),
    )


TWO = history(
    [
        session("Monday", "2026-08-09T18:00:00", "2026-08-09T18:12:00", 2),
        session("Tuesday", "2026-08-10T18:05:00", None, 1),
    ],
    [("deadlift", 2), ("prepare", 1)],
    [("2026-08-09", 2), ("2026-08-10", 1)],
)


def columns(page):
    """What each week says, and the height of its column."""
    return re.findall(r'<li data-says="([^"]*)".*?<i style="height:([\d.]+)%"', page)


def rows(page, table):
    """The rows of every table of that class, as their texts."""
    bodies = re.findall(rf'<table class="{table}">.*?<tbody>(.*?)</tbody>', page)
    return [
        [re.sub("<[^>]*>", "", c) for c in re.findall(r"<t[hd].*?</t[hd]>", row)]
        for body in bodies
        for row in re.findall("<tr>.*?</tr>", body)
    ]


def test_it_shows_the_sessions_latest_first_and_the_totals():
    page = shown(TWO)
    assert "2 sessions, 3 exercises finished." in page
    assert rows(page, "sessions") == [
        ["Mon 10 Aug 2026, 18:05", "Tuesday", "1", "not finished"],
        ["Sun 9 Aug 2026, 18:00", "Monday", "2", "✓ finished"],
    ]
    assert rows(page, "totals") == [["deadlift", "", "2"], ["prepare", "", "1"]]
    assert "width:100.0%" in page and "width:50.0%" in page
    assert "speechSynthesis" not in page and "<audio" not in page


def test_one_session_stopped_in_its_first_row_is_no_empty_table_or_graph():
    page = shown(history([session()]))
    assert "1 session, and no exercise finished yet." in page
    assert rows(page, "sessions") == [
        ["Tue 22 Dec 2026, 18:00", "Legs", "0", "not finished"]
    ]
    assert re.findall("<h2>(.*?)</h2>", page) == ["Sessions"]


def test_no_session_says_nothing_yet_rather_than_erroring():
    page = shown(history())
    assert "No sessions recorded yet." in page
    assert "<table" not in page and "<h2>" not in page


def test_an_unreadable_log_is_said_and_not_taken_for_an_empty_one():
    page = shown(TrainingHistory((), (), problem="it is <locked>"))
    assert "The training log could not be read. Nothing in it was changed." in page
    assert "it is &lt;locked&gt;" in page
    assert "No sessions recorded yet" not in page


def test_each_week_has_a_column_and_a_week_without_training_a_gap():
    page = shown(
        history(
            [session(count=9)],
            [("squats", 9)],
            # A Sunday, the Monday after it, and the turn of the year.
            [
                ("2026-12-13", 2),
                ("2026-12-14", 1),
                ("2026-12-16", 3),
                ("2027-01-01", 3),
            ],
        ),
        today=dt.date(2027, 1, 12),
    )
    # Up to this week, and with the year where it is not this one.
    assert columns(page) == [
        ("Week of 7 Dec 2026: 2 exercises", "50.0"),
        ("Week of 14 Dec 2026: 4 exercises", "100.0"),
        ("Week of 21 Dec 2026: 0 exercises", "0.0"),
        ("Week of 28 Dec 2026: 3 exercises", "75.0"),
        ("Week of 4 Jan: 0 exercises", "0.0"),
        ("Week of 11 Jan: 0 exercises", "0.0"),
    ]
    assert re.findall("<small>(.*?)</small>", page)[3:] == [
        *("28 Dec<br>2026", "4 Jan", "11 Jan")
    ]
    # So few weeks all say their number.
    assert re.findall("<b>(.*?)</b>", page) == ["2", "4", "0", "3", "0", "0"]


def test_a_log_from_long_ago_is_a_plain_line_and_no_graph():
    # The last day that still has a column, and the day before it.
    for day, graph in (("2026-06-29", True), ("2026-06-28", False)):
        old = history(
            [session(count=1)], [("squats", 1)], [("2025-03-05", 1), (day, 1)]
        )
        page = shown(old)
        assert len(columns(page)) == (WEEKS_SHOWN if graph else 0)
        line = "No exercise finished in the last 26 weeks. The last one was on 28 Jun."
        assert (line in page) == (not graph)
    older = history([session(count=1)], [("squats", 1)], [("2025-03-05", 1)])
    assert "The last one was on 5 Mar 2025." in shown(older)


def test_a_day_still_to_come_is_left_out_of_the_weeks():
    ahead = [("2026-12-15", 2), ("2026-12-24", 7), ("2031-01-01", 9)]
    page = shown(history([session(count=18)], [("squats", 18)], ahead))
    assert [says for says, _ in columns(page)] == [
        "Week of 14 Dec: 2 exercises",
        "Week of 21 Dec: 0 exercises",
    ]
    assert columns(shown(history([session()], [("squats", 9)], ahead[2:]))) == []


def test_what_a_week_says_on_hover_grows_away_from_the_nearest_edge():
    def late(first):
        page = shown(history([session(count=1)], [("squats", 1)], [(first, 1)]))
        return [
            bool(c) for c in re.findall(r'<li data-says="[^"]*"( class="late")?>', page)
        ]

    # So near the left edge there is no room to the left.
    assert late("2026-12-14") == [False, False]
    assert late("2026-07-01") == [False] * 13 + [True] * 13


def test_of_many_weeks_the_highest_and_the_last_say_their_number():
    volume = [("2026-10-05", 1), ("2026-10-26", 5), ("2026-12-21", 2)]
    page = shown(history([session(count=8)], [("squats", 8)], volume))
    assert len(columns(page)) == 12
    assert re.findall("<b>(.*?)</b>", page) == ["5", "2"]


def test_one_week_alone_is_no_graph():
    page = shown(
        history(
            [session(count=2)], [("squats", 2)], [("2026-12-21", 1), ("2026-12-23", 1)]
        )
    )
    assert columns(page) == [] and "each week" not in page
    # A day the log would never write is passed over.
    odd = history([session(count=1)], [("squats", 1)], [(None, 1), ("soon", 1)])
    assert columns(shown(odd)) == []


def test_a_long_history_shows_the_latest_and_keeps_the_rest_a_click_away():
    many = history(
        [session(f"Set {n}", f"2026-01-01T10:{n:02}:00") for n in range(50)],
        [(f"exercise {n}", 50 - n) for n in range(30)],
        [("2025-01-06", 1), ("2026-12-21", 1)],
    )
    page = shown(many)
    before, *_ = page.split("<details>")
    assert len(rows(before, "totals")) == EXERCISES_SHOWN
    assert "Show 20 more exercises" in page and len(rows(page, "totals")) == 30
    after_totals = page[page.index("<h2>Sessions") :]
    before, _ = after_totals.split("<details>")
    first = rows(before, "sessions")
    assert len(first) == SESSIONS_SHOWN and first[0][1] == "Set 49"
    assert "Show 30 more sessions" in page and len(rows(page, "sessions")) == 50
    assert len(columns(page)) == WEEKS_SHOWN
    assert columns(page)[-1][0] == "Week of 21 Dec: 1 exercise"
    assert 0 < page.count("<small>") <= 7


def test_one_or_two_rows_too_many_are_shown_at_once():
    for over, hidden in ((2, 0), (3, 3)):
        totals = [(f"exercise {n}", 1) for n in range(EXERCISES_SHOWN + over)]
        page = shown(history([session(count=1)], totals))
        assert len(rows(page, "totals")) == EXERCISES_SHOWN + over
        assert ("Show 3 more exercises" in page) == bool(hidden)
        assert ("<details>" in page) == bool(hidden)


def test_names_and_odd_times_are_shown_as_they_stand():
    page = shown(
        history([session("<b>Legs</b> & more", "yesterday")], [("a <i> b", 1)])
    )
    assert "&lt;b&gt;Legs&lt;/b&gt; &amp; more" in page
    assert "yesterday" in page and "a &lt;i&gt; b" in page


@pytest.mark.parametrize(
    "log", [TWO, history(), TrainingHistory((), (), problem="why")]
)
def test_the_way_back_leads_to_whoever_serves_it(log):
    session_page = shown(log)
    assert '<a href="/">‹ Back to the workout</a>' in session_page
    assert "<script" not in session_page
    page = shown(log, in_editor=True)
    assert '<a href="/">‹ Back to the editor</a>' in page
    # An open page keeps an editor with no window up, for the way back.
    assert 'fetch("/api/session")' in page


def test_it_has_the_editors_look_and_stands_on_its_own():
    page = shown(TWO)
    assert LOOK_CSS in page and LOOK_CSS in editor_page._PAGE
    # Every colour it names is one of that look, and nothing comes from the net.
    for name in set(re.findall(r"var\((--[\w-]+)\)", page)):
        assert f"{name}:" in LOOK_CSS
    assert "http" not in page and "src=" not in page and "@import" not in page
