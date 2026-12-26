"""The small grammar a name cell may hold.

A name cell in a workout block or a stretch block may offer alternatives —
``A // B`` picks exactly one — and pairs — ``A && B`` schedules every part as
its own entry. An alternative may end in a probability (``0.5`` or ``30%``);
alternatives without one share the remainder equally. ``&&`` binds tighter
than ``//``, as *and* usually binds tighter than *or*, and there are no
parentheses — a grouping like *A and (B or C)* is written distributed:
``A && B // A && C``.

A bracket group splices shared text into every variant instead of repeating
it: ``foam roller on calf [left side // right side]`` is exactly
``foam roller on calf left side // foam roller on calf right side``, and the
``&&`` form makes the pair. The bracket is pure shorthand — it expands to the
grammar above before anything else looks at the cell.

Pure text logic: no Excel, no randomness of its own. Parsing is deterministic
so a malformed cell fails at startup (the caller wraps :class:`NameCellError`
with sheet, block, column and row); the roll takes an injected
``random.Random`` at plan build, so a seeded run reproduces its choices.
"""

import random
from dataclasses import dataclass

ALTERNATIVE_SEPARATOR = "//"
PART_SEPARATOR = "&&"
BRACKETS = ("[", "]")

# Absorbs float round-off in probability sums (0.5 + 0.3 + 0.2 style), while
# staying far below the 0.001 a user could plausibly mean as a real weight.
_EPSILON = 1e-6


class NameCellError(Exception):
    """The cell's expression cannot be trusted; the message says why."""


@dataclass(frozen=True)
class Alternative:
    """One ``//`` alternative: its chance of being the drawn form, and the
    ``&&`` parts scheduled when it is."""

    parts: tuple[str, ...]
    probability: float


@dataclass(frozen=True)
class NameCell:
    text: str
    alternatives: tuple[Alternative, ...]

    @property
    def is_plain(self) -> bool:
        """A cell holding one ordinary name — no ``//`` and no ``&&``."""
        return len(self.alternatives) == 1 and len(self.alternatives[0].parts) == 1

    def all_parts(self) -> tuple[str, ...]:
        """Every part of every alternative, for validation and lookups."""
        return tuple(
            part for alternative in self.alternatives for part in alternative.parts
        )

    def roll(self, rng: random.Random) -> tuple[str, ...]:
        """The parts of one alternative, drawn by the stated probabilities."""
        return weighted_choice(
            rng,
            [
                (alternative.probability, alternative.parts)
                for alternative in self.alternatives
            ],
        )


def weighted_choice(rng: random.Random, weighted: list):
    """One item from ``(probability, item)`` pairs whose probabilities sum
    to 1. A single item is returned without consuming randomness, so plain
    cells leave a seeded stream untouched."""
    if len(weighted) == 1:
        return weighted[0][1]
    draw = rng.random()
    cumulative = 0.0
    for probability, item in weighted:
        cumulative += probability
        if draw < cumulative:
            return item
    return weighted[-1][1]  # float round-off left the draw past the last edge


def parse_name_cell(text: str) -> NameCell:
    """The validated expression a name cell holds.

    A cell with no operators parses to a single plain alternative with
    probability 1, so every name cell goes through one code path. A bracket
    group is expanded to its spelled-out form first; ``NameCell.text`` keeps
    the cell as written, so errors and row identities stay recognisable.
    """
    expanded = _expand_brackets(text)
    chunks = [chunk.strip() for chunk in expanded.split(ALTERNATIVE_SEPARATOR)]
    single = len(chunks) == 1
    raw: list[tuple[tuple[str, ...], float | None]] = []
    for chunk in chunks:
        if not chunk:
            raise NameCellError(f"{text!r} has an empty '//' alternative")
        parts = [part.strip() for part in chunk.split(PART_SEPARATOR)]
        if any(not part for part in parts):
            raise NameCellError(f"{text!r} has an empty '&&' part")
        trimmed, probability = _split_probability(parts[-1])
        if probability is not None:
            if single:
                raise NameCellError(
                    f"{text!r}: a probability on the only alternative means "
                    f"nothing — add '//' alternatives or remove it"
                )
            if not trimmed:
                raise NameCellError(
                    f"{text!r}: an alternative that is only a probability "
                    f"has no name"
                )
            parts[-1] = trimmed
        raw.append((tuple(parts), probability))

    labelled = [probability for _, probability in raw if probability is not None]
    total = sum(labelled)
    if total > 1 + _EPSILON:
        raise NameCellError(f"{text!r}: the probabilities sum to {total:g}, past 1")
    unlabelled = len(raw) - len(labelled)
    if unlabelled:
        remainder = 1.0 - total
        if remainder <= _EPSILON:
            raise NameCellError(
                f"{text!r}: the labelled probabilities use up everything — "
                f"nothing is left for the alternatives without one"
            )
        share = remainder / unlabelled
    else:
        share = 0.0  # never used: every alternative carries its own label
        if abs(total - 1) > _EPSILON:
            raise NameCellError(
                f"{text!r}: the probabilities sum to {total:g} — make them "
                f"sum to 1, or leave an alternative unlabelled to take the "
                f"remainder"
            )

    return NameCell(
        text=text,
        alternatives=tuple(
            Alternative(
                parts=parts,
                probability=probability if probability is not None else share,
            )
            for parts, probability in raw
        ),
    )


def _expand_brackets(text: str) -> str:
    """The cell with its bracket group spliced out, or the cell untouched.

    ``prefix [a // b] suffix`` becomes ``prefix a suffix // prefix b suffix``
    (and the ``&&`` form likewise), so brackets never reach the parser proper.
    A ``//`` item may end in a probability (``0.7`` or ``70%``); it moves to
    the end of its spliced alternative, where the spelled-out form carries it.
    The group is otherwise kept deliberately small — one group, no nesting,
    no mixing with operators outside it — because every case beyond the
    shorthand's point is already expressible in the spelled-out form.
    """
    opening, closing = BRACKETS
    if opening not in text and closing not in text:
        return text
    if text.count(opening) != text.count(closing):
        raise NameCellError(f"{text!r}: unbalanced brackets")
    if text.count(opening) > 1:
        raise NameCellError(
            f"{text!r}: only one bracket group is supported — write the "
            f"spelled-out '//' / '&&' form for anything more"
        )
    if text.index(closing) < text.index(opening):
        raise NameCellError(f"{text!r}: unbalanced brackets")
    prefix, _, rest = text.partition(opening)
    inner, _, suffix = rest.partition(closing)
    for outside in (prefix, suffix):
        if ALTERNATIVE_SEPARATOR in outside or PART_SEPARATOR in outside:
            raise NameCellError(
                f"{text!r}: a bracket group cannot be combined with "
                f"'{ALTERNATIVE_SEPARATOR}' or '{PART_SEPARATOR}' outside it "
                f"— write the spelled-out form"
            )
    has_alternatives = ALTERNATIVE_SEPARATOR in inner
    has_parts = PART_SEPARATOR in inner
    if has_alternatives and has_parts:
        raise NameCellError(
            f"{text!r}: a bracket group holds either '//' alternatives or "
            f"'&&' parts, not both"
        )
    if not has_alternatives and not has_parts:
        raise NameCellError(
            f"{text!r}: a bracket group needs '{ALTERNATIVE_SEPARATOR}' or "
            f"'{PART_SEPARATOR}' between its items"
        )
    separator = ALTERNATIVE_SEPARATOR if has_alternatives else PART_SEPARATOR
    items = [item.strip() for item in inner.split(separator)]
    if any(not item for item in items):
        raise NameCellError(f"{text!r}: the bracket group has an empty item")

    spliced = []
    for item in items:
        tokens = item.split()
        weight = tokens[-1] if _probability_token(tokens[-1]) is not None else None
        if weight is not None:
            if not has_alternatives:
                raise NameCellError(
                    f"{text!r}: a probability makes no sense in a "
                    f"'{PART_SEPARATOR}' bracket group — every part is "
                    f"scheduled, there is nothing to weight"
                )
            item = " ".join(tokens[:-1])
            if not item:
                raise NameCellError(
                    f"{text!r}: a bracket item that is only a probability "
                    f"has no name"
                )
        name = " ".join(f"{prefix} {item} {suffix}".split())
        if _probability_token(name.split()[-1]) is not None:
            raise NameCellError(
                f"{text!r}: a probability belongs at the end of its own item "
                f"inside the brackets — nothing after ']' can be one"
            )
        # The weight lands at the end of the spliced alternative, exactly
        # where the spelled-out form carries it, so the ordinary probability
        # rules (sum checks, remainder sharing) apply unchanged.
        spliced.append(name if weight is None else f"{name} {weight}")
    return f" {separator} ".join(spliced)


def _split_probability(part: str) -> tuple[str, float | None]:
    """The part without its trailing probability token, and that probability
    (None when the last token is ordinary text). Recognition is strict so real
    names stay names: the token must be a lone decimal containing a dot
    strictly between 0 and 1, or a number strictly between 0 and 100 followed
    by ``%``. ``round 3`` and ``incline 30 deg`` can never be misread."""
    tokens = part.split()
    probability = _probability_token(tokens[-1])
    if probability is None:
        return part, None
    return " ".join(tokens[:-1]), probability


def _probability_token(token: str) -> float | None:
    if token.endswith("%"):
        try:
            percent = float(token[:-1])
        except ValueError:
            return None
        return percent / 100 if 0 < percent < 100 else None
    if "." not in token:
        return None
    try:
        value = float(token)
    except ValueError:
        return None
    return value if 0 < value < 1 else None
