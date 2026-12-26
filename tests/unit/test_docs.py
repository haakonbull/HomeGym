"""Documentation-quality invariants for the README, the manual and .env.example.

A new reader gets from clone to a running session using the README alone, so the
run command and the test command must be present, and every configuration key
must be documented in ``docs/manual.md`` with its `.env` override name.
`.env.example` is the tracked companion that documents every key in
``settings._PARSERS`` — the gitignore unignores it precisely so this contract
can be checked. These assert the invariants, not a snapshot, so ordinary
edits to the prose do not break them.
"""

from __future__ import annotations

import re

import pytest

from homegym.settings import PROJECT_ROOT, _PARSERS, Settings
from homegym.speech import make_speaker

README = PROJECT_ROOT / "README.md"
MANUAL = PROJECT_ROOT / "docs" / "manual.md"
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"


class _TwoVoices:
    """A PC with the two voices the texts name, listed as Windows lists them."""

    VOICES = [
        ("Microsoft David Desktop - English (United States)", "id-david"),
        ("Microsoft Zira Desktop - English (United States)", "id-zira"),
    ]
    chosen = None

    def voices(self):
        return self.VOICES

    def set_voice(self, voice_id):
        self.chosen = voice_id

    def set_rate(self, rate):
        pass

    def voice_name(self):
        return self.VOICES[0][0]


@pytest.mark.parametrize("path", [MANUAL, ENV_EXAMPLE], ids=lambda path: path.name)
def test_every_voice_name_in_the_texts_is_found_when_it_is_installed(path):
    # A reader copies the name as it stands: a shorter one finds no voice.
    names = re.findall(
        r"Microsoft (?:David|Mark|Zira)\b(?: Desktop)?",
        path.read_text(encoding="utf-8"),
    )
    assert "Microsoft Zira Desktop" in names
    for name in names:
        engine = _TwoVoices()
        assert make_speaker(Settings(voice=name), engine).missing_voice is None, name
        assert engine.chosen is not None


def test_readme_shows_the_run_and_test_commands():
    text = README.read_text(encoding="utf-8")
    assert "uv run python -m homegym" in text
    assert "uv run pytest" in text


def test_readme_names_both_double_click_launchers():
    # The README must guide a non-technical user to the two .bat launchers by
    # name, so they are discoverable without a terminal.
    text = README.read_text(encoding="utf-8")
    assert "Start workout" in text
    assert "Edit workouts" in text


def test_readme_warns_the_user_about_the_one_time_first_run_download():
    # The first run reaches the internet once to fetch the Python interpreter
    # and dependencies (offline every run after). The README must say to expect
    # that one-time download rather than claim the program is offline from the
    # very first click. Assert that the first run mentions a download, not the
    # exact wording.
    text = README.read_text(encoding="utf-8").lower()
    assert "first run" in text
    assert "download" in text


def test_the_files_the_readme_links_to_are_there():
    # The front page leads on to the manual and the licence and shows a picture:
    # no link may go dead when a file moves.
    text = README.read_text(encoding="utf-8")
    for name in ("docs/manual.md", "images/basement.jpg", "LICENSE"):
        assert name in text
        assert (PROJECT_ROOT / name).is_file()


def test_manual_references_the_shipped_example_workbook():
    text = MANUAL.read_text(encoding="utf-8")
    assert "examples/example_workouts.xlsx" in text


def test_manual_documents_every_env_override_key():
    text = MANUAL.read_text(encoding="utf-8")
    for key in _PARSERS:
        assert key in text, f"docs/manual.md does not document the {key} override"


def test_env_example_exists_and_documents_every_key():
    assert ENV_EXAMPLE.exists(), ".env.example must be tracked (gitignore unignores it)"
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for key in _PARSERS:
        assert key in text, f".env.example does not cover the {key} key"
