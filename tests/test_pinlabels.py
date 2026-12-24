"""The names Altium's Smart PDF export hides over parts and pins."""

from dataclasses import replace

import pytest

from schem2net import pdf, pinlabels, pipeline
from schem2net.primitives import Document, Page, Text
from schem2net.symbols import Pin, Symbol


def _hidden(word, box, angle=0.0) -> Text:
    return Text(0, word, box, 1.0, angle, None, visible=False)


def _page(*texts) -> Page:
    return Page(1, 297, 210, texts=list(texts))


def _resistor(x, y, ref=None) -> Symbol:
    """A part from x to x + 20, with a pin of 5 mm at each end."""
    pins = [Pin(0, ((x + 5, y), (x, y))), Pin(1, ((x + 15, y), (x + 20, y)))]
    return Symbol([2], (x, y - 2, x + 20, y + 2), pins, body=(x + 5, y - 2, x + 15, y + 2), ref=ref)


def _over(x, y):
    """The box of a label over a pin from x to x + 5."""
    return (x, y - 0.5, x + 5, y + 0.5)


def test_labels_name_the_part_and_number_its_pins():
    page = _page(
        _hidden("COR7", (10, 5, 14, 7)),
        _hidden("PIR702", _over(10, 10)),
        _hidden("PIR701", _over(25, 10)),
    )
    (part,) = pinlabels.apply([_resistor(10, 10, "X9")], *pinlabels.read(page), [])
    assert part.ref == "R7"
    assert [(p.number, p.how) for p in part.pins] == [("2", "label"), ("1", "label")]


def test_a_label_is_split_where_a_designator_ends():
    """PIC1001 is C10's pin 1; PIC10101 is pin 1 of C101 or 101 of C1, whichever is near."""
    page = _page(
        _hidden("COC1", (10, 5, 14, 7)),
        _hidden("COC10", (110, 5, 114, 7)),
        _hidden("COC101", (210, 5, 214, 7)),
        _hidden("PIC1001", _over(110, 10)),
        _hidden("PIC10101", _over(210, 10)),
    )
    (ten, hundred), _ = pinlabels.read(page)
    assert [o[:2] for o in ten.options] == [("C10", "1")]
    assert min(hundred.options, key=lambda o: o[2])[:2] == ("C101", "1")


def test_a_sign_written_as_0_is_read_from_the_drawn_name():
    drawn = Text(1, "JP1-1", (10, 5, 16, 7), 1.0, 0.0, None)
    page = _page(_hidden("COJP101", drawn.bbox), _hidden("PIJP10102", _over(10, 10)), drawn)
    assert pinlabels.read(page)[0][0].options[0][:2] == ("JP1-1", "2")


def test_labels_that_do_not_lie_over_the_drawing_are_left():
    drawn = Text(1, "R7", (30, 25, 34, 27), 1.0, 0.0, None)
    page = _page(_hidden("COR7", (10, 5, 14, 7)), _hidden("PIR701", _over(10, 10)), drawn)
    assert pinlabels.read(page) == ([], set())


def test_a_symbol_over_two_parts_is_split_and_a_lead_without_a_label_is_no_pin():
    both = _resistor(10, 10, "R1")
    both.pins.append(Pin(3, ((20, 12), (20, 17))))
    page = _page(
        _hidden("COR1", (10, 5, 14, 7)),
        _hidden("COR2", (25, 5, 29, 7)),
        _hidden("PIR101", _over(10, 10)),
        _hidden("PIR202", _over(25, 10)),
    )
    parts = pinlabels.apply([both], *pinlabels.read(page), [])
    assert [(p.ref, [q.number for q in p.pins]) for p in parts] == [("R1", ["1"]), ("R2", ["2"])]


def test_a_labelled_pin_that_was_not_found_reaches_the_wire_that_ends_on_it():
    page = _page(_hidden("COU1", (40, 5, 44, 7)), _hidden("PIU103", _over(30, 10)))
    wires = [((10, 10), (29.5, 10)), ((36, 12), (50, 12))]
    (part,) = pinlabels.apply([], *pinlabels.read(page), wires)
    assert (part.ref, part.pins[0].number, part.pins[0].at) == ("U1", "3", (29.5, 10))


def test_other_hidden_texts_are_no_labels():
    """A search copy of drawn words, as other programs lay over a page."""
    words = ("PICO", "PI3010", "COM1", "R1")
    assert pinlabels.read(_page(*(_hidden(w, (10, 5, 14, 7)) for w in words)))[0] == []


@pytest.mark.parametrize(
    ("embedded", "region"),
    [(True, None), (False, None), (True, pipeline.Region(1, (0, 0, 90, 90)))],
)
def test_only_a_whole_reading_with_what_the_file_carries_sees_labels(
    tmp_path, monkeypatch, embedded, region
):
    page = _page(_hidden("COR7", (10, 5, 14, 7)), _hidden("PIR701", _over(10, 10)))
    doc = Document([replace(page)], {"Creator": "Altium Designer"})
    monkeypatch.setattr(pdf, "read", lambda *a, **k: doc)
    file = tmp_path / "a.pdf"
    file.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(pipeline.bookmarks, "read", lambda *a: None)
    pipeline.run(file, embedded=embedded, region=region)
    assert bool(doc.pages[0].texts) == (embedded and region is None)


def test_a_label_written_twice_over_is_one_pin():
    twice = [_hidden("PIR701", _over(10, 10))] * 2
    page = _page(_hidden("COR7", (10, 5, 14, 7)), *twice, _hidden("PIR701", _over(60, 10)))
    assert len(pinlabels.read(page)[0]) == 2


def test_on_a_labelled_page_a_part_the_file_does_not_name_is_none():
    page = _page(
        _hidden("COR7", (10, 5, 14, 7)),
        _hidden("COR8", (10, 45, 14, 47)),
        _hidden("PIR701", _over(10, 10)),
        _hidden("PIR702", _over(25, 10)),
    )
    copy, unlabelled, title = (
        _resistor(10, 80, "R7"),
        _resistor(10, 50, "R8"),
        _resistor(9, 99, "A4"),
    )
    found = [_resistor(10, 10), copy, unlabelled, title]
    kept = pinlabels.apply(found, *pinlabels.read(page), [])
    assert [p.ref for p in kept] == ["R7", "R8"]


def test_a_power_sign_on_a_labelled_pin_that_was_not_found_stays():
    sign = Symbol([0], (9, 10, 11, 13), [Pin(0, ((10, 12), (10, 10)))], power="GND")
    page = _page(_hidden("COU1", (10, 1, 14, 3)), _hidden("PIU104", (9.5, 5, 10.5, 10), 90.0))
    found = pinlabels.apply([sign], *pinlabels.read(page), [])
    assert sorted((s.ref, s.power) for s in found if s.power) == [(None, "GND")]
    assert [p.number for s in found if s.ref == "U1" for p in s.pins] == ["4"]


def test_a_labelled_pin_reaches_no_farther_wire():
    """One that ends more than 2 mm past the label is another net's."""
    label = pinlabels.PinLabel(_over(10, 10), False, [("R1", "1", 0.0)])
    for gap, tip in ((1.5, (8.5, 10)), (2.3, (15, 10))):
        found = pinlabels.apply([], [label], {"R1"}, [((10 - gap, 10), (0, 10))])
        assert found[0].pins[0].at == tip
