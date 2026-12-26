"""The name-cell grammar — parsing and the roll, separately."""

import random

import pytest

from homegym.namecell import NameCellError, parse_name_cell


def probabilities(cell):
    return [alternative.probability for alternative in cell.alternatives]


def parts(cell):
    return [alternative.parts for alternative in cell.alternatives]


class TestPlainNames:
    @pytest.mark.parametrize(
        "name",
        [
            "rows, round 3, incline 30 deg",
            "15 pushups",
            "wrist curls 0.5kg",  # not a lone number, so not a probability
            "make it 100% harder",  # 100 is outside (0, 100)
            "tempo 0",  # integers without a dot are never probabilities
        ],
    )
    def test_ordinary_names_stay_plain(self, name):
        cell = parse_name_cell(name)
        assert cell.is_plain
        assert parts(cell) == [(name,)]
        assert probabilities(cell) == [1.0]


class TestAlternatives:
    def test_two_alternatives_split_evenly(self):
        cell = parse_name_cell("heels up and down // toes up and down")
        assert parts(cell) == [("heels up and down",), ("toes up and down",)]
        assert probabilities(cell) == [0.5, 0.5]

    def test_decimal_probabilities_and_a_remainder(self):
        cell = parse_name_cell("A 0.5 // B 0.3 // C")
        assert parts(cell) == [("A",), ("B",), ("C",)]
        assert probabilities(cell) == pytest.approx([0.5, 0.3, 0.2])

    def test_percent_spelling_means_the_same(self):
        assert probabilities(parse_name_cell("A 50% // B 30% // C")) == pytest.approx(
            [0.5, 0.3, 0.2]
        )

    def test_the_two_spellings_may_be_mixed(self):
        assert probabilities(parse_name_cell("A 0.5 // B 30% // C")) == pytest.approx(
            [0.5, 0.3, 0.2]
        )

    def test_several_unlabelled_alternatives_share_the_remainder_equally(self):
        assert probabilities(parse_name_cell("A 0.4 // B // C")) == pytest.approx(
            [0.4, 0.3, 0.3]
        )

    def test_a_trailing_decimal_is_read_even_after_integers_in_the_name(self):
        cell = parse_name_cell("rows, round 3 0.5 // dips")
        assert parts(cell) == [("rows, round 3",), ("dips",)]
        assert probabilities(cell) == pytest.approx([0.5, 0.5])

    def test_integers_inside_alternatives_are_never_probabilities(self):
        cell = parse_name_cell("rows, round 3 // step-ups 30 deg")
        assert parts(cell) == [("rows, round 3",), ("step-ups 30 deg",)]
        assert probabilities(cell) == [0.5, 0.5]


class TestPairs:
    def test_a_pair_is_one_alternative_with_every_part(self):
        cell = parse_name_cell("Stretch forearm, left && Stretch forearm, right")
        assert not cell.is_plain
        assert parts(cell) == [("Stretch forearm, left", "Stretch forearm, right")]
        assert probabilities(cell) == [1.0]

    def test_and_binds_tighter_than_or_exactly_as_in_typescript(self):
        cell = parse_name_cell("A && B // C")
        assert parts(cell) == [("A", "B"), ("C",)]
        assert probabilities(cell) == [0.5, 0.5]

    def test_a_probability_belongs_to_the_whole_pair_it_ends(self):
        cell = parse_name_cell("hip left && hip right 0.7 // couch rest")
        assert parts(cell) == [("hip left", "hip right"), ("couch rest",)]
        assert probabilities(cell) == pytest.approx([0.7, 0.3])


class TestMalformedExpressions:
    @pytest.mark.parametrize(
        "text, complaint",
        [
            ("A 0.8 // B 0.5", "past 1"),
            ("A 0.6 // B 0.4 // C", "nothing is left"),
            ("A 0.5 // B 0.3", "sum to 0.8"),
            ("A //", "empty '//' alternative"),
            ("// B", "empty '//' alternative"),
            ("A && ", "empty '&&' part"),
            ("&& B", "empty '&&' part"),
            ("squats 0.5", "only alternative"),
            ("left && right 40%", "only alternative"),
            ("0.5 // B", "has no name"),
        ],
    )
    def test_each_failure_says_why(self, text, complaint):
        with pytest.raises(NameCellError, match=complaint):
            parse_name_cell(text)


class TestRoll:
    def test_a_plain_cell_never_consumes_randomness(self):
        rng = random.Random(1)
        parse_name_cell("deadlift").roll(rng)
        assert rng.random() == random.Random(1).random()

    def test_a_pair_returns_every_part(self):
        assert parse_name_cell("left && right").roll(random.Random(1)) == (
            "left",
            "right",
        )

    def test_a_seeded_roll_is_reproducible(self):
        cell = parse_name_cell("A // B // C")
        assert cell.roll(random.Random(7)) == cell.roll(random.Random(7))

    def test_every_alternative_is_reachable(self):
        cell = parse_name_cell("A && B // C")
        outcomes = {cell.roll(random.Random(seed)) for seed in range(50)}
        assert outcomes == {("A", "B"), ("C",)}

    def test_frequencies_track_the_stated_probabilities(self):
        cell = parse_name_cell("common 0.8 // rare")
        rng = random.Random(3)
        draws = [cell.roll(rng) for _ in range(2000)]
        share = draws.count(("common",)) / len(draws)
        assert share == pytest.approx(0.8, abs=0.03)


class TestBracketGroups:
    """`prefix [a // b] suffix` is pure shorthand for the spelled-out form."""

    def test_a_bracket_or_group_splices_the_shared_text_into_each_alternative(self):
        cell = parse_name_cell("foam roller on calf [left side // right side]")
        assert parts(cell) == [
            ("foam roller on calf left side",),
            ("foam roller on calf right side",),
        ]
        assert probabilities(cell) == [0.5, 0.5]

    def test_a_bracket_and_group_makes_the_spliced_pair(self):
        cell = parse_name_cell("foam roller on calf [left side && right side]")
        assert parts(cell) == [
            ("foam roller on calf left side", "foam roller on calf right side"),
        ]
        assert probabilities(cell) == [1.0]

    def test_the_bracket_may_sit_mid_name(self):
        cell = parse_name_cell("stretch [left // right] hip")
        assert parts(cell) == [("stretch left hip",), ("stretch right hip",)]

    def test_a_cell_that_is_only_a_bracket_group_works(self):
        cell = parse_name_cell("[neck rolls // shoulder rolls]")
        assert parts(cell) == [("neck rolls",), ("shoulder rolls",)]

    def test_the_bracket_cell_keeps_its_written_text_as_identity(self):
        raw = "foam roller on calf [left side // right side]"
        assert parse_name_cell(raw).text == raw

    def test_a_bracket_item_may_carry_a_decimal_probability(self):
        cell = parse_name_cell("shoulders, [military press 0.7// stand straight ]")
        assert parts(cell) == [
            ("shoulders, military press",),
            ("shoulders, stand straight",),
        ]
        assert probabilities(cell) == pytest.approx([0.7, 0.3])

    def test_a_bracket_item_may_carry_a_percent_probability(self):
        cell = parse_name_cell("shoulders, [military press 70% // stand straight]")
        assert parts(cell) == [
            ("shoulders, military press",),
            ("shoulders, stand straight",),
        ]
        assert probabilities(cell) == pytest.approx([0.7, 0.3])

    def test_bracket_weights_mix_spellings_and_share_the_remainder(self):
        cell = parse_name_cell("x [a 0.5 // b 30% // c] y")
        assert parts(cell) == [("x a y",), ("x b y",), ("x c y",)]
        assert probabilities(cell) == pytest.approx([0.5, 0.3, 0.2])

    def test_a_weight_survives_a_suffix_after_the_bracket(self):
        cell = parse_name_cell("stretch [left 0.7 // right] hip")
        assert parts(cell) == [("stretch left hip",), ("stretch right hip",)]
        assert probabilities(cell) == pytest.approx([0.7, 0.3])

    def test_both_spliced_forms_are_rolled(self):
        cell = parse_name_cell("foam roller on calf [left side // right side]")
        outcomes = {cell.roll(random.Random(seed)) for seed in range(30)}
        assert outcomes == {
            ("foam roller on calf left side",),
            ("foam roller on calf right side",),
        }

    @pytest.mark.parametrize(
        "text, complaint",
        [
            ("a [b [c // d]]", "one bracket group"),
            ("a [b // c] [d // e]", "one bracket group"),
            ("a [b // c", "unbalanced"),
            ("a b // c]", "unbalanced"),
            ("a [b // c && d]", "not both"),
            ("a [b]", "between its items"),
            ("a [b // ]", "empty item"),
            ("a [b // c] // d", "outside it"),
            ("a [b && c] && d", "outside it"),
            ("a [b && c 0.5]", "nothing to weight"),
            ("a [0.5 // b]", "only a probability"),
            ("a [b // c] 0.5", "nothing after ']'"),
            ("a [b 0.8 // c 0.5]", "past 1"),
        ],
    )
    def test_each_bracket_failure_says_why(self, text, complaint):
        with pytest.raises(NameCellError, match=complaint):
            parse_name_cell(text)
