"""Integration: the shipped example workbook really runs.

The unit suite builds synthetic workbooks with the ``workbook_path`` conftest
fixture, so nothing there guards the one real workbook that comes with a fresh
clone. This test walks ``examples/example_workouts.xlsx`` the whole way: it
reads it through :func:`read_workbook`, resolves the pointed-at workout, merges
the stretch pool into it, then speaks the plan through :func:`run_session` against a fake clock
and a fake speaker. A bad edit to that binary — a malformed sheet, a broken
pointer, a time cell that no longer parses — makes :class:`MalformedWorkbookError`
escape here, so it cannot ship silently.

The fakes are the same shape the runner already expects (a clock with
``monotonic``/``sleep`` and a speaker with ``say``), so nothing sleeps for real
and the assertion is on the spoken sequence, not on wall-clock timing.
"""

from __future__ import annotations

import random
import threading
import zipfile

from homegym import import_xlsx, store
from homegym.content import selected_stretch_block, selected_workout
from homegym.merge import merge
from homegym.resolve import resolve_workout
from homegym.runner import FINISH_ANNOUNCEMENT, run_session
from homegym.settings import PROJECT_ROOT, Settings
from homegym.workbook import read_workbook

# A fixed seed makes the stretch draw reproducible so the spoken sequence is
# stable run to run; the workout itself is chosen by the workbook pointer, not
# the draw, so the seed does not change which exercises appear.
SEED = 1


class FakeClock:
    """Advances an in-memory monotonic clock instantly, so the whole session is
    walked without ever sleeping for real."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, wake: threading.Event | None = None) -> bool:
        if seconds > 0:
            self.now += seconds
        return False


class FakeSpeaker:
    """Records every announcement instead of speaking it aloud."""

    def __init__(self) -> None:
        self.said: list[str] = []

    def say(self, name: str) -> None:
        self.said.append(name)


def _load_example_plan():
    """Read, resolve and merge the shipped workbook into a runnable plan.

    Every step here raises :class:`MalformedWorkbookError` on a bad edit, so
    simply reaching a plan is the guard."""
    settings = Settings()
    content = read_workbook(settings.workbook_path)
    workout = selected_workout(content, random.Random(SEED))
    pool = selected_stretch_block(content)
    resolved = resolve_workout(workout, content.default_values, settings)
    return merge(resolved, pool, settings, random.Random(SEED))


def test_shipped_example_workbook_reads_resolves_and_merges():
    # Reaching a non-empty plan proves the shipped binary reads, resolves and
    # merges without a MalformedWorkbookError.
    plan = _load_example_plan()
    assert plan.workout_heading
    assert plan.exercises  # the shipped workout names at least one exercise


def test_shipped_example_workbook_runs_end_to_end_to_the_finish():
    # Walk the shipped workbook's plan through the real runner with fakes for the
    # clock and the speaker: the session must run cleanly to its spoken finish.
    plan = _load_example_plan()
    speaker = FakeSpeaker()
    clock = FakeClock()

    restarted = run_session(plan, speaker, clock)

    assert restarted is False  # a normal run to the end, not a restart
    assert speaker.said, "the session announced nothing at all"
    assert speaker.said[-1] == FINISH_ANNOUNCEMENT  # the sequence ends in the finish
    # Every exercise name appears in the spoken sequence, in workout order, ahead
    # of the finish.
    spoken = speaker.said
    last_index = -1
    for exercise in plan.exercises:
        last_index = spoken.index(exercise.name, last_index + 1)
    assert last_index < len(spoken) - 1  # the finish follows the final exercise


def test_shipped_example_workbook_names_no_author_and_no_dates():
    # Excel and openpyxl write who saved the file, and when. The example is
    # public, so a workbook saved again by hand must have them taken out.
    book = PROJECT_ROOT / "examples" / "example_workouts.xlsx"
    with zipfile.ZipFile(book) as parts:
        core = parts.read("docProps/core.xml").decode("utf-8")
        app = parts.read("docProps/app.xml").decode("utf-8")
    for field in ("creator", "lastModifiedBy", "created", "modified", "lastPrinted"):
        assert field not in core
    for field in ("Company", "Manager"):
        assert field not in app


def test_shipped_example_workbook_holds_the_same_workouts_as_the_example_file():
    examples = PROJECT_ROOT / "examples"
    book = import_xlsx.import_workbook(examples / "example_workouts.xlsx").document
    file = store.loads((examples / "example_workouts.json").read_text("utf-8"))
    # The marks for no stretches after a row are compared too.
    assert book["exercise_sets"] == file["exercise_sets"]
    assert book["pools"] == file["pools"]
    assert book["tonight"] == file["tonight"]

    def without_frequency(document):
        return [
            (
                s["name"],
                [{k: v for k, v in r.items() if k != "frequency"} for r in s["rows"]],
            )
            for s in document["stretch_sets"]
        ]

    assert without_frequency(book) == without_frequency(file)


def test_shipped_example_workbook_imports_to_the_same_content_and_plans(tmp_path):
    # The only check on the real example workbook's import: synthetic books
    # cover the importer itself. It is imported to a scratch file, never to
    # examples/example_workouts.json, which has frequencies of its own.
    book = PROJECT_ROOT / "examples" / "example_workouts.xlsx"
    imported = import_xlsx.import_workbook(book)
    out = tmp_path / "workouts.json"
    out.write_text(store.dumps(imported.document), encoding="utf-8")

    result = import_xlsx.verify(book, out, Settings())

    assert result.content == []
    assert result.plans == []
    assert result.stable
    # 3 workouts x (2 pools + none) x seeds 1-10: a lost workout or pool in
    # the workbook changes the count.
    assert result.counts["plans"] == 3 * 3 * 10
