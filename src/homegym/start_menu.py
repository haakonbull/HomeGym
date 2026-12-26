"""Put a HomeGym icon on the user's own Start menu, or take it away.

``Install HomeGym.bat`` does this at its end (:mod:`.install`). It makes one
shortcut in the user's own folder of programs, which needs no administrator, and
changes nothing else on the PC. The shortcut points at ``pythonw.exe`` in this folder's ``.venv`` and
runs :mod:`.start` with no window. Running it again replaces the shortcut, which
is what to do after the HomeGym folder has been moved.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable

from .output import use_utf8
from .settings import PROJECT_ROOT

SHORTCUT = "HomeGym.lnk"
ICON = Path(__file__).with_name("homegym.ico")
ARGUMENTS = "-m homegym.start"


def programs_folder() -> Path:
    """The user's own folder of programs on the Start menu, as Windows says."""
    from win32com.shell import shell

    return Path(shell.SHGetKnownFolderPath(shell.FOLDERID_Programs))


def windowless_python() -> Path:
    """``pythonw.exe`` beside the Python this runs on."""
    return Path(sys.executable).with_name("pythonw.exe")


class NotOurs(Exception):
    """A shortcut with our name that this program did not make."""


def folder_it_opens(folder: Path) -> Path | None:
    """The HomeGym folder our shortcut in ``folder`` opens now; None when there
    is no shortcut of ours there."""
    path = Path(folder) / SHORTCUT
    try:
        link = _check_ours(path)
    except NotOurs:
        return None
    return None if link is None else Path(link.GetWorkingDirectory())


def _check_ours(path: Path):
    """The shortcut at ``path``, or None when there is none. Raise
    :class:`NotOurs` when it was not made here. One made from a folder that has
    moved since is still ours."""
    import pythoncom
    from win32com.shell import shell

    if not path.exists():
        return None
    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink,
        None,
        pythoncom.CLSCTX_INPROC_SERVER,
        shell.IID_IShellLink,
    )
    try:
        link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
        ours = link.GetArguments() == ARGUMENTS
    except pythoncom.com_error:
        ours = False  # not a shortcut Windows can read
    if not ours:
        raise NotOurs(
            f"{path} is there already, and HomeGym did not make it. "
            f"Rename it or delete it, and try again."
        )
    return link


def add(folder: Path, python: Path | None = None) -> Path:
    """Make the shortcut in ``folder``, or replace our own, and return its
    path."""
    import pythoncom
    from win32com.shell import shell

    python = windowless_python() if python is None else python
    if not python.is_file():
        raise FileNotFoundError(2, "No such file", str(python))
    path = Path(folder) / SHORTCUT
    _check_ours(path)
    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink,
        None,
        pythoncom.CLSCTX_INPROC_SERVER,
        shell.IID_IShellLink,
    )
    link.SetPath(str(python))
    link.SetArguments(ARGUMENTS)
    link.SetWorkingDirectory(str(PROJECT_ROOT))
    link.SetIconLocation(str(ICON), 0)
    link.SetDescription("A spoken interval timer for strength training at home")
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), True)
    return path


def remove(folder: Path) -> bool:
    """Delete our own shortcut; False when there was none."""
    path = Path(folder) / SHORTCUT
    _check_ours(path)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def main(
    argv: list[str] | None = None, folder: Callable[[], Path] = programs_folder
) -> int:
    use_utf8()
    parser = argparse.ArgumentParser(
        prog="python -m homegym.start_menu",
        description="Put a HomeGym icon on your Start menu.",
    )
    parser.add_argument(
        "--remove", action="store_true", help="take the icon off the Start menu"
    )
    args = parser.parse_args(argv)
    try:
        if args.remove:
            there = remove(folder())
            print(
                "HomeGym is off the Start menu."
                if there
                else "HomeGym was not on the Start menu."
            )
            return 0
        add(folder())
    except Exception as exc:  # noqa: BLE001 - pywin32 has errors of its own
        print(f"error: the Start menu could not be changed: {exc}", file=sys.stderr)
        return 1
    print("HomeGym is on the Start menu now: press the Windows key and write HomeGym.")
    print("If you move the HomeGym folder, run this again from its new place.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
