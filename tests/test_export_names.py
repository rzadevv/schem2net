"""Repeated net labels retain the first available suffix, including nested collisions, in
every export."""

import csv
import io

import pytest
from hypothesis import given
from hypothesis import strategies as st

from schem2net import export
from schem2net.export import unique_names
from schem2net.ir import Component, Design, Issue, Net, Pin, Source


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


def test_parts_and_pins_are_listed_as_csv():
    design = Design(
        source=Source(file="x.pdf"),
        components=[
            Component(ref="R10", value="10k", pins=[Pin(num="1", how="read"), Pin(num="2")]),
            Component(ref="R2", value="10k", pins=[Pin(num="1", how="guess"), Pin(num="?1")]),
            Component(ref="C1", value="10k"),  # another kind of part of the same value
            Component(ref="U1", value='=HYPERLINK("x")', pins=[Pin(num="3", name="IN, A")]),
        ],
        nets=[
            Net(id="n1", name="+12V", pins=[("R10", "1"), ("R2", "1")], confidence=0.9),
            Net(id="n2", pins=[("R2", "?1"), ("U1", "3")], confidence=0.5),
        ],
        issues=[Issue(kind="pin_number_guessed", pins=[("R2", "1")])],
    )
    assert list(csv.reader(io.StringIO(export.parts_csv(design)))) == [
        ["Quantity", "References", "Value", "Symbol"],
        ["1", "C1", "10k", ""],
        ["2", "R2 R10", "10k", ""],
        ["1", "U1", '\'=HYPERLINK("x")', ""],  # text to a spreadsheet, no formula
    ]
    assert list(csv.reader(io.StringIO(export.pins_csv(design))))[1:] == [
        ["R2", "1", "", "+12V", "0.90", "guessed"],
        ["R2", "", "", "Net-(U1-Pad3)", "0.50", "not shown"],
        ["R10", "1", "", "+12V", "0.90", "read"],
        ["R10", "2", "", "", "", ""],
        ["U1", "3", "IN, A", "Net-(U1-Pad3)", "0.50", ""],
    ]
    broken = design.components[0].model_copy(
        update={"ref": "Q1", "value": "+1\n+cmd|' /C calc'!A0"}
    )
    text = export.parts_csv(design.model_copy(update={"components": [broken]}))
    assert "\"'+1\n" in text
    assert '"Net-(U1-Pad3)"' in export.kicad_netlist(design)  # by the same name
