"""The training-history page: every session in the log, how much was done each
week, and how often each exercise was done.

Read-only. The editor serves it at ``/history``, reached from *Stats*, and so
does the session view when the session reads a workbook, since that user has
no editor. So it stands on its own: one page with its own CSS, nothing fetched
from the net, and every number is there without a script. What it shows comes
from :func:`.log.read_history`.
"""

from __future__ import annotations

import datetime as dt
import html
from collections import Counter

from .log import SessionSummary, TrainingHistory
from .page_look import LOOK_CSS

WEEK = dt.timedelta(days=7)
# What is shown at once. The rest of a list is behind one click; of the weeks,
# the latest are shown, and the list of sessions has them all.
WEEKS_SHOWN = 26
EXERCISES_SHOWN = 10
SESSIONS_SHOWN = 20

# English, whatever language Windows is set to.
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = (
    *("Jan", "Feb", "Mar", "Apr", "May", "Jun"),
    *("Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
)

# An open page asks the editor something now and then, as the editor's own page
# does: an editor with no window stops when no page has asked for a while, and
# the way back would then lead nowhere.
_KEEP_THE_EDITOR = """
<script>setInterval(() => fetch("/api/session").catch(() => {}), 30000);</script>"""


def render_history_page(
    history: TrainingHistory, *, in_editor: bool = False, today: dt.date | None = None
) -> str:
    """The read-only training-history page.

    An empty or missing log renders a plain "nothing yet" page rather than an
    error, because a first-time user having no history is a correct answer. A
    log that is there but cannot be read is said to be so, never taken for an
    empty one. The only way to change what the page says is to train, so it
    offers no controls and plays no sound. ``in_editor`` makes the way back lead
    to the editor; else it leads to the session view. The weeks end at ``today``.
    """
    if history.problem is not None:
        body = (
            "<p>The training log could not be read. Nothing in it was changed. "
            f"The reason: {html.escape(history.problem)}</p>"
        )
    elif history.is_empty:
        body = (
            "<p>No sessions recorded yet.</p>"
            '<p class="small">Train, and what you do will show up here by itself.</p>'
        )
    else:
        body = (
            _summary(history)
            + _weeks_chart(history, today or dt.date.today())
            + _exercise_totals(history)
            + _sessions(history)
        )
    return _document(body, in_editor)


def _summary(history: TrainingHistory) -> str:
    done = sum(t.count for t in history.exercise_totals)
    sessions = _times(len(history.sessions), "session")
    if not done:
        return (
            f'<p class="lead">{sessions}, and no exercise finished yet.</p>'
            '<p class="small">An exercise counts when you do it to its end.</p>'
        )
    return f'<p class="lead">{sessions}, {_times(done, "exercise")} finished.</p>'


def _weeks_chart(history: TrainingHistory, today: dt.date) -> str:
    """One column a week, from Monday, up to this week, with the weeks without
    training as gaps. Nothing for this week alone: one column says no more than
    the line above."""
    counts = _per_week(history, today)
    if not counts:
        return ""
    this_week = _monday(today)
    first = max(min(counts), this_week - (WEEKS_SHOWN - 1) * WEEK)
    if max(counts) < first:
        last = max(d for d in _days(history) if d <= today)
        return (
            f'<p class="small">No exercise finished in the last {WEEKS_SHOWN} weeks. '
            f"The last one was on {_day(last, today)}.</p>"
        )
    weeks = [
        (first + n * WEEK, counts[first + n * WEEK])
        for n in range((this_week - first) // WEEK + 1)
    ]
    if len(weeks) < 2:
        return ""
    most = max(count for _, count in weeks)
    top = next(n for n, (_, count) in enumerate(weeks) if count == most)
    every = -(-len(weeks) // 7)  # a date under each column would not fit
    columns = []
    for n, (monday, count) in enumerate(weeks):
        says = f"Week of {_day(monday, today)}: {_times(count, 'exercise')}"
        # Few weeks all have their number; of many, the highest and the last
        # have one, and the others on hover.
        numbered = every == 1 or n in (top, len(weeks) - 1)
        number = f"<b>{count}</b>" if numbered else ""
        year = "" if monday.year == today.year else f"<br>{monday.year}"
        date = f"<small>{_day(monday)}{year}</small>" if n % every == 0 else ""
        # What it says on hover grows away from the nearest edge of the page.
        late = ' class="late"' if n >= max(3, len(weeks) / 2) else ""
        columns.append(
            f'<li data-says="{says}"{late}><span class="for-reader">{says}</span>'
            f'<span class="column" aria-hidden="true">{number}'
            f'<i style="height:{100 * count / most:.1f}%"></i></span>'
            f'<span class="date" aria-hidden="true">{date}</span></li>'
        )
    return (
        "<h2>Exercises finished each week</h2>"
        f'<ol id="weeks">{"".join(columns)}</ol>'
    )


def _monday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def _days(history: TrainingHistory) -> dict[dt.date, int]:
    """The exercises finished on each day that has any."""
    days = {}
    for point in history.volume_over_time:
        try:
            days[dt.date.fromisoformat(point.day)] = point.exercise_count
        except (TypeError, ValueError):
            continue  # not a day the log writes
    return days


def _per_week(history: TrainingHistory, today: dt.date) -> Counter[dt.date]:
    """The exercises finished in each week that has any, by its Monday. A day
    still to come, from a clock that was wrong, is left out."""
    counts: Counter[dt.date] = Counter()
    for day, count in _days(history).items():
        if day <= today:
            counts[_monday(day)] += count
    return counts


def _exercise_totals(history: TrainingHistory) -> str:
    if not history.exercise_totals:
        return ""
    most = max(t.count for t in history.exercise_totals)
    rows = [
        f'<tr><th scope="row">{html.escape(t.name)}</th>'
        f'<td class="bar"><i style="width:{100 * t.count / most:.1f}%"></i></td>'
        f'<td class="number">{t.count}</td></tr>'
        for t in history.exercise_totals
    ]
    return "<h2>How often you did each exercise</h2>" + _table(
        "totals", "", rows, EXERCISES_SHOWN, "exercise"
    )


def _sessions(history: TrainingHistory) -> str:
    """Every session, the latest first."""
    head = (
        '<thead><tr><th scope="col">Started</th><th scope="col">Workout</th>'
        '<th scope="col" class="number">Exercises</th><th scope="col">Status</th>'
        "</tr></thead>"
    )
    rows = [_session_row(s) for s in reversed(history.sessions)]
    return "<h2>Sessions</h2>" + _table(
        "sessions", head, rows, SESSIONS_SHOWN, "session"
    )


def _session_row(session: SessionSummary) -> str:
    # The mark goes with the word, so neither rests on the colour alone.
    status = (
        '<td><span aria-hidden="true">✓ </span>finished</td>'
        if session.finished
        else '<td class="muted">not finished</td>'
    )
    return (
        f'<tr><td class="when">{html.escape(_when(session.started_at))}</td>'
        f"<td>{html.escape(session.workout)}</td>"
        f'<td class="number">{session.exercise_count}</td>{status}</tr>'
    )


def _table(name: str, head: str, rows: list[str], shown: int, one: str) -> str:
    """The first ``shown`` rows, and the rest behind one click, unless the rest
    is so short that the click takes as much room."""
    if len(rows) <= shown + 2:
        shown = len(rows)
    first, rest = rows[:shown], rows[shown:]
    table = f'<table class="{name}">{head}<tbody>{"".join(first)}</tbody></table>'
    if not rest:
        return table
    return (
        f"{table}<details><summary>Show {_times(len(rest), 'more ' + one)}</summary>"
        f'<table class="{name}">{head}<tbody>{"".join(rest)}</tbody></table></details>'
    )


def _times(count: int, one: str) -> str:
    return f"{count} {one}{'' if count == 1 else 's'}"


def _day(day: dt.date, today: dt.date | None = None) -> str:
    """The day and month, and the year too when it is not ``today``'s."""
    year = f" {day.year}" if today and day.year != today.year else ""
    return f"{day.day} {_MONTHS[day.month - 1]}{year}"


def _when(iso: str) -> str:
    """A recorded start as a day and a time, or the text as it stands when it is
    not one the log writes — the history never refuses to show what it holds."""
    try:
        when = dt.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return str(iso)
    return f"{_DAYS[when.weekday()]} {_day(when)} {when.year}, {when:%H:%M}"


_CSS = r"""
  .back { padding: 1.1rem 1.4rem; background: rgba(10, 11, 13, 0.72); border-bottom: 1px solid var(--line); }
  a { color: #ff9a90; text-decoration: none; }
  a:hover { text-decoration: underline; }
  h1 { margin: 0 0 0.8rem; font-size: 1.25rem; }
  h2 { margin: 1.9rem 0 0.6rem; font-size: 1rem; }
  p { line-height: 1.45; overflow-wrap: anywhere; }
  .lead { font-size: 1.15rem; margin: 0 0 0.3rem; }
  .small { font-size: 0.85rem; color: var(--dim); }
  .muted { color: var(--dim); }
  .for-reader { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }

  /* The weeks: columns on one line, 2px apart, each over the start of its date. */
  #weeks { display: flex; margin: 0; padding: 1.4rem 0 0; list-style: none; }
  #weeks li { position: relative; flex: 1 1 0; min-width: 0; max-width: 4rem; }
  .column { display: flex; flex-direction: column; justify-content: flex-end; height: 8rem; border-bottom: 1px solid rgba(255, 255, 255, 0.28); }
  /* Never squeezed by the number above it: the heights are the data. */
  .column i, .column b { flex: none; width: calc(100% - 2px); max-width: 1.5rem; }
  .column i { background: var(--accent); border-radius: 4px 4px 0 0; }
  .column b { display: flex; justify-content: center; font-size: 0.8rem; font-weight: normal; margin-bottom: 0.2rem; }
  .date { display: block; min-height: 1.3rem; padding-top: 0.3rem; }
  .date small { display: block; width: max-content; font-size: 0.75rem; color: var(--dim); }
  #weeks li:hover i { background: var(--accent-hover); }
  #weeks li:hover::after {
    content: attr(data-says); position: absolute; left: 0; bottom: 100%; z-index: 1;
    padding: 0.3rem 0.6rem; background: #1c1e23; border: 1px solid rgba(255, 255, 255, 0.16); border-radius: 4px;
    font-size: 0.8rem; white-space: nowrap; pointer-events: none;
  }
  #weeks li.late:hover::after { left: auto; right: 0; }

  table { border-collapse: collapse; width: 100%; }
  th { text-align: left; font-weight: normal; }
  tr > * { vertical-align: baseline; }  /* the ✓ comes from a taller font */
  th, td { padding: 0.35rem 0.8rem 0.35rem 0; border-bottom: 1px solid rgba(255, 255, 255, 0.05); overflow-wrap: anywhere; }
  thead th { color: var(--dim); font-size: 0.8rem; border-bottom-color: var(--line); }
  .number { text-align: right; font-variant-numeric: tabular-nums; }
  .totals { table-layout: fixed; }
  .totals th { width: 45%; }
  .totals .number { width: 4rem; }
  .totals .bar i { display: block; height: 0.6rem; min-width: 2px; background: var(--accent); border-radius: 0 4px 4px 0; }
  .sessions .when { white-space: nowrap; }
  .sessions .number { padding-right: 1.6rem; }
  summary { margin-top: 0.7rem; color: #ff9a90; cursor: pointer; }
  @media (max-width: 34rem) { .card { padding: 1rem; } .sessions .when { white-space: normal; } }
"""


def _document(body: str, in_editor: bool) -> str:
    back = "Back to the editor" if in_editor else "Back to the workout"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Training history</title>
<style>{LOOK_CSS}{_CSS}</style>
</head>
<body>
<nav class="back"><a href="/">‹ {back}</a></nav>
<main class="card">
<h1>Training history</h1>
{body}
</main>{_KEEP_THE_EDITOR if in_editor else ""}
</body>
</html>"""
