"""The one-time import: workbook to workout file, mirror pools, what is left
behind, and the check that nothing changed on the way."""

import datetime as dt
import hashlib
import json
import sqlite3

import openpyxl
import pytest

from homegym import first_run, import_xlsx, store
from homegym.import_xlsx import Mirror, _Grid, detect_mirrors
from homegym import log as log_module
from homegym.log import SessionLog
from tests.logs import empty_log_beside
from homegym.merge import chance
from homegym.settings import Settings, SettingsError

from tests.conftest import build_workbook

FORTY = dt.time(0, 0, 40)
THIRTY = dt.time(0, 0, 30)


def stretch_grids(mirror_rows, source_rows=None):
    """The stretches sheet as (formulas, values): a source pool in B–E and a
    pool in G–J whose cells are given as (formula, value) pairs."""
    if source_rows is None:
        source_rows = [("hip", FORTY, 3, None), ("neck", THIRTY, 0.6, 2)]
    header = ("Stretch pool:", "Name", "Time", "Probability", "Effort", None)
    header += ("Name", "Time", "Probability", "Effort")
    headings = ("Source", "Source", None, None, None, None, "Mirror", None, None, None)
    formulas, values = [header, headings], [header, headings]
    for source, mirror in zip(source_rows, mirror_rows):
        left = (None, *source, None)
        formulas.append(left + tuple(formula for formula, _ in mirror))
        values.append(left + tuple(value for _, value in mirror))
    return _Grid("stretches", formulas), _Grid("stretches", values)


def mirror_row(r, name, time, probability, effort, divisor="10"):
    return [
        (f'=IF(B{r}<>"",B{r},"")', name),
        (f"=C{r}", time),
        (f"=D{r}/{divisor}", probability),
        (f'=IF(E{r}<>"",E{r},"")', effort),
    ]


class TestMirrorDetection:
    def test_a_pool_of_copying_formulas_is_a_mirror(self):
        grids = stretch_grids(
            [
                mirror_row(3, "hip", FORTY, 0.3, None),
                mirror_row(4, "neck", THIRTY, 0.06, 2),
            ]
        )
        mirrors, notes = detect_mirrors(*grids)
        assert mirrors == {"Mirror": Mirror(source="Source", scale=0.1)}
        assert notes == []

    def test_a_divisor_of_three_keeps_its_full_precision(self):
        grids = stretch_grids(
            [
                mirror_row(3, "hip", FORTY, 1.0, None, divisor="3"),
                mirror_row(4, "neck", THIRTY, 0.19999999999999998, 2, divisor="3"),
            ]
        )
        mirrors, _ = detect_mirrors(*grids)
        assert mirrors["Mirror"].scale == 1 / 3

    def test_a_typed_in_value_makes_it_a_copy(self):
        row = mirror_row(4, "neck", THIRTY, 0.06, 2)
        row[2] = (0.5, 0.5)
        grids = stretch_grids([mirror_row(3, "hip", FORTY, 0.3, None), row])
        mirrors, notes = detect_mirrors(*grids)
        assert mirrors == {}
        assert (
            "'Mirror' holds formulas but is not a mirror (I4 is not a copy" in notes[0]
        )

    def test_two_scales_make_it_a_copy(self):
        grids = stretch_grids(
            [
                mirror_row(3, "hip", FORTY, 0.3, None),
                mirror_row(4, "neck", THIRTY, 0.2, 2, divisor="3"),
            ]
        )
        mirrors, notes = detect_mirrors(*grids)
        assert mirrors == {}
        assert "not scaled by one constant" in notes[0]

    def test_a_blank_source_probability_makes_it_a_copy(self):
        # Excel divides a blank cell to 0, while a mirror would inherit the
        # default: the two are not the same, so the values are copied.
        grids = stretch_grids(
            [
                mirror_row(3, "hip", FORTY, 0, None),
                mirror_row(4, "neck", THIRTY, 0.06, 2),
            ],
            source_rows=[("hip", FORTY, None, None), ("neck", THIRTY, 0.6, 2)],
        )
        mirrors, notes = detect_mirrors(*grids)
        assert mirrors == {}
        assert "the source's Probability is None" in notes[0]

    def test_a_stale_cached_value_makes_it_a_copy(self):
        grids = stretch_grids(
            [
                mirror_row(3, "hip", FORTY, 0.3, None),
                mirror_row(4, "neck", THIRTY, 0.5, 2),
            ]
        )
        mirrors, notes = detect_mirrors(*grids)
        assert mirrors == {}
        assert "row 4: Probability 0.5 is not 0.6" in notes[0]

    def test_a_pool_without_formulas_is_neither(self):
        grids = stretch_grids(
            [
                [(v, v) for v in ("hip", FORTY, 0.3, None)],
                [(v, v) for v in ("neck", THIRTY, 0.06, 2)],
            ]
        )
        assert detect_mirrors(*grids) == ({}, [])


@pytest.fixture
def book(tmp_path):
    path = build_workbook(tmp_path / "book.xlsx", extra_sheets=("notes",))
    wb = openpyxl.load_workbook(path)
    wb["notes"]["A1"] = "remember the chalk"
    wb["exercises"]["Z9"] = "scratch"
    wb.save(path)
    return path


class TestImport:
    def test_writes_the_workbook_as_a_workout_file(self, book):
        document = import_xlsx.import_workbook(book).document

        assert document["schema"] == 4
        assert document["tonight"] == {
            "exercise_set": "Monday",
            "stretch_set": "Stretch1",
        }
        monday = document["exercise_sets"][0]
        assert monday == {
            "name": "Monday",
            "rows": [
                {"name": "prepare"},
                {"name": "deadlift"},
                {"name": "15 pushups", "time": "0:45"},
            ],
        }
        assert document["pools"]["exercises"][0] == {
            "name": "deadlift",
            "time": "6:00",
            "exercise_time": "1:20",
        }
        assert document["pools"]["stretches"][1] == {
            "name": "neck rolls",
            "time": "0:40",
            "effort": 1,
        }
        assert [pool["name"] for pool in document["stretch_sets"]] == [
            "Stretch1",
            "default_values",
        ]

    def test_a_default_probability_is_written_onto_the_rows_that_inherit_it(
        self, tmp_path
    ):
        columns = ["Name", "Time", "Probability", "Effort"]
        rows = [
            ("neck rolls", None, None, None),  # inherits 0.5
            ("couch stretch", None, 0.2, None),  # says its own
            ("wrist circles", dt.time(0, 0, 30), None, None),  # not in the pool
            # A row with && never read a part's default: it stays at 1.
            ("neck rolls && couch stretch", None, None, None),
        ]
        book = build_workbook(
            tmp_path / "book.xlsx", stretches=("Evening", [("Evening", columns, rows)])
        )

        document = import_xlsx.import_workbook(book).document

        assert all(
            "probability" not in entry for entry in document["pools"]["stretches"]
        )
        assert document["stretch_sets"] == [
            {
                "name": "Evening",
                "rows": [
                    {"name": "neck rolls", "frequency": 0.5},
                    {"name": "couch stretch", "frequency": 0.2},
                    {"name": "wrist circles", "time": "0:30"},
                    {"name": "neck rolls && couch stretch"},
                ],
            }
        ]

    COLUMNS = ["Name", "Time", "Probability", "Effort"]

    def evening(self, tmp_path, rows, defaults="default"):
        return build_workbook(
            tmp_path / "book.xlsx",
            stretches=("Evening", [("Evening", self.COLUMNS, rows)]),
            stretch_default_values=defaults,
        )

    def test_a_row_with_alternatives_gets_no_default_probability(self, tmp_path):
        # A row with // never read a part's default either: it stays at 1.
        book = self.evening(
            tmp_path, [("neck rolls // couch stretch", None, None, None)]
        )

        document = import_xlsx.import_workbook(book).document

        assert document["stretch_sets"][0]["rows"] == [
            {"name": "neck rolls // couch stretch"}
        ]

    def test_the_name_is_matched_as_the_program_matches_it(self, tmp_path, capsys):
        book = self.evening(tmp_path, [("Neck   ROLLS", None, None, None)])
        out = tmp_path / "workouts.json"
        empty_log_beside(out)

        assert import_xlsx.main([str(book), str(out)]) == 0

        (row,) = json.loads(out.read_text(encoding="utf-8"))["stretch_sets"][0]["rows"]
        assert row == {"name": "Neck   ROLLS", "frequency": 0.5}
        assert "Result: clean" in capsys.readouterr().out

    def test_a_default_of_0_and_one_above_1_are_written_as_they_are(
        self, tmp_path, capsys
    ):
        defaults = [
            ("never", dt.time(0, 0, 20), 0, None),
            ("always", dt.time(0, 0, 20), 3, None),
        ]
        rows = [("never", None, None, None), ("always", None, None, None)]
        book = self.evening(tmp_path, rows, defaults)
        out = tmp_path / "workouts.json"
        empty_log_beside(out)

        assert import_xlsx.main([str(book), str(out)]) == 0

        document = json.loads(out.read_text(encoding="utf-8"))
        assert document["stretch_sets"][0]["rows"] == [
            {"name": "never", "frequency": 0},
            {"name": "always", "frequency": 3},
        ]
        # With no session in the log N is 1, so f = p: 0 is "never", and 3
        # is certain in the file as in the workbook.
        assert "Result: clean" in capsys.readouterr().out

    def test_a_default_probability_no_row_inherits_is_named(self, tmp_path):
        defaults = [
            ("used", dt.time(0, 0, 20), 0.5, None),
            ("said on the row", dt.time(0, 0, 20), 0.4, None),
            ("in no set", dt.time(0, 0, 20), "often", None),
            ("only with others", dt.time(0, 0, 20), -1, None),
            ("no probability", dt.time(0, 0, 20), None, 3),
        ]
        rows = [
            ("used", None, None, None),
            ("said on the row", None, 0.9, None),
            ("only with others && used", None, None, None),
        ]
        book = self.evening(tmp_path, rows, defaults)

        skipped = import_xlsx.import_workbook(book).skipped

        notes = [line for line in skipped if "is not carried over" in line]
        assert [line.split(": the default ")[1] for line in notes] == [
            f"probability {value!r} of {name!r} is not carried over: the stretch "
            f"pool keeps no probability, and no row of a stretch set inherited it"
            for value, name in [
                (0.4, "said on the row"),
                ("often", "in no set"),
                (-1, "only with others"),
            ]
        ]
        assert notes[0].startswith(
            "default_values, block 'stretches', column G, row 4: "
        )

    def test_a_row_with_alternatives_does_not_inherit_for_the_note(self, tmp_path):
        rows = [("neck rolls // couch stretch", None, None, None)]
        book = self.evening(tmp_path, rows)

        skipped = import_xlsx.import_workbook(book).skipped

        notes = [line for line in skipped if "is not carried over" in line]
        assert len(notes) == 2
        assert "the default probability 0.5 of 'neck rolls'" in notes[0]
        assert "the default probability 1 of 'couch stretch'" in notes[1]

    def test_a_default_only_a_mirror_inherits_is_named(self, tmp_path):
        # A mirror is not written as a set, so its rows carry nothing over.
        from homegym.workbook import read_raw_workbook

        blocks = [
            ("Source", self.COLUMNS, [("couch stretch", None, None, None)]),
            ("Third", self.COLUMNS, [("neck rolls", None, None, None)]),
        ]
        book = build_workbook(tmp_path / "book.xlsx", stretches=("Source", blocks))
        raw = read_raw_workbook(book)
        named = "the default probability 0.5 of 'neck rolls'"

        assert not any(named in n for n in import_xlsx._dropped_defaults(raw, {}))
        mirrors = {"Third": Mirror(source="Source", scale=1 / 3)}
        (note,) = import_xlsx._dropped_defaults(raw, mirrors)
        assert named in note

    def test_the_rows_then_plan_as_the_workbook_does(self, tmp_path):
        columns = ["Name", "Time", "Probability", "Effort"]
        rows = [("neck rolls", None, None, None), ("couch stretch", None, None, None)]
        book = build_workbook(
            tmp_path / "book.xlsx", stretches=("Evening", [("Evening", columns, rows)])
        )
        out = tmp_path / "workouts.json"
        out.write_text(
            store.dumps(import_xlsx.import_workbook(book).document), encoding="utf-8"
        )

        assert import_xlsx.verify(book, out, Settings()).clean

    def test_lists_what_it_leaves_behind(self, book):
        skipped = import_xlsx.import_workbook(book).skipped

        assert "sheet 'notes' is not read (1 cells with content)" in skipped
        assert "exercises!Z9 is outside every block: 'scratch'" in skipped
        assert any("stretch pool 'default_values'" in line for line in skipped)

    def test_the_workbook_is_never_saved(self, book, tmp_path):
        before = (book.stat().st_mtime_ns, hashlib.sha256(book.read_bytes()).digest())
        empty_log_beside(tmp_path / "out.json")
        assert import_xlsx.main([str(book), str(tmp_path / "out.json")]) == 0
        after = (book.stat().st_mtime_ns, hashlib.sha256(book.read_bytes()).digest())
        assert before == after


class TestVerify:
    def test_a_fresh_import_is_clean(self, book, tmp_path, capsys):
        out = tmp_path / "workouts.json"
        empty_log_beside(out)
        assert import_xlsx.main([str(book), str(out)]) == 0
        report = capsys.readouterr().out
        assert "Result: clean" in report
        assert "1. Same content: OK" in report
        assert "2. Same plan: OK" in report

        result = import_xlsx.verify(book, out, Settings())
        assert result.clean
        assert result.counts["plans"] == 2 * 3 * 10  # workouts x (pools + none) x seeds

    def test_a_changed_time_is_found(self, book, tmp_path, capsys):
        out = tmp_path / "workouts.json"
        empty_log_beside(out)
        import_xlsx.main([str(book), str(out)])
        document = json.loads(out.read_text(encoding="utf-8"))
        document["exercise_sets"][0]["rows"][2]["time"] = "0:46"
        out.write_text(store.dumps(document), encoding="utf-8")
        capsys.readouterr()

        assert import_xlsx.main([str(book), str(out), "--verify"]) == 1
        report = capsys.readouterr().out
        assert "1. Same content: 1 difference(s)" in report
        assert "Result: NOT clean" in report

    def test_a_number_too_large_to_write_back_is_not_stable(
        self, book, tmp_path, capsys
    ):
        # 1e400 parses as infinity, which the file cannot be written with.
        out = tmp_path / "workouts.json"
        import_xlsx.main([str(book), str(out), "--per-week", "2"])
        text = out.read_text(encoding="utf-8")
        assert '"frequency": 1,' in text
        out.write_text(
            text.replace('"frequency": 1,', '"frequency": 1e400,', 1), encoding="utf-8"
        )
        capsys.readouterr()

        assert (
            import_xlsx.main([str(book), str(out), "--verify", "--per-week", "2"]) == 1
        )
        report = capsys.readouterr().out
        assert "3. Same bytes when loaded and written again: NO" in report
        assert "Result: NOT clean" in report

    def test_a_reordered_file_is_not_stable(self, book, tmp_path):
        out = tmp_path / "workouts.json"
        empty_log_beside(out)
        import_xlsx.main([str(book), str(out)])
        document = json.loads(out.read_text(encoding="utf-8"))
        out.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")

        result = import_xlsx.verify(book, out, Settings())
        assert not result.stable
        assert not result.clean


class TestWritingTheFile:
    def test_an_existing_file_is_kept_unless_asked(self, book, tmp_path, capsys):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")
        empty_log_beside(out)

        assert import_xlsx.main([str(book), str(out)]) == 2
        assert "--overwrite" in capsys.readouterr().err
        assert out.read_text(encoding="utf-8") == "mine"

    def test_overwrite_keeps_the_old_file_as_a_backup(self, book, tmp_path):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")
        empty_log_beside(out)

        assert import_xlsx.main([str(book), str(out), "--overwrite"]) == 0
        backups = list(tmp_path.glob("workouts.backup-*.json"))
        assert [b.read_text(encoding="utf-8") for b in backups] == ["mine"]
        assert json.loads(out.read_text(encoding="utf-8"))["schema"] == 4

    def files(self, tmp_path):
        return sorted(p.name for p in tmp_path.iterdir() if p.name != "book.xlsx")

    def test_a_failed_write_leaves_the_old_file_whole(
        self, book, tmp_path, monkeypatch
    ):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")

        def disk_full(_fd):
            raise OSError("disk full")

        monkeypatch.setattr(import_xlsx.os, "fsync", disk_full)
        with pytest.raises(OSError, match="disk full"):
            import_xlsx._write(out, "new text", overwrite=True)

        assert out.read_text(encoding="utf-8") == "mine"
        assert self.files(tmp_path) == ["workouts.json"]  # no tmp, no backup

    def test_a_failed_replace_leaves_the_old_file_whole(
        self, book, tmp_path, monkeypatch
    ):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")

        def refused(*_args):
            raise PermissionError("file in use")

        monkeypatch.setattr(import_xlsx.os, "replace", refused)
        with pytest.raises(PermissionError):
            import_xlsx._write(out, "new text", overwrite=True)

        assert out.read_text(encoding="utf-8") == "mine"
        assert not list(tmp_path.glob("*.tmp"))

    def test_two_imports_in_one_second_keep_every_version(
        self, book, tmp_path, monkeypatch
    ):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")
        monkeypatch.setattr(store, "_stamp", lambda: "20261221-130000")

        import_xlsx._write(out, "first import", overwrite=True)
        import_xlsx._write(out, "second import", overwrite=True)

        assert out.read_text(encoding="utf-8") == "second import"
        backups = sorted(tmp_path.glob("workouts.backup-*.json"))
        assert [b.name for b in backups] == [
            "workouts.backup-20261221-130000-2.json",
            "workouts.backup-20261221-130000.json",
        ]
        assert sorted(b.read_text(encoding="utf-8") for b in backups) == [
            "first import",
            "mine",
        ]

    def test_an_existing_backup_is_never_overwritten(self, book, tmp_path, monkeypatch):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")
        older = tmp_path / "workouts.backup-20261221-130000.json"
        older.write_text("older", encoding="utf-8")
        monkeypatch.setattr(store, "_stamp", lambda: "20261221-130000")

        import_xlsx._write(out, "new", overwrite=True)

        assert older.read_text(encoding="utf-8") == "older"
        assert (tmp_path / "workouts.backup-20261221-130000-2.json").read_text(
            encoding="utf-8"
        ) == "mine"


class TestWhereTheImportWrites:
    def test_the_workout_file_the_program_reads(self, book, tmp_path, monkeypatch):
        target = tmp_path / "mine.json"
        empty_log_beside(target)
        monkeypatch.setattr(
            import_xlsx, "load_settings", lambda: Settings(workouts_path=target)
        )
        assert import_xlsx.main([str(book)]) == 0
        assert json.loads(target.read_text(encoding="utf-8"))["schema"] == 4

    def test_the_default_workout_file_when_nothing_is_set(self):
        assert import_xlsx.default_out(Settings()) == first_run.DEFAULT_WORKOUTS
        # The files are still in the root: the import writes there too.
        first_run.OLD_WORKOUTS.with_name("settings.json").write_text("{}", "utf-8")
        assert import_xlsx.default_out(Settings()) == first_run.OLD_WORKOUTS

    def test_the_first_import_makes_the_user_folder(self, book, monkeypatch):
        first_run.DEFAULT_WORKOUTS.parent.rmdir()
        monkeypatch.setattr(import_xlsx, "load_settings", lambda: Settings())
        assert import_xlsx.main([str(book), "--per-week", "1"]) == 0
        made = json.loads(first_run.DEFAULT_WORKOUTS.read_text(encoding="utf-8"))
        assert made["schema"] == 4
        assert not first_run.OLD_WORKOUTS.exists()

    def test_no_folder_is_made_for_a_file_named_elsewhere(
        self, book, tmp_path, monkeypatch
    ):
        elsewhere = tmp_path / "Dropbox" / "workouts.json"
        monkeypatch.setattr(import_xlsx, "load_settings", lambda: Settings())
        assert import_xlsx.main([str(book), str(elsewhere), "--per-week", "1"]) != 0
        assert not elsewhere.parent.exists()

    def test_never_over_a_workbook(self, book, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(
            import_xlsx, "load_settings", lambda: Settings(workouts_path=book)
        )
        before = book.read_bytes()
        assert import_xlsx.main([str(book)]) == 2
        assert "not a .json workout file" in capsys.readouterr().err
        assert book.read_bytes() == before


def _with_cached_values(path, sheet_index, cached):
    """Put Excel's last calculated value into formula cells, as Excel would
    on save: openpyxl writes the formula but no value. ``cached`` maps a cell
    reference to its value; text gets t="str", numbers none."""
    import re
    import zipfile
    from xml.sax.saxutils import escape

    member = f"xl/worksheets/sheet{sheet_index}.xml"
    with zipfile.ZipFile(path) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    xml = parts[member].decode("utf-8")
    for ref, value in cached.items():
        if isinstance(value, str):
            extra, shown = ' t="str"', escape(value)
        else:
            extra, shown = "", repr(float(value))

        def cached_cell(match, extra=extra, shown=shown, ref=ref):
            return f'<c r="{ref}"{match.group(1)}{extra}>{match.group(2)}<v>{shown}</v>'

        pattern = re.compile(rf'<c r="{ref}"([^>]*)>(<f>.*?</f>)<v\s*/>')
        xml, count = pattern.subn(cached_cell, xml)
        assert count == 1, ref
    parts[member] = xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)


@pytest.fixture
def mirror_book(tmp_path):
    """A workbook whose pool 'Third' mirrors 'Source' at 1/3 with formulas,
    each cell holding the value Excel would have cached."""
    from openpyxl.utils.datetime import to_excel

    source = [
        ("hip", dt.time(0, 1, 20), 3, 2),  # above 1: the mirror lands on 1
        ("neck", dt.time(0, 0, 40), 0.6, 1),
    ]
    mirror = [
        mirror_row(r, *row[:1], None, None, None, divisor="3")
        for r, row in enumerate(source, start=3)
    ]
    blocks = [
        ("Source", ["Name", "Time", "Probability", "Effort"], source),
        (
            "Third",
            ["Name", "Time", "Probability", "Effort"],
            [tuple(formula for formula, _ in row) for row in mirror],
        ),
    ]
    path = build_workbook(tmp_path / "mirror.xlsx", stretches=("Third", blocks))
    wb = openpyxl.load_workbook(path)
    sheet = wb["stretches"]
    for r in (3, 4):
        sheet.cell(r, 8).number_format = "h:mm:ss"
    sheet_index = wb.sheetnames.index("stretches") + 1
    wb.save(path)
    cached = {}
    for r, (name, time, probability, effort) in enumerate(source, start=3):
        cached[f"G{r}"] = name
        cached[f"H{r}"] = to_excel(time)
        cached[f"I{r}"] = probability / 3
        cached[f"J{r}"] = effort
    _with_cached_values(path, sheet_index, cached)
    return path


class TestAMirrorEndToEnd:
    def test_a_mirror_becomes_no_stretch_set_and_tonight_its_source_and_scale(
        self, mirror_book
    ):
        imported = import_xlsx.import_workbook(mirror_book)
        assert imported.mirrors == {"Third": Mirror(source="Source", scale=1 / 3)}
        document = imported.document
        assert [pool["name"] for pool in document["stretch_sets"]] == ["Source"]
        # The workbook's pointer names the mirror.
        assert document["tonight"] == {
            "exercise_set": "Monday",
            "stretch_set": "Source",
            "stretch_scale": 1 / 3,
        }

    def test_verify_compares_the_mirror_with_its_source_scaled(
        self, mirror_book, tmp_path
    ):
        imported = import_xlsx.import_workbook(mirror_book)
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(imported.document), encoding="utf-8")
        result = import_xlsx.verify(mirror_book, out, Settings())

        assert result.content == []
        assert result.plans == []
        assert result.stable
        assert result.clean
        # Two workouts x (Source, the mirror as Source x 1/3, none) x seeds.
        assert result.counts["plans"] == 2 * 3 * 10
        assert (result.counts["stretch sets"], result.counts["mirrors"]) == (1, 1)

    def test_verify_finds_a_wrong_scale(self, mirror_book, tmp_path):
        document = import_xlsx.import_workbook(mirror_book).document
        document["tonight"]["stretch_scale"] = 0.5
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(document), encoding="utf-8")
        result = import_xlsx.verify(mirror_book, out, Settings())
        assert result.content == [
            "tonight's stretch scale: 0.3333333333333333 in the workbook, 0.5 in "
            "the file"
        ]

    def test_verify_finds_a_missing_scale(self, mirror_book, tmp_path):
        document = import_xlsx.import_workbook(mirror_book).document
        del document["tonight"]["stretch_scale"]
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(document), encoding="utf-8")
        result = import_xlsx.verify(mirror_book, out, Settings())
        assert not result.clean
        assert any("stretch scale" in line for line in result.content)

    def test_the_report_names_the_mirror_and_tonights_scale(
        self, mirror_book, tmp_path, capsys
    ):
        empty_log_beside(tmp_path / "w.json")
        assert import_xlsx.main([str(mirror_book), str(tmp_path / "w.json")]) == 0
        report = capsys.readouterr().out
        assert "   - 'Third' = 'Source' x 1/3" in report
        assert "   Tonight: 'Source' x 1/3" in report
        assert "Result: clean" in report

    def test_tonight_reads_as_the_workbook_does(self, mirror_book, tmp_path):
        from homegym.content import selected_stretch_block
        from homegym.workbook import read_workbook

        out = tmp_path / "workouts.json"
        out.write_text(
            store.dumps(import_xlsx.import_workbook(mirror_book).document),
            encoding="utf-8",
        )
        from_json = selected_stretch_block(store.read_workouts(out))
        from_xlsx = selected_stretch_block(read_workbook(mirror_book))
        assert (from_xlsx.heading, from_json.heading) == ("Third", "Source")
        chances = [chance(s) for s in from_json.stretches]
        assert chances == pytest.approx([s.probability for s in from_xlsx.stretches])
        assert chances == pytest.approx([1.0, 0.2])


class TestTonightsStretches:
    MIRRORS = {"Third": Mirror(source="Source", scale=1 / 3)}

    def test_a_pointer_to_a_mirror_becomes_its_source_and_scale(self):
        assert import_xlsx.tonights_stretches(" third ", self.MIRRORS) == (
            "Source",
            1 / 3,
        )

    @pytest.mark.parametrize("pointer", ["Source", "none", "Other"])
    def test_any_other_pointer_stays_with_no_scale(self, pointer):
        assert import_xlsx.tonights_stretches(pointer, self.MIRRORS) == (
            pointer,
            None,
        )


@pytest.mark.parametrize(
    "scale, shown",
    [(1 / 3, "1/3"), (0.1, "1/10"), (0.5, "1/2"), (0.4, "0.4"), (2.0, "2.0")],
)
def test_a_scale_is_shown_as_a_person_reads_it(scale, shown):
    assert import_xlsx.scale_text(scale) == shown


class TestTargetsTheImportRefuses:
    @pytest.fixture(autouse=True)
    def no_settings_file(self, monkeypatch):
        monkeypatch.setattr(import_xlsx, "load_settings", lambda: Settings())

    def test_never_over_the_workbook_itself(self, book, capsys):
        before = book.read_bytes()
        assert import_xlsx.main([str(book), str(book), "--overwrite"]) == 2
        assert "is not a .json file" in capsys.readouterr().err
        assert book.read_bytes() == before
        assert not list(book.parent.glob("*.backup-*"))

    @pytest.mark.parametrize("name", ["other.xlsx", "notes.txt", "workouts"])
    def test_never_a_target_that_is_not_json(self, book, tmp_path, capsys, name):
        target = tmp_path / name
        target.write_text("keep me", encoding="utf-8")
        assert import_xlsx.main([str(book), str(target), "--overwrite"]) == 2
        assert "is not a .json file" in capsys.readouterr().err
        assert target.read_text(encoding="utf-8") == "keep me"

    def test_never_the_source_by_another_name(self, tmp_path, capsys):
        # A source that ends in .json passes the ending check; the same file
        # under another spelling of its path must still be refused.
        source = tmp_path / "book.json"
        source.write_text("mine", encoding="utf-8")
        other_spelling = tmp_path / "." / "book.json"
        assert import_xlsx.main([str(source), str(other_spelling), "--overwrite"]) == 2
        assert "is the workbook itself" in capsys.readouterr().err
        assert source.read_text(encoding="utf-8") == "mine"

    def test_a_folder_is_refused(self, book, tmp_path, capsys):
        folder = tmp_path / "workouts.json"
        folder.mkdir()
        assert import_xlsx.main([str(book), str(folder), "--overwrite"]) == 2
        assert "is a folder" in capsys.readouterr().err
        assert folder.is_dir() and not list(folder.iterdir())


class TestWriteErrors:
    @pytest.fixture(autouse=True)
    def no_settings_file(self, monkeypatch):
        monkeypatch.setattr(import_xlsx, "load_settings", lambda: Settings())

    def test_a_file_held_open_elsewhere(self, book, tmp_path, monkeypatch, capsys):
        out = tmp_path / "workouts.json"
        out.write_text("mine", encoding="utf-8")
        empty_log_beside(out)

        def in_use(source, target):
            raise PermissionError(13, "Permission denied", str(target))

        monkeypatch.setattr(import_xlsx.os, "replace", in_use)
        assert import_xlsx.main([str(book), str(out), "--overwrite"]) == 2
        err = capsys.readouterr().err
        assert f"error: could not write {out}" in err
        assert "Permission denied; the file there is unchanged" in err
        assert "Traceback" not in err
        assert out.read_text(encoding="utf-8") == "mine"
        assert not list(tmp_path.glob("*.tmp"))

    def test_a_folder_that_cannot_be_written(self, book, tmp_path, monkeypatch, capsys):
        out = tmp_path / "workouts.json"
        empty_log_beside(out)

        def read_only(*_args, **_kwargs):
            raise PermissionError(13, "Permission denied", str(tmp_path))

        monkeypatch.setattr(store.tempfile, "NamedTemporaryFile", read_only)
        assert import_xlsx.main([str(book), str(out)]) == 2
        assert "Permission denied; nothing was written" in capsys.readouterr().err
        assert not out.exists()


class TestMarkersBecomeTicks:
    """Each marker family on the first, a middle and the last row, on a row
    '&&' splits, and twice: the ticks it becomes, and the same plans as the
    workbook for seeds 1-20 with stretches after the last exercise on and
    off."""

    START = "_no_stretching_before_this_"

    def raw(self, names):
        from homegym.content import (
            RawBlock,
            RawCell,
            RawContent,
            RawRow,
        )

        def row(name, n, time, **extra):
            fields = {"time": RawCell(dt.timedelta(seconds=time), f"r{n}, time")}
            fields.update(
                {key: RawCell(value, f"r{n}, {key}") for key, value in extra.items()}
            )
            return RawRow(
                name=name, row=n, name_where=f"r{n}", time_where=f"r{n}", fields=fields
            )

        workout = RawBlock(
            heading="W",
            place="W",
            rows_place="W",
            empty_place="W",
            rows=tuple(row(name, n, 150) for n, name in enumerate(names, 1)),
        )
        stretches = RawBlock(
            heading="S",
            place="S",
            rows_place="S",
            empty_place="S",
            rows=tuple(
                row(f"stretch {n}", n, 20, probability=0.9, effort=2)
                for n in range(1, 41)
            ),
        )
        return RawContent(
            workouts=(workout,),
            exercise_defaults=(),
            stretch_defaults=None,
            stretch_blocks=(stretches,),
            workout_pointer="W",
            stretch_pointer="S",
            workout_pointer_where="tonight",
            stretch_pointer_where="tonight",
            stretch_defaults_place="the stretch pool",
        )

    def ticks(self, names):
        ticked, notes = import_xlsx.ticks_for_markers(self.raw(names), Settings())
        rows = ticked.workouts[0].rows
        return [r.name for r in rows], [r.no_stretch_after for r in rows], notes

    CASES = {
        # name: (rows, ticks)
        "x first": (["a _x_", "b", "c", "d", "e"], [1, 0, 0, 0, 0]),
        "x middle": (["a", "b", "c _x_", "d", "e"], [0, 0, 1, 0, 0]),
        "x last": (["a", "b", "c", "d", "e _x_"], [0, 0, 0, 0, 1]),
        "nostretch middle": (["a", "b _nostretch_", "c", "d", "e"], [0, 1, 0, 0, 0]),
        "x twice": (["a _x_", "b", "c", "d _x_", "e"], [1, 0, 0, 1, 0]),
        "x on a pair": (["a", "b && c _x_", "d", "e"], [0, 1, 0, 0]),
        "nopri first": (["a _nopri_", "b", "c", "d", "e"], [0, 0, 0, 0, 0]),
        "nopri middle": (["a", "b", "c _nopri_", "d", "e"], [1, 1, 0, 0, 0]),
        "nopri last": (["a", "b", "c", "d", "e _nopri_"], [1, 1, 1, 1, 0]),
        "nopri twice, the last decides": (
            ["a", "b _nopri_", "c", "d _nopri_", "e"],
            [1, 1, 1, 0, 0],
        ),
        "nopri on a pair": (["a", "b", "c && d _nopri_", "e"], [1, 1, 0, 0]),
        "noafter first": (["a _noafter_", "b", "c", "d", "e"], [1, 1, 1, 1, 1]),
        "noafter middle": (["a", "b", "c _noafter_", "d", "e"], [0, 0, 1, 1, 1]),
        "noafter last": (["a", "b", "c", "d", "e _noafter_"], [0, 0, 0, 0, 1]),
        "noafter twice, the first decides": (
            ["a", "b _noafter_", "c", "d _noafter_", "e"],
            [0, 1, 1, 1, 1],
        ),
        "noafter on a pair": (["a", "b && c _noafter_", "d", "e"], [0, 1, 1, 1]),
        "start first": ([f"a {START}", "b", "c", "d", "e"], [0, 0, 0, 0, 0]),
        "start middle": (["a", "b", f"c {START}", "d", "e"], [1, 1, 0, 0, 0]),
        "start last": (["a", "b", "c", "d", f"e {START}"], [1, 1, 1, 1, 0]),
        "start twice, the first decides": (
            ["a", f"b {START}", "c", f"d {START}", "e"],
            [1, 0, 0, 0, 0],
        ),
        "start and nopri and noafter": (
            ["a", f"b {START}", "c _x_", "d _nopri_", "e _noafter_", "f"],
            [1, 1, 1, 0, 1, 1],
        ),
        "a pair that may be drawn": (
            ["a", "b && c // d _x_", "e _nopri_", "f"],
            [1, 1, 0, 0],
        ),
    }

    @pytest.mark.parametrize("case", list(CASES))
    def test_the_ticks_each_marker_becomes(self, case):
        rows, expected = self.CASES[case]
        names, ticks, notes = self.ticks(rows)
        assert ticks == [bool(t) for t in expected]
        assert all("_" not in name for name in names)
        assert notes == []

    @pytest.mark.parametrize("allow_tail", [True, False])
    @pytest.mark.parametrize("case", list(CASES))
    def test_the_ticks_plan_as_the_markers_do(self, case, allow_tail):
        from homegym.content import build_content

        raw = self.raw(self.CASES[case][0])
        ticked, _ = import_xlsx.ticks_for_markers(raw, Settings())
        settings = Settings(allow_stretches_after_last_exercise=allow_tail)
        marked, as_ticks = build_content(raw), build_content(ticked)
        for seed in range(1, 21):
            mine = import_xlsx._plan_text(marked, "W", seed, settings)
            theirs = import_xlsx._plan_text(as_ticks, "W", seed, settings)
            assert mine == theirs, seed

    def test_the_start_marker_on_a_split_row_is_listed(self):
        names, ticks, notes = self.ticks(["a", "b", f"c && d {self.START}", "e"])
        assert names == ["a", "b", "c && d", "e"]
        assert ticks == [True, True, False, False]
        assert notes == [
            "r3: the stretch-start marker on a row that '&&' splits also keeps "
            "the rests inside the row silent; only the rows above it are ticked"
        ]

    def test_the_markers_the_run_is_set_up_with(self):
        settings = Settings(no_stretch_markers=("_rest_",))
        ticked, _ = import_xlsx.ticks_for_markers(
            self.raw(["a _rest_", "b _x_", "c"]), settings
        )
        rows = ticked.workouts[0].rows
        # '_x_' is not a marker in this setup, so it stays in the name.
        assert [(r.name, r.no_stretch_after) for r in rows] == [
            ("a", True),
            ("b _x_", False),
            ("c", False),
        ]

    def test_a_name_of_only_markers_is_kept_and_listed(self):
        names, ticks, notes = self.ticks(["a", "_x_", "c"])
        assert names == ["a", "_x_", "c"]
        assert ticks == [False, True, False]
        assert notes == ["r2: '_x_' is nothing but markers; the name is kept as it is"]

    def test_the_import_writes_the_ticks(self, tmp_path):
        path = build_workbook(
            tmp_path / "marked.xlsx",
            exercises=(
                "Monday",
                [
                    (
                        "Monday",
                        ["Name", "Time"],
                        [
                            ("warm up _nopri_", None),
                            ("deadlift _x_", None),
                            ("15 pushups", FORTY),
                        ],
                    )
                ],
            ),
        )
        document = import_xlsx.import_workbook(path).document
        assert document["exercise_sets"][0]["rows"] == [
            {"name": "warm up"},
            {"name": "deadlift", "no_stretch_after": True},
            {"name": "15 pushups", "time": "0:40"},
        ]
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(document), encoding="utf-8")
        assert import_xlsx.verify(path, out, Settings()).clean


class TestProbabilityBecomesFrequency:
    """Schema 4: each probability p becomes f = p x N, N the sessions a week
    the session log shows on the day (or --per-week). On that day, with no
    stretch done, every row keeps its chance, a mirror's scale included."""

    def evening(self, tmp_path, rows):
        return build_workbook(
            tmp_path / "book.xlsx",
            stretches=(
                "Evening",
                [("Evening", ["Name", "Time", "Probability", "Effort"], rows)],
            ),
            stretch_default_values=None,
        )

    def test_a_frequency_too_large_stops_the_import(self, tmp_path, capsys):
        book = self.evening(tmp_path, [("huge", dt.time(0, 0, 30), 1e308, None)])
        out = tmp_path / "w.json"
        assert import_xlsx.main([str(book), str(out), "--per-week", "3.25"]) == 2
        assert "is too large to be a frequency" in capsys.readouterr().err
        assert not out.exists()

    def test_each_probability_becomes_p_times_n_exactly(self, tmp_path):
        rows = [
            ("half", dt.time(0, 0, 30), 0.5, None),
            ("rare", dt.time(0, 0, 30), 0.0448875, None),
            ("always", dt.time(0, 0, 30), 1, None),
            ("blank", dt.time(0, 0, 30), None, None),
            ("under a factor too", dt.time(0, 0, 30), 10, None),
            ("never", dt.time(0, 0, 30), 0, None),
        ]
        imported = import_xlsx.import_workbook(
            self.evening(tmp_path, rows), per_week=3.25
        )
        frequencies = {
            row["name"]: row.get("frequency")
            for row in imported.document["stretch_sets"][0]["rows"]
        }
        assert frequencies == {
            "half": 1.625,
            "rare": 0.0448875 * 3.25,
            "always": None,  # every session, no cap
            "blank": None,
            "under a factor too": 32.5,
            "never": 0,
        }
        assert all(
            "probability" not in row
            for row in imported.document["stretch_sets"][0]["rows"]
        )

    def test_the_report_prints_n_and_each_conversion(self, tmp_path, capsys):
        rows = [
            ("a", dt.time(0, 0, 30), 0.5, None),
            ("b", dt.time(0, 0, 30), 0.5, None),
            ("c", dt.time(0, 0, 30), 0.0448875, None),
            ("d", dt.time(0, 0, 30), None, None),
        ]
        book = self.evening(tmp_path, rows)
        out = tmp_path / "w.json"
        assert import_xlsx.main([str(book), str(out), "--per-week", "3.25"]) == 0
        report = capsys.readouterr().out
        assert "5. Probability became frequency (times a week):" in report
        assert "   - N = 3.25 sessions a week, as given with --per-week." in report
        assert "   - probability 0.0448875 -> frequency 0.146 a week: 1 row" in report
        assert "   - probability 0.5 -> frequency 1.62 a week: 2 rows" in report
        assert "   - no probability -> no frequency (every session): 1 row" in report
        assert "Result: clean" in report
        report.encode("cp1252")  # prints on a Windows console

    def test_n_comes_from_the_session_log_read_only(self, tmp_path, capsys):
        log_path = tmp_path / "log.sqlite3"
        now = dt.datetime.now()
        # 8 sessions in the last 28 days, and one long before, so the log is
        # older than the window.
        for days in (1, 2, 3, 4, 5, 6, 7, 8, 60):
            log = SessionLog(log_path)
            log.start("Legs", now - dt.timedelta(days=days, hours=1))
            log.record_exercise("squats", now - dt.timedelta(days=days))
            log.finish(now - dt.timedelta(days=days))
        before = hashlib.sha256(log_path.read_bytes()).hexdigest()
        settings = Settings(session_log_path=log_path)

        per_week, source = import_xlsx.log_per_week(settings)
        assert per_week == pytest.approx(2.0)
        assert "from the session log" in source
        book = self.evening(tmp_path, [("a", dt.time(0, 0, 30), 0.5, None)])
        imported = import_xlsx.import_workbook(book, settings)
        assert imported.per_week == pytest.approx(2.0)
        assert imported.document["stretch_sets"][0]["rows"][0]["frequency"] == 1
        assert hashlib.sha256(log_path.read_bytes()).hexdigest() == before

    def test_a_log_with_no_session_gives_n_1_with_a_warning(self, tmp_path):
        log_path = tmp_path / "log.sqlite3"
        conn = sqlite3.connect(log_path)
        conn.executescript(log_module._SCHEMA)
        conn.close()
        settings = Settings(session_log_path=log_path)
        per_week, source = import_xlsx.log_per_week(settings)
        assert per_week == 1.0
        assert "holds no session yet" in source
        assert "Warning: if you train more often than once a week" in source

    @pytest.mark.parametrize("log", ["missing", "unreadable"])
    def test_a_log_it_cannot_read_stops_the_import_without_per_week(
        self, tmp_path, monkeypatch, capsys, log
    ):
        # The log beside the file the import writes, w.json.
        log_path = tmp_path / "w.session_log.sqlite3"
        if log == "unreadable":
            log_path.write_bytes(b"not a database" * 100)
        why = "there is no session log" if log == "missing" else "cannot be read"
        settings = Settings(session_log_path=log_path)
        with pytest.raises(SettingsError, match="add --per-week N"):
            import_xlsx.log_per_week(settings)

        book = self.evening(tmp_path, [("a", dt.time(0, 0, 30), 0.5, None)])
        out = tmp_path / "w.json"
        monkeypatch.setattr(import_xlsx, "load_settings", lambda: settings)
        assert import_xlsx.main([str(book), str(out)]) == 2
        err = capsys.readouterr().err
        assert why in err and str(log_path) in err
        assert "cannot tell how often you train" in err
        assert "add --per-week N" in err
        assert not out.exists()
        # With --per-week it goes ahead, and the log is left as it was.
        assert import_xlsx.main([str(book), str(out), "--per-week", "3"]) == 0
        assert log_path.exists() == (log == "unreadable")

    @pytest.mark.parametrize("per_week", [1, 3.25, 7])
    def test_a_mirror_above_1_verifies_clean_at_any_n(
        self, mirror_book, tmp_path, capsys, per_week
    ):
        # 'hip' has p = 3 in 'Source', mirrored at 1/3: certain in the
        # workbook's mirror, and certain in the file (f = 3N, scale inside
        # the clamp).
        out = tmp_path / "w.json"
        argv = [str(mirror_book), str(out), "--per-week", str(per_week)]
        assert import_xlsx.main(argv) == 0
        assert "Result: clean" in capsys.readouterr().out
        rows = json.loads(out.read_text(encoding="utf-8"))["stretch_sets"][0]["rows"]
        assert [row.get("frequency") for row in rows] == pytest.approx(
            [3 * per_week, 0.6 * per_week]
        )

    def test_a_later_verify_with_another_n_is_not_clean(
        self, mirror_book, tmp_path, capsys
    ):
        out = tmp_path / "w.json"
        import_xlsx.main([str(mirror_book), str(out), "--per-week", "3.25"])
        capsys.readouterr()
        assert (
            import_xlsx.main(
                [str(mirror_book), str(out), "--verify", "--per-week", "2"]
            )
            == 1
        )
        assert (
            import_xlsx.main(
                [str(mirror_book), str(out), "--verify", "--per-week", "3.25"]
            )
            == 0
        )

    @pytest.mark.parametrize("value", ["0.5", "nan", "inf", "-2"])
    def test_per_week_must_be_a_number_from_1(self, value, tmp_path):
        with pytest.raises(SystemExit):
            import_xlsx.main(
                [
                    str(tmp_path / "b.xlsx"),
                    str(tmp_path / "w.json"),
                    "--per-week",
                    value,
                ]
            )


class TestTimesEqualToTheDefault:
    """A plain exercise set row whose time only repeats the Exercises default
    is left blank, so it inherits."""

    ROWS = [
        ("deadlift", dt.time(0, 6, 0)),  # = the default: blanked
        ("Deadlift", dt.time(0, 6, 1)),  # one second off: kept
        ("prepare", None),  # blank already
        ("deadlift // prepare", dt.time(0, 6, 0)),  # an expression row: kept
        ("lunges", dt.time(0, 2, 0)),  # no default: kept
        ("deadlift && deadlift", dt.time(0, 6, 0)),  # kept, as // is
    ]

    def legs(self, tmp_path):
        return build_workbook(
            tmp_path / "book.xlsx",
            exercises=("Legs", [("Legs", ["Name", "Time"], self.ROWS)]),
        )

    def written(self, tmp_path):
        book = self.legs(tmp_path)
        imported = import_xlsx.import_workbook(book, per_week=1)
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(imported.document), encoding="utf-8")
        return book, out, imported

    def test_only_a_plain_row_equal_to_its_default_is_blanked(self, tmp_path):
        _, _, imported = self.written(tmp_path)
        (legs,) = imported.document["exercise_sets"]
        assert legs["rows"] == [
            {"name": "deadlift"},
            {"name": "Deadlift", "time": "6:01"},
            {"name": "prepare"},
            {"name": "deadlift // prepare", "time": "6:00"},
            {"name": "lunges", "time": "2:00"},
            {"name": "deadlift && deadlift", "time": "6:00"},
        ]
        assert imported.blanked == [import_xlsx.Blanked("Legs", "deadlift", "6:00")]
        # The stretch set's rows repeat their Stretches default too: left blank
        # the same way.
        stretch1 = next(
            b for b in imported.document["stretch_sets"] if b["name"] == "Stretch1"
        )
        assert all("time" not in row for row in stretch1["rows"])
        assert imported.blanked_stretches == [
            import_xlsx.Blanked("Stretch1", "stretch left hip", "1:20"),
            import_xlsx.Blanked("Stretch1", "neck rolls", "0:40"),
            import_xlsx.Blanked("Stretch1", "couch stretch", "2:00"),
        ]

    def test_the_name_is_matched_as_the_program_matches_it(self, tmp_path):
        book = build_workbook(
            tmp_path / "book.xlsx",
            exercises=(
                "Legs",
                [
                    (
                        "Legs",
                        ["Name", "Time"],
                        [
                            ("  DEADLIFT ", dt.time(0, 6, 0)),
                            ("15   PUSHUPS", dt.time(0, 0, 31)),
                        ],
                    )
                ],
            ),
        )
        (legs,) = import_xlsx.import_workbook(book, per_week=1).document[
            "exercise_sets"
        ]
        # The workbook reader trims the ends and closes up inner spaces.
        assert legs["rows"] == [{"name": "DEADLIFT"}, {"name": "15 PUSHUPS"}]

    def test_case_and_inner_whitespace_match_as_the_program_matches(self):
        sets, blanked = import_xlsx.blank_default_times(
            [{"name": "S", "rows": [{"name": " 15 \t  PUSHUPS ", "time": "0:31"}]}],
            [{"name": "15 pushups", "time": "0:31"}],
        )
        assert sets[0]["rows"] == [{"name": " 15 \t  PUSHUPS "}]  # kept as written
        assert [b.row for b in blanked] == [" 15 \t  PUSHUPS "]

    @pytest.mark.parametrize("name", ["deadlift", "lunges"])  # a default, none
    def test_an_absurd_number_of_seconds_is_refused_at_its_cell(self, tmp_path, name):
        book = build_workbook(
            tmp_path / "book.xlsx",
            exercises=("Legs", [("Legs", ["Name", "Time"], [(name, 1e20)])]),
        )
        with pytest.raises(
            import_xlsx.MalformedWorkbookError,
            match=r"^exercises, block 'Legs', column C, row 3: "
            r"100000000000000000000 is too long to be a duration$",
        ):
            import_xlsx.import_workbook(book, per_week=1)

    def test_an_absurd_number_is_never_equal_to_a_default(self):
        sets, blanked = import_xlsx.blank_default_times(
            [{"name": "S", "rows": [{"name": "deadlift", "time": 10**20}]}],
            [{"name": "deadlift", "time": "6:00"}],
        )
        assert sets[0]["rows"][0]["time"] == 10**20 and blanked == []

    def test_the_report_lists_them_and_verify_is_clean(self, tmp_path, capsys):
        book = self.legs(tmp_path)
        out = tmp_path / "workouts.json"
        assert import_xlsx.main([str(book), str(out), "--per-week", "1"]) == 0
        report = capsys.readouterr().out
        assert "6. Times that only repeated the default:" in report
        assert (
            "   - time equal to the Exercises default, left blank so it inherits: "
            "1 row\n   -   'Legs': deadlift (6:00)\n" in report
        )
        assert (
            "   - time equal to the Stretches default, left blank so it "
            "inherits: 3 rows\n" in report
        )
        assert (
            "7. Names cleaned:\n   - a leading ___ taken off the name: 0 names\n"
            in report
        )
        assert "8. Not carried over" in report
        assert "Result: clean" in report

    def test_a_blanked_row_plans_as_the_workbook_does(self, tmp_path):
        book, out, _ = self.written(tmp_path)
        result = import_xlsx.verify(book, out, Settings(), per_week=1)
        assert result.clean
        assert result.counts["plans"] > 0

    def test_a_written_time_that_differs_from_the_workbook_still_fails(self, tmp_path):
        book, out, _ = self.written(tmp_path)
        document = json.loads(out.read_text(encoding="utf-8"))
        document["exercise_sets"][0]["rows"][0]["time"] = "6:30"
        out.write_text(store.dumps(document), encoding="utf-8")
        result = import_xlsx.verify(book, out, Settings(), per_week=1)
        assert not result.clean
        assert any(
            "6:00 in the workbook, 6:30 in the file" in c for c in result.content
        )

    def test_a_blanked_time_whose_default_differs_fails(self, tmp_path):
        # 'Deadlift' says 6:01; blank, it would read the default 6:00.
        book, out, _ = self.written(tmp_path)
        document = json.loads(out.read_text(encoding="utf-8"))
        del document["exercise_sets"][0]["rows"][1]["time"]
        out.write_text(store.dumps(document), encoding="utf-8")
        result = import_xlsx.verify(book, out, Settings(), per_week=1)
        assert not result.clean
        assert any(
            "6:01 in the workbook, 6:00 in the file" in c for c in result.content
        )

    def test_a_row_without_a_default_that_loses_its_time_fails(self, tmp_path):
        book, out, _ = self.written(tmp_path)
        document = json.loads(out.read_text(encoding="utf-8"))
        del document["exercise_sets"][0]["rows"][4]["time"]  # lunges
        out.write_text(store.dumps(document), encoding="utf-8")
        assert not import_xlsx.verify(book, out, Settings(), per_week=1).clean

    def test_none_blanked_says_0_rows(self):
        assert import_xlsx.blanked_report([]) == [
            "time equal to the Exercises default, left blank so it inherits: 0 rows"
        ]

    @pytest.mark.parametrize(
        "row_time, default, same",
        [
            ("6:00", "6:00", True),
            ("6:00", 360, True),
            (360, "0:06:00", True),
            ("6:00", "6:01", False),
            ("1:00:00", "60:00", True),
        ],
    )
    def test_equal_is_the_same_whole_seconds(self, row_time, default, same):
        sets, blanked = import_xlsx.blank_default_times(
            [{"name": "S", "rows": [{"name": "deadlift", "time": row_time}]}],
            [{"name": "deadlift", "time": default}],
        )
        assert ("time" not in sets[0]["rows"][0]) == same
        assert len(blanked) == int(same)


class TestStretchTimesEqualToTheDefault:
    """A plain stretch set row whose time only repeats the Stretches default
    is left blank too, and plans stay the same."""

    ROWS = [
        ("stretch left hip", dt.time(0, 1, 20), None, None),  # = default: blanked
        ("neck rolls", dt.time(0, 0, 41), 0.5, 1),  # one second off: kept
        ("couch stretch", None, 1, 4),  # blank already
        ("neck rolls // couch stretch", dt.time(0, 2, 0), 1, None),  # kept
        ("toe touch", dt.time(0, 0, 30), 1, None),  # no default: kept
    ]

    def book(self, tmp_path):
        return build_workbook(
            tmp_path / "book.xlsx",
            stretches=(
                "Stretch1",
                [("Stretch1", ["Name", "Time", "Probability", "Effort"], self.ROWS)],
            ),
        )

    def test_only_a_plain_row_equal_to_its_default_is_blanked(self, tmp_path):
        imported = import_xlsx.import_workbook(self.book(tmp_path), per_week=1)
        (stretch1,) = [
            b for b in imported.document["stretch_sets"] if b["name"] == "Stretch1"
        ]
        times = [row.get("time") for row in stretch1["rows"]]
        assert times == [None, "0:41", None, "2:00", "0:30"]
        assert imported.blanked_stretches == [
            import_xlsx.Blanked("Stretch1", "stretch left hip", "1:20")
        ]

    def test_verify_is_clean_and_plans_are_the_same(self, tmp_path):
        book = self.book(tmp_path)
        imported = import_xlsx.import_workbook(book, per_week=1)
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(imported.document), encoding="utf-8")
        result = import_xlsx.verify(book, out, Settings(), per_week=1)
        assert result.clean and result.counts["plans"] > 0

    def test_a_blanked_stretch_time_whose_default_differs_fails(self, tmp_path):
        book = self.book(tmp_path)
        imported = import_xlsx.import_workbook(book, per_week=1)
        document = imported.document
        (stretch1,) = [b for b in document["stretch_sets"] if b["name"] == "Stretch1"]
        del stretch1["rows"][1]["time"]  # neck rolls 0:41 would read 0:40
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(document), encoding="utf-8")
        assert not import_xlsx.verify(book, out, Settings(), per_week=1).clean


class TestLeadingUnderscoresInNames:
    """The import takes a leading ``___`` and the spaces after it off names,
    and says loudly when a cleaned name clashes."""

    @pytest.mark.parametrize(
        "name, cleaned",
        [
            ("___decline treadmill", "decline treadmill"),
            ("___   pack down", "pack down"),
            ("_____five", "five"),
            ("__two", "__two"),  # only three or more
            ("_x_ deadlift", "_x_ deadlift"),  # a marker stays
            ("deadlift ___", "deadlift ___"),  # only at the start
            ("___", "___"),  # nothing would be left
            ("A // ___B", "A // B"),  # every name in an expression
            ("___A && ___ B 0.5 // C", "A && B 0.5 // C"),
            ("neck [___left // right]", "neck [left // right]"),
            ("A // ___", "A // ___"),  # an empty part would not read
            ("___\xa0P", "P"),  # all white space, a no-break space too
            ("___ \u2003 P", "P"),
        ],
    )
    def test_clean_name(self, name, cleaned):
        assert import_xlsx.clean_name(name) == cleaned

    def book(self, tmp_path, rows):
        return build_workbook(
            tmp_path / "book.xlsx",
            exercises=("Legs", [("Legs", ["Name", "Time"], rows)]),
        )

    def test_names_are_cleaned_and_listed(self, tmp_path, capsys):
        book = self.book(
            tmp_path, [("___lunges", dt.time(0, 2, 0)), ("deadlift", None)]
        )
        out = tmp_path / "workouts.json"
        assert import_xlsx.main([str(book), str(out), "--per-week", "1"]) == 0
        report = capsys.readouterr().out
        document = json.loads(out.read_text(encoding="utf-8"))
        assert [r["name"] for r in document["exercise_sets"][0]["rows"]] == [
            "lunges",
            "deadlift",
        ]
        assert (
            "7. Names cleaned:\n   - a leading ___ taken off the name: 1 name\n"
            "   -   exercise set 'Legs': '___lunges' -> 'lunges'\n" in report
        )
        assert "!!!" not in report
        assert "Result: clean" in report

    def test_a_clash_that_changes_a_value_stops_the_import(self, tmp_path, capsys):
        # '___deadlift' has no time and read no default (5:00, 1:00);
        # 'deadlift' would read 6:00 and 1:20.
        book = self.book(tmp_path, [("___deadlift", None), ("prepare", None)])
        out = tmp_path / "workouts.json"
        assert import_xlsx.main([str(book), str(out), "--per-week", "1"]) == 2
        error = capsys.readouterr().err
        assert "nothing is written" in error
        assert (
            "!!! exercise set 'Legs': '___deadlift' -> 'deadlift': now shares its "
            "spoken name and the session log's history with the Exercises entry "
            "'deadlift', and a COLLISIONS line in the settings file can match it; "
            "it would now take time 5:00 -> 6:00, exercise_time 1:00 -> 1:20" in error
        )
        assert not out.exists()

    def test_a_clash_that_changes_nothing_is_a_note(self, tmp_path, capsys):
        # 'prepare' in the pool has a time and no exercise time; the row has
        # its own time: every value stays as it was.
        book = self.book(tmp_path, [("___prepare", dt.time(0, 2, 0))])
        out = tmp_path / "workouts.json"
        assert import_xlsx.main([str(book), str(out), "--per-week", "1"]) == 0
        report = capsys.readouterr().out
        assert (
            "   -   ! exercise set 'Legs': '___prepare' -> 'prepare': now shares its "
            "spoken name and the session log's history with the Exercises entry "
            "'prepare', and a COLLISIONS line in the settings file can match it; "
            "its values stay as they were\n" in report
        )
        assert "Result: clean" in report
        document = json.loads(out.read_text(encoding="utf-8"))
        assert document["exercise_sets"][0]["rows"] == [
            {"name": "prepare", "time": "2:00"}
        ]

    def test_a_name_that_meets_another_row_is_a_note(self, tmp_path):
        # Two rows of one name are fine in an exercise set.
        book = self.book(
            tmp_path, [("___lunges", dt.time(0, 2, 0)), ("Lunges", dt.time(0, 2, 0))]
        )
        imported = import_xlsx.import_workbook(book, per_week=1)
        assert imported.cleaned == [
            import_xlsx.Cleaned(
                "exercise set 'Legs'",
                "___lunges",
                "lunges",
                "same name as row 2 in exercise set 'Legs'; its values stay as they "
                "were",
                "note",
            )
        ]

    @pytest.mark.parametrize("changes, outcome", [(False, "note"), (True, "stop")])
    def test_a_clash_stops_only_when_a_value_would_change(self, changes, outcome):
        assert import_xlsx._clash_outcome(changes) == outcome

    def test_two_stretch_rows_of_one_name_stop(self, tmp_path):
        rows = [
            ("___neck rolls", dt.time(0, 0, 40), 0.5, 1),
            ("neck rolls", dt.time(0, 0, 40), 0.5, 1),
        ]
        book = build_workbook(
            tmp_path / "book.xlsx",
            stretches=(
                "Stretch1",
                [("Stretch1", ["Name", "Time", "Probability", "Effort"], rows)],
            ),
        )
        with pytest.raises(import_xlsx.NameClash) as caught:
            import_xlsx.import_workbook(book, per_week=1)
        assert "same name as row 2 in stretch set 'Stretch1'" in str(caught.value)

    def test_verify_compares_the_cleaned_names(self, tmp_path):
        book = self.book(tmp_path, [("___lunges", dt.time(0, 2, 0))])
        imported = import_xlsx.import_workbook(book, per_week=1)
        out = tmp_path / "workouts.json"
        out.write_text(store.dumps(imported.document), encoding="utf-8")
        assert import_xlsx.verify(book, out, Settings(), per_week=1).clean
        # A file that kept the old name no longer matches.
        document = imported.document
        document["exercise_sets"][0]["rows"][0]["name"] = "___lunges"
        out.write_text(store.dumps(document), encoding="utf-8")
        assert not import_xlsx.verify(book, out, Settings(), per_week=1).clean


def _doc(exercises=(), stretches=(), exercise_rows=(), stretch_rows=()):
    return {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "Hips"},
        "pools": {"exercises": list(exercises), "stretches": list(stretches)},
        "exercise_sets": [{"name": "Legs", "rows": list(exercise_rows)}],
        "stretch_sets": [{"name": "Hips", "rows": list(stretch_rows)}],
    }


class TestEveryResolvedValueIsCompared:
    """A clash is any row whose values change when the names are cleaned,
    also a row whose own name stays: each part of each row, before and after."""

    def test_a_pool_name_cleaned_onto_a_plain_row_stops(self):
        document = _doc(
            exercises=[{"name": "___Plank", "time": "1:00"}],
            exercise_rows=[{"name": "Plank"}],
        )
        _, cleaned = import_xlsx.clean_names(document)
        (row,) = [c for c in cleaned if c.place == "exercise set 'Legs'"]
        assert row.stops
        assert row.clash == (
            "now reads the Exercises entry 'Plank', which it did not before; "
            "it would now take time 5:00 -> 1:00"
        )
        assert "'Plank' keeps its name" in str(import_xlsx.NameClash(cleaned))

    def test_a_stretch_pool_name_cleaned_onto_a_row_stops(self):
        document = _doc(
            stretches=[{"name": "___Neck", "time": "0:40", "effort": 4}],
            stretch_rows=[{"name": "Neck", "frequency": 2}],
        )
        _, cleaned = import_xlsx.clean_names(document)
        (row,) = [c for c in cleaned if c.place == "stretch set 'Hips'"]
        assert row.stops
        assert "it would now take time none -> 0:40, effort 2 -> 4" in row.clash

    def test_a_part_cleaned_with_its_pool_entry_still_reads_it(self):
        document = _doc(
            exercises=[{"name": "___B", "time": "0:30"}],
            exercise_rows=[{"name": "A // ___B"}],
        )
        result, cleaned = import_xlsx.clean_names(document)
        assert [c.outcome for c in cleaned] == ["clean", "clean"]
        assert result["exercise_sets"][0]["rows"] == [{"name": "A // B"}]
        assert result["pools"]["exercises"] == [{"name": "B", "time": "0:30"}]

    def test_a_part_that_would_lose_its_pool_entry_stops(self):
        # The pool entry 'neck ___left' is no name start, so it stays; the
        # bracket part is cleaned and would no longer read it.
        document = _doc(
            exercises=[
                {"name": "neck ___left", "time": "0:30", "exercise_time": "0:20"}
            ],
            exercise_rows=[{"name": "neck [___left // right]", "time": "2:00"}],
        )
        _, cleaned = import_xlsx.clean_names(document)
        (row,) = cleaned
        assert row.stops
        assert row.clash == (
            "no longer reads the Exercises entry 'neck ___left'; it would now "
            "take 'neck left' exercise_time 0:20 -> 1:00"
        )

    def test_a_part_that_changes_names_its_part(self):
        document = _doc(
            exercises=[{"name": "___B", "time": "0:30", "exercise_time": "0:20"}],
            exercise_rows=[{"name": "A // B"}],
        )
        _, cleaned = import_xlsx.clean_names(document)
        (row,) = [c for c in cleaned if c.place == "exercise set 'Legs'"]
        assert "'B' time 5:00 -> 0:30, 'B' exercise_time 1:00 -> 0:20" in row.clash

    def test_a_tidy_with_a_pool_clash_writes_nothing(self, tmp_path):
        from homegym.tidy_workouts import TidyError, tidy_file

        path = tmp_path / "workouts.json"
        document = _doc(
            exercises=[{"name": "___Plank", "time": "1:00"}],
            exercise_rows=[{"name": "Plank"}],
            stretches=[{"name": "hip", "time": "1:00"}],
            stretch_rows=[{"name": "hip", "frequency": 1}],
        )
        path.write_text(store.dumps(document), encoding="utf-8")
        before = path.read_bytes()
        with pytest.raises(TidyError, match="time 5:00 -> 1:00"):
            tidy_file(path)
        assert path.read_bytes() == before
        assert [p.name for p in tmp_path.iterdir()] == ["workouts.json"]


class TestOneStretchHistoryAcrossSets:
    """The stretch history is kept by row name alone, so a cleaned name
    that meets a stretch row in another set would share its history."""

    @staticmethod
    def two_sets(first, second):
        document = _doc(stretches=[{"name": "hip", "time": "1:00"}])
        document["stretch_sets"] = [
            {"name": "H", "rows": [{"name": first, "time": "0:40"}]},
            {"name": "K", "rows": [{"name": second, "time": "0:40"}]},
        ]
        return document

    def test_a_name_that_meets_a_row_in_another_set_stops(self):
        _, cleaned = import_xlsx.clean_names(self.two_sets("___neck", "neck"))
        (row,) = cleaned
        assert row.stops
        assert row.clash == (
            "same name as a row in stretch set 'K': the two would share one "
            "stretch history, so each would count the other's sessions"
        )

    def test_a_history_shared_already_is_no_clash(self):
        result, cleaned = import_xlsx.clean_names(self.two_sets("___neck", "___Neck"))
        assert [c.outcome for c in cleaned] == ["clean", "clean"]
        assert [b["rows"][0]["name"] for b in result["stretch_sets"]] == [
            "neck",
            "Neck",
        ]

    def test_it_is_never_a_note(self):
        _, cleaned = import_xlsx.clean_names(self.two_sets("___neck", "neck"))
        assert [c.outcome for c in cleaned] == ["stop"]
