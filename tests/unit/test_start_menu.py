"""The shortcut on the Start menu, made in a folder of the test's own. The user's
real Start menu is never asked for (conftest guards it)."""

from __future__ import annotations

import struct
import sys

import pytest

from homegym import start, start_menu
from homegym.settings import PROJECT_ROOT

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")


def read(path):
    """The shortcut as Windows reads it."""
    import pythoncom
    from win32com.shell import shell

    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink,
        None,
        pythoncom.CLSCTX_INPROC_SERVER,
        shell.IID_IShellLink,
    )
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
    return {
        "target": link.GetPath(0)[0],
        "arguments": link.GetArguments(),
        "folder": link.GetWorkingDirectory(),
        "icon": link.GetIconLocation()[0],
    }


@pytest.fixture
def python(tmp_path):
    path = tmp_path / "Min mappe Ł" / "pythonw.exe"
    path.parent.mkdir()
    path.touch()
    return path


def test_the_shortcut_runs_the_start_module_with_no_window(tmp_path, python):
    # A folder with a space and a letter outside the Windows code page.
    path = start_menu.add(tmp_path, python)
    assert path == tmp_path / "HomeGym.lnk"
    found = read(path)
    assert found["target"].lower() == str(python).lower()
    assert found["arguments"] == f"-m {start.__name__}"
    assert found["folder"] == str(PROJECT_ROOT)
    assert found["icon"] == str(start_menu.ICON)


def test_by_default_it_is_the_pythonw_of_this_folder():
    python = start_menu.windowless_python()
    assert python.name == "pythonw.exe"
    assert python.is_file()


def test_a_second_time_replaces_it(tmp_path, python):
    start_menu.add(tmp_path, python)
    moved = tmp_path / "pythonw.exe"
    moved.touch()
    path = start_menu.add(tmp_path, moved)
    assert read(path)["target"].lower() == str(moved).lower()
    assert [p.name for p in tmp_path.glob("*.lnk")] == ["HomeGym.lnk"]


def test_it_says_which_folder_the_shortcut_opens(tmp_path, python, monkeypatch):
    assert start_menu.folder_it_opens(tmp_path) is None
    old = tmp_path / "Gammel mappe Ł"  # gone since, and still told
    monkeypatch.setattr(start_menu, "PROJECT_ROOT", old)
    path = start_menu.add(tmp_path, python)
    assert start_menu.folder_it_opens(tmp_path) == old
    path.write_bytes(b"no shortcut")
    assert start_menu.folder_it_opens(tmp_path) is None


@pytest.fixture
def not_ours(tmp_path):
    """Another program's shortcut with our name."""
    import pythoncom
    from win32com.shell import shell

    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink,
        None,
        pythoncom.CLSCTX_INPROC_SERVER,
        shell.IID_IShellLink,
    )
    link.SetPath(sys.executable)
    link.SetArguments("-m other")
    path = tmp_path / "HomeGym.lnk"
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), True)
    return path


@pytest.mark.parametrize("args", [[], ["--remove"]])
def test_a_shortcut_someone_else_made_is_left_alone(not_ours, args, capsys):
    before = not_ours.read_bytes()
    assert start_menu.main(args, folder=lambda: not_ours.parent) == 1
    assert "HomeGym did not make it" in capsys.readouterr().err
    assert not_ours.read_bytes() == before


def test_a_file_that_is_no_shortcut_is_left_alone(tmp_path, python):
    path = tmp_path / "HomeGym.lnk"
    path.write_bytes(b"something else")
    for change in (
        lambda: start_menu.add(tmp_path, python),
        lambda: start_menu.remove(tmp_path),
    ):
        with pytest.raises(start_menu.NotOurs):
            change()
    assert path.read_bytes() == b"something else"


def test_one_of_ours_from_a_folder_that_is_gone_can_go(tmp_path, python):
    start_menu.add(tmp_path, python)
    python.unlink()
    python.parent.rmdir()
    assert start_menu.remove(tmp_path) is True


def test_a_python_that_is_not_there_makes_no_shortcut(tmp_path):
    with pytest.raises(FileNotFoundError):
        start_menu.add(tmp_path, tmp_path / "gone" / "pythonw.exe")
    assert list(tmp_path.iterdir()) == []


def test_removing_it_takes_only_the_shortcut(tmp_path, python, capsys):
    start_menu.add(tmp_path, python)
    other = tmp_path / "Other.lnk"
    other.touch()
    assert start_menu.main(["--remove"], folder=lambda: tmp_path) == 0
    assert "off the Start menu" in capsys.readouterr().out
    assert not (tmp_path / "HomeGym.lnk").exists() and other.exists()
    assert start_menu.main(["--remove"], folder=lambda: tmp_path) == 0
    assert "was not on the Start menu" in capsys.readouterr().out


def test_the_command_says_where_to_find_it(tmp_path, capsys):
    assert start_menu.main([], folder=lambda: tmp_path) == 0
    assert (tmp_path / "HomeGym.lnk").is_file()
    assert "write HomeGym" in capsys.readouterr().out


def test_an_error_is_said_and_is_not_a_crash(tmp_path, capsys):
    # Windows refuses to write it: here the folder is not there.
    assert start_menu.main([], folder=lambda: tmp_path / "gone") == 1
    assert "error: the Start menu could not be changed" in capsys.readouterr().err


def test_the_users_own_start_menu_is_out_of_reach_for_a_test():
    with pytest.raises(AssertionError):
        start_menu.programs_folder()


def test_the_icon_holds_the_sizes_windows_asks_for():
    data = start_menu.ICON.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind) == (0, 1)
    sizes = [data[6 + 16 * n] or 256 for n in range(count)]
    assert sizes == [16, 32, 48, 256]
