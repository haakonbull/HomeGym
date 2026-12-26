"""Times for next time: where a + or − of the session lands, how the clicks
are collected, and how they are written once at the end. Every file is in
``tmp_path``; nothing speaks and nothing listens on a port."""

import copy
import datetime as dt
import json
import random

import pytest

from homegym import next_time, store
from homegym.content import (
    build_content,
    selected_stretch_block,
    selected_workout,
)
from homegym.merge import merge
from homegym.next_time import (
    EXERCISE_POOL,
    EXERCISE_ROW,
    STRETCH_POOL,
    STRETCH_ROW,
    Pending,
    Target,
    plan_targets,
    write_pending,
)
from homegym.resolve import resolve_workout
from homegym.settings import Settings

S = dt.timedelta(seconds=1)


def document():
    return {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "Pool"},
        "pools": {
            "exercises": [
                {"name": "squat", "time": "3:00", "exercise_time": "1:00"},
                {"name": "lunge", "exercise_time": "0:30"},
            ],
            "stretches": [
                {"name": "hip", "time": "0:40", "effort": 3},
                {"name": "neck", "time": "0:20", "effort": 1},
            ],
        },
        "exercise_sets": [
            {
                "name": "Legs",
                "rows": [
                    {"name": "prepare", "time": "4:00"},
                    {"name": "squat"},
                    {"name": "lunge"},
                    {"name": "wall sit"},
                    {"name": "squat // lunge"},
                    {"name": "squat && lunge"},
                    {"name": "end", "time": "0:30"},
                    # The last exercise takes no clicks.
                    {"name": "bow", "time": "0:30"},
                ],
            },
            {"name": "Arms", "rows": [{"name": "squat"}]},
        ],
        "stretch_sets": [
            {
                "name": "Pool",
                "rows": [
                    {"name": "hip"},
                    {"name": "neck", "time": "0:25"},
                    {"name": "hip // neck"},
                ],
            }
        ],
    }


def session(doc, settings=None, seed=0):
    """What a session holds for ``doc``: the resolved workout, its plan and
    the targets of every line."""
    settings = settings or Settings()
    content = build_content(store.raw_content(doc))
    rng = random.Random(seed)
    workout = selected_workout(content, rng)
    pool = selected_stretch_block(content)
    resolved = resolve_workout(workout, content.default_values, settings, rng=rng)
    plan = merge(resolved, pool, settings, random.Random(seed))
    targets = plan_targets(doc, resolved, plan, pool.heading if pool else None)
    return resolved, plan, targets


def exercise_target(doc, name):
    _, plan, targets = session(doc)
    found = [t for e, t in zip(plan.exercises, targets.exercises) if e.name == name]
    return found


def stretch_targets(doc):
    """Each placed stretch's row (as written) and its target."""
    _, plan, targets = session(doc)
    return {
        (s.row or s.name): t
        for e, ts in zip(plan.exercises, targets.stretches)
        for s, t in zip(e.stretches, ts)
    }


def write(tmp_path, doc):
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(doc), encoding="utf-8")
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# --- Where a click lands -----------------------------------------------------


def test_a_row_with_its_own_time_is_the_target():
    (target,) = exercise_target(document(), "prepare")
    legs = next_time._snapshot(document()["exercise_sets"][0]["rows"])
    assert target == Target(
        EXERCISE_ROW,
        "prepare",
        read=240 * S,
        used=240 * S,
        set_name="Legs",
        row=1,
        rows_read=legs,
    )


def test_a_row_without_a_time_points_at_the_pool():
    targets = exercise_target(document(), "squat")
    assert targets[0] == Target(
        EXERCISE_POOL, "squat", read=180 * S, used=180 * S, set_name="Legs"
    )


def test_a_pool_entry_with_no_time_is_still_the_target():
    # The exercise is in the pool, so the pool gets the time, though the session
    # ran on the fallback.
    target = exercise_target(document(), "lunge")[0]  # row 3; row 6 is &&
    fallback = Settings().fallback_interval
    assert target == Target(
        EXERCISE_POOL, "lunge", read=None, used=fallback, set_name="Legs"
    )


def test_an_exercise_not_in_the_pool_lands_on_its_row():
    # Not in Exercises, so its own row in the set.
    (target,) = exercise_target(document(), "wall sit")
    assert target.kind == EXERCISE_ROW
    assert (target.set_name, target.row, target.read) == ("Legs", 4, None)


def test_a_row_that_is_not_the_one_the_session_ran_has_no_target():
    doc = document()
    resolved, plan, _ = session(doc)
    doc["exercise_sets"][0]["rows"][0]["name"] = "something else"
    targets = plan_targets(doc, resolved, plan, "Pool")
    assert targets.exercises[0] is None


def test_expression_rows_take_no_time_for_next_time():
    resolved, plan, targets = session(document())
    from_expressions = [
        t
        for r, t in zip(resolved.exercises, targets.exercises)
        if r.source_row in (5, 6)
    ]
    assert len(from_expressions) >= 2
    assert all(t is None for t in from_expressions)


def test_stretch_rows_point_at_their_own_time_or_the_pool():
    targets = stretch_targets(document())
    pool_rows = next_time._snapshot(document()["stretch_sets"][0]["rows"])
    assert targets["neck"] == Target(
        STRETCH_ROW,
        "neck",
        read=25 * S,
        used=25 * S,
        set_name="Pool",
        rows_read=pool_rows,
    )
    assert targets["hip"] == Target(
        STRETCH_POOL, "hip", read=40 * S, used=40 * S, set_name="Pool"
    )
    assert targets["hip // neck"] is None


def test_without_stretches_there_are_no_stretch_targets():
    doc = document()
    doc["tonight"]["stretch_set"] = "none"
    _, plan, targets = session(doc)
    assert all(ts == () for ts in targets.stretches)
    assert len(targets.exercises) == len(plan.exercises)


def test_the_last_exercise_has_no_target():
    # More time does not make it last longer, whatever sets that time.
    doc = document()
    assert exercise_target(doc, "bow") == [None]
    doc["exercise_sets"][0]["rows"][-1] = {"name": "squat"}
    *others, last = exercise_target(doc, "squat")
    assert others[0] is not None and last is None
    # A session of one exercise has none at all.
    doc["tonight"]["exercise_set"] = "Arms"
    assert exercise_target(doc, "squat") == [None]


def test_stretches_after_the_last_exercise_keep_their_targets():
    doc = document()
    doc["exercise_sets"][0]["rows"] = [
        {"name": "prepare", "time": "1:00"},  # with no room for a stretch
        {"name": "bow", "time": "5:00"},
    ]
    for row in doc["stretch_sets"][0]["rows"]:
        row["frequency"] = 100
    settings = Settings(allow_stretches_after_last_exercise=True)
    _, plan, targets = session(doc, settings)
    assert plan.exercises[-1].stretches
    assert targets.exercises[-1] is None
    assert any(targets.stretches[-1])


def test_a_workbook_session_has_no_targets():
    _, plan, _ = session(document())
    none = next_time.PlanTargets.none(plan)
    assert all(t is None for t in none.exercises)
    assert all(t is None for ts in none.stretches for t in ts)


def test_a_restart_finds_the_same_targets():
    # A restart merges again with a fresh stretch draw; every line that is
    # in both plans has an equal target, so the clicks made before it count.
    doc = document()
    resolved, plan, first = session(doc)
    content = build_content(store.raw_content(doc))
    pool = selected_stretch_block(content)
    again_plan = merge(resolved, pool, Settings(), random.Random(7))
    again = plan_targets(doc, resolved, again_plan, "Pool")
    assert again.exercises == first.exercises

    def by_row(plan, targets):
        return {
            (s.row or s.name): t
            for e, ts in zip(plan.exercises, targets.stretches)
            for s, t in zip(e.stretches, ts)
        }

    before, after = by_row(plan, first), by_row(again_plan, again)
    assert before.keys() & after.keys()
    for row in before.keys() & after.keys():
        assert before[row] == after[row]
    pending = Pending()
    pending.nudge(first.exercises[0], 5 * S)
    assert pending.next_time(again.exercises[0]) == 245 * S


# --- Collecting the clicks ---------------------------------------------------


def pool_target(read=180 * S):
    return Target(EXERCISE_POOL, "squat", read=read, used=read or 300 * S)


def test_clicks_add_up_from_the_time_the_session_used():
    pending = Pending()
    target = pool_target()
    pending.nudge(target, 5 * S)
    assert pending.nudge(target, 5 * S) == 190 * S
    assert pending.changes() == [(target, 190 * S)]


def test_back_where_it_started_is_no_change():
    pending = Pending()
    target = pool_target()
    pending.nudge(target, 10 * S)
    pending.nudge(target, -10 * S)
    assert pending.changes() == []
    assert not pending


def test_a_time_stays_within_its_bounds():
    pending = Pending()
    target = pool_target()
    assert pending.nudge(target, -1000 * S) == next_time.SHORTEST
    assert pending.nudge(target, dt.timedelta(hours=9)) == next_time.LONGEST


def test_a_bound_never_turns_a_click_around():
    pending = Pending()
    long = Target(EXERCISE_POOL, "squat", read=4 * 3600 * S, used=4 * 3600 * S)
    zero = Target(EXERCISE_POOL, "lunge", read=0 * S, used=0 * S)
    assert pending.nudge(long, 5 * S) == 4 * 3600 * S
    assert pending.nudge(long, -5 * S) == 4 * 3600 * S - 5 * S
    assert pending.nudge(zero, -5 * S) == 0 * S
    assert pending.nudge(zero, 5 * S) == 5 * S


def test_a_part_of_a_second_is_refused():
    with pytest.raises(ValueError):
        Pending().nudge(pool_target(), dt.timedelta(milliseconds=500))


# --- Writing them once -------------------------------------------------------


def targets_of(doc):
    _, plan, targets = session(doc)
    by_name = {}
    for e, t in zip(plan.exercises, targets.exercises):
        by_name.setdefault(e.name, t)
    return by_name


def test_each_change_is_written_where_the_session_read_it(tmp_path):
    doc = document()
    path = write(tmp_path, doc)
    before = path.read_bytes()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    pending.nudge(t["squat"], -20 * S)
    pending.nudge(t["lunge"], 30 * S)
    pending.nudge(t["wall sit"], 6 * S)

    report = write_pending(path, pending, Settings())

    after = read(path)
    rows = after["exercise_sets"][0]["rows"]
    pool = {e["name"]: e for e in after["pools"]["exercises"]}
    assert rows[0]["time"] == "4:10"
    assert pool["squat"]["time"] == "2:40"
    assert pool["lunge"]["time"] == "5:30"
    assert rows[3]["time"] == "5:06"
    assert "wall sit" not in pool  # nothing is added to the pool
    assert rows[1] == {"name": "squat"}  # the pool's time, not the row's
    assert report.failure is None and not report.skipped
    assert len(report.written) == 4
    assert report.backup is not None and report.backup.read_bytes() == before


def test_a_stretch_change_is_written(tmp_path):
    doc = document()
    path = write(tmp_path, doc)
    targets = stretch_targets(doc)
    pending = Pending()
    pending.nudge(targets["neck"], 5 * S)
    pending.nudge(targets["hip"], -10 * S)

    write_pending(path, pending, Settings())

    after = read(path)
    assert after["stretch_sets"][0]["rows"][1]["time"] == "0:30"
    assert after["pools"]["stretches"][0]["time"] == "0:30"
    assert after["stretch_sets"][0]["rows"][0] == {"name": "hip"}


def test_no_clicks_writes_nothing(tmp_path):
    path = write(tmp_path, document())
    before = path.read_bytes()
    report = write_pending(path, Pending(), Settings())
    assert path.read_bytes() == before
    assert report.backup is None and report.lines() == []
    assert list(tmp_path.iterdir()) == [path]


def test_a_time_changed_meanwhile_is_left_and_reported(tmp_path):
    doc = document()
    path = write(tmp_path, doc)
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    pending.nudge(t["squat"], 10 * S)
    edited = document()
    edited["pools"]["exercises"][0]["time"] = "3:30"  # the editor saved
    path.write_text(store.dumps(edited), encoding="utf-8")

    report = write_pending(path, pending, Settings())

    after = read(path)
    assert after["pools"]["exercises"][0]["time"] == "3:30"
    assert after["exercise_sets"][0]["rows"][0]["time"] == "4:10"
    ((target, reason),) = report.skipped
    assert target == t["squat"] and "3:30" in reason
    assert any("not saved for next time" in line for line in report.lines())


def test_a_time_already_there_is_not_written_again(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    doc["exercise_sets"][0]["rows"][0]["time"] = "4:10"
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert report.already == [(t["prepare"], 250 * S)]
    assert report.backup is None


def test_a_row_moved_meanwhile_is_found_by_its_name(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["end"], 6 * S)
    doc["exercise_sets"][0]["rows"].insert(0, {"name": "warm up", "time": "1:00"})
    path = write(tmp_path, doc)

    write_pending(path, pending, Settings())

    rows = read(path)["exercise_sets"][0]["rows"]
    assert rows[7] == {"name": "end", "time": "0:36"}


def test_a_moved_row_with_no_time_of_its_own_is_not_guessed(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["wall sit"], 6 * S)
    doc["exercise_sets"][0]["rows"].insert(0, {"name": "warm up", "time": "1:00"})
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    ((_, reason),) = report.skipped
    assert "no time of its own to know it by" in reason


def test_a_set_renamed_and_made_again_under_its_name_gets_nothing(tmp_path):
    # Legs is renamed «Legs A» during the session and a new Legs is made with a
    # blank row of the same name; that row must not get the time meant for the
    # old one.
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["wall sit"], 6 * S)
    doc["exercise_sets"][0]["name"] = "Legs A"
    doc["exercise_sets"].append(
        {"name": "Legs", "rows": [{"name": "bar"}, {"name": "wall sit"}]}
    )
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert "no time of its own" in report.skipped[0][1]


def test_a_row_renamed_meanwhile_is_skipped(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["end"], 6 * S)
    doc["exercise_sets"][0]["rows"][6]["name"] = "the end"
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert report.skipped[0][1] == "it is no longer in the workout file"


def test_a_name_that_got_a_twin_meanwhile_says_so(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["end"], 6 * S)
    doc["exercise_sets"][0]["rows"].insert(0, {"name": "end", "time": "0:30"})
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert "got the same name after the session read it" in report.skipped[0][1]


def two_foos():
    """A set whose first two rows share a name and a time; the second is
    ticked. Returns the document and the first row's target."""
    doc = document()
    rows = doc["exercise_sets"][0]["rows"]
    rows[0:0] = [
        {"name": "foo", "time": "1:00"},
        {"name": "foo", "time": "1:00", "no_stretch_after": True},
    ]
    _, plan, targets = session(doc)
    first = targets.exercises[0]
    assert (first.row, first.unique) == (1, False)
    return doc, first


def test_a_change_never_lands_on_a_twin_after_a_delete(tmp_path):
    # + on row 1, the editor deletes row 1; the ticked twin moves into its slot
    # and must not get the time.
    doc, first = two_foos()
    pending = Pending()
    pending.nudge(first, 30 * S)
    del doc["exercise_sets"][0]["rows"][0]
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    ((target, reason),) = report.skipped
    assert target == first and "cannot be told" in reason


def test_a_change_never_lands_on_a_twin_after_an_insert(tmp_path):
    doc, first = two_foos()
    pending = Pending()
    pending.nudge(first, 30 * S)
    doc["exercise_sets"][0]["rows"].insert(0, {"name": "foo", "time": "1:00"})
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert [t for t, _ in report.skipped] == [first]


def test_twins_in_an_unchanged_set_are_each_written_in_place(tmp_path):
    doc, first = two_foos()
    _, plan, targets = session(doc)
    second = targets.exercises[1]
    pending = Pending()
    pending.nudge(first, 30 * S)
    pending.nudge(second, -30 * S)
    path = write(tmp_path, doc)

    write_pending(path, pending, Settings())

    rows = read(path)["exercise_sets"][0]["rows"]
    assert rows[0] == {"name": "foo", "time": "1:30"}
    assert rows[1] == {"name": "foo", "time": "0:30", "no_stretch_after": True}


def test_a_unique_row_in_a_changed_set_is_written_and_the_change_named(tmp_path):
    # Also the case of a set renamed while a copy kept the old name and was
    # changed: the row is found by its name, and the report says the set's
    # rows changed.
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    doc["exercise_sets"][0]["rows"].append({"name": "cool down", "time": "1:00"})
    path = write(tmp_path, doc)

    report = write_pending(path, pending, Settings())

    assert read(path)["exercise_sets"][0]["rows"][0]["time"] == "4:10"
    ((target, remark),) = report.remarks
    assert target == t["prepare"] and "rows of its set changed" in remark
    assert any(line.startswith("note for next time: ") for line in report.lines())


def test_a_pool_time_a_row_no_longer_follows_is_named(tmp_path):
    # The editor gave the squat row its own time during the session: the
    # pool is written, but the row's own time wins there, and that is said.
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["squat"], 10 * S)
    doc["exercise_sets"][0]["rows"][1]["time"] = "2:00"
    path = write(tmp_path, doc)

    report = write_pending(path, pending, Settings())

    assert read(path)["pools"]["exercises"][0]["time"] == "3:10"
    ((target, remark),) = report.remarks
    assert target == t["squat"] and "that time wins there" in remark


def test_twins_that_traded_places_are_never_written(tmp_path):
    # The editor swaps the twins in place; the tick tells them apart, so the
    # time never lands on the ticked one.
    doc, first = two_foos()
    pending = Pending()
    pending.nudge(first, 30 * S)
    rows = doc["exercise_sets"][0]["rows"]
    rows[0], rows[1] = rows[1], rows[0]
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert "cannot be told" in report.skipped[0][1]


def test_like_twins_with_other_times_that_traded_places_say_so(tmp_path):
    doc, first = two_foos()
    rows = doc["exercise_sets"][0]["rows"]
    del rows[1]["no_stretch_after"]
    rows[1]["time"] = "2:00"
    _, plan, targets = session(doc)
    first = targets.exercises[0]
    pending = Pending()
    pending.nudge(first, 30 * S)
    rows[0], rows[1] = rows[1], rows[0]
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert "rows of the same name traded places" in report.skipped[0][1]


def test_a_row_name_twice_is_not_guessed(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["wall sit"], 6 * S)
    rows = doc["exercise_sets"][0]["rows"]
    rows.insert(0, {"name": "wall sit", "time": "1:00"})
    rows.insert(0, {"name": "wall sit", "time": "1:00"})
    path = write(tmp_path, doc)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert report.skipped


def test_a_file_changed_between_read_and_write_is_read_again(tmp_path, monkeypatch):
    doc = document()
    path = write(tmp_path, doc)
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    real = store.write_atomically
    calls = []

    def racing(target_path, text, expected=None):
        calls.append(1)
        if len(calls) == 1:
            # Someone else saves another field right before the replace.
            other = document()
            other["exercise_sets"][1]["rows"][0]["time"] = "2:00"
            target_path.write_text(store.dumps(other), encoding="utf-8")
        return real(target_path, text, expected=expected)

    monkeypatch.setattr(store, "write_atomically", racing)

    report = write_pending(path, pending, Settings())

    after = read(path)
    assert len(calls) == 2
    assert after["exercise_sets"][0]["rows"][0]["time"] == "4:10"
    assert after["exercise_sets"][1]["rows"][0]["time"] == "2:00"
    assert report.failure is None


def test_a_file_that_keeps_changing_is_given_up(tmp_path, monkeypatch):
    doc = document()
    path = write(tmp_path, doc)
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)

    def always_changed(target_path, text, expected=None):
        raise store.FileChanged(target_path, b"")

    monkeypatch.setattr(store, "write_atomically", always_changed)

    report = write_pending(path, pending, Settings())

    assert "kept changing" in report.failure
    assert "the workout file is unchanged" in report.lines()[0]


def test_a_file_that_is_gone_is_reported(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    report = write_pending(tmp_path / "workouts.json", pending, Settings())
    assert "is gone" in report.failure
    assert list(tmp_path.iterdir()) == []


def test_a_file_that_would_not_be_valid_is_not_written(tmp_path):
    doc = document()
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["prepare"], 10 * S)
    broken = copy.deepcopy(doc)
    broken["tonight"]["exercise_set"] = "No such set"
    path = write(tmp_path, broken)
    before = path.read_bytes()

    report = write_pending(path, pending, Settings())

    assert path.read_bytes() == before
    assert "would not be valid" in report.failure
    assert list(tmp_path.iterdir()) == [path]


def test_the_report_names_each_time(tmp_path):
    doc = document()
    path = write(tmp_path, doc)
    t = targets_of(doc)
    pending = Pending()
    pending.nudge(t["squat"], 10 * S)
    lines = write_pending(path, pending, Settings()).lines()
    assert lines[0] == (
        "next time: the exercise pool, 'squat' (every set that uses it) "
        "gets 3:10 (this session had 3:00)"
    )
    for line in lines:
        line.encode("cp1252")  # a session's log may be written in cp1252
    assert lines[-1].startswith("the workout file before this change: ")
