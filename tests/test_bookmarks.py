"""Bookmark pin lookups retain the longest known reference and the complete pad name."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from schem2net import bookmarks
from schem2net.ir import Source


@pytest.mark.parametrize(
    "title,refs,expected",
    [
        ("J-1-A-2", {"J", "J-1"}, ("J-1", "A-2")),
        ("J-1-A-2", {"J"}, ("J", "1-A-2")),
        ("J-1-A-2", {"J-1-A"}, ("J-1-A", "2")),
        ("J-1-A-2", set(), ("J", "1-A-2")),
        ("R1-001", {"R1"}, ("R1", "001")),
        ("R1-", {"R1"}, ("R1", "")),
        ("R1-", set(), None),
        ("R1", {"R1"}, None),
        ("-1", set(), None),
    ],
)
def test_pin_titles_prefer_the_longest_known_reference(title, refs, expected):
    assert bookmarks._split(title, refs) == expected


@given(
    refs=st.sets(st.text(alphabet="JR012-α", max_size=12), max_size=30),
    pad=st.text(alphabet="012AB-α", max_size=12),
)
def test_pin_lookup_matches_the_reference_prefix_rule(refs, pad):
    for title in [pad, *(ref + "-" + pad for ref in sorted(refs))]:
        matches = [ref for ref in refs if title.startswith(ref + "-")]
        if matches:
            reference = max(matches, key=len)
            expected = reference, title[len(reference) + 1 :]
        else:
            reference, _, number = title.partition("-")
            expected = (reference, number) if reference and number else None
        assert bookmarks._split(title, refs) == expected


def test_bookmark_connections_keep_hyphenated_references_and_pad_names(tmp_path):
    source = Source(file="board.pdf")
    outline = [
        (0, "Components"), (1, "J"), (1, "J-1"), (1, "R1"),
        (0, "Nets"), (1, "DATA"), (2, "Pins"), (3, "J-1-A-2"), (3, "R1-001"),
        (1, "GND"), (2, "Pins"), (3, "J-1-B-3"), (3, "R1-002"),
    ]  # fmt: skip
    design = bookmarks.from_outline(outline, source)
    assert {net.name: net.pins for net in design.nets} == {
        "DATA": [("J-1", "A-2"), ("R1", "001")],
        "GND": [("J-1", "B-3"), ("R1", "002")],
    }
    path = tmp_path / "board.ir.json"
    design.save(path)
    assert type(design).load(path) == design
