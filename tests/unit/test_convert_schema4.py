"""The one-time convert command, schema 3 to schema 4: f = p x N, with a
backup of the old file. Every file is in tmp_path; no test reads the real
session log."""

import datetime as dt
import hashlib
import json
import sqlite3

from pathlib import Path

import pytest

from homegym import convert_schema4, store
from homegym import log as log_module
from homegym.log import SessionLog
from homegym.settings import Settings


def schema3(**overrides):
    doc = {
        "schema": 3,
        "tonight": {
            "exercise_set": "Legs",
            "stretch_set": "Pool",
            "stretch_scale": 0.5,
        },
        "pools": {
            "exercises": [{"name": "squat", "time": "3:00", "exercise_time": "1:00"}],
            "stretches": [{"name": "hip", "time": "0:40", "effort": 3}],
        },
        "exercise_sets": [
            {"name": "Legs", "rows": [{"name": "prepare", "time": "4:00"}]},
            {"name": "Arms", "rows": [{"name": "squat", "no_stretch_after": True}]},
        ],
        "stretch_sets": [
            {
                "name": "Pool",
                "rows": [
                    {"name": "hip", "probability": 0.5},
                    {"name": "calf", "time": 30, "probability": 1, "effort": 2},
                    {"name": "neck", "time": "0:20"},
                    {"name": "rare", "time": "0:20", "probability": 0.0448875},
                    {"name": "certain", "time": "0:20", "probability": 10},
                    {"name": "never", "time": "0:20", "probability": 0},
                ],
            },
        ],
    }
    doc.update(overrides)
    return doc


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Settings with a log in tmp_path that does not exist yet."""
    chosen = Settings(session_log_path=tmp_path / "session_log.sqlite3")
    monkeypatch.setattr(convert_schema4, "load_settings", lambda: chosen)
    return chosen


def write(tmp_path, doc, name="workouts.json"):
    path = tmp_path / name
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def sessions(log_path, days_ago):
    now = dt.datetime.now()
    for days in days_ago:
        log = SessionLog(log_path)
        log.start("Legs", now - dt.timedelta(days=days, hours=1))
        log.record_exercise("squats", now - dt.timedelta(days=days))
        log.finish(now - dt.timedelta(days=days))


def files(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir())


class TestConverting:
    def test_each_probability_becomes_p_times_n_and_nothing_else_changes(
        self, tmp_path, settings, capsys
    ):
        path = write(tmp_path, schema3())
        before = path.read_bytes()

        assert convert_schema4.main([str(path), "--per-week", "3.25"]) == 0

        new = json.loads(path.read_text(encoding="utf-8"))
        old = schema3()
        assert new["schema"] == 4
        for key in ("tonight", "pools", "exercise_sets"):
            assert new[key] == old[key]
        assert new["stretch_sets"][0]["rows"] == [
            {"name": "hip", "frequency": 1.625},
            {"name": "calf", "time": 30, "effort": 2},  # 1: every session
            {"name": "neck", "time": "0:20"},
            {"name": "rare", "time": "0:20", "frequency": 0.0448875 * 3.25},
            {"name": "certain", "time": "0:20", "frequency": 32.5},
            {"name": "never", "time": "0:20", "frequency": 0},
        ]
        # It reads as schema 4, and as dumps writes it.
        store.read_workouts(path)
        assert path.read_text(encoding="utf-8") == store.dumps(new)
        # The backup is the old file, byte for byte; the usual timed backup too.
        backup = tmp_path / "workouts.json.schema3.bak"
        assert backup.read_bytes() == before
        assert len(list(tmp_path.glob("workouts.backup-*.json"))) == 1

        out = capsys.readouterr().out
        assert f"Kept the schema 3 file as {backup}" in out
        assert "  - N = 3.25 sessions a week, as given with --per-week." in out
        assert "  - probability 0.5 -> frequency 1.62 a week: 1 row" in out
        assert "  - probability 10 -> frequency 32.5 a week: 1 row" in out
        assert "  - probability 1 -> no frequency (every session): 1 row" in out
        assert "  - no probability -> no frequency (every session): 1 row" in out
        assert out.rstrip().endswith(f"Wrote {path}")

    def test_the_chance_on_the_day_is_the_old_probability(self, tmp_path, settings):
        from homegym.content import selected_stretch_block
        from homegym.merge import chance
        from homegym.stretch_history import StretchHistory

        path = write(tmp_path, schema3())
        convert_schema4.main([str(path), "--per-week", "3.25"])
        rows = selected_stretch_block(store.read_workouts(path)).stretches
        history = StretchHistory(sessions_per_week=3.25)
        # scale 0.5 inside the clamp, as the workbook's mirrors read it.
        assert [chance(row, history) for row in rows] == pytest.approx(
            [0.25, 0.5, 0.5, 0.0448875 * 0.5, 1.0, 0.0], rel=1e-12
        )

    def test_without_file_it_converts_workouts_path(
        self, tmp_path, monkeypatch, capsys
    ):
        path = write(tmp_path, schema3())
        chosen = Settings(
            session_log_path=tmp_path / "session_log.sqlite3", workouts_path=path
        )
        monkeypatch.setattr(convert_schema4, "load_settings", lambda: chosen)
        assert convert_schema4.main(["--per-week", "2"]) == 0
        assert json.loads(path.read_text(encoding="utf-8"))["schema"] == 4

    def test_no_file_and_no_workouts_path_converts_the_default(self, settings, capsys):
        # The default workouts.json, missing here (tests/conftest.py): named,
        # and nothing made.
        from homegym import first_run

        assert convert_schema4.main(["--per-week", "2"]) == 2
        assert str(first_run.default_workouts()) in capsys.readouterr().err
        assert not first_run.default_workouts().exists()

    def test_problems_the_file_had_are_listed_and_it_is_still_converted(
        self, tmp_path, settings, capsys
    ):
        # 'ghost' has no time and no default: a schema 3 file had that too,
        # and the editor shows it; the conversion does not hold it back.
        doc = schema3()
        doc["stretch_sets"][0]["rows"].append({"name": "ghost", "probability": 0.5})
        path = write(tmp_path, doc)
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 0
        out = capsys.readouterr().out
        assert "The file has problems it had before, which the editor shows too:" in out
        assert "ghost" in out
        assert json.loads(path.read_text(encoding="utf-8"))["schema"] == 4


class TestRefusals:
    @pytest.mark.parametrize(
        "doc, message",
        [
            (schema3(schema=4), "is schema 4 already: nothing to do"),
            (
                schema3(schema=2),
                "only a schema 3 file is converted, and this one has 'schema' 2",
            ),
            (schema3(schema=3.0), "has 'schema' 3.0"),
            ([1, 2], "has 'schema' None"),
        ],
    )
    def test_anything_but_schema_3_is_left_as_it_is(
        self, tmp_path, settings, capsys, doc, message
    ):
        path = write(tmp_path, doc)
        before = path.read_bytes()
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        assert message in capsys.readouterr().err
        assert path.read_bytes() == before
        assert files(tmp_path) == ["workouts.json"]

    def test_not_json_is_refused(self, tmp_path, settings, capsys):
        path = tmp_path / "workouts.json"
        path.write_text("{not json", encoding="utf-8")
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        assert files(tmp_path) == ["workouts.json"]

    def test_a_missing_file_is_refused(self, tmp_path, settings, capsys):
        assert convert_schema4.main([str(tmp_path / "no.json"), "--per-week", "2"]) == 2
        assert "workout file not found" in capsys.readouterr().err
        assert files(tmp_path) == []

    def test_an_existing_backup_is_never_replaced_without_the_flag(
        self, tmp_path, settings, capsys
    ):
        path = write(tmp_path, schema3())
        before = path.read_bytes()
        backup = tmp_path / "workouts.json.schema3.bak"
        backup.write_bytes(b"an earlier backup")

        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        err = capsys.readouterr().err
        assert "exists already" in err and "--overwrite-backup" in err
        assert path.read_bytes() == before
        assert backup.read_bytes() == b"an earlier backup"

        assert (
            convert_schema4.main([str(path), "--per-week", "2", "--overwrite-backup"])
            == 0
        )
        assert backup.read_bytes() == before
        assert json.loads(path.read_text(encoding="utf-8"))["schema"] == 4

    def test_a_second_run_finds_schema_4(self, tmp_path, settings, capsys):
        path = write(tmp_path, schema3())
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 0
        converted = path.read_bytes()
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        assert "schema 4 already" in capsys.readouterr().err
        assert path.read_bytes() == converted

    @pytest.mark.parametrize("value", ["0.5", "0", "nan", "inf", "-2"])
    def test_per_week_must_be_a_number_from_1(self, tmp_path, settings, value):
        path = write(tmp_path, schema3())
        with pytest.raises(SystemExit) as exit_:
            convert_schema4.main([str(path), "--per-week", value])
        assert exit_.value.code == 2
        assert files(tmp_path) == ["workouts.json"]

    def test_a_file_changed_while_converting_is_left_and_the_backup_removed(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        path = write(tmp_path, schema3())
        before = path.read_bytes()

        def changed(target, text, expected=None):
            raise store.FileChanged(target, b"someone else's")

        monkeypatch.setattr(store, "write_atomically", changed)
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        assert "changed while it was converted" in capsys.readouterr().err
        assert path.read_bytes() == before
        assert files(tmp_path) == ["workouts.json"]


class TestN:
    def test_n_comes_from_the_session_log_read_only(self, tmp_path, settings, capsys):
        log_path = settings.session_log_path
        sessions(log_path, (1, 2, 3, 4, 5, 6, 7, 8, 60))
        before = hashlib.sha256(log_path.read_bytes()).hexdigest()
        names = files(tmp_path)
        path = write(tmp_path, schema3())

        assert convert_schema4.main([str(path)]) == 0
        assert json.loads(path.read_text(encoding="utf-8"))["stretch_sets"][0]["rows"][
            0
        ]["frequency"] == pytest.approx(
            1.0
        )  # 0.5 x 2
        assert "N = 2 sessions a week, from the session log" in capsys.readouterr().out
        assert hashlib.sha256(log_path.read_bytes()).hexdigest() == before
        assert set(names) <= set(files(tmp_path))
        assert not any(
            name.startswith("session_log.sqlite3-") for name in files(tmp_path)
        )

    @pytest.mark.parametrize("log", ["missing", "unreadable"])
    def test_a_log_it_cannot_read_stops_it_without_per_week(
        self, tmp_path, settings, capsys, log
    ):
        if log == "unreadable":
            settings.session_log_path.write_bytes(b"not a database" * 100)
        path = write(tmp_path, schema3())
        before = path.read_bytes()
        assert convert_schema4.main([str(path)]) == 2
        err = capsys.readouterr().err
        assert "cannot tell how often you train" in err
        assert "add --per-week N" in err
        assert path.read_bytes() == before
        assert not (tmp_path / "workouts.json.schema3.bak").exists()
        assert settings.session_log_path.exists() == (log == "unreadable")

    def test_a_log_with_no_session_gives_1_with_a_warning(
        self, tmp_path, settings, capsys
    ):
        conn = sqlite3.connect(settings.session_log_path)
        conn.executescript(log_module._SCHEMA)
        conn.close()
        path = write(tmp_path, schema3())
        assert convert_schema4.main([str(path)]) == 0
        out = capsys.readouterr().out
        assert "N = 1 sessions a week, since the session log" in out
        assert "Warning: if you train more often than once a week" in out


def test_the_schema_3_refusal_names_this_command_first(tmp_path):
    path = write(tmp_path, schema3())
    with pytest.raises(store.MalformedWorkbookError) as refused:
        store.read_workouts(path)
    message = str(refused.value)
    assert message.index("convert_schema4") < message.index("import_xlsx")


class TestReviewFixes:
    def test_a_replace_that_fails_takes_its_backup_back(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        # A read-only file, or one another program holds open on Windows.
        path = write(tmp_path, schema3())
        before = path.read_bytes()
        real = store.write_atomically

        def denied(target, text, expected=None):
            raise PermissionError(13, "Access is denied", str(target))

        monkeypatch.setattr(store, "write_atomically", denied)
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        err = capsys.readouterr().err
        assert "cannot be replaced — Access is denied; it is not converted" in err
        assert path.read_bytes() == before
        assert files(tmp_path) == ["workouts.json"]

        # A rerun is not told a file was converted from here before.
        monkeypatch.setattr(store, "write_atomically", real)
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 0

    def test_a_frequency_too_large_is_refused_before_anything_is_written(
        self, tmp_path, settings, capsys
    ):
        doc = schema3()
        doc["stretch_sets"][0]["rows"][0]["probability"] = 1e308
        path = write(tmp_path, doc)
        before = path.read_bytes()
        assert convert_schema4.main([str(path), "--per-week", "3.25"]) == 2
        err = capsys.readouterr().err
        assert (
            "stretch set 'Pool', row 1 ('hip'): probability 1e+308 x N = 3.25 is "
            "too large to be a frequency" in err
        )
        assert path.read_bytes() == before
        assert files(tmp_path) == ["workouts.json"]

    @pytest.mark.parametrize(
        "rows, message",
        [
            (
                [{"probability": 0.5}],
                "stretch set 'Pool', row 1: a row is an object with a name",
            ),
            (
                ["hip"],
                "stretch set 'Pool', row 1: a row is an object with a name, got 'hip'",
            ),
            (
                [{"name": 3}],
                "stretch set 'Pool', row 1: a row is an object with a name",
            ),
            ("hip", "stretch set 'Pool': has no list of rows"),
            (
                [{"name": "hip", "probability": 0.5, "frequency": 2}],
                "stretch set 'Pool', row 1 ('hip'): has both a probability and a "
                "frequency",
            ),
        ],
    )
    def test_a_malformed_row_is_refused_by_its_place(
        self, tmp_path, settings, capsys, rows, message
    ):
        doc = schema3()
        doc["stretch_sets"][0]["rows"] = rows
        path = write(tmp_path, doc)
        before = path.read_bytes()
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        assert message in capsys.readouterr().err
        assert path.read_bytes() == before
        assert files(tmp_path) == ["workouts.json"]

    def test_a_set_that_is_no_object_is_refused(self, tmp_path, settings, capsys):
        path = write(tmp_path, schema3(stretch_sets=["Pool"]))
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        assert "stretch set 1: has no list of rows" in capsys.readouterr().err
        assert files(tmp_path) == ["workouts.json"]

    def test_the_empty_log_warning_says_how_to_redo_the_conversion(
        self, tmp_path, settings, capsys
    ):
        conn = sqlite3.connect(settings.session_log_path)
        conn.executescript(log_module._SCHEMA)
        conn.close()
        path = write(tmp_path, schema3())
        assert convert_schema4.main([str(path)]) == 0
        out = capsys.readouterr().out
        assert (
            "put workouts.json.schema3.bak back as workouts.json and run "
            "convert_schema4 again with --per-week N, or every frequency is too "
            "small" in out
        )
        assert "import again" not in out


class TestOverwriteBackup:
    def test_an_earlier_backup_with_other_bytes_is_kept_by_its_time(
        self, tmp_path, settings, capsys
    ):
        path = write(tmp_path, schema3())
        before = path.read_bytes()
        backup = tmp_path / "workouts.json.schema3.bak"
        backup.write_bytes(b"an earlier backup")

        assert (
            convert_schema4.main([str(path), "--per-week", "2", "--overwrite-backup"])
            == 0
        )
        assert backup.read_bytes() == before
        (kept,) = tmp_path.glob("workouts.json.schema3-*.bak")
        assert kept.read_bytes() == b"an earlier backup"
        assert f"Kept the earlier backup as {kept}" in capsys.readouterr().out

    def test_an_earlier_backup_with_the_same_bytes_is_left_as_it_is(
        self, tmp_path, settings
    ):
        path = write(tmp_path, schema3())
        backup = tmp_path / "workouts.json.schema3.bak"
        backup.write_bytes(path.read_bytes())
        assert (
            convert_schema4.main([str(path), "--per-week", "2", "--overwrite-backup"])
            == 0
        )
        assert not list(tmp_path.glob("workouts.json.schema3-*.bak"))

    @pytest.mark.parametrize("earlier", [b"an earlier backup", None])
    def test_a_file_changed_meanwhile_leaves_the_earlier_backup_as_it_was(
        self, tmp_path, settings, monkeypatch, capsys, earlier
    ):
        path = write(tmp_path, schema3())
        before = path.read_bytes()
        backup = tmp_path / "workouts.json.schema3.bak"
        backup.write_bytes(earlier if earlier is not None else before)

        def changed(target, text, expected=None):
            raise store.FileChanged(target, b"someone else's")

        monkeypatch.setattr(store, "write_atomically", changed)
        assert (
            convert_schema4.main([str(path), "--per-week", "2", "--overwrite-backup"])
            == 2
        )
        assert "changed while it was converted" in capsys.readouterr().err
        assert path.read_bytes() == before
        assert backup.read_bytes() == (earlier if earlier is not None else before)
        assert files(tmp_path) == ["workouts.json", "workouts.json.schema3.bak"]


class TestWhenTakingBackFails:
    def earlier(self, tmp_path):
        path = write(tmp_path, schema3())
        backup = tmp_path / "workouts.json.schema3.bak"
        backup.write_bytes(b"an earlier backup")
        return path, backup

    def test_a_rename_back_that_fails_is_reported_with_the_first_error(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        path, backup = self.earlier(tmp_path)
        before = path.read_bytes()
        real_rename = convert_schema4.os.rename
        renames = []

        def rename(source, target):
            renames.append((source, target))
            if len(renames) == 2:  # the rename back
                raise PermissionError(13, "Access is denied", str(source))
            real_rename(source, target)

        def changed(target, text, expected=None):
            raise store.FileChanged(target, b"someone else's")

        monkeypatch.setattr(convert_schema4.os, "rename", rename)
        monkeypatch.setattr(store, "write_atomically", changed)
        argv = [str(path), "--per-week", "2", "--overwrite-backup"]
        assert convert_schema4.main(argv) == 2
        err = capsys.readouterr().err
        (kept,) = tmp_path.glob("workouts.json.schema3-*.bak")
        assert "changed while it was converted, so it is not converted" in err
        assert (
            f"Also: the earlier backup is at {kept}: it could not be renamed "
            f"back to workouts.json.schema3.bak (Access is denied)" in err
        )
        assert kept.read_bytes() == b"an earlier backup"
        assert path.read_bytes() == before
        assert not backup.exists()

    def test_a_new_backup_that_cannot_be_removed_is_reported(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        path = write(tmp_path, schema3())
        real_unlink = convert_schema4.Path.unlink

        def unlink(self, missing_ok=False):
            if self.name.endswith(".schema3.bak"):
                raise PermissionError(13, "Access is denied", str(self))
            return real_unlink(self, missing_ok=missing_ok)

        def denied(target, text, expected=None):
            raise PermissionError(13, "Access is denied", str(target))

        monkeypatch.setattr(convert_schema4.Path, "unlink", unlink)
        monkeypatch.setattr(store, "write_atomically", denied)
        assert convert_schema4.main([str(path), "--per-week", "2"]) == 2
        err = capsys.readouterr().err
        assert "cannot be replaced — Access is denied; it is not converted" in err
        assert "Also: the new backup" in err and "could not be removed" in err

    def test_a_backup_that_appears_meanwhile_says_where_the_earlier_one_is(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        path, backup = self.earlier(tmp_path)
        before = path.read_bytes()

        def raced(target, data):
            target.write_bytes(b"another run's backup")
            raise FileExistsError(17, "File exists", str(target))

        monkeypatch.setattr(convert_schema4, "_write_new", raced)
        argv = [str(path), "--per-week", "2", "--overwrite-backup"]
        assert convert_schema4.main(argv) == 2
        err = capsys.readouterr().err
        (kept,) = tmp_path.glob("workouts.json.schema3-*.bak")
        assert f"{backup} appeared meanwhile; {path} is not converted" in err
        assert (
            f"Also: the earlier backup is at {kept}, since "
            f"workouts.json.schema3.bak exists" in err
        )
        assert kept.read_bytes() == b"an earlier backup"
        assert backup.read_bytes() == b"another run's backup"
        assert path.read_bytes() == before

    def test_a_ctrl_c_says_where_the_backups_are_and_goes_on_up(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        path, backup = self.earlier(tmp_path)

        def interrupted(target, text, expected=None):
            raise KeyboardInterrupt

        def rename(source, target):
            if Path(source).name.startswith("workouts.json.schema3-"):
                raise PermissionError(13, "Access is denied", str(source))
            real_rename(source, target)

        real_rename = convert_schema4.os.rename
        monkeypatch.setattr(convert_schema4.os, "rename", rename)
        monkeypatch.setattr(store, "write_atomically", interrupted)
        with pytest.raises(KeyboardInterrupt):
            convert_schema4.main([str(path), "--per-week", "2", "--overwrite-backup"])
        (kept,) = tmp_path.glob("workouts.json.schema3-*.bak")
        assert f"note: the earlier backup is at {kept}" in capsys.readouterr().err


class TestSetAside:
    STAMP = "20261222-130000"

    def test_a_taken_name_gets_the_next_number(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        monkeypatch.setattr(store, "_stamp", lambda: self.STAMP)
        path = write(tmp_path, schema3())
        (tmp_path / "workouts.json.schema3.bak").write_bytes(b"earlier")
        for taken in ("", "-2"):
            (tmp_path / f"workouts.json.schema3-{self.STAMP}{taken}.bak").write_bytes(
                b"taken" + taken.encode()
            )
        argv = [str(path), "--per-week", "2", "--overwrite-backup"]
        assert convert_schema4.main(argv) == 0
        kept = tmp_path / f"workouts.json.schema3-{self.STAMP}-3.bak"
        assert kept.read_bytes() == b"earlier"
        assert (tmp_path / f"workouts.json.schema3-{self.STAMP}.bak").read_bytes() == (
            b"taken"
        )
        assert (
            tmp_path / f"workouts.json.schema3-{self.STAMP}-2.bak"
        ).read_bytes() == b"taken-2"

    def test_no_free_name_refuses_and_touches_nothing(
        self, tmp_path, settings, monkeypatch, capsys
    ):
        monkeypatch.setattr(store, "_stamp", lambda: self.STAMP)
        path = write(tmp_path, schema3())
        before = path.read_bytes()
        backup = tmp_path / "workouts.json.schema3.bak"
        backup.write_bytes(b"earlier")
        for n in range(1, 1000):
            suffix = "" if n == 1 else f"-{n}"
            (tmp_path / f"workouts.json.schema3-{self.STAMP}{suffix}.bak").touch()
        argv = [str(path), "--per-week", "2", "--overwrite-backup"]
        assert convert_schema4.main(argv) == 2
        assert "no free name to keep the earlier" in capsys.readouterr().err
        assert backup.read_bytes() == b"earlier"
        assert path.read_bytes() == before
