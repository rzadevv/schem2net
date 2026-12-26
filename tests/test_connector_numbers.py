"""Explicit numbers inside connector outlines precede hidden-number guesses."""

import math

import pytest

from schem2net import fields, geometry, profile
from schem2net.primitives import Text
from schem2net.scene import Scene
from schem2net.symbols import Pin, Symbol


def connector(ref="P1", count=2, angle=0, words=None):
    c, s = round(math.cos(math.radians(angle))), round(math.sin(math.radians(angle)))

    def turn(x, y):
        return (c * x + s * y, -s * x + c * y)

    def box(x0, y0, x1, y1):
        return geometry.bbox_of(turn(x, y) for x in (x0, x1) for y in (y0, y1))

    pins = [Pin(k, (turn(10, 7 + 2.54 * k), turn(7.46, 7 + 2.54 * k))) for k in range(count)]
    part = Symbol(
        [],
        box(7.46, 5, 16, 9 + 2.54 * (count - 1)),
        pins,
        body=box(10, 5, 16, 9 + 2.54 * (count - 1)),
        ref=ref,
    )
    scene = Scene(page=1)
    for k, word in enumerate(words if words is not None else map(str, range(1, count + 1))):
        y = 7 + 2.54 * k
        scene.pin_numbers.append(
            Text(k, word, box(11.8, y - 0.65, 12.6, y + 0.65), 1.27, angle, (0, 0, 0))
        )
    return part, scene


def number(part, scene):
    fields._number_pins([part], scene, profile.load("altium"), set())


@pytest.mark.parametrize("ref", ["J1", "P1", "CN1", "CON1"])
@pytest.mark.parametrize("count", [2, 4])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_complete_inside_connector_numbers_are_read(ref, count, angle):
    part, scene = connector(ref, count, angle)
    number(part, scene)
    assert [p.number for p in part.pins] == list(map(str, range(1, count + 1)))
    assert all(p.how == "read" for p in part.pins)


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_connector_numbers_follow_the_printed_labels_not_pin_order(angle):
    part, scene = connector(count=3, angle=angle, words=("1", "3", "2"))
    number(part, scene)
    assert [p.number for p in part.pins] == ["1", "3", "2"]
    assert all(p.how == "read" for p in part.pins)


@pytest.mark.parametrize("ref", ["U1", "IC1", "R1", "C1"])
def test_numeric_signal_names_and_values_do_not_number_nonconnectors(ref):
    part, scene = connector(ref)
    number(part, scene)
    assert all(p.how != "read" for p in part.pins)


@pytest.mark.parametrize("words", [("1",), ("1", "1"), ("2", "3"), ("1", "A2")])
def test_incomplete_duplicate_or_nonsequential_inside_labels_are_not_pad_numbers(words):
    part, scene = connector(words=words)
    number(part, scene)
    assert all(p.how != "read" for p in part.pins)


def test_ambiguous_inside_numbers_do_not_claim_pins():
    part, scene = connector()
    for text in scene.pin_numbers:
        text.bbox = (11.8, 6.5, 12.6, 10)
    number(part, scene)
    assert all(p.how != "read" for p in part.pins)


def test_inside_labels_do_not_override_external_pad_numbers():
    part, scene = connector()
    for k, word in enumerate(("7", "8")):
        y = 7 + 2.54 * k
        scene.pin_numbers.append(Text(k + 2, word, (8, y - 1.3, 9, y - 0.3), 1.0, 0, (0, 0, 0)))
    number(part, scene)
    assert [p.number for p in part.pins] == ["7", "8"]
    assert all(p.how == "read" for p in part.pins)


def test_names_that_count_most_pins_number_them_though_one_was_not_read():
    from schem2net import fields
    from schem2net.symbols import Pin, Symbol

    def part(*names):
        pins = [Pin(0, ((0.0, k), (1.0, k)), n, "name" if n else None) for k, n in enumerate(names)]
        return Symbol([], (0.0, 0.0, 5.0, 9.0), pins=pins, ref="J1")

    header, chip = part("1", "2", None, "4", "5"), part("1", "GND", "VCC", "OUT", "3")
    fields.names_apart([header])
    fields.names_apart([chip])

    assert [p.number for p in header.pins] == ["1", "2", None, "4", "5"]
    assert [p.number for p in chip.pins] == [None] * 5


def test_a_large_part_takes_the_far_designator_that_nothing_else_does():
    from schem2net import fields
    from schem2net.primitives import Text
    from schem2net.symbols import Pin, Symbol

    def part(x, pins):
        lines = [((x, float(k)), (x - 3.0, float(k))) for k in range(pins)]
        return Symbol([], (x, 0.0, x + 10, 20.0), pins=[Pin(0, line) for line in lines])

    chip, switch = part(50.0, 8), part(100.0, 2)
    texts = fields._Texts(
        [
            Text(0, "U1", (20.0, 0.0, 23.0, 2.0), 2.0, 0.0, None),
            Text(1, "SW1", (120.0, 0.0, 124.0, 2.0), 2.0, 0.0, None),
        ]
    )

    named = fields._name_from_afar([chip, switch], texts, set(), {}, set())

    assert (chip.ref, named, texts.used) == ("U1", {id(chip): 0}, {0})
    assert switch.ref is None  # small parts are as often pieces of others


def test_contacts_drawn_apart_make_one_connector_and_a_lone_supply_none():
    from schem2net import fields
    from schem2net.primitives import Text
    from schem2net.symbols import Pin, Symbol

    pins = [Pin(0, ((0.0, y), (-2.5, y))) for y in (0.0, 5.0, 10.0)]
    marks = [
        Symbol([], (-2.5, y - 1, 1.5, y + 1), [p]) for y, p in zip((0, 5, 10), pins, strict=False)
    ]
    names = ["SK1-1", "SK1-2", "VEE-5"]
    boxes = [(2.0, y - 1, 8.0, y + 1) for y in (0.0, 5.0, 10.0)]
    texts = fields._Texts(
        [Text(k, n, b, 1.5, 0.0, None) for k, (n, b) in enumerate(zip(names, boxes, strict=False))]
    )

    fields._name_contacts(marks, texts)

    assert [(s.ref, s.pins[0].number) for s in marks] == [("SK1", "1"), ("SK1", "2"), (None, None)]
    assert texts.used == {0, 1}


def test_a_solder_jumpers_ends_turn_about_its_middle_pad():
    from schem2net import fields
    from schem2net.symbols import Pin

    def pin(x, y):
        return Pin(0, ((0.0, 0.0), (x, y)))

    right, up, left, down = pin(5, 0), pin(0, -5), pin(-5, 0), pin(0, 5)
    assert fields._in_turn(right, [up, down]) == [down, up]  # pad 1, pad 3
    assert fields._in_turn(up, [left, right]) == [right, left]
    assert fields._in_turn(left, [down, up]) == [up, down]


def test_a_plus_by_one_pin_of_a_capacitor_marks_it():
    from schem2net import fields
    from schem2net.primitives import Text
    from schem2net.symbols import Pin, Symbol

    top, bottom = Pin(0, ((0.0, 4.0), (0.0, 0.0))), Pin(1, ((0.0, 6.0), (0.0, 10.0)))
    part = Symbol([], (-2.0, 0.0, 2.0, 10.0), [top, bottom])
    plus = Text(0, "+", (-1.0, 6.5, -0.2, 7.5), 1.0, 0.0, None)
    far = Text(1, "+", (30.0, 6.5, 31.0, 7.5), 1.0, 0.0, None)

    assert fields._by_plus([part], [plus, far], [part]) is bottom
    assert fields._by_plus([part], [far], [part]) is None


def test_a_reference_to_another_sheet_is_no_part_of_a_name_and_a_fraction_is():
    from schem2net.primitives import Text
    from schem2net.scene import Scene, drop_sheet_references

    ratings = ["5V/2.1A", "12V/2.5A", "10R/1.5W"]
    names = ["3V3/5.2B", "GND/1.4C", "TX/2", "3V3/9.2B", *ratings]
    page = Scene(page=1, fields=[Text(0, n, (0, 0, 9, 1), 1.0, 0.0, None) for n in names])
    drop_sheet_references(page, sheets=6)
    # Its own sheet, a bare number and a sheet the document lacks tell nothing.
    assert [t.text for t in page.fields] == ["3V3", *names[1:]]


def test_a_label_on_a_tip_names_the_pins_stacked_there():
    from schem2net import nets
    from schem2net.geometry import GridIndex, bbox_of
    from schem2net.scene import Label

    tip = ((10.0, 5.0), (10.0, 7.5))
    lines = [(tip, "15"), (tip, "9")]
    label = Label("GND_1", "local", (10.0, 5.9, 18.0, 7.3), 0.0)
    args = (GridIndex(), lines, GridIndex(boxes=[bbox_of(s) for s, _ in lines]), ("w", 1))
    assert nets._under_label(label, [], *args) == "15"
    apart = [(tip, "15"), (((18.0, 5.0), (18.0, 7.5)), "9")]
    args = (GridIndex(), apart, GridIndex(boxes=[bbox_of(s) for s, _ in apart]), ("w", 1))
    assert nets._under_label(label, [], *args) is None  # at either end: which, is unknown


@pytest.mark.parametrize("vary", [True, False])
def test_what_a_guessed_diode_end_alone_connects_to_is_doubted_with_it(vary):
    from schem2net.nets import Netlister
    from schem2net.scene import Scene
    from schem2net.symbols import Pin, Symbol

    def part(ref, x, how):
        pins = [
            Pin(0, ((x + 1, 0.0), (x, 0.0)), "1", how),
            Pin(1, ((x + 4, 0.0), (x + 5, 0.0)), "2", how),
        ]
        return Symbol([], (x, -1, x + 5, 1), pins, ref=ref)

    parts = [part("R1", 0.0, "read"), part("LED1", 10.0, "polarity")]
    netlister = Netlister(diode_ends_vary=vary)
    netlister.add_page(Scene(page=1, wires=[((5.0, 0.0), (10.0, 0.0))]), parts)

    (issue,) = [i for i in netlister.result().issues if i.kind == "pin_number_guessed"]
    pads = {("LED1", "1"), ("LED1", "2")}
    assert {tuple(p) for p in issue.pins} == pads | ({("R1", "2")} if vary else set())
