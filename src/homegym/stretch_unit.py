"""Switch the unit of a workout file's stretch numbers: per week or per session.

A stretch set row's number is either about how many times a week the stretch
should come (``"week"``, the default: drawn by ``f / N``, capped, the rows
furthest behind first) or its chance in each session (``"session"``: drawn by
``p``, with no history). The unit is stored with the numbers, as the workout
file's ``stretch_unit``. Switching converts every number with ``N``, the
sessions a week the session log shows today (read only), so on that day every
stretch keeps the chance it had:

- per week to per session: ``p = f / N``; a blank frequency stays blank (every
  session);
- per session to per week: ``f = p × N``, as the import converts; ``p = 1``
  and a blank become blank (every session, no cap), as the import does, and
  each row that does so is named, since a row that had a cap before an
  earlier switch loses it.

Nothing else in the file changes. :func:`switch_unit` works on a parsed
document; the editor's endpoint reads, checks and writes the file.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from . import store
from .content import finite_number
from .frequency import ConversionError, short

# N above this is no number of sessions a week anyone trains: a typing slip.
MAX_PER_WEEK = 50
# A converted number is written short, with at most 12 significant digits
# when one is within 1e-14 of the exact result and converting it back gives
# the number it came from; else as the exact result. So a switch there and
# back gives the number that was written (up to 12 digits), for any N, not
# one with float noise (1.906 -> 1.9060000000000001, 0.1 ->
# 0.09999999999999999), and a chance moves by no more than 1e-14 of itself.
SHORT, NEAR = 12, 1e-14


def check_per_week(value) -> float:
    """N as given, checked: a number from 1 to :data:`MAX_PER_WEEK`."""
    number = finite_number(value)
    if number is None or not 1 <= number <= MAX_PER_WEEK:
        raise ConversionError(
            f"N, your sessions a week, must be a number from 1 to "
            f"{MAX_PER_WEEK}, got {value!r}"[:200]
        )
    return number


def check_switch(document, to) -> str:
    """The unit the file is in now, when ``to`` is a unit and another one."""
    if to not in store.UNITS:
        raise ConversionError(
            f"the unit must be {' or '.join(repr(u) for u in store.UNITS)}, "
            f"got {to!r}"[:200]
        )
    now = store.stretch_unit(document)
    if now == to:
        raise ConversionError(f"the stretch numbers are per {to} already")
    return now


@dataclass(frozen=True)
class Switched:
    """One stretch set row: its number before and after (None: blank)."""

    stretch_set: str
    row: str
    before: float | None
    after: float | None


def switch_unit(
    document: dict, to: str, per_week: float
) -> tuple[dict, list[Switched]]:
    """``document`` with every stretch set row's number converted to the unit
    ``to``, and what each row became. The document itself is not changed.
    Raises :class:`ConversionError` when the file is in that unit already, a
    row has no name or a number that is not a finite number from 0, or a
    number becomes too large to be finite."""
    now = check_switch(document, to)
    per_week = check_per_week(per_week)
    old_key, new_key = store.UNIT_KEYS[now], store.UNIT_KEYS[to]

    switched: list[Switched] = []
    sets = []
    for set_number, stretch_set in enumerate(document.get("stretch_sets", []), 1):
        name = stretch_set.get("name") if isinstance(stretch_set, dict) else None
        place = (
            f"stretch set {name!r}"
            if isinstance(name, str)
            else f"stretch set {set_number}"
        )
        rows_in = stretch_set.get("rows") if isinstance(stretch_set, dict) else None
        if not isinstance(rows_in, list):
            raise ConversionError(f"{place}: has no list of rows")
        rows = []
        for number, row in enumerate(rows_in, 1):
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise ConversionError(
                    f"{place}, row {number}: a row is an object with a name, "
                    f"got {row!r}"
                )
            where = f"{place}, row {number} ({row['name']!r})"
            before = row.get(old_key)
            if before is not None and (finite_number(before) is None or before < 0):
                raise ConversionError(
                    f"{where}: {old_key} {before!r} is not a number from 0 — "
                    f"fix it before the unit is switched"
                )
            after = _converted(before, to, per_week)
            if after is not None and not math.isfinite(after):
                raise ConversionError(
                    f"{where}: {old_key} {before!r} with N = {per_week:g} is "
                    f"too large to convert"
                )
            new_row = {k: v for k, v in row.items() if k != old_key}
            if after is not None:
                new_row[new_key] = after
            rows.append(new_row)
            switched.append(
                Switched(
                    stretch_set=name if isinstance(name, str) else str(set_number),
                    row=row["name"],
                    before=before,
                    after=after,
                )
            )
        sets.append({**stretch_set, "rows": rows})

    converted = {k: v for k, v in document.items() if k != "stretch_unit"}
    if to != store.WEEK:
        converted["stretch_unit"] = to  # per week is said by leaving it out
    if "stretch_sets" in document:
        converted["stretch_sets"] = sets
    return converted, switched


def _converted(number, to: str, per_week: float):
    if number is None:
        return None  # every session, in either unit
    if to == store.SESSION:
        there, back = (lambda x: x / per_week), (lambda x: x * per_week)
    else:
        if number == 1:
            return None  # every session, no cap: as the import converts 1
        there, back = (lambda x: x * per_week), (lambda x: x / per_week)
    result = there(number)
    if not math.isfinite(result):
        return result  # refused by the caller, by its row
    short = _shortest(result)
    # Written short only when the way back finds the number again: a short
    # result can be up to NEAR off, and so can its way back, which is then
    # more than NEAR off. The exact result always comes back: its way back
    # is a few float roundings off, far inside NEAR.
    if _shortest(back(short)) == _shortest(number):
        result = short
    return int(result) if result.is_integer() else result


def _shortest(value: float) -> float:
    """``value`` with the fewest significant digits, up to :data:`SHORT`,
    within :data:`NEAR` of it; else ``value`` itself."""
    for digits in range(1, SHORT + 1):
        near = float(f"{value:.{digits}g}")
        if abs(near - value) <= NEAR * abs(value):
            return near
    return value


def report(
    to: str, per_week: float, source: str, switched: list[Switched]
) -> list[str]:
    """What the switch did, as lines: N and where it came from, one line per
    conversion with its count, and, on the way to per week, each row whose
    chance of 1 became no frequency, by set and name."""
    lines = [f"N = {short(per_week)} sessions a week, {source}."]
    groups: dict[tuple, int] = {}
    for item in switched:
        key = (item.before, item.after)
        groups[key] = groups.get(key, 0) + 1

    def order(key):
        before = key[0]
        return (before is None, before if before is not None else 0)

    for (before, after), count in sorted(groups.items(), key=lambda g: order(g[0])):
        rows = f"{count} row" + ("" if count == 1 else "s")
        lines.append(
            f"{_shown(before, to, True)} -> {_shown(after, to, False)}: {rows}"
        )
    if to == store.WEEK:
        uncapped = [s for s in switched if s.before == 1 and s.after is None]
        if uncapped:
            lines.append(
                "A chance of 1 became no frequency: every session, with no cap. "
                "A row that had a frequency before an earlier switch has no cap "
                "now:"
            )
            lines += [f"  {s.stretch_set!r}: {s.row}" for s in uncapped]
    return lines


def _shown(number, to: str, before: bool) -> str:
    unit_is_week = (to == store.WEEK) != before  # the unit this number is in
    if number is None:
        return (
            "no frequency (every session)"
            if unit_is_week
            else "no chance written (every session)"
        )
    if unit_is_week:
        return f"frequency {short(number)} a week"
    return f"chance {short(number)} a session"
