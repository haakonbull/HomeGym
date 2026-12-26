"""From a probability per session to a frequency per week (workout file
schema 4).

A stretch set row in a schema 4 workout file says about how many times a week
the stretch should come, not its chance in one session. A probability ``p``
becomes the frequency ``f = p × N``, where ``N`` is the sessions a week the
session log shows on the day of the conversion. On that day, with no stretch
done yet, the merge then gives every row the chance it had:
``min(1, f / N × scale) = min(1, p × scale)``, tonight's scale included.

- ``p = 1`` and a blank probability become a blank frequency: every session,
  with no cap, as before.
- ``p > 1`` keeps ``f = p × N`` exactly. Such a row was written to stay
  certain under a scale below 1 (10 × 1/3 is still 1), and so it stays.
- ``f`` is kept exact; a report shows it short.

A value that is not a number is left as it is, under ``frequency``, so the
reader refuses it with its place, as it refused the probability.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .content import MalformedWorkbookError, finite_number


class ConversionError(MalformedWorkbookError):
    """A stretch set row that cannot be converted; nothing is written."""


@dataclass(frozen=True)
class Converted:
    """One stretch set row: its probability and the frequency it became
    (None: blank, every session)."""

    stretch_set: str
    row: str
    probability: float | None
    frequency: float | None


def to_frequency(probability, per_week: float):
    """The frequency a written probability becomes, or None for a blank
    one. Anything but a finite number from 0 is returned as it is."""
    number = finite_number(probability)
    if number is None or number < 0:
        return probability
    if number == 1:
        return None
    frequency = number * per_week
    return int(frequency) if float(frequency).is_integer() else frequency


def convert_stretch_sets(
    stretch_sets: list[dict], per_week: float
) -> tuple[list[dict], list[Converted]]:
    """The stretch sets of a workout file with ``probability`` on each row
    turned into ``frequency``, and what each row became."""
    converted: list[Converted] = []
    sets = []
    for set_number, stretch_set in enumerate(stretch_sets, 1):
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
            if "probability" in row and "frequency" in row:
                raise ConversionError(
                    f"{where}: has both a probability and a frequency — keep "
                    f"one, so neither is lost in silence"
                )
            row = dict(row)
            probability = row.pop("probability", None)
            frequency = (
                None if probability is None else to_frequency(probability, per_week)
            )
            if isinstance(frequency, float) and not math.isfinite(frequency):
                raise ConversionError(
                    f"{where}: probability {probability!r} x N = {per_week:g} is "
                    f"too large to be a frequency"
                )
            if frequency is not None:
                row["frequency"] = frequency
            converted.append(
                Converted(
                    stretch_set=name if isinstance(name, str) else str(set_number),
                    row=row["name"],
                    probability=finite_number(probability),
                    frequency=finite_number(frequency),
                )
            )
            rows.append(_ordered(row))
        sets.append({**stretch_set, "rows": rows})
    return sets, converted


def _ordered(row: dict) -> dict:
    order = ("name", "time", "frequency", "effort")
    known = [key for key in order if key in row]
    return {key: row[key] for key in known + [k for k in row if k not in order]}


def short(number: float) -> str:
    """A frequency as it is shown: three significant digits, no trailing
    zeros (0.145884375 → 0.146, 32.5 → 32.5, 325.0 → 325)."""
    if number == 0:
        return "0"
    digits = max(0, 2 - math.floor(math.log10(abs(number))))
    text = f"{round(number, digits):.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def report(per_week: float, source: str, converted: list[Converted]) -> list[str]:
    """What the conversion did, for a person: N and where it came from, then
    each probability and what it became, with how many rows."""
    lines = [f"N = {short(per_week)} sessions a week, {source}."]
    groups: dict[tuple, int] = {}
    for item in converted:
        key = (item.probability, item.frequency)
        groups[key] = groups.get(key, 0) + 1

    def order(key):
        probability, _ = key
        return (probability is None, probability if probability is not None else 0)

    for (probability, frequency), count in sorted(
        groups.items(), key=lambda g: order(g[0])
    ):
        rows = f"{count} row" + ("" if count == 1 else "s")
        before = (
            "no probability" if probability is None else f"probability {probability:g}"
        )
        after = (
            "no frequency (every session)"
            if frequency is None
            else f"frequency {short(frequency)} a week"
        )
        lines.append(f"{before} -> {after}: {rows}")
    return lines
