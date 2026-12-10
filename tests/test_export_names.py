"""Repeated net labels retain the first available suffix, including nested collisions."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from schem2net.export import unique_names
from schem2net.ir import Net


@pytest.mark.parametrize(
    "labels,expected",
    [
        (
            ["GND", "GND", "GND_2", "GND", "GND_2", "GND"],
            ["GND", "GND_2", "GND_2_2", "GND_3", "GND_2_3", "GND_4"],
        ),
        (["A", "A_3", "A", "A", "A_2", "A"], ["A", "A_3", "A_2", "A_4", "A_2_2", "A_5"]),
        (["路径", "路径", "路径_2", "路径"], ["路径", "路径_2", "路径_2_2", "路径_3"]),
    ],
)
def test_existing_suffixes_and_nested_collisions_keep_their_order(labels, expected):
    nets = [Net(id=f"n{i}", name=label) for i, label in enumerate(labels)]
    assert list(unique_names(nets, lambda net: net.name).values()) == expected


@given(st.lists(st.text(alphabet="AB12_路径", max_size=8), max_size=80))
def test_each_name_is_the_first_available_name_in_input_order(labels):
    nets = [Net(id=f"n{i}", name=label) for i, label in enumerate(labels)]
    actual = unique_names(nets, lambda net: net.name)
    taken = set()
    for net in nets:
        expected = net.name
        suffix = 2
        while expected in taken:
            expected = f"{net.name}_{suffix}"
            suffix += 1
        assert actual[net.id] == expected
        taken.add(expected)
    assert len(taken) == len(nets)
