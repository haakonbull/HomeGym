"""Windows' two lists of voices, read as one.

Windows is a fake here: no test asks it for a voice, and none speaks.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import types
from pathlib import Path

import pytest

from homegym import editor_page, speech, voice_check
from homegym.installed_voices import NEWER_VOICES, voice_tokens
from homegym.settings import PROJECT_ROOT, Settings

# Taken before tests/conftest.py puts its guards in their place.
from homegym.installed_voices import installed_voice_names as _read_names
from homegym.speech import SapiEngine as _Engine

US = "English (United States)"
DAVID_OLD = f"Microsoft David Desktop - {US}"
ZIRA_OLD = f"Microsoft Zira Desktop - {US}"
DAVID_NEW = f"Microsoft David - {US}"
MARK = f"Microsoft Mark - {US}"
ZIRA_NEW = f"Microsoft Zira - {US}"
JON = "Microsoft Jon - Norwegian (Bokmål)"
NO_ID = "Microsoft Broken - English (Canada)"


class Token:
    def __init__(self, name, where):
        self._name = name
        self._where = where

    @property
    def Id(self):
        if self._name == NO_ID:
            raise OSError("no id")
        return f"{self._where}\\{self._name}"

    def GetDescription(self):
        if isinstance(self._name, Exception):
            raise self._name
        return self._name


class Tokens:
    def __init__(self, names, where):
        self._tokens = [Token(name, where) for name in names]
        self.Count = len(self._tokens)

    def Item(self, i):
        return self._tokens[i]


class Windows:
    """The older and the newer list. An exception in place of the newer list,
    or of a name in it, is raised when it is read."""

    def __init__(self, older, newer, fails_at="SetId"):
        self.older, self.newer, self.fails_at = older, newer, fails_at
        self.spoken = []
        self.asked = []
        self.cannot_speak = ()

    def dispatch(self, program):
        if program == "SAPI.SpVoice":
            return Voice(self)
        assert program == "SAPI.SpObjectTokenCategory"
        self._fail("Dispatch")
        return types.SimpleNamespace(SetId=self._set_id, EnumerateTokens=self._newer)

    def _fail(self, where):
        if isinstance(self.newer, Exception) and self.fails_at == where:
            raise self.newer

    def _set_id(self, where, make_it):
        self.asked.append((where, make_it))
        self._fail("SetId")

    def _newer(self):
        self._fail("EnumerateTokens")
        return Tokens(self.newer, "new")


class Voice:
    def __init__(self, windows):
        self._windows = windows
        self.Voice = Tokens(windows.older[:1], "old").Item(0) if windows.older else None
        self.Rate = 0

    def GetVoices(self):
        if isinstance(self._windows.older, Exception):
            raise self._windows.older
        return Tokens(self._windows.older, "old")

    def Speak(self, text):
        if self.Voice.GetDescription() in self._windows.cannot_speak:
            raise RuntimeError("No such file")
        self._windows.spoken.append((self.Voice.Id, text))


def names(windows):
    voice = windows.dispatch("SAPI.SpVoice")
    return [name for name, _token in voice_tokens(voice, windows.dispatch)]


@pytest.fixture
def pc(monkeypatch):
    """A PC with two voices in the older list, and four in the newer."""
    client = pytest.importorskip("win32com.client")
    windows = Windows([DAVID_OLD, ZIRA_OLD], [DAVID_NEW, MARK, ZIRA_NEW, JON])
    monkeypatch.setattr(client, "Dispatch", windows.dispatch)
    monkeypatch.setattr(speech, "SapiEngine", _Engine)
    return windows


def test_the_older_list_comes_first_and_a_voice_in_both_stands_once():
    windows = Windows([ZIRA_OLD, DAVID_OLD], [DAVID_NEW, MARK, ZIRA_NEW, JON])
    assert names(windows) == [ZIRA_OLD, DAVID_OLD, MARK, JON]


def test_a_voice_only_in_the_newer_list_is_there_also_beside_its_namesake():
    # The same name in another language is another voice.
    other = "Microsoft Zira Desktop - English (Canada)"
    assert names(Windows([other], [ZIRA_NEW, ZIRA_NEW])) == [other, ZIRA_NEW]
    assert names(Windows([], [JON])) == [JON]


def test_the_newer_list_is_read_and_never_made():
    windows = Windows([ZIRA_OLD], [JON])
    names(windows)
    assert windows.asked == [(NEWER_VOICES, False)]


@pytest.mark.parametrize("where", ["Dispatch", "SetId", "EnumerateTokens"])
def test_with_no_newer_list_the_older_stands_alone(where):
    windows = Windows([DAVID_OLD, ZIRA_OLD], OSError("no such key"), where)
    assert names(windows) == [DAVID_OLD, ZIRA_OLD]


def test_a_newer_voice_with_no_name_or_no_id_hides_no_other():
    windows = Windows([ZIRA_OLD], [OSError("broken"), None, " ", NO_ID, JON])
    assert names(windows) == [ZIRA_OLD, JON]


def test_an_older_list_that_cannot_be_read_is_an_error_as_before(pc):
    engine = _Engine()
    pc.older = OSError("no voices")
    with pytest.raises(OSError, match="no voices"):
        engine.voices()


def test_the_editors_list_and_the_sessions_are_the_same(pc):
    pytest.importorskip("pythoncom")
    expected = [DAVID_OLD, ZIRA_OLD, MARK, JON]
    assert _read_names() == expected
    assert [name for name, _id in _Engine().voices()] == expected


@pytest.mark.parametrize(
    "wanted, speaks",
    [
        (None, f"old\\{DAVID_OLD}"),
        # What could be chosen before gives the same voice as before.
        ("Microsoft Zira Desktop", f"old\\{ZIRA_OLD}"),
        (ZIRA_OLD, f"old\\{ZIRA_OLD}"),
        (f"old\\{ZIRA_OLD}", f"old\\{ZIRA_OLD}"),
        ("microsoft jon", f"new\\{JON}"),
        (JON, f"new\\{JON}"),
        ("Microsoft Mark", f"new\\{MARK}"),
        # Not on this PC: its own voice, as before.
        ("Microsoft Hazel", f"old\\{DAVID_OLD}"),
    ],
)
def test_the_voice_in_the_settings_speaks(pc, wanted, speaks):
    speaker = speech.make_speaker(Settings(voice=wanted))
    speaker.say("squats")
    assert pc.spoken == [(speaks, "squats")]
    assert (speaker.missing_voice is None) == (wanted != "Microsoft Hazel")


def test_hear_it_plays_a_voice_of_the_newer_list(pc):
    pytest.importorskip("pythoncom")
    assert voice_check.play(Settings(voice="Microsoft Jon")) == (JON, True)
    assert pc.spoken == [(f"new\\{JON}", voice_check.SENTENCE)]


def test_a_newer_voice_that_cannot_speak_is_told_and_not_silent(pc):
    # The same way as any voice that fails: the error comes out.
    pytest.importorskip("pythoncom")
    pc.cannot_speak = (JON,)
    settings = Settings(voice="Microsoft Jon")
    with pytest.raises(RuntimeError, match="No such file"):
        speech.make_speaker(settings).say("squats")
    with pytest.raises(voice_check.VoiceCheckError) as raised:
        voice_check.play(settings)
    assert str(raised.value) == "The voice could not be played: No such file."
    assert pc.spoken == []


def test_the_page_and_the_manual_say_what_to_do_when_a_voice_does_not_show():
    page = Path(editor_page.__file__).read_text(encoding="utf-8")
    assert "A new voice does not show? Stop HomeGym with the ✕" in page
    assert "«Choosing a voice» in docs/manual.md" in page
    manual = (PROJECT_ROOT / "docs" / "manual.md").read_text(encoding="utf-8")
    assert "### Choosing a voice" in manual
    assert "**When a voice you installed does not show**" in manual


@pytest.mark.parametrize("wanted", [None, "Microsoft Hazel"])
def test_with_an_empty_older_list_the_first_of_the_newer_speaks(pc, wanted):
    # Windows then has no voice of its own.
    pytest.importorskip("pythoncom")
    pc.older = []
    pc.newer = [MARK, JON]
    settings = Settings(voice=wanted)
    speech.make_speaker(settings).say("squats")
    assert pc.spoken == [(f"new\\{MARK}", "squats")]
    assert voice_check.play(settings) == (MARK, wanted is None)


def test_with_no_voice_in_either_list_it_is_said(pc):
    pc.older = pc.newer = []
    with pytest.raises(speech.VoiceError) as raised:
        speech.make_speaker(Settings())
    assert str(raised.value) == speech.NO_VOICE


def test_windows_failing_to_give_its_own_voice_is_as_having_none(pc, monkeypatch):
    class Fails(Voice):
        """Raises when it is asked for a voice before one is set."""

        chosen = None

        @property
        def Voice(self):
            if self.chosen is None:
                raise OSError("no voice")
            return self.chosen

        @Voice.setter
        def Voice(self, token):
            self.chosen = token

    pc.older = []
    monkeypatch.setitem(globals(), "Voice", Fails)
    speech.make_speaker(Settings()).say("squats")
    assert pc.spoken == [(f"new\\{DAVID_NEW}", "squats")]


BOTH = (DAVID_OLD, ZIRA_OLD, MARK, JON)
MATCHES = [
    # What Windows' own pages call the voices of the older list.
    ("Microsoft Zira", BOTH, ZIRA_OLD),
    (" microsoft  DAVID ", BOTH, DAVID_OLD),
    (ZIRA_NEW, BOTH, ZIRA_OLD),
    # The older name on a PC that has the voice only in the newer list.
    ("Microsoft Zira Desktop", (MARK, ZIRA_NEW), ZIRA_NEW),
    # The name as it stands goes before the likeness.
    ("Microsoft Zira", (ZIRA_OLD, ZIRA_NEW), ZIRA_NEW),
    ("Microsoft Jon", BOTH, JON),
    # A part of a name is no name.
    ("Microsoft", BOTH, None),
    ("Zira", BOTH, None),
    ("Desktop", BOTH, None),
    ("Microsoft Zira - English (Canada)", BOTH, None),
]


@pytest.mark.parametrize("wanted, voices, found", MATCHES)
def test_a_voice_is_found_with_or_without_desktop(wanted, voices, found):
    assert speech._match_voice(wanted, [(name, name) for name in voices]) == found


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_finds_the_same_voice_as_a_session():
    page = Path(editor_page.__file__).read_text(encoding="utf-8")
    start = page.index("const plainVoice =")
    code = page[start : page.index("async function loadVoices()", start)]
    cases = [[wanted, voices] for wanted, voices, _found in MATCHES]
    # Escaped to plain ASCII by json, so no console encoding is in the way.
    script = (
        f"let voiceNames;\n{code}\n"
        f"const found = {json.dumps(cases)}.map(([wanted, voices]) =>"
        " { voiceNames = voices; const v = voiceMatch(wanted);"
        " return v === null ? null : voices.indexOf(v); });\n"
        "console.log(JSON.stringify(found));"
    )
    ran = subprocess.run(
        ["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8"
    )
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == [
        None if found is None else voices.index(found)
        for _wanted, voices, found in MATCHES
    ]
