"""Git ignores what the tools leave beside a workout file in the root, and
still sees the examples that are tracked. Only names are asked about: no
file is made, and ``--no-index`` keeps the answer from what is tracked."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from homegym.settings import PROJECT_ROOT

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

LEFT_BESIDE_A_WORKOUT_FILE = [
    "workouts.json",
    "workouts.json.before-tidy.bak",  # tidy_workouts
    "workouts.json.schema3.bak",  # convert_schema4
    "workouts.json.schema3-20261222-140700.bak",  # an earlier one set aside
    "workouts.json.schema3-20261222-140700-2.bak",
    "workouts.backup-20261222-140700.json",  # every write
    "workouts.json.k2j4h1.tmp",  # a write under way
    # A WORKOUTS_PATH with another name in the root.
    "mine.json.before-tidy.bak",
    "mine.json.schema3.bak",
    "mine.backup-20261222-140700.json",
]

STILL_SEEN = [
    "examples/example_workouts.json",
    "examples/example_workouts.xlsx",
    "src/homegym/tidy_workouts.py",
]


def _ignored(names: list[str]) -> set[str]:
    done = subprocess.run(
        ["git", "check-ignore", "--no-index", "--", *names],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert done.returncode in (0, 1), done.stderr  # 1: none ignored
    return set(done.stdout.splitlines())  # a name may hold a space


def test_what_the_tools_leave_beside_a_workout_file_is_ignored():
    assert _ignored(LEFT_BESIDE_A_WORKOUT_FILE) == set(LEFT_BESIDE_A_WORKOUT_FILE)


def test_the_tracked_examples_and_code_are_still_seen():
    assert _ignored(STILL_SEEN) == set()


def test_a_workbook_in_the_root_is_ignored_and_the_ignore_file_is_not():
    # Someone's own workbook in the project root is never added, whatever its
    # name; the example workbook, one folder down, still is.
    root_workbooks = ["mine.xlsx", "my workouts-ver2.xlsx", "~$mine.xlsx"]
    assert _ignored(root_workbooks) == set(root_workbooks)
    # The ignore file itself must be added by a fresh `git add .`.
    assert _ignored([".gitignore", "examples/example_workouts.xlsx"]) == set()


def test_a_json_file_in_the_root_is_ignored_whatever_its_name():
    # A test file opened with --path, or a copy of the workout file, is the
    # user's own; the example, one folder down, is still added.
    own = ["test-workouts.json", "mine.json", "test-workouts.json.k2j4h1.tmp"]
    assert _ignored(own) == set(own)
    assert _ignored(["examples/example_workouts.json"]) == set()


def test_no_tracked_file_in_the_root_is_ignored():
    # A rule for the root must not catch a file the repo itself keeps there.
    tracked = subprocess.run(
        ["git", "ls-files"], capture_output=True, text=True, cwd=PROJECT_ROOT
    )
    if tracked.returncode != 0:
        pytest.skip("not a git checkout")
    in_root = [name for name in tracked.stdout.splitlines() if "/" not in name]
    assert in_root, "no tracked files found in the root"
    assert _ignored(in_root) == set()


def test_what_the_editor_leaves_beside_the_example_file_is_ignored():
    left = [
        "examples/settings.json",
        "examples/settings.backup-20261223-101500.json",
        "examples/settings.json.k2j4h1.tmp",
        "examples/example_workouts.settings.json",
        "examples/example_workouts.settings.backup-20261223-101500.json",
        "examples/example_workouts.settings.json.k2j4h1.tmp",
        "examples/example_workouts.session_log.sqlite3",
        "examples/example_workouts.session_log.sqlite3.lock",
        "examples/example_workouts.backup-20261223-101500.json",
        "examples/example_workouts.json.k2j4h1.tmp",
        "examples/example_workouts.json.before-tidy.bak",
        "examples/example_workouts.json.schema3.bak",
        "examples/example_workouts.json.schema3-20261223-101500.bak",
    ]
    assert _ignored(left) == set(left)
    # The same two by name beside a file in the root.
    in_root = ["mine.settings.json", "mine.session_log.sqlite3"]
    assert _ignored(in_root) == set(in_root)


def test_no_tracked_example_is_ignored():
    tracked = subprocess.run(
        ["git", "ls-files", "examples"],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    if tracked.returncode != 0:
        pytest.skip("not a git checkout")
    examples = tracked.stdout.splitlines()
    assert "examples/example_workouts.json" in examples
    assert "examples/example_workouts.xlsx" in examples
    assert _ignored(examples) == set()


def test_the_users_own_folder_is_ignored_whatever_is_in_it():
    own = [
        "user/workouts.json",
        "user/workouts.backup-20261223-101500.json",
        "user/workouts.json.before-tidy.bak",
        "user/settings.json",
        "user/settings.backup-20261223-101500.json",
        "user/session_log.sqlite3",
        "user/session_log.sqlite3-journal",
        "user/notes.txt",
    ]
    assert _ignored(own) == set(own)


def test_a_training_log_is_ignored_wherever_it_is():
    # SQLite keeps a journal or a write-ahead log beside an open database, and
    # each of them can hold rows of the log itself.
    ends = ["", "-journal", "-wal", "-shm", ".lock"]
    folders = ["", "user/", "examples/", "docs/", "somewhere/else/"]
    logs = [f"{folder}session_log.sqlite3{end}" for folder in folders for end in ends]
    logs += [f"old.{kind}{end}" for kind in ("db", "sqlite") for end in ends[:4]]
    assert _ignored(logs) == set(logs)


def test_what_belongs_to_one_machine_is_ignored():
    local = [
        ".env",
        ".env.local",
        ".claude/settings.local.json",
        ".claude/agents/mine.md",
        ".claude/skills/mine/SKILL.md",
        ".data/notes.db",
        ".localonly/notes.md",
        "last_silent_workout.log",
        "last_editor.log",
    ]
    assert _ignored(local) == set(local)
    assert _ignored([".env.example"]) == set()  # the template is tracked


def test_only_the_picture_the_readme_shows_is_seen_among_the_images():
    # basement.png is the large original: it would stay in every clone.
    kept_out = ["images/basement.png", "images/another-photo.jpg"]
    assert _ignored(kept_out) == set(kept_out)
    assert _ignored(["images/basement.jpg"]) == set()
