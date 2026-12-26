"""Reads an Excel workbook: sheets, block layout, pointers.

For a user who keeps the workouts in Excel, and for the import into a workout
file. This module knows only the Excel layout: it finds the sheets, the blocks
and the pointer cells, and hands every row on as a
:class:`~.content.RawContent` with each cell's value and its place (sheet,
block, column and row). What the values mean — and every error about them —
belongs to :func:`~.content.build_content`. This is the only module that
imports openpyxl. It never writes to the workbook.

Every name is matched forgivingly — surrounding whitespace and letter case
ignored — via :func:`~.content.normalize_name`, field names included.
"""

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

from . import content as _content
from .content import (
    DEFAULT_VALUES_HEADING,
    MalformedWorkbookError,
    RawBlock,
    RawCell,
    RawContent,
    RawLookup,
    RawRow,
    WorkbookContent,
    build_content,
    normalize_name,
)
from .content import is_blank as _blank

EXERCISES_SHEET = "exercises"
STRETCHES_SHEET = "stretches"
DEFAULT_VALUES_SHEET = "default_values"
DEFAULT_EXERCISES_BLOCK = "exercises"
DEFAULT_STRETCHES_BLOCK = "stretches"
DEFAULT_SETTINGS_BLOCK = "settings"

# The fields whose cells hold a duration, converted from Excel's shapes.
_DURATION_FIELDS = ("time", "exercise time")

# openpyxl hands a duration past 24 hours back as a datetime counted from
# this day: 25:00:00 in a clock-formatted cell arrives as 1900-01-01 01:00.
_EXCEL_DAY_ZERO = dt.datetime(1899, 12, 31)


def _excel_duration(value):
    """Normalise the shapes Excel stores a duration in to ``timedelta``.

    Real workbooks hold ``datetime.time`` below 24 hours, ``timedelta`` for
    ``[h]:mm:ss``-formatted cells, and ``datetime`` once a clock-formatted
    duration passes 24 hours. Anything else is passed on untouched, so the
    check in :func:`~.content.as_duration` can report it as it is."""
    if isinstance(value, dt.timedelta):
        return value
    if isinstance(value, dt.datetime):
        return value - _EXCEL_DAY_ZERO
    if isinstance(value, dt.time):
        return dt.timedelta(
            hours=value.hour, minutes=value.minute, seconds=value.second
        )
    return value


def as_duration(value, where: str) -> dt.timedelta:
    """A duration from an Excel cell value, checked; anything that is not a
    time value — a string, a bare number — is reported, not guessed at."""
    return _content.as_duration(_excel_duration(value), where)


def column_letter(index: int) -> str:
    """The Excel letters of a 0-based column index."""
    return get_column_letter(index + 1)


def _open(path: Path, data_only: bool):
    """The workbook, read only. What openpyxl raises for a file that is no
    workbook says little, and is of many kinds; a file that cannot be read at
    all is an ``OSError`` and says why itself."""
    try:
        return openpyxl.load_workbook(path, data_only=data_only, read_only=True)
    except OSError:
        raise
    except Exception as exc:  # noqa: BLE001 - see above
        raise MalformedWorkbookError(
            f"{path} cannot be read as an Excel workbook — it must be an .xlsx "
            f"file, saved by Excel and with no password "
            f"({type(exc).__name__}: {str(exc)[:200]})"
        ) from exc


def read_sheet_grids(path: Path, formulas: bool = False) -> dict[str, list[tuple]]:
    """Every sheet as rows of cell values, by sheet name, opened read-only.
    With ``formulas`` a formula cell holds its formula text; without, the
    value Excel last calculated."""
    wb = _open(path, data_only=not formulas)
    try:
        return {
            name: [tuple(row) for row in wb[name].iter_rows(values_only=True)]
            for name in wb.sheetnames
        }
    finally:
        wb.close()


def read_workbook(path: Path) -> WorkbookContent:
    """The workbook's content, with every value checked."""
    return build_content(read_raw_workbook(path))


def read_raw_workbook(path: Path) -> RawContent:
    """The workbook's blocks and rows as they stand, layout checked."""
    if not Path(path).exists():
        raise FileNotFoundError(f"workbook not found: {path}")
    wb = _open(path, data_only=True)
    try:
        # The exercises and stretches sheets must be present. The default_values
        # sheet is optional for old/small workbooks. Any other extra sheet is
        # ignored rather than rejected — the program reads no sheet it does not
        # recognise, so a stray ``scratch`` tab in a hand-edited workbook is
        # harmless, not a startup error. Do not "tighten" this into an exact
        # sheet set: that would punish an ordinary Excel habit for no gain.
        sheets = {normalize_name(name): wb[name] for name in wb.sheetnames}
        for required in (EXERCISES_SHEET, STRETCHES_SHEET):
            if required not in sheets:
                raise MalformedWorkbookError(
                    f"workbook has no {required!r} sheet — found {wb.sheetnames}"
                )
        exercises = _Sheet(EXERCISES_SHEET, sheets[EXERCISES_SHEET])
        stretches = _Sheet(STRETCHES_SHEET, sheets[STRETCHES_SHEET])
        default_values_sheet = (
            sheets[DEFAULT_VALUES_SHEET] if DEFAULT_VALUES_SHEET in sheets else None
        )
        default_values_blocks = (
            _Sheet(
                DEFAULT_VALUES_SHEET,
                default_values_sheet,
                require_pointer=False,
            )
            if default_values_sheet is not None
            else None
        )
        legacy_default_values_table = (
            _TableSheet(DEFAULT_VALUES_SHEET, default_values_sheet)
            if default_values_sheet is not None
            else None
        )
    finally:
        wb.close()

    workouts, legacy_exercise_defaults = _read_exercises(exercises)
    exercise_defaults = list(legacy_exercise_defaults)
    stretch_defaults = None
    if default_values_blocks is not None and legacy_default_values_table is not None:
        sheet_exercise_defaults, stretch_defaults = _read_default_values_sheet(
            default_values_blocks,
            legacy_default_values_table,
        )
        if sheet_exercise_defaults is not None:
            exercise_defaults.append(sheet_exercise_defaults)
    stretch_blocks = tuple(
        _raw_block(stretches, block) for block in _find_blocks(stretches)
    )
    return RawContent(
        workouts=workouts,
        exercise_defaults=tuple(exercise_defaults),
        stretch_defaults=stretch_defaults,
        stretch_blocks=stretch_blocks,
        workout_pointer=exercises.pointer,
        stretch_pointer=stretches.pointer,
        workout_pointer_where=f"{EXERCISES_SHEET}, cell A2",
        stretch_pointer_where=f"{STRETCHES_SHEET}, cell A2",
        stretch_defaults_place=(
            f"the {DEFAULT_STRETCHES_BLOCK!r} block on the "
            f"{DEFAULT_VALUES_SHEET!r} sheet"
        ),
    )


class _Sheet:
    """A sheet pulled into a plain grid, with the pointer already checked."""

    def __init__(self, name: str, worksheet, require_pointer: bool = True):
        self.name = name
        rows = [tuple(row) for row in worksheet.iter_rows(values_only=True)]
        ncols = max((len(r) for r in rows), default=0)
        self.grid = [r + (None,) * (ncols - len(r)) for r in rows]
        self.ncols = ncols
        pointer = self.cell(1, 0)
        if _blank(pointer):
            if not require_pointer:
                self.pointer = ""
                return
            raise MalformedWorkbookError(
                f"{name}, cell A2: the pointer is blank — an empty cell cannot "
                f"be told apart from one you meant to fill in, so it fails here "
                f"rather than silently changing the session"
            )
        self.pointer = str(pointer).strip()

    def cell(self, r: int, c: int):
        if r < len(self.grid) and c < self.ncols:
            return self.grid[r][c]
        return None


class _TableSheet:
    """A plain table sheet with field names in row 1 and entries from row 2."""

    def __init__(self, name: str, worksheet):
        self.name = name
        rows = [tuple(row) for row in worksheet.iter_rows(values_only=True)]
        ncols = max((len(r) for r in rows), default=0)
        self.grid = [r + (None,) * (ncols - len(r)) for r in rows]
        self.ncols = ncols

    def cell(self, r: int, c: int):
        if r < len(self.grid) and c < self.ncols:
            return self.grid[r][c]
        return None


@dataclass(frozen=True)
class _Block:
    heading: str
    column: str  # Excel letter of the first column
    fields: dict[str, int]  # normalized field name -> 0-based column index


def _find_blocks(sheet: _Sheet, start_col: int = 1) -> list[_Block]:
    """Find side-by-side blocks.

    The canonical layout names fields in row 1 and the block heading in row 2.
    A hand-edited sheet may briefly contain field names without a heading, or a
    simpler block whose heading is the upper-left cell and whose entries are
    directly below it. Treat headings as authoritative and ignore empty drafts
    without headings.
    """
    blocks = []
    c = start_col
    while c < sheet.ncols:
        heading_value = sheet.cell(1, c)
        field_value = sheet.cell(0, c)

        if _blank(heading_value):
            if not _blank(field_value) and _has_entries_below(sheet, c):
                raise MalformedWorkbookError(
                    f"{sheet.name}, column {get_column_letter(c + 1)}, row 2: "
                    f"the block starting here has entries below it but no "
                    f"heading, so no pointer can select it"
                )
            c += 1
            continue

        start = c
        if _blank(field_value):
            fields = _inferred_fields(sheet, start)
            c = start + len(fields)
        else:
            fields = {}
            while c < sheet.ncols and not _blank(sheet.cell(0, c)):
                field_name = normalize_name(sheet.cell(0, c))
                if field_name in fields:
                    raise MalformedWorkbookError(
                        f"{sheet.name}, column {get_column_letter(c + 1)}, row 1: "
                        f"field {field_name!r} appears twice in the same block"
                    )
                fields[field_name] = c
                c += 1
        heading = heading_value
        column = get_column_letter(start + 1)
        if "name" not in fields:
            raise MalformedWorkbookError(
                f"{sheet.name}, block {str(heading).strip()!r} (column "
                f"{column}): no 'Name' field in row 1"
            )
        blocks.append(_Block(str(heading).strip(), column, fields))

    seen: dict[str, _Block] = {}
    for block in blocks:
        key = normalize_name(block.heading)
        if key in seen:
            raise MalformedWorkbookError(
                f"{sheet.name}: two blocks share the heading {block.heading!r} "
                f"(columns {seen[key].column} and {block.column}) — headings "
                f"must be unique so the pointer can choose"
            )
        seen[key] = block
    return blocks


def _has_entries_below(sheet: _Sheet, col: int) -> bool:
    for r in range(2, len(sheet.grid)):
        if not _blank(sheet.cell(r, col)):
            return True
    return False


def _inferred_fields(sheet: _Sheet, start: int) -> dict[str, int]:
    if sheet.name == EXERCISES_SHEET:
        return {"name": start, "time": start + 1}
    if sheet.name == STRETCHES_SHEET:
        return {
            "name": start,
            "time": start + 1,
            "probability": start + 2,
            "effort": start + 3,
        }
    return {"name": start}


def _raw_value(field_name: str, value):
    return _excel_duration(value) if field_name in _DURATION_FIELDS else value


def _block_place(sheet: _Sheet, block: _Block) -> str:
    return f"{sheet.name}, block {block.heading!r}"


def _where(sheet: _Sheet, block: _Block, field_name: str, excel_row: int) -> str:
    column = get_column_letter(block.fields[field_name] + 1)
    return f"{_block_place(sheet, block)}, column {column}, row {excel_row}"


def _time_place(sheet: _Sheet, block: _Block, excel_row: int) -> str:
    if "time" in block.fields:
        return _where(sheet, block, "time", excel_row)
    return f"{_block_place(sheet, block)} (column {block.column}), row {excel_row}"


def _raw_rows(sheet: _Sheet, block: _Block) -> tuple[RawRow, ...]:
    """The block's rows down to the first empty name cell — the one and only
    end-of-block rule."""
    name_col = block.fields["name"]
    rows = []
    r = 2
    while not _blank(sheet.cell(r, name_col)):
        excel_row = r + 1
        rows.append(
            RawRow(
                name=str(sheet.cell(r, name_col)).strip(),
                row=excel_row,
                name_where=_where(sheet, block, "name", excel_row),
                time_where=_time_place(sheet, block, excel_row),
                fields={
                    field_name: RawCell(
                        _raw_value(field_name, sheet.cell(r, col)),
                        _where(sheet, block, field_name, excel_row),
                    )
                    for field_name, col in block.fields.items()
                    if field_name != "name"
                },
            )
        )
        r += 1
    return tuple(rows)


def _raw_block(sheet: _Sheet, block: _Block) -> RawBlock:
    name_column = get_column_letter(block.fields["name"] + 1)
    return RawBlock(
        heading=block.heading,
        place=_block_place(sheet, block),
        rows_place=f"{_block_place(sheet, block)} (column {block.column})",
        empty_place=f"{_block_place(sheet, block)} (column {name_column})",
        rows=_raw_rows(sheet, block),
    )


def _raw_lookup(
    sheet: _Sheet, block: _Block, *, source: str, rejects_expressions: bool
) -> RawLookup:
    return RawLookup(
        place=_block_place(sheet, block),
        source=source,
        rejects_expressions=rejects_expressions,
        rows=_raw_rows(sheet, block),
    )


def _read_exercises(
    sheet: _Sheet,
) -> tuple[tuple[RawBlock, ...], tuple[RawLookup, ...]]:
    """The workout blocks, and the legacy ``default_values`` block when the
    exercises sheet still has one."""
    workouts = []
    lookups = []
    for block in _find_blocks(sheet):
        if normalize_name(block.heading) == DEFAULT_VALUES_HEADING:
            lookups.append(
                _raw_lookup(
                    sheet,
                    block,
                    source=_block_place(sheet, block),
                    rejects_expressions=False,
                )
            )
            continue
        workouts.append(_raw_block(sheet, block))
    return tuple(workouts), tuple(lookups)


def _table_fields(sheet: _TableSheet) -> dict[str, int]:
    fields: dict[str, int] = {}
    for c in range(sheet.ncols):
        value = sheet.cell(0, c)
        if _blank(value):
            continue
        field_name = normalize_name(value)
        if field_name in fields:
            raise MalformedWorkbookError(
                f"{sheet.name}, column {get_column_letter(c + 1)}, row 1: "
                f"field {field_name!r} appears twice"
            )
        fields[field_name] = c
    if "name" not in fields:
        raise MalformedWorkbookError(f"{sheet.name}, row 1: no 'Name' field")
    return fields


def _table_where(
    sheet: _TableSheet, fields: dict[str, int], field_name: str, row: int
) -> str:
    column = get_column_letter(fields[field_name] + 1)
    return f"{sheet.name}, column {column}, row {row}"


def _read_legacy_table(sheet: _TableSheet) -> RawLookup:
    """The old one-table form of the default_values sheet: exercise defaults
    with field names in row 1 and one exercise per row from row 2."""
    fields = _table_fields(sheet)
    name_col = fields["name"]
    rows = []
    r = 1
    while not _blank(sheet.cell(r, name_col)):
        excel_row = r + 1
        name_where = _table_where(sheet, fields, "name", excel_row)
        rows.append(
            RawRow(
                name=str(sheet.cell(r, name_col)).strip(),
                row=excel_row,
                name_where=name_where,
                time_where=(
                    _table_where(sheet, fields, "time", excel_row)
                    if "time" in fields
                    else name_where
                ),
                fields={
                    field_name: RawCell(
                        _raw_value(field_name, sheet.cell(r, col)),
                        _table_where(sheet, fields, field_name, excel_row),
                    )
                    for field_name, col in fields.items()
                    if field_name != "name"
                },
            )
        )
        r += 1
    return RawLookup(
        place=sheet.name,
        source=DEFAULT_VALUES_SHEET,
        rejects_expressions=True,
        rows=tuple(rows),
    )


def _read_default_values_sheet(
    block_sheet: _Sheet, legacy_table: _TableSheet
) -> tuple[RawLookup | None, RawLookup | None]:
    """The exercise and the stretch defaults on the default_values sheet."""
    if _looks_like_legacy_default_values_table(legacy_table):
        return _read_legacy_table(legacy_table), None

    exercise_values = None
    stretch_values = None
    for block in _find_blocks(block_sheet, start_col=0):
        heading = normalize_name(block.heading)
        if heading == DEFAULT_EXERCISES_BLOCK:
            exercise_values = _raw_lookup(
                block_sheet,
                block,
                source=DEFAULT_VALUES_SHEET,
                rejects_expressions=True,
            )
        elif heading == DEFAULT_STRETCHES_BLOCK:
            stretch_values = _raw_lookup(
                block_sheet,
                block,
                source=DEFAULT_VALUES_SHEET,
                rejects_expressions=True,
            )
        elif heading == DEFAULT_SETTINGS_BLOCK:
            continue
        else:
            raise MalformedWorkbookError(
                f"{DEFAULT_VALUES_SHEET}, block {block.heading!r}: unknown default "
                f"values block — expected {DEFAULT_EXERCISES_BLOCK!r}, "
                f"{DEFAULT_STRETCHES_BLOCK!r}, or {DEFAULT_SETTINGS_BLOCK!r}"
            )
    return exercise_values, stretch_values


def _looks_like_legacy_default_values_table(sheet: _TableSheet) -> bool:
    if normalize_name(sheet.cell(0, 0)) != "name":
        return False
    second_row_name = normalize_name(sheet.cell(1, 0))
    return second_row_name not in {
        DEFAULT_EXERCISES_BLOCK,
        DEFAULT_STRETCHES_BLOCK,
        DEFAULT_SETTINGS_BLOCK,
    }
