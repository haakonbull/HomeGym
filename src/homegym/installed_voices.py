"""The names of the voices installed on this PC, for the editor's Settings page.

Apart from :mod:`.speech`, which the editor loads only for a press on «Hear
it»: here nothing is spoken, and no voice object outlives the call.
"""


def installed_voice_names() -> list[str] | None:
    """The names of the installed voices, as Windows lists them. ``None``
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
            tokens = win32com.client.Dispatch("SAPI.SpVoice").GetVoices()
            return [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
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
