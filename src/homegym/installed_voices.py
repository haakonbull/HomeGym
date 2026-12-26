"""The voices installed on this PC: which there are, and their names.

Windows keeps two lists of voices. The older one is what its speech interface
gives by itself; a voice added in Windows' settings often comes only in the
newer. :func:`voice_tokens` reads both, for the session, for «Hear it» and for
the editor's Settings page, so all three have the same voices.

Apart from :mod:`.speech`, which the editor loads only for a press on «Hear
it»: here nothing is spoken.
"""

# Where Windows keeps the newer list. A PC may not have it.
NEWER_VOICES = r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices"


def voice_tokens(voice, dispatch) -> list[tuple[str, object]]:
    """The voices of both lists as ``(name, token)``, the older list first and
    just as Windows gives it. A voice of the newer list that is in the older
    one too is left out, so whoever chose it before gets the same as before.

    ``voice`` is Windows' ``SAPI.SpVoice`` and ``dispatch`` what makes such an
    object. An error in the older list is raised. The newer is an extra: when
    it is missing or cannot be read, the older stands alone.
    """
    tokens = voice.GetVoices()
    older = [tokens.Item(i) for i in range(tokens.Count)]
    found = [(token.GetDescription(), token) for token in older]
    seen = {plain_name(name) for name, _token in found}
    for name, token in _newer(dispatch):
        if plain_name(name) not in seen:
            seen.add(plain_name(name))
            found.append((name, token))
    return found


def _newer(dispatch) -> list[tuple[str, object]]:
    found = []
    try:
        category = dispatch("SAPI.SpObjectTokenCategory")
        # False: the key is not made when it is missing.
        category.SetId(NEWER_VOICES, False)
        tokens = category.EnumerateTokens()
        count = tokens.Count
    except Exception:  # noqa: BLE001 (any COM failure means: no newer list)
        return found
    for i in range(count):
        try:
            token = tokens.Item(i)
            name = token.GetDescription()
            token.Id  # asked for later on, so it must be there
        except Exception:  # noqa: BLE001 (one broken voice hides no other)
            continue
        if isinstance(name, str) and name.strip():
            found.append((name, token))
    return found


def plain_name(name: str | None) -> str:
    """What the names of one voice have in common, whole or only the part
    before « - »: «Microsoft Zira Desktop - English (United States)» in the
    older list is «Microsoft Zira - English (United States)» in the newer."""
    voice, dash, language = " ".join((name or "").casefold().split()).partition(" - ")
    return voice.removesuffix(" desktop") + dash + language


def installed_voice_names() -> list[str] | None:
    """The names of the installed voices, of both lists. ``None``
    when they cannot be read: not Windows, no pywin32, or SAPI fails.

    It may be called from any thread: COM is set up for the call and let go
    of after it. Not exercised by the test suite, which replaces it.
    """
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None

    def read() -> list | None:
        # In a function of its own that never raises, so every COM object is
        # let go of when it returns, before COM itself is, below: a
        # traceback would keep this frame and its objects alive past that.
        try:
            dispatch = win32com.client.Dispatch
            voices = voice_tokens(dispatch("SAPI.SpVoice"), dispatch)
            return [name for name, _token in voices]
        except Exception:  # noqa: BLE001 (any COM failure means: no list)
            return None

    try:
        pythoncom.CoInitialize()
    except Exception:  # noqa: BLE001
        return None
    try:
        names = read()
    finally:
        pythoncom.CoUninitialize()
    if names is None:
        return None
    return [name for name in names if isinstance(name, str) and name.strip()]
