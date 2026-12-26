"""``settings.json``: the five settings in a file of their own beside the
workout file.

Without the file, or with a value left out, a run is exactly as before: the
program's own value holds, and nothing is written. A value `.env` also sets
stays as `.env` has it, and startup says so in one line. Nothing here speaks
or touches the real session log: every file is in ``tmp_path``.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

import homegym.main as main_module
from homegym import settings_json, store
from homegym.content import MalformedWorkbookError
from homegym.main import main
from homegym.settings import (
    FILE_SETTINGS,
    PROJECT_ROOT,
    Settings,
    load_settings,
    with_file_settings,
)


@pytest.fixture(autouse=True)
def _no_real_error_boxes(monkeypatch):
    monkeypatch.setattr(main_module, "_show_error_box", lambda message: None)


def document(**overrides):
    doc = {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "none"},
        "pools": {"exercises": [{"name": "squat", "time": "3:00"}]},
        "exercise_sets": [
            # «jump» has no time here and none in the pool: the fallback. It is not
            # last, since the last one does not get its whole time.
            {"name": "Legs", "rows": [{"name": "jump"}, {"name": "squat"}]},
        ],
        "stretch_sets": [],
    }
    doc.update(overrides)
    return doc


ALL = {
    "fallback_interval": "4:00",
    "default_exercise_time": 45,
    "allow_stretches_after_last_exercise": False,
    "voice": " Zira ",
    "speech_rate": 180,
}


def write_settings(folder, written) -> None:
    (folder / "settings.json").write_text(json.dumps(written), encoding="utf-8")


# --- Where it is ------------------------------------------------------------------


def test_it_is_found_beside_the_workout_file(tmp_path):
    assert settings_json.beside(tmp_path / "workouts.json") == (
        tmp_path / "settings.json"
    )
    assert settings_json.beside(tmp_path / "WORKOUTS.json") == (
        tmp_path / "settings.json"
    )
    # Any other file has its own, by its name.
    assert settings_json.beside(tmp_path / "Mine.JSON") == (
        tmp_path / "Mine.settings.json"
    )


def test_a_workbook_has_none_and_neither_has_a_file_with_that_name(tmp_path):
    assert settings_json.beside(tmp_path / "workouts.xlsx") is None
    assert settings_json.beside(tmp_path / "Settings.json") is None
    assert settings_json.beside(tmp_path / "mine.settings.json") is None


@pytest.mark.parametrize("place", ["user", "."])
@pytest.mark.parametrize("name", ["workouts", "test-only-not-there"])
def test_the_projects_own_folders_have_none_in_a_test(place, name):
    # tests/conftest.py: the user's settings are never read or written, in user/
    # or in the root, nor those of another file there.
    folder = PROJECT_ROOT / place
    assert settings_json.beside(folder / f"{name}.json") is None
    prefix = "" if name == "workouts" else f"{name}."
    with pytest.raises(AssertionError) as raised:
        store.write_atomically(folder / f"{prefix}settings.json", "{}\n")
    assert str(raised.value) == "a test must never write the user's settings.json"
    assert settings_json.read_values(None) == {}


# --- The file ---------------------------------------------------------------------


def test_no_file_means_no_values_and_none_is_made(tmp_path):
    assert settings_json.read_values(tmp_path / "settings.json") == {}
    assert list(tmp_path.iterdir()) == []


def test_an_empty_object_means_no_values(tmp_path):
    write_settings(tmp_path, {})
    assert settings_json.read_values(tmp_path / "settings.json") == {}


def test_every_value_is_read_as_the_settings_field_it_is(tmp_path):
    write_settings(tmp_path, ALL)
    values = settings_json.read_values(tmp_path / "settings.json")
    assert values == {
        "fallback_interval": dt.timedelta(minutes=4),
        "default_exercise_time": dt.timedelta(seconds=45),
        "allow_stretches_after_last_exercise": False,
        "voice": "Zira",
        "speech_rate": 180,
    }
    # Each is a field of Settings, with a key the settings file of the PC knows.
    assert set(values) == set(FILE_SETTINGS) == set(settings_json.KEYS)
    Settings(**values)


def test_a_byte_order_mark_is_read_past(tmp_path):
    (tmp_path / "settings.json").write_text(
        '{"speech_rate": 180}', encoding="utf-8-sig"
    )
    assert settings_json.read_values(tmp_path / "settings.json") == {"speech_rate": 180}


@pytest.mark.parametrize(
    "written, message",
    [
        ({"fallback_interval": "soon"}, ", fallback_interval: expected a time"),
        ({"fallback_interval": 0}, ", fallback_interval: must be above zero"),
        ({"fallback_interval": "0:00"}, ", fallback_interval: must be above zero"),
        ({"default_exercise_time": 1.5}, ", default_exercise_time: expected a time"),
        ({"default_exercise_time": True}, ", default_exercise_time: expected a time"),
        (
            {"allow_stretches_after_last_exercise": "yes"},
            ", allow_stretches_after_last_exercise: expected true or false",
        ),
        ({"voice": ""}, ", voice: expected the name of a voice"),
        ({"voice": 3}, ", voice: expected the name of a voice"),
        ({"speech_rate": 0}, ", speech_rate: expected a whole number"),
        ({"speech_rate": "250"}, ", speech_rate: expected a whole number"),
        ({"speech_rate": 250.0}, ", speech_rate: expected a whole number"),
        ({"speech_rate": True}, ", speech_rate: expected a whole number"),
        ({"voice": None}, ": 'voice' is null"),
        ({"webview_port": 80}, ": unknown field 'webview_port'"),
        ({"session_log_path": "x"}, ": unknown field 'session_log_path'"),
        ([], ": expected an object"),
    ],
)
def test_a_bad_value_is_refused_with_the_file_and_the_field(tmp_path, written, message):
    write_settings(tmp_path, written)
    path = tmp_path / "settings.json"
    with pytest.raises(MalformedWorkbookError) as raised:
        settings_json.read_values(path)
    assert f"{path}{message}" in str(raised.value)


def test_text_that_is_not_json_names_the_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(MalformedWorkbookError) as raised:
        settings_json.read_values(path)
    assert str(path) in str(raised.value)


def test_the_keys_are_written_in_one_order():
    text = settings_json.dumps(dict(reversed(list(ALL.items()))))
    assert list(json.loads(text)) == list(ALL)
    assert text.endswith("}\n")
    assert settings_json.dumps({}) == "{}\n"
    assert settings_json.dumps({"voice": "Zoë"}) == '{\n  "voice": "Zoë"\n}\n'


def test_the_workout_file_holds_no_settings():
    with pytest.raises(MalformedWorkbookError, match="unknown field 'settings'"):
        store.raw_sets(document(settings={"speech_rate": 180}))


# --- Applying them ----------------------------------------------------------------


def test_no_values_leave_the_settings_as_they_are(tmp_path):
    settings = Settings()
    same, notes = with_file_settings(settings, {}, tmp_path / "settings.json")
    assert same is settings
    assert notes == []


def test_the_files_values_replace_the_programs_own_and_the_file_is_named(tmp_path):
    values = settings_json.check(ALL)
    path = tmp_path / "settings.json"
    settings, notes = with_file_settings(Settings(), values, path)
    assert notes == [f"Settings: {path}"]
    assert settings.fallback_interval == dt.timedelta(minutes=4)
    assert settings.default_exercise_time == dt.timedelta(seconds=45)
    assert settings.allow_stretches_after_last_exercise is False
    assert settings.voice == "Zira"
    assert settings.speech_rate == 180
    # Nothing else moves.
    assert settings.webview_port == Settings().webview_port
    assert settings.session_log_path == Settings().session_log_path


def test_the_settings_file_of_the_pc_wins_and_one_note_says_so(tmp_path):
    env_file = tmp_path / "settings-file"
    env_file.write_text("FALLBACK_INTERVAL_SECONDS=100\n", encoding="utf-8")
    path = tmp_path / "settings.json"
    settings, notes = with_file_settings(
        load_settings(env_file), settings_json.check(ALL), path
    )
    assert settings.fallback_interval == dt.timedelta(seconds=100)
    # The ones it does not set still come from settings.json.
    assert settings.speech_rate == 180
    assert notes == [
        f"Settings: {path}",
        "note: .env sets FALLBACK_INTERVAL_SECONDS, so the value of "
        "settings.json for it is not used",
    ]


def test_it_wins_also_at_its_default_value(tmp_path):
    # SPEECH_RATE=250 is the default written out: still that file's word.
    env_file = tmp_path / "settings-file"
    env_file.write_text("SPEECH_RATE=250\nVOICE=David\n", encoding="utf-8")
    settings, notes = with_file_settings(
        load_settings(env_file),
        settings_json.check({"voice": "Zira", "speech_rate": 180}),
        tmp_path / "settings.json",
    )
    assert (settings.speech_rate, settings.voice) == (250, "David")
    # Nothing of settings.json is used, so it is not named as a source.
    assert notes == [
        "note: .env set VOICE and SPEECH_RATE, so the values of settings.json "
        "for them are not used"
    ]


def test_a_value_only_in_the_settings_file_of_the_pc_gives_no_note(tmp_path):
    env_file = tmp_path / "settings-file"
    env_file.write_text("SPEECH_RATE=300\n", encoding="utf-8")
    settings, notes = with_file_settings(load_settings(env_file), {})
    assert settings.speech_rate == 300
    assert notes == []


# --- A run ------------------------------------------------------------------------


def _plan(monkeypatch, capsys, tmp_path, written=None, **settings) -> str:
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8", newline="\n")
    own = tmp_path / "settings.json"
    own.unlink(missing_ok=True)
    if written is not None:
        write_settings(tmp_path, written)
    before = sorted(p.name for p in tmp_path.iterdir())
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(
            workouts_path=path, session_log_path=tmp_path / "log.sqlite3", **settings
        ),
    )

    def no_speaker(*_args, **_kwargs):
        raise AssertionError("make_speaker must not be called in --plan-only mode")

    monkeypatch.setattr(main_module, "make_speaker", no_speaker)
    assert main(["--plan-only", "--seed", "1"]) == 0
    # A run writes no settings file, and none of anything else here.
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    return capsys.readouterr().out


def test_without_the_file_a_run_plans_as_before(monkeypatch, capsys, tmp_path):
    plain = _plan(monkeypatch, capsys, tmp_path)
    empty = _plan(monkeypatch, capsys, tmp_path, {})
    assert plain == empty
    assert "Settings:" not in plain and "settings.json" not in plain


def test_its_fallback_interval_changes_the_plan(monkeypatch, capsys, tmp_path):
    plain = _plan(monkeypatch, capsys, tmp_path)
    own = _plan(monkeypatch, capsys, tmp_path, {"fallback_interval": "1:11"})
    assert "1:11" in own and "1:11" not in plain
    assert f"Settings: {tmp_path / 'settings.json'}\n" in own


def test_a_run_says_when_the_settings_file_of_the_pc_wins(
    monkeypatch, capsys, tmp_path
):
    plain = _plan(monkeypatch, capsys, tmp_path)
    out = _plan(
        monkeypatch,
        capsys,
        tmp_path,
        {"fallback_interval": "1:11"},
        env_keys=frozenset({"FALLBACK_INTERVAL_SECONDS"}),
    )
    note = (
        "note: .env sets FALLBACK_INTERVAL_SECONDS, so the value of "
        "settings.json for it is not used\n"
    )
    assert note in out
    # The plan itself is the one without the file's value.
    assert out.replace(note, "") == plain


def test_a_bad_setting_stops_the_start_with_the_file_and_the_field(
    monkeypatch, capsys, tmp_path
):
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8")
    write_settings(tmp_path, {"speech_rate": -1})
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workouts_path=path, session_log_path=tmp_path / "log.sqlite3"),
    )
    assert main(["--plan-only"]) == 1
    assert f"{tmp_path / 'settings.json'}, speech_rate" in capsys.readouterr().err


def test_a_workbook_has_no_settings_file(workbook_path):
    settings = Settings(workbook_path=workbook_path)
    workbook_path.with_name("settings.json").write_text(
        '{"speech_rate": 180}', encoding="utf-8"
    )
    same, notes = main_module.settings_with_file(settings, workbook_path)
    assert same is settings and notes == []


# --- What cannot be opened, and a write that must make the file -------------------


def test_a_folder_by_that_name_is_an_error_that_names_it(tmp_path):
    path = tmp_path / "settings.json"
    path.mkdir()
    with pytest.raises(MalformedWorkbookError) as raised:
        settings_json.read_values(path)
    assert f"{path}: cannot be read" in str(raised.value)


def test_a_settings_path_that_cannot_be_opened_stops_the_start_with_a_message(
    monkeypatch, capsys, tmp_path
):
    shown = []
    monkeypatch.setattr(main_module, "_show_error_box", shown.append)
    monkeypatch.setattr(main_module, "_console_is_visible", lambda: False)
    path = tmp_path / "workouts.json"
    path.write_text(store.dumps(document()), encoding="utf-8")
    (tmp_path / "settings.json").mkdir()
    monkeypatch.setattr(
        main_module,
        "load_settings",
        lambda: Settings(workouts_path=path, session_log_path=tmp_path / "log.sqlite3"),
    )
    # No traceback: the start ends with its error, in the box when no
    # console shows.
    assert main(["--plan-only"]) == 1
    said = f"{tmp_path / 'settings.json'}: cannot be read"
    assert said in capsys.readouterr().err
    assert len(shown) == 1 and said in shown[0]


def test_a_write_that_must_make_the_file_makes_it(tmp_path):
    path = tmp_path / "settings.json"
    assert store.write_atomically(path, "{}\n", absent=True) is None
    assert path.read_text(encoding="utf-8") == "{}\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]


def test_a_write_that_must_make_the_file_never_replaces_one(tmp_path):
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"voice": "Zira"}')
    with pytest.raises(store.FileChanged) as raised:
        store.write_atomically(path, "{}\n", absent=True)
    assert raised.value.current == b'{"voice": "Zira"}'
    assert path.read_bytes() == b'{"voice": "Zira"}'
    # No backup, no temporary file left.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]


def test_a_write_cannot_ask_for_both_no_file_and_given_bytes(tmp_path):
    path = tmp_path / "settings.json"
    with pytest.raises(ValueError, match="both be absent and hold expected"):
        store.write_atomically(path, "{}\n", expected=b"{}", absent=True)
    # Refused before anything is written.
    assert list(tmp_path.iterdir()) == []
