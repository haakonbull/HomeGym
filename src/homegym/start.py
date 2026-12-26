"""What the HomeGym icon on the Start menu runs, with ``pythonw``: no window.

It opens the page of the session when one runs, else the editor's
(:func:`.edit_workouts.open_homegym`). With no window an error would go unseen
and the icon would seem dead, so whatever goes wrong is shown in a message box.
Hence also the imports inside :func:`main`: this module needs nothing but
Python itself, and can say so when the rest is not complete.
"""

from __future__ import annotations

from typing import Callable

NOT_COMPLETE = (
    "HomeGym is not complete. Double-click «Install HomeGym» in the HomeGym "
    "folder: it fetches what is missing."
)


def show_box(message: str) -> None:
    import ctypes

    mb_iconerror = 0x10
    # In front of the other windows: nothing else tells that the box is there.
    mb_setforeground = 0x10000
    mb_topmost = 0x40000
    style = mb_iconerror | mb_setforeground | mb_topmost
    ctypes.windll.user32.MessageBoxW(None, message, "HomeGym", style)


def _open() -> None:
    from .edit_workouts import open_homegym
    from .settings import load_settings

    open_homegym(load_settings())


def main(
    opens: Callable[[], None] = _open, box: Callable[[str], object] | None = None
) -> int:
    from .output import use_utf8

    use_utf8()
    box = show_box if box is None else box
    try:
        opens()
    except ImportError as exc:
        # A new version needs a package that is not here yet.
        box(f"{NOT_COMPLETE}\n\n{exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - nothing else would show it
        box(f"HomeGym could not be opened.\n\n{str(exc) or type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
