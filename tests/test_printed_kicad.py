"""KiCad sheets printed through a driver that leaves their text as bare strokes."""

import json
import time
from dataclasses import replace
from itertools import pairwise

import pytest

from schem2net import fields, pipeline, profile, strokes, symbols
from schem2net import scene as scenes
from schem2net.primitives import Page, Path, Text
from schem2net.profile import font_file
from tests.test_extract import SceneBuilder

KICAD = profile.load("kicad")
TEAL, RED, GREEN, BLACK = (0, 100, 100), (132, 0, 0), (0, 150, 0), (15, 15, 15)
FONT = {e["char"]: e for e in json.loads(font_file("kicad_font.json").read_text(encoding="utf-8"))}
WORDS = ["R1", "10k", "GPIO26_ADC0", "Conn_01x04_Pin", "3.3V/300mA LDO", "~{RESET}"]


def _written(text, x, y, height=1.27, seq=0, turned=False, dots=None, color=TEAL):
    """A text in KiCad's font, a path a stroke, or a path a line on a printer's `dots`."""
    paths = []
    for char in text:
        letter = FONT[char]
        for stroke in letter["strokes"]:
            points = [(x + (u - letter["left"]) * height, y - v * height) for u, v in stroke]
            if turned:  # a quarter turn, reading up the page
                points = [(b, 200 - a) for a, b in points]
            if dots:
                points = [(round(a / dots) * dots, round(b / dots) * dots) for a, b in points]
            for line in pairwise(points) if dots else [points]:
                paths.append(Path(seq, [list(line)], 0.15, color, None, seq=seq))
                seq += 1
        x += (letter["right"] - letter["left"]) * height
    return paths


def _page(texts):
    """The paths of (text, x, y, options), drawn one after another."""
    paths = []
    for text, x, y, options in texts:
        paths += _written(text, x, y, seq=len(paths), **options)
    return Page(1, 297, 210, paths=paths, texts=[])


@pytest.mark.parametrize("dots", [None, 25.4 / 600])
@pytest.mark.parametrize("turned", [False, True])
def test_every_word_is_read(turned, dots):
    page = _page(
        [(w, 20, 20 + 10 * k, {"turned": turned, "dots": dots}) for k, w in enumerate(WORDS)]
    )
    read = strokes.printed(page)
    assert sorted(t.text for t in read.texts) == sorted(WORDS)
    assert {t.angle for t in read.texts} == {90.0 if turned else 0.0}
    assert read.paths == []


def test_every_letter_is_told_from_the_others():
    text = "".join(c for c in FONT if c.isalnum())
    read = strokes.printed(_page([(text, 10, 20, {}), (text[::-1], 10, 40, {})]))
    assert sorted(t.text for t in read.texts) == sorted([text, text[::-1]])


def test_a_number_alone_is_read_where_it_has_the_size_of_other_texts():
    words = [(w, 20, 20 + 10 * k, {}) for k, w in enumerate(WORDS)]
    usual = strokes.printed(_page([*words, ("7", 100, 20, {}), ("1", 100, 40, {})]))
    assert {"7", "1"} <= {t.text for t in usual.texts}
    larger = strokes.printed(_page([*words, ("7", 100, 20, {"height": 3.1})]))
    assert "7" not in {t.text for t in larger.texts} and len(larger.paths) == 1


def test_a_page_spelt_too_long_is_left_as_drawn(monkeypatch):
    monkeypatch.setattr(pipeline, "PAGE_SECONDS", 0.05)
    monkeypatch.setattr(strokes, "printed", lambda page: time.sleep(1))
    assert pipeline._lettered(Page(1, 297, 210)) is None


def test_a_drawing_spells_nothing():
    box = [(10, 10), (20, 10), (20, 18), (10, 18), (10, 10)]
    paths = [Path(k, [[(x + 15 * k, y) for x, y in box]], 0.15, RED, None, seq=k) for k in range(9)]
    assert strokes.printed(Page(1, 297, 210, paths=paths, texts=[])) is None


def _text(word, box, seq, color) -> Text:
    return Text(seq, word, box, 1.27, 0.0, color, seq)


@pytest.mark.parametrize("ink", [RED, TEAL])
def test_pin_numbers_in_the_colour_of_parts_or_fields(ink):
    """KiCad's classic theme draws them in the colour of parts, and so of global labels."""
    texts = [_text(str(n), (10, 10 * n, 11, 10 * n + 1.3), n, ink) for n in range(1, 5)]
    built = scenes.build(Page(1, 297, 210, paths=[], texts=texts), KICAD)
    assert [t.text for t in built.pin_numbers] == ["1", "2", "3", "4"] and not built.labels
    usual = [*texts, _text("9", (50, 50, 51, 51.3), 9, (169, 0, 0))]
    built = scenes.build(Page(1, 297, 210, paths=[], texts=usual), KICAD)
    assert [t.text for t in built.pin_numbers] == ["9"]


def test_leads_that_meet_are_two_parts_where_texts_are_drawn_last():
    """Nothing is drawn between two parts then, and one lead seems to go on as the other."""
    b = SceneBuilder()
    b.resistor(20, 20, "R1", "10k")
    b.resistor(20, 30.16, "R2", "22k")
    for text in b.scene.fields:
        text.seq += 1000
    assert scenes.texts_last(b.scene.fields, b.scene.shapes)
    b.scene.fields[0].seq = 0
    b.scene.fields[1].seq = 0
    assert not scenes.texts_last(b.scene.fields, b.scene.shapes)


def test_each_reading_of_a_page_has_labels_of_its_own(monkeypatch):
    """The second reading takes a label off the page; the first, which is kept, still has it."""
    built = SceneBuilder()
    built.scene.labels.append(scenes.Label("SDA", "local", (13, 6.0, 16, 7.2), 0.0))
    monkeypatch.setattr(scenes, "build", lambda page, rules: built.scene)
    monkeypatch.setattr(pipeline, "_seq_coherent", lambda *a: False)

    def find(scene, rules, labelled):
        if not rules.fields_follow_symbol:
            scene.labels.clear()
        return []

    monkeypatch.setattr(symbols, "find", find)
    result = pipeline.PageResult(Page(1, 297, 210))
    pipeline._read(result, KICAD, 1)
    assert [label.text for label in result.scene.labels] == ["SDA"]


def test_a_pin_with_its_number_printed_is_no_power_symbol():
    pin = symbols.Pin(0, ((10, 10), (13.8, 10)))
    part = symbols.Symbol([], (9, 9.8, 13.8, 10.2), [pin], body=(9, 9.8, 10, 10.2))
    scene = SceneBuilder().scene
    assert not fields.number_printed(part.pins[0], scene)
    scene.pin_numbers = [_text("1", (11.5, 8.4, 12.3, 9.7), 1, RED)]
    assert fields.number_printed(part.pins[0], scene)
    scene.pin_numbers = [_text("1", (15.5, 8.4, 16.3, 9.7), 1, RED)]  # the next part's
    assert not fields.number_printed(part.pins[0], scene)


def test_a_lead_through_the_whole_diode_still_shows_its_cathode():
    pins = [symbols.Pin(0, ((9, 10), (8, 10))), symbols.Pin(1, ((12, 10), (13, 10)))]
    assert fields._on_axis(pins, (11, 10), (10, 10))
    assert not fields._on_axis(pins, (10.5, 9), (10.5, 11))


def test_the_last_part_drawn_before_the_wires_keeps_its_lines():
    """KiCad draws wires in one run, whatever their colour, even that of parts. A part's
    lines right before them, with no text between, are still the part's."""
    lead = Path(0, [[(10, 10), (12.5, 10)]], 0.15, RED, None, seq=0)
    wire = Path(1, [[(12.5, 10), (30, 10)]], 0.15, GREEN, None, seq=1)
    red_wire = Path(2, [[(30, 10), (40, 10)]], 0.15, RED, None, seq=2)
    built = scenes.build(Page(1, 297, 210, paths=[lead, wire, red_wire], texts=[]), KICAD)
    assert [s.seq for s in built.shapes] == [0]
    assert sorted(w[0] for w in built.wires) == [(12.5, 10), (30, 10)]


def test_a_label_on_the_tip_shows_which_way_a_pin_points():
    """The pin of KiCad's single connectors starts on a short stub, not on an outline."""
    b = SceneBuilder()
    b.shape((10, 10), (9.6, 10))
    b.shape((8.7, 9.87), (9.6, 9.87), (9.6, 10.13), (8.7, 10.13), (8.7, 9.87))
    b.shape((10, 10), (13.8, 10))
    rules = replace(KICAD, fields_follow_symbol=False, drawn_by_part=False)
    label = scenes.Label("SCK", "local", (14.1, 8.1, 17, 9.4), 0.0)
    for labels, tips in (([], []), ([label], [(13.8, 10)])):
        b.scene.labels = labels
        index = symbols.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
        pins = symbols._find_pins(b.scene, index, rules)
        assert [p.at for p in pins.values()] == tips


def test_bare_values_do_not_make_pin_numbers_of_the_other_fields():
    """330 is digits alone in the fields' colour, on a sheet that hides its pin numbers."""
    names = [("R1", 1), ("330", 2), ("16V", 3)]
    texts = [_text(word, (10, 5 * seq, 13, 5 * seq + 1.3), seq, TEAL) for word, seq in names]
    built = scenes.build(Page(1, 297, 210, texts=texts), KICAD)
    assert [t.text for t in built.fields] == ["R1", "330", "16V"]
    assert "16V" not in [t.text for t in built.pin_numbers]


def test_a_sheet_whose_file_is_not_printed_still_has_its_name():
    """KiCad hides a sheet's file name and its own apart; the pin's name is no sheet's."""
    outline = [(20, 20), (60, 20), (60, 60), (20, 60), (20, 20)]
    pin = [(60, 39), (58.7, 39), (58.7, 41), (60, 41), (60, 39)]
    paths = [
        Path(1, [outline], 0.15, (132, 0, 0), None, seq=1),
        Path(2, [pin], 0.15, (0, 100, 100), None, seq=2),
    ]
    texts = [_text("SDA", (54, 39.3, 57.5, 40.7), 3, (0, 100, 100))]
    name = _text("Module_A1", (20.2, 18, 28.6, 19.5), 4, (0, 100, 100))
    for shown in ([], [name]):
        built = scenes.build(Page(1, 297, 210, paths=paths, texts=[*texts, *shown]), KICAD)
        (sheet,) = built.sheets
        assert sheet.name == ("Module_A1" if shown else "")
        assert [p.name for p in sheet.pins] == ["SDA"] and not built.fields
