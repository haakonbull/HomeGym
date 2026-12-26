"""Speaking a name, with the engine replaced by a silent fake.

Every test here drives :class:`Speaker` through a :class:`FakeEngine`, so the
suite asserts the voice/rate contract without a real voice ever making a sound.
"""

from __future__ import annotations

import pytest

from homegym.settings import Settings
from homegym.speech import SapiEngine as _RealEngine
from homegym.speech import Speaker, make_speaker


class FakeEngine:
    """A silent stand-in for the real engine, recording what it was told."""

    def __init__(self, voices=()):
        self._voices = list(voices)
        self.voice_id = None
        self.rate = None
        self.said = []

    def voices(self):
        return list(self._voices)

    def set_voice(self, voice_id):
        self.voice_id = voice_id

    def voice_name(self):
        return next(n for n, own in self._voices if self.voice_id in (None, own))

    def set_rate(self, rate):
        self.rate = rate

    def say(self, text):
        self.said.append(text)


def test_say_speaks_the_name_through_the_engine():
    engine = FakeEngine()
    Speaker(engine, Settings()).say("deadlift")
    assert engine.said == ["deadlift"]


def test_default_voice_none_leaves_the_machine_default_untouched():
    engine = FakeEngine(voices=[("Zira", "id-zira")])
    Speaker(engine, Settings(voice=None))
    assert engine.voice_id is None  # never asked the engine to change voice


def test_named_voice_is_matched_and_selected():
    engine = FakeEngine(voices=[("Microsoft David", "id-david"), ("Zira", "id-zira")])
    Speaker(engine, Settings(voice="Zira"))
    assert engine.voice_id == "id-zira"


def test_windows_desktop_voice_short_name_matches_installed_long_name():
    engine = FakeEngine(
        voices=[
            (
                "Microsoft David Desktop - English (United States)",
                "id-david",
            )
        ]
    )
    Speaker(engine, Settings(voice="Microsoft David Desktop"))
    assert engine.voice_id == "id-david"


@pytest.mark.parametrize("wanted", ["  zira  ", "ZIRA", "id-zira"])
def test_voice_match_is_forgiving_on_case_whitespace_and_id(wanted):
    engine = FakeEngine(voices=[("Zira", "id-zira")])
    Speaker(engine, Settings(voice=wanted))
    assert engine.voice_id == "id-zira"


def test_absent_named_voice_falls_back_to_default_without_failing():
    engine = FakeEngine(voices=[("Zira", "id-zira")])
    speaker = Speaker(engine, Settings(voice="Some Voice Not Installed"))
    assert engine.voice_id is None  # fell back rather than raising
    assert speaker.missing_voice == (
        "the voice 'Some Voice Not Installed' was not found on this PC; "
        "Zira speaks instead"
    )


def test_a_voice_that_cannot_be_named_stops_nothing():
    # No voice at all: the fake then raises when it is asked for a name.
    speaker = Speaker(FakeEngine(), Settings(voice="Zira"))
    assert speaker.missing_voice == (
        "the voice 'Zira' was not found on this PC; the PC's own voice speaks instead"
    )


@pytest.mark.parametrize("voice", [None, "zira"])
def test_nothing_is_said_of_a_voice_that_is_there(voice):
    engine = FakeEngine(voices=[("Zira", "id-zira")])
    assert Speaker(engine, Settings(voice=voice)).missing_voice is None


@pytest.mark.parametrize(
    "rate, expected", [(None, None), (180, 180)], ids=["unset", "set"]
)
def test_rate_applied_only_when_set(rate, expected):
    engine = FakeEngine()
    Speaker(engine, Settings(speech_rate=rate))
    assert engine.rate == expected


def test_make_speaker_uses_the_injected_engine():
    engine = FakeEngine()
    speaker = make_speaker(Settings(), engine=engine)
    speaker.say("prepare")
    assert isinstance(speaker, Speaker)
    assert engine.said == ["prepare"]


def test_no_test_can_reach_the_real_voice(_never_real_speech):
    # tests/conftest.py: with no engine of its own, a speaker would get the
    # real one. The try is refused, and noted so the test would fail.
    with pytest.raises(AssertionError, match="a test must never speak out loud"):
        make_speaker(Settings())
    assert _never_real_speech == ["the real voice"]
    _never_real_speech.clear()


def test_no_test_can_reach_windows_voice_past_the_engine(_never_real_speech):
    # _RealEngine was imported before the guard was up, as another module's
    # could be: Windows' own voice is refused too.
    client = pytest.importorskip("win32com.client")
    for reach in (_RealEngine, lambda: client.Dispatch("sapi.spvoice")):
        with pytest.raises(AssertionError, match="a test must never speak out loud"):
            reach()
    assert _never_real_speech == ["Windows' SAPI.SpVoice", "Windows' sapi.spvoice"]
    _never_real_speech.clear()
