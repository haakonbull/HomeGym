"""Says a name out loud through the PC's own text-to-speech.

The actual TTS engine sits behind the small :class:`SpeechEngine` interface so
tests can drop in a silent fake — nothing in the suite touches a real voice.
The real engine speaks through Windows' own SAPI5 API via pywin32, and not
through pyttsx3, whose ``runAndWait`` went permanently silent after the first
utterance, so a session announced only its first exercise.

The shipped default names no voice at all: with ``settings.voice`` set to
``None`` the program leaves whatever voice the machine itself considers default
untouched, so speech works on a stock Windows PC with exactly one installed
voice. A named voice that is not installed falls back to that same default
rather than failing, and ``settings.speech_rate`` is applied whenever set — the
shipped default is a brisk 250 words per minute.
"""

from __future__ import annotations

import math
from typing import Protocol

from .installed_voices import plain_name, voice_tokens
from .settings import Settings


NO_VOICE = "The program finds no voice on this PC, so nothing was spoken."


class VoiceError(Exception):
    """The voice cannot be used; the message says why, in plain words."""


def voice_failed(exc: Exception) -> str:
    """What went wrong with the voice, in the same words wherever it is said.
    A COM error keeps its plain words in ``excepinfo`` or ``strerror``; its
    own text is a tuple of codes."""
    if isinstance(exc, VoiceError):
        return str(exc)
    info = getattr(exc, "excepinfo", None)
    words = (info[2] if info else None) or getattr(exc, "strerror", None) or str(exc)
    reason = str(words).strip().rstrip(".") or type(exc).__name__
    return f"The voice could not be played: {reason}."


class SpeechEngine(Protocol):
    """The slice of a text-to-speech engine :class:`Speaker` needs.

    Tests implement this with a silent fake; :class:`SapiEngine` implements it
    with Windows' own SAPI5 voice.
    """

    def voices(self) -> list[tuple[str, str]]:
        """The installed voices as ``(name, id)`` pairs, never indexed by
        position: a PC may have only one, and the order says nothing."""
        ...

    def set_voice(self, voice_id: str) -> None:
        """Select the voice with this id for subsequent speech."""
        ...

    def voice_name(self) -> str:
        """The name of the voice that speaks now: the one set, else the
        machine's own."""
        ...

    def voice_language(self) -> str | None:
        """The language of the voice that speaks now, or None."""
        ...

    def set_rate(self, rate: int) -> None:
        """Set the words-per-minute speaking rate."""
        ...

    def say(self, text: str) -> None:
        """Speak ``text`` and block until it has finished."""
        ...


class Speaker:
    """Speaks a name, configured once from settings against a given engine.

    Configuration happens at construction: a named voice is matched forgivingly
    and applied if present, a missing one is left as the machine default and
    noted in ``missing_voice``, and a rate is applied only when set. After that,
    :meth:`say` is the whole of the interface the session loop uses.
    """

    # What to tell the user when the voice the settings name was not found:
    # which voice speaks in its place. None when nothing is amiss.
    missing_voice: str | None = None

    def __init__(self, engine: SpeechEngine, settings: Settings) -> None:
        self._engine = engine
        if settings.voice is not None:
            voice_id = _match_voice(settings.voice, engine.voices())
            if voice_id is not None:
                engine.set_voice(voice_id)
            else:
                # A named-but-absent voice falls back to the machine default
                # rather than failing: the engine's own is left in place.
                self.missing_voice = (
                    f"the voice '{settings.voice}' was not found on this PC; "
                    f"{_name_of(engine)} speaks instead"
                )
        if settings.speech_rate is not None:
            engine.set_rate(settings.speech_rate)

    def say(self, name: str) -> None:
        self._engine.say(name)


def make_speaker(settings: Settings, engine: SpeechEngine | None = None) -> Speaker:
    """Build a :class:`Speaker` for ``settings``.

    The real SAPI5 engine is created lazily so importing this module (and the
    package) never spins up a TTS engine; tests pass their own ``engine`` and
    the import stays cheap and headless-safe. A PC with no voice at all is
    refused there with :class:`VoiceError`.
    """
    if engine is None:
        engine = SapiEngine()
        if not engine.voices():
            raise VoiceError(NO_VOICE)
    return Speaker(engine, settings)


def _name_of(engine: SpeechEngine) -> str:
    try:
        return engine.voice_name()
    except Exception:  # noqa: BLE001 (any COM failure: a name must stop nothing)
        return "the PC's own voice"


def _match_voice(wanted: str, voices: list[tuple[str, str]]) -> str | None:
    """The id of the installed voice matching ``wanted``, or ``None``.

    Matched forgivingly — surrounding whitespace and letter case ignored — on
    the voice name first, then on the id, so ``.env`` can name a voice the way a
    person reads it. Last comes the name with or without «Desktop»: Windows' own
    pages say «Microsoft Zira» of the voice listed as «Microsoft Zira Desktop».
    ``None`` signals the caller to keep the machine default.
    """
    target = wanted.strip().casefold()
    for name, voice_id in voices:
        if name is not None and name.strip().casefold() == target:
            return voice_id
    for name, voice_id in voices:
        if name is not None and _voice_name_starts_with(name, target):
            return voice_id
    for name, voice_id in voices:
        if voice_id is not None and voice_id.strip().casefold() == target:
            return voice_id
    plain = plain_name(wanted)
    for name, voice_id in voices:
        if plain and (plain_name(name) + " - ").startswith(plain + " - "):
            return voice_id
    return None


def _voice_name_starts_with(name: str, target: str) -> bool:
    actual = name.strip().casefold()
    return actual.startswith(target + " - ")


def _language_name(code: int) -> str | None:
    """Windows' English name of a language code; None when it knows none."""
    import ctypes

    locale_senglishdisplayname = 0x72
    name = ctypes.create_unicode_buffer(128)
    found = ctypes.windll.kernel32.GetLocaleInfoW(
        code, locale_senglishdisplayname, name, len(name)
    )
    return name.value if found else None


class SapiEngine:
    """The real engine: Windows' own SAPI5 voice via pywin32. Not exercised by
    the test suite.

    ``win32com`` is imported lazily inside ``__init__`` so merely importing
    this module never creates a COM speech object. ``Speak`` blocks until the
    utterance has finished and stays audible across any number of calls — the
    property pyttsx3 lost after its first ``runAndWait``.
    """

    # pyttsx3's SAPI5 rate curve: SAPI rate 0 is ~156.63 words per minute and
    # each SAPI unit multiplies by ~1.11. It turns SPEECH_RATE, in words per
    # minute, into a SAPI rate.
    _BASELINE_WPM = 156.63
    _STEP = 1.11

    def __init__(self) -> None:
        import win32com.client

        self._dispatch = win32com.client.Dispatch
        self._voice = self._dispatch("SAPI.SpVoice")
        if not self._has_voice():
            # Windows has no voice of its own to speak with when the older
            # list is empty: then the first of the newer speaks.
            for _name, token in self._tokens()[:1]:
                self._voice.Voice = token

    def _has_voice(self) -> bool:
        try:
            return self._voice.Voice is not None
        except Exception:  # noqa: BLE001 (any COM failure means: none)
            return False

    def _tokens(self) -> list[tuple[str, object]]:
        return voice_tokens(self._voice, self._dispatch)

    def voices(self) -> list[tuple[str, str]]:
        return [(name, token.Id) for name, token in self._tokens()]

    def set_voice(self, voice_id: str) -> None:
        for _name, token in self._tokens():
            if token.Id == voice_id:
                self._voice.Voice = token
                return

    def voice_name(self) -> str:
        """The voice that speaks now: the one set, else the PC's own."""
        return self._voice.Voice.GetDescription()

    def voice_language(self) -> str | None:
        """The language of the voice that speaks now, in English, such as
        «English (United States)». None when it does not say."""
        # One or more language codes in hex, the voice's own first.
        codes = self._voice.Voice.GetAttribute("Language")
        try:
            code = int(codes.split(";")[0], 16)
        except ValueError:
            return None
        return _language_name(code)

    def set_rate(self, rate: int) -> None:
        sapi_rate = round(math.log(rate / self._BASELINE_WPM, self._STEP))
        self._voice.Rate = max(-10, min(10, sapi_rate))

    def say(self, text: str) -> None:
        self._voice.Speak(text)
