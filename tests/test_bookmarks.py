"""Bookmark pin lookups retain the longest known reference and the complete pad name."""

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from schem2net import bookmarks, fields, pdf, pipeline
from schem2net.ir import Source
from schem2net.primitives import Text
from schem2net.symbols import Symbol

from .conftest import KICAD_INK, MM, resistor_page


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


def _add_symbol_list(path, marks, shallow=()):
    """Bookmarks as KiCad writes its list of symbols, appended to the file as an update:
    page, group and one per name, leading to a box of the first page or of the page number
    given third. Those of `shallow` stand beside the page's. PDFium writes none itself."""
    data = path.read_bytes().rstrip(b"\n") + b"\n"
    root = re.findall(rb"/Root (\d+) 0 R", data)[-1]
    size = int(re.findall(rb"/Size (\d+)", data)[-1])
    prev = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
    info = b"".join(re.findall(rb"/Info \d+ 0 R", data)[-1:])
    page = re.search(rb"/Kids\s*\[\s*(\d+) 0 R", data)[1]
    catalog = re.findall(rb"\n%s 0 obj\s*<<(.*?)>>\s*endobj" % root, data, re.S)[-1]
    top, sheet, group, first = size, size + 1, size + 2, size + 3
    last = first + len(marks) - 1
    others = list(range(last + 1, last + 1 + len(shallow)))
    end = others[-1] if others else sheet
    objects = {
        int(root): b"<<%s /Outlines %d 0 R>>" % (catalog, top),
        top: b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count 1 >>" % (sheet, end),
        sheet: b"<< /Title (Root) /Parent %d 0 R /First %d 0 R /Last %d 0 R /Count 1%s >>"
        % (top, group, group, b" /Next %d 0 R" % others[0] if others else b""),
        group: b"<< /Title (Symbols) /Parent %d 0 R /First %d 0 R /Last %d 0 R /Count %d >>"
        % (sheet, first, last, len(marks)),
    }

    def leaf(name, box, parent, number, siblings, at=None):
        links = b"/Prev %d 0 R " % (number - 1) if number - 1 in siblings else b""
        links += b"/Next %d 0 R " % (number + 1) if number + 1 in siblings else b""
        where = b"%d" % at if at is not None else b"%s 0 R" % page
        return b"<< /Title (%s) /Parent %d 0 R %s/Dest [%s /FitR %f %f %f %f] >>" % (
            name.encode(), parent, links, where, *box,
        )  # fmt: skip

    for n, (name, box, *at) in enumerate(marks, first):
        objects[n] = leaf(name, box, group, n, range(first, last + 1), *at)
    for n, (name, box) in zip(others, shallow, strict=True):
        objects[n] = leaf(name, box, top, n, [sheet, *others])
    if others:  # the page's bookmark is the first of its siblings
        objects[others[0]] = objects[others[0]].replace(
            b"/Parent %d 0 R " % top, b"/Parent %d 0 R /Prev %d 0 R " % (top, sheet), 1
        )
    body, table = b"", b"xref\n0 1\n0000000000 65535 f \n"
    for number, content in objects.items():
        table += b"%d 1\n%010d 00000 n \n" % (number, len(data) + len(body))
        body += b"%d 0 obj\n%s\nendobj\n" % (number, content)
    path.write_bytes(
        data + body + table
        + b"trailer\n<< /Root %s 0 R %s /Size %d /Prev %d >>\n" % (root, info, last + 1, prev)
        + b"startxref\n%d\n%%%%EOF\n" % (len(data) + len(body))
    )  # fmt: skip


def _boxes():
    """Around each of the resistors of resistor_page and what is written by it, in points."""
    return [(x * MM - 8, 300 - 40 * MM, x * MM + 28, 300 - 14 * MM) for x in (30.48, 50.8, 71.12)]


def _far_named_page(tmp_path, listed, shallow=()):
    """Three resistors, the first one's name written too far off to be read as its own,
    with the list of symbols `listed`."""
    b = resistor_page(KICAD_INK, refs=("", "R2", "R3"))
    b.text("R1", 30.48 * MM, 300 - 18 * MM, size=1.778 * MM, color=KICAD_INK["field"])
    file = b.save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    _add_symbol_list(file, listed, shallow)
    return file


def _refs(file, **how):
    return sorted(c.ref for c in pipeline.extract(file, **how).components)


@pytest.mark.parametrize("scale", [1.0, 2.0])  # KiCad may give the boxes at the size drawn
def test_the_list_of_symbols_a_kicad_file_carries_names_its_parts(tmp_path, scale):
    boxes = [  # about the page's top left
        (x0 * scale, 300 - (300 - y0) * scale, x1 * scale, 300 - (300 - y1) * scale)
        for x0, y0, x1, y1 in _boxes()
    ]
    listed = [("R1", boxes[0]), ("R2", boxes[1]), ("R?", boxes[2]), ("R9", boxes[2], 999)]
    # A bookmark someone added to a corner and one to a page the file lacks say nothing.
    file = _far_named_page(tmp_path, listed, shallow=[("Power input", (20, 20, 60, 60))])

    marks = bookmarks.marks(file, [p.to_mm for p in pdf.read(file).pages])[0]
    left, bottom, right, top = boxes[0]
    expected = [v * 25.4 / 72 for v in (left, 300 - top, right, 300 - bottom)]
    assert [name for name, _ in marks] == ["R1", "R2", "R?"]
    assert marks[0][1] == pytest.approx(expected, abs=1e-3)

    # The third, not yet numbered, keeps the name printed by it.
    assert _refs(file) == ["R1", "R2", "R3"]
    assert _refs(file, embedded=False) != ["R1", "R2", "R3"]


def test_a_list_that_disagrees_with_the_print_is_left_alone(tmp_path):
    listed = list(zip(["R2", "R1", "R3"], _boxes(), strict=True))  # one name of three fits
    file = _far_named_page(tmp_path, listed)

    assert _refs(file) == _refs(file, embedded=False)


def test_a_unit_listed_as_it_is_shown_keeps_its_name(tmp_path):
    # As KiCad 7.0.0 to 7.0.2 list them.
    page = resistor_page(KICAD_INK, refs=("R1A", "R2", "R3"))
    file = page.save(tmp_path / "r.pdf", creator="Eeschema (KiCad 7.0.1)")
    _add_symbol_list(file, list(zip(["R1A", "R2", "R3"], _boxes(), strict=True)))

    assert _refs(file) == ["R1", "R2", "R3"]


def test_two_parts_read_by_each_others_names_swap_their_texts_too():
    a = Symbol([], (0.0, 0.0, 2.0, 5.0), pins=[None])
    b = Symbol([], (4.0, 0.0, 6.0, 5.0), pins=[None])
    texts = fields._Texts(
        [
            Text(0, "R1", (1.0, 6.0, 3.0, 7.0), 1.0, 0.0, None),
            Text(1, "R2", (3.5, 6.0, 5.5, 7.0), 1.0, 0.0, None),
        ]
    )
    a.ref, b.ref, texts.used = "R2", "R1", {0, 1}
    named_by = {id(a): 1, id(b): 0}

    marks = [("R1", (0.0, 0.0, 3.0, 7.0)), ("R2", (3.5, 0.0, 6.0, 7.0))]
    fields._refs_from_marks([a, b], marks, texts, named_by)

    # Each claims its own name's text, so neither is left over to be read as a value.
    assert (a.ref, b.ref) == ("R1", "R2")
    assert named_by == {id(a): 0, id(b): 1}
    assert texts.used == {0, 1}


def test_a_neighbours_closer_box_does_not_take_a_name_read_and_listed_alike():
    a = Symbol([], (1.0, 0.0, 3.0, 5.0), pins=[None])
    b = Symbol([], (4.0, 0.0, 6.0, 5.0), pins=[None])
    a.ref, b.ref = "R1", "R2"
    # Each part lies in both boxes and fills the other's better, being nearer its size.
    marks = [("R1", (0.0, 0.0, 9.0, 8.0)), ("R2", (0.5, 0.0, 6.0, 5.0))]

    fields._refs_from_marks([a, b], marks, fields._Texts([]), {})

    assert (a.ref, b.ref) == ("R1", "R2")


def test_a_list_names_the_parts_of_a_sheet_that_prints_none():
    marks = [("R1", (0.0, 0.0, 3.0, 7.0))]

    assert fields._fit_marks(marks, [Text(0, "4k7", (1.0, 6.0, 3.0, 7.0), 1.0, 0.0, None)]) == marks


def test_a_part_in_no_box_keeps_only_a_name_the_list_has_free():
    parts = [Symbol([], (x, 0.0, x + 2, 5.0), pins=[None]) for x in range(0, 60, 10)]
    names = ["R7", "R2", "+3V3", "R1", "R3", "U1"]
    for part, ref in zip(parts, names, strict=True):
        part.ref = ref
    parts[5].unit = "B"
    boxes = [(x, 0.0, x + 3.0, 7.0) for x in (0.0, 10.0, 25.0, 35.0)]
    marks = list(zip(["R1", "R2", "R3", "U1B"], boxes, strict=True))
    # Enough of the parts lie in a box for the list to count.
    parts += [Symbol([], (0.5, 1.0, 1.5, 2.0), pins=[None]) for _ in range(2)]

    fields._refs_from_marks(parts, marks, fields._Texts([]), {})

    # The first has its box's name, which the fourth had by mistake; +3V3 is no part's.
    assert [p.ref for p in parts[:6]] == ["R1", "R2", None, None, "R3", "U1"]
    assert parts[5].unit == "B"


def test_a_part_listed_without_a_designator_is_left_out():
    outline = [
        (0, "Components"), (1, ""), (1, "R1"),
        (0, "Nets"), (1, "VCC"), (2, "Pins"), (3, "-1"), (3, "R1-1"),
    ]  # fmt: skip
    design = bookmarks.from_outline(outline, Source(file="x.pdf"))

    assert [c.ref for c in design.components] == ["R1"]
    assert design.nets[0].pins == [("R1", "1")]


def test_a_name_two_orcad_blocks_use_is_each_blocks_own():
    from schem2net.bookmarks import blocks_from_outline
    from schem2net.nets import keep_blocks_apart
    from schem2net.scene import Label, Scene

    outline = [
        (0, "Design Hierarchy", None),
        (1, "Root [DEMO]", 0),
        (2, "P2: Block Diagram", 1),
        (3, "MCU Module [MCU]", 3),
        (4, "P4: MCU", 3),
        (3, "LED Module [LED]", 2),
        (4, "P3: LED", 2),
        (2, "P1: Contents", 0),
    ]
    blocks = blocks_from_outline(outline)
    assert blocks == {3: "MCU Module", 2: "LED Module"}
    assert blocks_from_outline([(0, "Top", 0), (1, "P1: Main", 0)]) == {}

    # RUN is on the root's page too, GND a supply, and ONE in a single block.
    names = {0: ["RUN"], 2: ["LED1", "RUN", "GND"], 3: ["led1", "RUN", "GND", "ONE"]}
    pages = [
        (
            blocks.get(i),
            Scene(page=i + 1, labels=[Label(n, "local", (0, 0, 1, 1), 0) for n in on]),
            [],
        )
        for i, on in names.items()
    ]
    keep_blocks_apart(pages, case_blind=True)
    assert [[label.text for label in scene.labels] for _, scene, _ in pages] == [
        ["RUN"],
        ["LED1_LED Module", "RUN", "GND"],
        ["led1_MCU Module", "RUN", "GND", "ONE"],
    ]


def test_what_joins_orcad_blocks_keeps_them_joined():
    from schem2net.bookmarks import blocks_from_outline
    from schem2net.nets import keep_blocks_apart
    from schem2net.primitives import Text
    from schem2net.scene import Scene, Shape
    from schem2net.symbols import Symbol

    # A block within a block meets it on the outer one's page.
    outline = [
        (0, "Design Hierarchy", None),
        (1, "Root [DEMO]", 0),
        (2, "Radio [RADIO]", 1),
        (3, "P2: Radio", 1),
        (3, "Filter [FILTER]", 2),
        (4, "P3: Filter", 2),
    ]
    assert blocks_from_outline(outline) == {1: "Radio", 2: "Radio"}

    arrow = [(0, 0), (3, 0), (4, 1), (3, 2), (0, 2), (0, 0)]

    def names(points, root=()):
        def page(block, texts=()):
            shape = Shape(0, points, 0.2, (0, 0, 4, 2), 0, None)
            shape.filled = False
            fields = [Text(k, n, (9, 9, 12, 10), 1.0, 0.0, None) for k, n in enumerate(texts)]
            sign = Symbol([0], (0, 0, 4, 2), [], power="BATT")
            return block, Scene(page=1, shapes=[shape], fields=fields), [sign] if block else []

        pages = [page(None, root), page("A"), page("B")]
        keep_blocks_apart(pages, case_blind=True)
        return [s.power for _, _, symbols in pages for s in symbols]

    assert names(arrow) == ["BATT_A", "BATT_B"]
    assert names([(0, 0), (4, 0)]) == ["BATT", "BATT"]  # a power symbol: the whole design's
    assert names(arrow, root=["BATT"]) == ["BATT", "BATT"]  # the root wires the two ports
