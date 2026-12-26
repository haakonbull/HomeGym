"""A fresh clone runs as it is: no settings file, no workouts.json, no Excel.

The project's tracked files are copied to tmp_path, as a clone has them, and
``--plan-only`` runs there in a process of its own, with the package from the
copy. It must show the plan from the example workout file and write nothing.
This catches a first start that again needs a settings file, a workbook or a
file Git does not carry.

Left out of the copy: the folders of local tools (``.claude``, ``.data``) and
any workbook at the root, which is the user's own and only ever read where it
is. No sound (a plan only), and a startup error is printed, never a message
box."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from homegym.settings import PROJECT_ROOT

SETTINGS_FILE = "." + "env"
LEFT_OUT_FOLDERS = (".claude", ".data")
# Runs main with the error box replaced by a line on stderr: under a test the
# console may read as hidden, and a real box would wait for a click.
RUN = (
    "import sys; from homegym import main as m; "
    "m._show_error_box = lambda message: print('[error box]', message, "
    "file=sys.stderr); print('package:', m.__file__); "
    "sys.exit(m.main(sys.argv[1:]))"
)


def tracked_files() -> list[str]:
    if shutil.which("git") is None:
        pytest.skip("git is not on PATH")
    listed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        check=True,
    )
    names = [n for n in listed.stdout.decode("utf-8").split("\0") if n]
    if not names:
        pytest.skip("not a git checkout")
    return names


def kept(name: str) -> bool:
    parts = Path(name).parts
    if parts[0] in LEFT_OUT_FOLDERS:
        return False
    if len(parts) == 1 and Path(name).suffix.lower() in {".xlsx", ".xlsm"}:
        return False
    return True


def everything(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if "__pycache__" not in p.parts
    }


@pytest.fixture
def clone(tmp_path) -> Path:
    root = tmp_path / "clone"
    for name in filter(kept, tracked_files()):
        source = PROJECT_ROOT / name
        if not source.is_file():
            continue  # tracked but gone from this checkout
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return root


def test_a_fresh_clone_plans_from_the_example_and_writes_nothing(clone):
    assert not (clone / SETTINGS_FILE).exists()
    assert not (clone / "workouts.json").exists()
    assert not (clone / "user").exists()
    assert (clone / "examples" / "example_workouts.json").is_file()
    before = everything(clone)

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"WORKOUTS_PATH", "WORKBOOK_PATH", "PYTHONPATH"}
    }
    env["PYTHONPATH"] = str(clone / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    run = subprocess.run(
        [sys.executable, "-c", RUN, "--plan-only", "--seed", "1"],
        cwd=clone,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert run.returncode == 0, run.stderr
    lines = run.stdout.splitlines()
    # The package came from the copy, not from this checkout.
    assert lines[0] == f"package: {clone / 'src' / 'homegym' / 'main.py'}"
    assert lines[1] == (
        f"note: {clone / 'user' / 'workouts.json'} is not there yet, so this plan is "
        f"from the example; the first session makes your workout file from it"
    )
    assert lines[2] == f"Workouts: {clone / 'examples' / 'example_workouts.json'}"
    assert any(line.startswith("Workout:") for line in lines)
    assert any(line.startswith("Length:") for line in lines)
    assert "[error box]" not in run.stderr
    assert everything(clone) == before
