"""The editor's voice check: one sentence in the voice a session would use.

The editor imports this module only when «Hear it» is pressed, so an editor
nobody asks to speak loads no speech. The sentence goes through
:mod:`.speech`, as in a session: the same choice of voice, the same speed.
"""

from __future__ import annotations

from typing import NamedTuple

from . import speech
from .settings import Settings
from .speech import NO_VOICE, voice_failed
from .speech import VoiceError as VoiceCheckError

SENTENCE = "This is how your workout will sound."


class Spoken(NamedTuple):
    """What was heard: the name of the voice that spoke, and whether it is
    the one asked for. It is not when the settings name a voice this PC does
    not have: the PC's own voice then speaks in its place."""

    name: str
    installed: bool


def say_sentence(settings: Settings, engine: speech.SpeechEngine) -> Spoken:
    """Say the sentence, and return when it is spoken."""
    if not engine.voices():
        raise VoiceCheckError(NO_VOICE)
    speaker = speech.make_speaker(settings, engine)
    name = engine.voice_name()
    speaker.say(SENTENCE)
    return Spoken(name, speaker.missing_voice is None)


def play(settings: Settings) -> Spoken:
    """:func:`say_sentence` with Windows' own voice, from any thread: COM is
    set up for the call and let go of after it."""
    try:
        import pythoncom
    except ImportError as exc:
        raise VoiceCheckError(voice_failed(exc)) from exc
    try:
        pythoncom.CoInitialize()
    except Exception as exc:  # noqa: BLE001 (any COM failure: not spoken)
        raise VoiceCheckError(voice_failed(exc)) from exc
    try:
        spoken = _spoken(settings)
    finally:
        pythoncom.CoUninitialize()
    if isinstance(spoken, str):
        raise VoiceCheckError(spoken)
    return spoken


def _spoken(settings: Settings) -> Spoken | str:
    # What was heard, or why nothing was.
    # In a function of its own that never raises, so every COM object is let
    # go of when it returns, before COM itself is: a traceback would keep
    # this frame and its objects alive past that.
    try:
        return say_sentence(settings, speech.SapiEngine())
    except Exception as exc:  # noqa: BLE001 (any COM failure: not spoken)
        return voice_failed(exc)
