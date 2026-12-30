"""Drawing habits of the generators met in schematics from the wild, each on a small scene."""

from dataclasses import replace
from itertools import pairwise

import pytest

from schem2net import (
    buses,
    fields,
    fills,
    geometry,
    ingest,
    nets,
    pdf,
    pipeline,
    profile,
    strokes,
    symbols,
)
from schem2net import scene as scenes
from schem2net.primitives import Document, Page, Path, Text
from schem2net.refdes import number_gates, split_ref
from schem2net.scene import Label, SheetPin
from tests.test_extract import SceneBuilder, netlist

ALTIUM, EAGLE, EASYEDA, KICAD = (
    profile.load(name) for name in ("altium", "eagle", "easyeda", "kicad")
)
RED, GREEN, GREY = (128, 0, 0), (0, 128, 0), (128, 128, 128)
NAVY, BLUE, INK = (0, 0, 128), (0, 0, 255), (0, 0, 0)


def _text(word, x, y, seq, color=GREY, angle=0.0, size=1.8) -> Text:
    """A word whose baseline starts at (x, y)."""
    long = 0.8 * size * len(word)
    box = (x, y - size, x + long, y) if angle == 0 else (x - size, y - long, x, y)
    return Text(seq, word, box, size, angle, color, seq)


def _line(a, b, seq, color=GREEN, width=0.17) -> Path:
    return Path(seq, [[a, b]], width, color, None, seq=seq)


def _labels(rules, wires, texts) -> list[str]:
    paths = [_line(*w, k, min(rules.colors["wire"])) for k, w in enumerate(wires)]
    page = Page(1, 297, 210, paths=paths, texts=texts)
    return sorted(label.text for label in scenes.build(page, rules).labels)


# Text


def test_words_written_backwards_in_one_text_object_are_apart():
    """A value and then, back to its left, the designator: EasyEDA through a printer."""
    chars = [(c, (50 + k, 10, 50.9 + k, 12)) for k, c in enumerate("10k")]
    chars += [(c, (30 + k, 10, 30.9 + k, 12)) for k, c in enumerate("R2")]
    text = Text(0, "10kR2", (30, 10, 53, 12), 2.5, 0.0, NAVY)
    assert [t.text for t in pdf._apart(text, chars)] == ["10k", "R2"]


def test_one_word_twice_names_two_signs_side_by_side():
    for word in ("GNDGND", "GND GND"):
        left, right = scenes._two_apart(_text(word, 10, 20, 1), EAGLE)
        assert left.text == right.text == "GND"
        assert left.bbox[2] == pytest.approx(right.bbox[0])
        assert left.bbox[2] == pytest.approx(10 + 0.4 * 1.8 * len(word))
    for word in ("GND SDA", "XXXXXX", "DATDAT"):
        assert len(scenes._two_apart(_text(word, 10, 20, 1), EAGLE)) == 1


def test_a_word_of_low_letters_joins_the_line_it_is_on():
    first = Text(1, "and", (10, 10, 13, 12), 2.0, 0.0, GREY, 1)
    low = Text(2, "amp", (13.6, 10.7, 17, 12.6), 2.0, 0.0, GREY, 2)
    assert scenes.continues(first, low)


def test_a_copy_shorter_than_the_drawn_word_joins_the_next():
    first = Text(1, "LONGWORD", (10, 10, 18, 12), 2.0, 0.0, GREY, 1)
    after = Text(2, "two", (20, 10, 23, 12), 2.0, 0.0, GREY, 2)
    assert not scenes.continues(first, after)
    assert scenes.continues(replace(first, shrink=1.4), after)


def test_a_labels_flag_is_not_taken_for_its_letters():
    flag = Path(0, [[(0, 0), (4, 0), (5, 1), (4, 2), (0, 2), (0, 0)]], 0.1, RED, None)
    assert strokes._is_flag(flag)
    assert not strokes._is_flag(replace(flag, subpaths=[[(0, 0), (4, 0), (5, 1)]]))
    letter_l = replace(flag, subpaths=[[(0, 0), (0.2, 0), (0.2, 2), (0, 2), (0, 0)]])
    assert strokes._is_flag(letter_l)
    assert not strokes._is_flag(replace(letter_l, stroke=None, fill=RED))


def test_a_plus_is_read_by_its_form():
    a, b, c, d = 0.0, 1.0, 1.4, 2.4
    cross = [(b, a), (c, a), (c, b), (d, b), (d, c), (c, c), (c, d), (b, d), (b, c), (a, c)]
    cross += [(a, b), (b, b), (b, a)]
    letter_h = [(a, a), (b, a), (b, b), (c, b), (c, a), (d, a), (d, d), (c, d), (c, c), (b, c)]
    letter_h += [(b, d), (a, d), (a, a)]

    def glyph(ring):
        return fills.Glyph([fills.np.array(ring)], geometry.bbox_of(ring))

    assert fills._plus(glyph(cross)) == "+"
    assert fills._plus(glyph(letter_h)) is None


# Colours and fills


def test_a_drawing_whose_colours_macos_converted_is_known():
    inks = [(50, 121, 30)] * 12 + [(121, 27, 10)] * 20 + [GREY] * 9
    page = Page(1, 210, 297)
    page.paths = [Path(k, [[(k, 0), (k, 5)]], 0.2, c, None, seq=k) for k, c in enumerate(inks)]
    pale = (165, 165, 165)  # a frame's lettering: greys stay as they are
    page.texts = [_text("A", 5, 290, 99, pale)]
    profiles = {"eagle": EAGLE, "kicad": KICAD, "easyeda": EASYEDA}
    assert ingest.unshifted(Document([page], {"Producer": "Skia/PDF"}), profiles) is None
    doc = Document([page], {"Producer": "Mac OS X 10.10.1 Quartz PDFContext"})
    assert ingest.guess_by_colour(doc, profiles) is None
    assert ingest.unshifted(doc, profiles) == "eagle"
    assert {p.stroke for p in doc.pages[0].paths} == {GREEN, RED, GREY}
    assert doc.pages[0].texts[0].color == pale


def test_grey_names_tell_eagle_from_orcad_in_a_macos_print():
    inks = [(58, 122, 28)] * 14 + [(116, 26, 22)] * 90
    page = Page(1, 210, 297)
    page.paths = [Path(k, [[(k, 0), (k, 5)]], 0.2, c, None, seq=k) for k, c in enumerate(inks)]
    page.texts = [_text("R1", 5, 290, 200 + k, GREY) for k in range(25)]
    doc = Document([page], {"Producer": "Mac OS X 10.9.2 Quartz PDFContext"})
    profiles = {name: profile.load(name) for name in pipeline.PROFILES}
    assert ingest.unshifted(doc, profiles) == "eagle"


def test_colours_of_converted_parts_are_no_sign_of_easyeda():
    brown, green = (165, 75, 75), (74, 166, 74)
    page = Page(1, 210, 297)
    inks = [green] * 12 + [brown] * 30
    page.paths = [Path(k, [[(k, 0), (k, 5)]], 0.2, c, None, seq=k) for k, c in enumerate(inks)]
    doc, profiles = Document([page], {}), {"easyeda": EASYEDA, "eagle": EAGLE}
    assert EASYEDA.is_("symbol", brown) and EASYEDA.is_("pin_number", brown)
    assert ingest.guess_by_colour(doc, profiles) is None
    assert (
        ingest.guess_by_colour(doc, profiles, converted=True) == "easyeda"
    )  # where all else fails


def test_the_line_below_an_eagle_sheet_names_its_tool():
    def page(text):
        return Document([Page(1, 210, 297, texts=[_text(text, 5, 290, 1)])], {})

    assert ingest.has_sheet_line(page("6/20/14 3:42 PM f=0.65 /home/me/radio.sch (Sheet: 1/2)"))
    assert not ingest.has_sheet_line(page("see radio.sch (Sheet: 1/2) for the rest"))
    assert not ingest.has_sheet_line(page("radio.kicad_sch"))


def test_a_macos_print_in_colours_of_no_generator_is_not_taken_for_one(tmp_path, monkeypatch):
    producer = {"Producer": "Mac OS X 10.10.1 Quartz PDFContext"}
    green, red, other = (50, 121, 30), (121, 27, 10), (0, 250, 250)

    def printed(inks):
        page = Page(1, 210, 297)
        page.paths = [Path(k, [[(k, 0), (k, 5)]], 0.2, c, None, seq=k) for k, c in enumerate(inks)]
        return Document([page], producer)

    unknown = printed([green] * 12 + [red] * 8 + [other] * 40)
    assert ingest.unshifted(unknown, {"eagle": EAGLE}) is None
    file = tmp_path / "drawing.pdf"
    file.write_bytes(b"")
    monkeypatch.setattr(pdf, "read", lambda *_, **__: printed([green] * 12 + [red] * 20))
    design = pipeline.extract(file, embedded=False)
    assert "generator_guessed" in {i.kind for i in design.issues}


@pytest.mark.parametrize("title", ["", "board.sch"])
@pytest.mark.parametrize("green,set_back", [((0, 129, 0), True), (GREEN, False)])
def test_an_eagle_sheet_known_by_its_wires_or_title_has_its_other_inks_set_back(
    tmp_path, monkeypatch, title, green, set_back
):
    page = Page(1, 210, 297)
    inks = [green] * 12 + [(130, 0, 0)] * 20 + [(100, 0, 0)] * 3
    page.paths = [Path(k, [[(k, 0), (k, 5)]], 0.2, c, None, seq=k) for k, c in enumerate(inks)]
    file = tmp_path / "drawing.pdf"
    file.write_bytes(b"")
    doc = Document([page], {"Producer": "Mac OS X 10.11.6 Quartz PDFContext", "Title": title})
    monkeypatch.setattr(pdf, "read", lambda *_, **__: doc)
    result = pipeline.run(file, embedded=False)
    assert result.design.source.generator == "eagle"
    assert ((100, 0, 0) not in {p.stroke for p in doc.pages[0].paths}) == set_back


def test_an_area_hatched_with_hairlines_is_one_filled_outline():
    hatched = [_line((10, 5 + 0.02 * k), (14, 5 + 0.02 * k), k, RED, 0.0) for k in range(50)]
    wires = [_line((0, 30 + 2.54 * k), (9, 30 + 2.54 * k), 90 + k) for k in range(20)]
    area, *rest = scenes._hatching_filled([*hatched, *wires])
    assert area.fill == RED and area.stroke is None
    assert area.bbox == pytest.approx((10, 5, 14, 5.98))
    assert len(area.subpaths[0]) == 5  # its corners alone
    assert rest == wires


def test_a_hatched_arrowhead_is_a_triangle_and_the_bar_at_its_tip_stays():
    rows = [(0.07 * k, 0.02 + 0.05 * k) for k in range(20)]
    head = [
        _line((9.98 - half, 5 + y), (9.98 + half, 5 + y), k, RED)
        for k, (y, half) in enumerate(rows)
    ]
    bar = [_line((8.7, 4.95), (9.98, 4.95), 50, RED), _line((9.98, 4.95), (11.3, 4.95), 51, RED)]
    triangle, *rest = scenes._hatching_filled([*head, *bar])
    assert len({(round(x, 2), round(y, 2)) for x, y in triangle.subpaths[0]}) == 3
    assert rest == bar


# Net names


def test_a_name_anchored_at_the_open_end_of_a_wire_across_it_names_the_net():
    """At the start of its baseline, or turned half a turn, at its far top corner."""
    below, hung = _text("MISO", 20.2, 40, 50), _text("MOSI", 60, 42, 51)
    corner = (hung.bbox[2] + 0.2, hung.bbox[1])
    wires = [((20, 10), (20, 40)), ((corner[0], 10), corner)]
    assert _labels(EAGLE, wires, [below, hung]) == ["MISO", "MOSI"]
    assert _labels(EAGLE, wires, [_text("MISO", 23, 40, 50)]) == []
    # Where another wire goes on, as beside a pad's number, the end is a corner.
    assert _labels(EAGLE, [*wires, ((20, 40), (20, 60))], [below]) == []


def test_a_word_a_grid_step_ahead_of_open_wires_is_a_name_only_among_names():
    """SDA is drawn with the other net names; DNP is a note on each of two parts."""
    wires = [((10, 10 * k), (30, 10 * k)) for k in range(1, 9)]
    ahead = [_text("SDA", 31.9, 20, 53), _text("SDA", 31.9, 60, 54)]
    assert _labels(EAGLE, wires, ahead) == []
    others = [(10, "MISO", 50), (30, "MOSI", 51), (40, "SCK", 52), (50, "SCL", 55), (70, "TX", 56)]
    others = [_text(word, 12, y - 0.3, seq) for y, word, seq in others]
    names = [t.text for t in others]
    assert _labels(EAGLE, wires, ahead + others) == sorted([*names, "SDA", "SDA"])


def test_one_note_repeated_down_a_row_of_wires_does_not_vouch_for_itself():
    wires = [((10, 10 * k), (30, 10 * k)) for k in range(1, 9)]
    notes = [_text("NC", 31.9, 10 * k, 50 + k) for k in range(1, 9)]
    assert _labels(EAGLE, wires, notes) == []
    words = [w for w in ("TEMP", "SCL", "SDA", "VIN") for _ in range(2)]
    names = [replace(note, text=word) for note, word in zip(notes, words, strict=True)]
    assert set(_labels(EAGLE, wires, names)) == {"SCL", "SDA"}  # with two other words around


def test_a_note_level_with_open_ends_joins_nothing():
    wires = [((10, 20), (30, 20)), ((10, 60), (30, 60))]
    notes = [_text("DNP", 30.3, y + 0.9, 50 + y) for y in (20, 60)]
    assert _labels(EAGLE, wires, notes) == []


def test_a_name_between_two_wires_takes_the_nearer_whichever_is_drawn_first():
    near, far = ((10, 20), (30, 20)), ((10, 21.27), (30, 21.27))
    for wires in ([near, far], [far, near]):
        index = geometry.GridIndex(boxes=(geometry.bbox_of(w) for w in wires))
        assert scenes._on_wire(_text("SDA_A", 12, 20.3, 1), wires, index) == near


def test_names_set_low_at_a_row_of_wires_each_take_the_wire_by_their_middle():
    """The baseline of each is nearer to the next wire down than to its own."""
    b = SceneBuilder()
    names = ["MOSI", "MISO", "RESET"]
    b.scene.wires += [((50, 20 + 2.54 * k), (47.4, 20 + 2.54 * k)) for k in range(4)]
    for k, name in enumerate(names):
        text = _text(name, 0, 0, k)
        box = (47 - 6, 20 + 2.54 * k, 47, 21.7 + 2.54 * k)
        text = replace(text, bbox=box, size=1.63)
        index = geometry.GridIndex(boxes=(geometry.bbox_of(w) for w in b.scene.wires))
        wire = scenes._on_wire(text, b.scene.wires, index)
        b.scene.labels.append(Label(name, "local", box, 0.0, wire=wire))
    netlister = nets.Netlister()
    netlister.add_page(b.scene, [])
    found = {}
    for k, name in enumerate(names):
        node = ("local", 1, name)
        found[name] = netlister.uf.find(node) == netlister.uf.find(("w", 1, k))
    assert found == dict.fromkeys(names, True)


def test_a_net_named_like_a_designator_is_read_where_it_is_on_two_wires():
    wires = [((10, 20), (40, 20)), ((10, 60), (40, 60))]
    twice = [_text("D9", 15, 19.8, 50), _text("D9", 15, 59.8, 51)]
    assert _labels(EAGLE, wires, twice) == ["D9", "D9"]
    assert _labels(EAGLE, wires, twice[:1]) == []


def test_a_text_in_the_designators_colour_names_no_net():
    wires = [((10, 20), (40, 20)), ((10, 60), (40, 60))]

    def texts(color):
        return [_text("2k-10k", 15, 19.8, 50, color), _text("2k-10k", 15, 59.8, 51, color)]

    assert _labels(EASYEDA, wires, texts(NAVY)) == []
    assert _labels(EASYEDA, wires, [_text("SDA", 15, 19.8, 50, BLUE)]) == ["SDA"]


def test_easyeda_nets_and_bodies_may_have_colours_of_their_own():
    """Pins, which EasyEDA draws like bodies, tell both: wires end on them, and they start
    square from a body's edge."""
    maroon, pink, violet = (102, 0, 0), (204, 0, 102), (153, 0, 255)
    box = [(20, 0), (30, 0), (30, 60), (20, 60), (20, 0)]
    paths = [Path(0, [box], 0.25, maroon, None, seq=0)]
    for k in range(10):
        y = 5 + 5 * k
        paths.append(_line((20, y), (15, y), 2 * k + 1, (135, 0, 0), 0.25))
        paths.append(_line((15, y), (5, y), 2 * k + 2, pink if k < 5 else violet, 0.25))
    built = scenes.build(Page(1, 297, 210, paths=paths, texts=[]), EASYEDA)
    assert len(built.wires) == 10
    assert maroon in {s.color for s in built.shapes}


def test_parts_all_in_a_colour_of_their_own_are_parts():
    """Capacitors in a shade their library gave them: their leads go on from wires' open
    ends. Lines that cross a wire, or meet two joined ones, are a designer's notes, and
    a stem on one side only is a flag's, as those of Altium's directives."""
    ink, shade = min(EASYEDA.colors["wire"]), (133, 40, 0)
    wires, joined, parts, notes, flags = [], [], [], [], []
    for x in range(20, 80, 20):
        wires += [_line((x, 5), (x, 10), 0, ink), _line((x, 18), (x, 23), 0, ink)]
        joined += [_line((x, 23), (x + 9, 23), 0, ink), _line((x, 5), (x + 9, 5), 0, ink)]
        parts += [_line((x, 10), (x, 13), 0, shade), _line((x, 15), (x, 18), 0, shade)]
        parts += [_line((x - 2, y), (x + 2, y), 0, shade) for y in (13, 15)]
        notes += [_line((x, 23), (x, 30), 0, shade), _line((x, 5), (x, 1), 0, shade)]
        notes.append(_line((x - 5, 7), (x + 5, 7), 0, shade))
        flags += [_line((x, 5), (x, 4), 0, shade), _line((x, 23), (x + 1, 24), 0, shade)]

    def shapes(*groups):
        paths = [replace(p, seq=k) for k, p in enumerate(sum(groups, []))]
        return scenes.build(Page(1, 297, 210, paths=paths, texts=[]), EASYEDA).shapes

    assert [s.color for s in shapes(wires, parts)] == [shade] * 12
    assert shapes(wires, joined, notes) == []
    assert shapes(wires, flags) == []

    upper = [_line((x, 20), (x, 80), 0, ink) for x in (20, 90, 160)]
    lower = [_line((x, 100), (x, 160), 0, ink) for x in (20, 90, 160)]

    def stems(*ends):
        return [_line((x, y), (x, inner), 0, shade) for x in (20, 90, 160) for y, inner in ends]

    assert shapes(upper, lower, stems((80, 81), (100, 99)))  # the leads of parts between them
    assert shapes(upper, lower, stems((20, 19), (160, 161))) == []  # flags at the far ends
    assert shapes(upper, stems((20, 19), (80, 81))) == []  # and at both ends of a wire
    assert shapes(upper, lower, stems((80, 100))) == []  # a net's own colour between two wires


def test_designators_in_the_pin_texts_colour_are_known_by_their_number():
    """Texas Instruments' Altium sheets have both in black. The pads of a ball grid, A4 and
    C2, stand on their pins' lines."""
    black, navy, altium = (0, 0, 0), (0, 0, 128), profile.load("altium")

    def fields_of(r1, others, pins=()):
        words = [("R1", r1), ("C2", others), ("C3", others), ("GPIO4", black)]
        texts = [_text(w, 20 * k, 20, 5 * k, c) for k, (w, c) in enumerate(words)]
        paths = [_line((x, 20.2), (x + 5, 20.2), 5 * k + 1, black) for k, x in enumerate(pins)]
        page = Page(1, 297, 210, paths=paths, texts=texts)
        return [t.text for t in scenes.build(page, altium).fields]

    assert fields_of(navy, black) == ["R1", "C2", "C3"]
    assert fields_of(black, navy) == ["C2", "C3"]
    assert fields_of(navy, black, pins=(20, 40)) == ["R1"]


def test_a_value_repeated_over_wires_is_no_net_name():
    """Eagle draws values in a layer of their own: NA on two parts, among other values."""
    values = ["10k", "4.7k", "1uF", "2.2uF", "100n", "22p", "NA"]
    values += ["33k", "1M", "10uF", "47k", "15p", "6.8k"]
    wires = [((10, 20), (14, 20)), ((10, 60), (14, 60))]
    scene = scenes.Scene(page=1, wires=wires)
    scene.fields = [_text(v, 200, 10 * k, k) for k, v in enumerate(values)]
    for k, text in enumerate(scene.fields[6:7] * 2):
        y = wires[k][0][1]
        scene.fields.append(replace(text, bbox=(11.4, y - 1.3, 14.3, y + 0.5)))
    del scene.fields[6]
    scenes.recover_labels(scene, [], replace(EAGLE, names_by_layer=False))
    assert scene.labels == []
    scene.labels = [Label("NA", "local", (80, 80, 84, 82), 0.0)]
    scenes.recover_labels(scene, [], EAGLE)
    assert len(scene.labels) == 1  # nor where a net has the name
    scenes.recover_labels(scene, [], replace(EAGLE, names_by_layer=False))
    assert [label.text for label in scene.labels] == ["NA"] * 3


def test_a_word_like_a_designator_drawn_among_net_names_is_one():
    """Eagle draws all its net names in turn: D4, on one wire only, is one of them."""
    words = ["MOSI", "MISO", "D4", "SCK", "RXD", "TXD", "SCL", "SDA"]
    wires = [((10, 10 * k), (30, 10 * k)) for k in range(1, 9)]
    texts = [_text(w, 11, 10 * k + 9.7, 20 + k) for k, w in enumerate(words)]
    assert _labels(EAGLE, wires, texts) == sorted(words)
    names = [_text(f"R{k}", 100, 10 * k, 10 + k) for k in range(1, 6)]
    among_names = [*names[:3], _text("D4", 11, 29.7, 14), *names[3:]]
    assert "D4" not in _labels(EAGLE, wires, among_names)


def test_a_bodys_own_colour_is_no_wire_colour():
    """The leads of resistors end on their zigzags as they do on wires."""
    ink, violet, paths = (135, 0, 0), (102, 0, 102), []
    for x in range(20, 80, 10):
        zigzag = [(x, 22), (x + 1, 22.5), (x - 1, 23.5), (x + 1, 24.5), (x - 1, 25.5), (x, 26)]
        paths += [_line((x, 20), (x, 22), 0, ink), _line((x, 26), (x, 28), 0, ink)]
        paths.append(Path(0, [zigzag], 0.25, violet, None))
    paths = [replace(p, seq=k) for k, p in enumerate(paths)]
    built = scenes.build(Page(1, 297, 210, paths=paths, texts=[]), EASYEDA)
    assert built.wires == []


def test_straight_lines_of_parts_in_a_colour_of_their_own_are_no_wires():
    """A transistor's channel ends on its black pins, which go on to navy wires. Where the
    pins end there, as on a wire, the colour is the designer's own for wires."""
    ink, navy, blue, paths = (0, 0, 0), min(ALTIUM.colors["wire"]), (31, 73, 125), []
    for x in range(20, 80, 10):
        paths += [_line((x, 22), (x + 4, 22), 0, blue), _line((x, 22), (x, 17), 0, ink)]
    leads = [_line((x, 17), (x, 10), 0, navy) for x in range(20, 80, 10)]

    def built(paths):
        paths = [replace(p, seq=k) for k, p in enumerate(paths)]
        return scenes.build(Page(1, 297, 210, paths=paths, texts=[]), ALTIUM).wires

    assert len(built(paths)) == 6
    # Nor do bodies in navy, met partway along, make the wires' own colour theirs.
    plates = [_line((x - 2, 17), (x + 2, 17), 0, navy) for x in range(20, 80, 10)]
    assert {((x, 22), (x + 4, 22)) for x in range(20, 80, 10)} <= set(built([*paths, *plates]))
    assert sorted(built([*paths, *leads])) == [((x, 17), (x, 10)) for x in range(20, 80, 10)]


def test_a_thick_line_that_ends_on_a_pin_is_a_supplys():
    ink, body = min(EASYEDA.colors["wire"]), (135, 0, 0)
    wires = [_line((20, 10 + 5 * k), (40, 10 + 5 * k), k, ink, 0.25) for k in range(6)]
    pin = _line((60, 10), (60, 15), 7, body)
    rail = Path(8, [[(60, 15), (60, 20), (80, 20)]], 0.51, ink, None, seq=8)
    built = scenes.build(Page(1, 297, 210, paths=[*wires, pin, rail], texts=[]), EASYEDA)
    assert len(built.wires) == 8 and built.buses == []


def test_a_line_twice_as_thick_is_a_bus_in_easyeda():
    ink = min(EASYEDA.colors["wire"])
    wires = [_line((20, 10 + 5 * k), (40, 10 + 5 * k), k, ink, 0.25) for k in range(6)]
    bus = _line((20, 10), (20, 35), 9, ink, 0.51)
    built = scenes.build(Page(1, 297, 210, paths=[*wires, bus], texts=[]), EASYEDA)
    assert len(built.wires) == 6


@pytest.mark.parametrize("end", [20, 17])
def test_eagle_label_hanging_from_an_open_end_above_another_wire(end):
    """Eagle turns the text upright. Its top stays on the wire, even in a tight row."""
    wires = [((10, 10), (end, 10)), ((10, 12.54), (end, 12.54)), ((10, 30), (30, 30))]
    paths = [_line(a, b, k) for k, (a, b) in enumerate(wires)]
    texts = [_text("CLOCK", 12, 11.9, 3, size=2), _text("CLOCK", 12, 29.8, 4)]
    built = scenes.build(Page(1, 100, 100, paths=paths, texts=texts), EAGLE)
    assert [label.wire for label in built.labels] == [wires[0], wires[2]]


def test_eagle_keeps_a_label_on_its_baseline_between_two_wires():
    paths = [_line((10, y), (20, y), k) for k, y in enumerate((10, 12, 30))]
    texts = [_text("CLOCK", 12, 11.9, 3, size=2), _text("CLOCK", 12, 29.8, 4)]
    built = scenes.build(Page(1, 100, 100, paths=paths, texts=texts), EAGLE)
    assert [label.wire for label in built.labels] == built.wires[1:]


def test_eagle_hanging_label_needs_one_open_end_and_a_known_name():
    paths = [_line((10, 30), (30, 30), 0)]
    texts = [_text("CLOCK", 12, 11.9, 3, size=2), _text("CLOCK", 12, 29.8, 4)]
    left, right = _line((10, 10), (14, 10), 1), _line((18, 10), (25, 10), 2)
    assert _labels(EAGLE, [((10, 10), (14, 10))], texts[:1]) == []
    for extra in (right, _line((14, 10), (14, 5), 2, RED)):
        page = Page(1, 100, 100, paths=[*paths, left, extra], texts=texts)
        assert [label.seq for label in scenes.build(page, EAGLE).labels] == [4]


def test_a_label_found_on_a_wire_names_it_unless_it_floats_too_far_above():
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "10k")
    wire = ((10, 7.46), (30, 7.46))
    b.scene.wires.append(wire)
    low = (32, 6.2, 36, 8.0)  # its underscore reaches past the wire's line
    b.scene.labels.append(Label("A_B", "local", low, 0.0, wire=wire))
    assert "A_B" in netlist(b.scene)[1]
    b.scene.labels[0].bbox = (12, 3.9, 16, 5.7)
    assert "A_B" not in netlist(b.scene)[1]


def test_a_name_under_a_bar_is_another_net():
    """KiCad draws the bar right after the word, in its colour: an inverter's two sides."""
    ink = (15, 15, 15)
    wires = [((10, 20), (30, 20)), ((40, 20), (60, 20)), ((10, 40), (30, 40))]
    texts = [
        _text("CLK", x, y - 0.2, seq, ink, size=1.27)
        for x, y, seq in ((12, 20, 10), (42, 20, 12), (12, 40, 15))
    ]
    width = texts[0].bbox[2] - texts[0].bbox[0]
    bars = [
        _line((x + 0.1, y - 2.1), (x + width - 0.1, y - 2.1), seq, ink)
        for x, y, seq in ((42, 20, 13), (80, 40, 16))
    ]  # the last is over no word
    paths = [_line(*w, k, min(KICAD.colors["wire"])) for k, w in enumerate(wires)] + bars
    built = scenes.build(Page(1, 297, 210, paths=paths, texts=texts), KICAD)
    assert sorted(label.text for label in built.labels) == ["CLK", "CLK", "~{CLK}"]
    printed = [replace(p, stroke=(17, 16, 14)) if p in bars else p for p in paths]
    for rules, names in ((KICAD, 1), (replace(KICAD, bars_follow_labels=False), 0)):
        built = scenes.build(Page(1, 297, 210, paths=printed, texts=texts), rules)
        assert [label.text for label in built.labels].count("~{CLK}") == names
    assert buses.parse("~{CLK}") is None
    assert buses.parse("MEM{~{CS} D0}").members == ("~{CS}", "D0")


def test_a_bar_over_a_whole_bus_is_over_each_net_of_it():
    chips = buses.parse("~{CS[0..2]}")
    assert buses.member_nets(chips, set()) == {"0": "~{CS0}", "1": "~{CS1}", "2": "~{CS2}"}
    assert buses.member_nets(buses.parse("~{CS}[0..1]"), set()) == {"0": "~{CS}0", "1": "~{CS}1"}
    assert buses.parse("D[0..1]}") is None
    ink = min(KICAD.colors["bus"])
    word = _text("CS[0..2]", 12, 19.8, 10, ink, size=1.27)
    bar = _line((12.1, 17.9), (word.bbox[2] - 0.1, 17.9), 11, ink)
    bus = _line((10, 20), (30, 20), 1, ink, 0.5)
    built = scenes.build(Page(1, 297, 210, paths=[bus, bar], texts=[word]), KICAD)
    assert [label.text for label in built.labels] == ["~{CS[0..2]}"]
    paths = {11: bar}
    assert scenes._barred(replace(word, text="~{CS[0..2]}"), paths).text == "~{CS[0..2]}"


def test_a_bare_label_at_a_port_joins_it():
    b = SceneBuilder()
    b.scene.path = "/"
    b.scene.labels += [
        Label("SDA", "local", (10, 18.5, 14, 19.8), 0.0),
        Label("I2C_SDA", "hier", (16, 19, 22, 20.5), 0.0, [(14, 20)]),
    ]
    netlister = nets.Netlister()
    netlister.add_page(b.scene, [])
    assert netlister.uf.find(("l", 1, 0)) == netlister.uf.find(("l", 1, 1))


def test_a_bare_label_at_a_sheet_pin_joins_it():
    label = Label("RX", "local", (10.3, 8, 13, 9.8), 0.0)
    pins = [(SheetPin("RX", (10, 10)).at, "pin"), ((40, 10), "other")]
    assert nets._ends_at(label, pins) == "pin"


# Parts


def test_a_ground_sign_straight_on_a_capacitors_pin_leaves_it_whole():
    """Eagle's capacitor in lines and filled plates, its lower pin on the sign's stem."""
    b = SceneBuilder()
    for x, sign in ((20, True), (60, False)):
        b.shape((x, 17), (x, 18.8), width=0.13, color=RED)
        b.shape((x, 18.8), (x, 19.2), width=0.13, color=RED)
        for y in (19.17, 19.91):
            plate = [(x - 1.5, y), (x + 1.5, y), (x + 1.5, y + 0.38), (x - 1.5, y + 0.38)]
            b.shape(*plate, plate[0], width=0.0, color=RED)
            b.scene.shapes[-1].filled = True
        b.shape((x, 20.27), (x, 20.65), width=0.13, color=RED)
        b.shape((x, 20.65), (x, 22.47), width=0.13, color=RED)
        if sign:
            b.shape((x - 1.4, 24.29), (x + 1.4, 24.29), width=0.19, color=RED)
            b.shape((x, 22.47), (x, 24.29), width=0.13, color=RED)
        else:
            b.scene.wires.append(((x, 22.47), (x, 30)))
        b.scene.wires.append(((x, 10), (x, 17)))
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    pins = symbols._find_pins(b.scene, index, EAGLE)
    tips = {pin.at for pin in pins.values()}
    assert {(20, 17), (20, 22.47), (60, 17), (60, 22.47)} <= tips
    # The capacitor's lower pin leaves its plates, and the sign's stem its bar.
    assert sorted(p.line[0][1] for p in pins.values() if p.at == (20, 22.47)) == [20.65, 24.29]


def test_round_contacts_drawn_within_a_box_are_one_connector():
    ring = [(0.7, 0), (1.4, 0.7), (0.7, 1.4), (0, 0.7), (0.7, 0)]
    b = SceneBuilder()
    corners = [(10, 10), (22, 10), (22, 16), (10, 16), (10, 10)]
    for a, c in zip(corners, corners[1:], strict=False):
        b.shape(a, c, width=0.42, color=RED)
    for x in (12, 15, 18):
        b.shape(*((x + u, 11 + v) for u, v in ring), width=0.17, color=RED)
        b.shape((x + 0.7, 12.4), (x + 0.7, 13.0), width=0.17, color=RED)
        b.scene.wires.append(((x + 0.7, 13.0), (x + 0.7, 25)))
    b.scene.fields.append(_text("J1", 10, 9, b.seq + 1))
    (part,) = [s for s in symbols.find(b.scene, EAGLE) if s.pins]
    assert part.ref == "J1" and len(part.pins) == 3
    # With names of their own they are parts in a frame, such as mounting holes.
    b.scene.fields = [
        _text(f"H{k}", x, 10.9, b.seq + k, size=0.8) for k, x in enumerate((12, 15, 18))
    ]
    named = [s for s in symbols.find(b.scene, EAGLE) if s.pins]
    assert sorted((s.ref, len(s.pins)) for s in named) == [("H0", 1), ("H1", 1), ("H2", 1)]


def test_a_sign_hangs_on_a_pins_tip_and_a_serif_does_not():
    """A ground sign's stem ends between the halves of its bar; the serif at the end of a
    Schottky diode's bar has one hook."""
    b = SceneBuilder()
    for line in (
        [(10, 10), (14, 10)],  # a pin's line, and a serif with its hook at the tip
        [(14, 10), (14, 9)],
        [(14, 9), (13, 9)],
        [(10, 20), (14, 20)],  # a pin, and a ground sign hung from the tip
        [(14, 21.3), (14, 20)],
        [(12.7, 21.3), (14, 21.3)],
        [(14, 21.3), (15.3, 21.3)],
    ):
        b.shape(*line, width=0.17, color=RED)
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    pins = {k: symbols.Pin(k, tuple(b.scene.shapes[k].points)) for k in (0, 3)}
    assert set(symbols._set_on_tips(pins, b.scene, index, EAGLE)) == {4}


def test_a_supply_arrow_takes_the_voltage_written_along_its_stem():
    b = SceneBuilder()
    b.shape((20, 20), (21.2, 21.6), width=0.19, color=RED)
    b.shape((18.8, 21.6), (20, 20), width=0.19, color=RED)
    b.shape((20, 20), (20, 22.5), width=0.13, color=RED)
    b.scene.wires.append(((20, 22.5), (20, 40)))
    b.scene.fields.append(_text("+3V3", 18, 25, b.seq + 1, angle=90.0))
    assert [s.power for s in symbols.find(b.scene, EAGLE)] == ["+3V3"]


@pytest.mark.parametrize("rail", ["V+", "V-", "+5V"])
def test_a_supply_along_the_stem_takes_precedence_over_a_caption(rail):
    b = SceneBuilder()
    b.shape((20, 20), (21, 21.5), width=0.19, color=RED)
    b.shape((19, 21.5), (20, 20), width=0.19, color=RED)
    b.shape((19, 21.5), (21, 21.5), width=0.19, color=RED)
    b.shape((20, 20), (20, 22.5), width=0.13, color=RED)
    b.scene.wires.append(((20, 22.5), (20, 40)))
    b.scene.fields.append(_text("Input Stage", 12, 18, b.seq + 1))
    b.scene.fields.append(_text(rail, 17.5, 22.5, b.seq + 2, angle=90.0))
    assert [s.power for s in symbols.find(b.scene, EAGLE)] == [rail]


def test_a_supply_sign_takes_the_name_beside_it_that_a_sign_drawn_the_same_has():
    b = SceneBuilder()
    for x, word, box in ((20, "3.3V", (17, 15, 23, 16.8)), (60, "3.3V", (62.2, 17, 64, 23))):
        ring = [
            (x + 1.3 * c, 18.7 + 1.3 * s) for c, s in ((0, 1), (1, 0), (0, -1), (-1, 0), (0, 1))
        ]
        b.shape(*ring, width=0.25, color=RED)
        b.shape((x, 20), (x, 22.5), width=0.13, color=RED)
        b.scene.wires.append(((x, 22.5), (x, 40)))
        b.scene.fields.append(
            Text(b.seq, word, box, 1.8, 0.0 if x == 20 else 90.0, GREY, b.seq + 1)
        )
    signs = symbols.find(b.scene, EAGLE)
    assert [s.power for s in signs] == ["3.3V", "3.3V"]
    b.shape((90, 20), (90, 22.5), width=0.13, color=RED)  # a stem alone is another drawing
    b.scene.wires.append(((90, 22.5), (90, 40)))
    b.scene.fields.append(Text(b.seq, "3.3V", (91, 17, 92.8, 23), 1.8, 90.0, GREY, b.seq + 1))
    assert [s.power for s in symbols.find(b.scene, EAGLE)].count("3.3V") == 2


def test_two_bars_across_a_stem_are_eagles_analog_ground():
    b = SceneBuilder()
    b.shape((18.13, 22.51), (21.87, 22.51), width=0.3, color=RED)
    b.shape((18.92, 23), (21.08, 23), width=0.3, color=RED)
    b.shape((20, 20), (20, 22.51), width=0.2, color=RED)
    b.scene.wires.append(((20, 20), (20, 5)))
    (sign,) = symbols.find(b.scene, EAGLE)
    assert (sign.power, sign.power_hidden) == ("AGND", True)


def test_a_number_over_the_part_of_a_pin_that_a_wire_covers():
    """The wire of a connector's pin may be drawn over all of the pin but its last bit."""
    b = SceneBuilder()
    b.shape((20, 20), (28, 20), (28, 31), (20, 31), (20, 20), width=0.4, color=RED)
    for k in range(3):
        y = 23 + 2.54 * k
        b.shape((24.4, y), (23.8, y), width=0.13, color=RED)
        ring = [(25.4 + c, y + s) for c, s in ((-1, 0), (0, 1), (1, 0), (0, -1), (-1, 0))]
        b.shape(*ring, width=0.25, color=RED)
        if k < 2:
            b.scene.wires.append(((23.8, y), (10, y)))
        number = _text(str(k + 1), 22.6, y - 0.4, b.seq + 1, size=1.4)
        b.scene.fields.append(number)
        b.scene.pin_numbers.append(number)
    name = _text("JP1", 20, 19, 60)
    b.scene.fields.append(name)
    (part,) = symbols.find(b.scene, EAGLE)
    # No wire says the last pin is longer than it looks.
    assert [p.number for p in sorted(part.pins, key=lambda p: p.at[1])] == ["1", "2", None]


def _supply(b, x, y, down):
    """An Altium supply bar on a stem, or a ground sign, hung from (x, y); its stem last."""
    bars = [(1.4, 3.5)] if not down else [(1.8, 1.8), (1.2, 2.3), (0.7, 2.8), (0.2, 3.4)]
    for half, off in bars:
        b.shape((x - half, y + off), (x + half, y + off), width=0.17, color=RED)
    b.shape((x, y), (x, y + bars[0][1]), width=0.17, color=RED)


def test_the_word_drawn_beside_a_parts_pin_texts_is_its_name():
    """Eagle draws a part's pin texts and its name in turn, whatever the name's form."""
    b = SceneBuilder()
    b.shape((20, 20), (40, 20), (40, 50), (20, 50), (20, 20), color=RED)
    pins = []
    for k in range(4):
        y = 25 + 6 * k
        b.shape((20, y), (15, y), color=RED)
        pins += [
            _text(f"PB{k}", 21, y + 0.9, 30 + 2 * k),
            _text(str(k + 1), 17, y - 0.3, 31 + 2 * k),
        ]
    name, note = _text("ATMEGA32U4", 20, 18, 38), _text("A4", 49, 30, 60)
    b.scene.fields += [_text("C1", 80, 20, 29), *pins, name, _text("C2", 80, 30, 39), note]
    found = symbols.find(b.scene, EAGLE)
    chip = [s for s in found if len(s.pins) == 4]
    assert len(chip) == 1
    assert fields._names_beside_pin_texts(chip, b.scene, EAGLE) == {id(name)}
    assert chip[0].ref == "ATMEGA32U4"
    beside_a_pin = replace(name, text="GND1", bbox=(10, 24, 18, 25.8))
    b.scene.fields[b.scene.fields.index(name)] = beside_a_pin
    assert fields._names_beside_pin_texts(chip, b.scene, EAGLE) == set()


def test_two_parts_set_end_to_end_are_two():
    """Zigzag resistors in series, the lead of one drawn right to the lead of the next."""
    b = SceneBuilder()
    for k in range(2):
        y = 10 + 13 * k
        zigzag = [(20, y + 2.5), (21, y + 4), (19, y + 6), (21, y + 8), (19, y + 9), (20, y + 10.5)]
        for start, end in zip(zigzag, zigzag[1:], strict=False):
            b.shape(start, end, color=RED)
        b.shape((20, y + 2.5), (20, y), color=RED)
        b.shape((20, y + 10.5), (20, y + 13), color=RED)
        b.seq += 1
        b.scene.fields.append(_text(f"R{k + 1}", 24, y + 7, b.seq))
    b.scene.wires += [((20, 10), (5, 10)), ((20, 36), (5, 36))]
    parts = symbols.find(b.scene, EAGLE)
    assert sorted((s.ref, len(s.pins)) for s in parts) == [("R1", 2), ("R2", 2)]


@pytest.mark.parametrize(("count", "pins"), [(4, 4), (2, 0)])
def test_pins_drawn_within_their_parts_box_connect_at_its_edge(count, pins):
    """Two such lines alone are drawing, as the arrows in a plug's outline are."""
    b = SceneBuilder()
    b.shape((20, 20), (40, 20), (40, 40), (20, 40), (20, 20))
    for k in range(count):
        b.shape((37.5, 24 + 2.54 * k), (40, 24 + 2.54 * k))
        b.scene.wires.append(((40, 24 + 2.54 * k), (50, 24 + 2.54 * k)))
    b.field("U1", 22, 16)
    found = [p.at[0] for s in symbols.find(b.scene, KICAD) for p in s.pins]
    assert found == [40] * pins


def test_a_box_side_in_two_halves_is_no_pair_of_leads():
    b = SceneBuilder()
    for a, c in pairwise([(20, 20), (25, 20), (30, 20), (30, 40), (20, 40), (20, 20)]):
        b.shape(a, c, color=RED)
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    assert symbols._tip_to_tip({}, b.scene, index, EAGLE) == {}


def test_designators_set_far_off_do_not_shift_a_page_by_one():
    """All but the first are nearer the part above than their own, drawn right after them."""
    b = SceneBuilder()
    parts = []
    for k in range(6):
        y = 20 + 12 * k
        b.seq += 1
        b.scene.fields.append(_text(f"R{k + 1}", 24, y + 3 if k == 0 else y - 4.5, b.seq, NAVY))
        b.shape((19, y), (21, y), (21, y + 5), (19, y + 5), (19, y))
        shape = b.scene.shapes[-1]
        parts.append(symbols.Symbol([shape.id], shape.bbox, [symbols.Pin(0, ((20, y), (20, 0)))]))
    named = fields._designators_by_order(parts, b.scene, EASYEDA)
    assert [named[id(s)].text for s in parts] == [f"R{k}" for k in range(1, 7)]


def test_contacts_inside_one_connector_do_not_join_the_next_box():
    """The last contact is drawn just before the neighbouring connector's outline."""
    b = SceneBuilder()
    pieces = []
    for x in (0, 9):
        b.shape((x, 0), (x + 7, 0), (x + 7, 8), (x, 8), (x, 0))
        box = b.scene.shapes[-1]
        pieces.append(symbols.Symbol([box.id], box.bbox))
        for y in (2, 6):
            b.shape((x + 4, y), (x + 5, y - 1), (x + 6, y), (x + 5, y + 1), (x + 4, y))
            line = ((x + 4, y), (x + 3, y))
            b.shape(*line)
            i = b.scene.shapes[-1].id
            bounds = geometry.union_bbox(b.scene.shapes[i - 1].bbox, b.scene.shapes[i].bbox)
            pieces.append(symbols.Symbol([i - 1, i], bounds, [symbols.Pin(i, line)]))

    found = symbols._join_drawn_together(pieces, b.scene, EAGLE)
    assert [[p.at for p in s.pins] for s in found] == [[(3, 2), (3, 6)], [(12, 2), (12, 6)]]


def test_the_hook_on_a_diodes_bar_belongs_to_it():
    """Drawn layer by layer: the triangle and the bar in turn, then the bar's slanted end."""
    b = SceneBuilder()
    b.shape((20, 20), (24, 22), color=RED)
    b.shape((24.1, 20), (24.1, 22), color=RED)
    b.shape((24, 22), (20, 24), color=RED)
    b.shape((24.1, 22), (24.1, 24), color=RED)
    b.shape((20, 24), (20, 20), color=RED)
    b.shape((24.1, 20), (24.6, 19.5), color=RED)
    b.shape((50, 20), (50.5, 19.5), color=RED)  # touches nothing
    shapes = b.scene.shapes

    def piece(*ids):
        box = geometry.bbox_of([p for i in ids for p in shapes[i].points])
        return symbols.Symbol(list(ids), box)

    joined = symbols._join_drawn_together(
        [piece(0, 2, 4), piece(1, 3), piece(5), piece(6)], b.scene, EAGLE
    )
    assert sorted(sorted(s.shapes) for s in joined) == [[0, 1, 2, 3, 4, 5], [6]]


def test_the_spine_of_a_switch_is_no_row_of_leads():
    """Lines of one length end to end, each with a branch at its middle."""
    b = SceneBuilder()
    for k in range(4):
        b.shape((20, 10 + 2.5 * k), (20, 12.5 + 2.5 * k), color=RED)
        b.shape((20, 11.25 + 2.5 * k), (17, 11.25 + 2.5 * k), color=RED)
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    assert symbols._tip_to_tip({}, b.scene, index, EAGLE) == {}


def test_the_reading_kept_keeps_its_own_unnamed_parts(monkeypatch):
    """A page out of drawing order is read twice; the second list replaced the first's."""
    lists = iter([[[(1, 1)]], [[(2, 2)], [(3, 3)]]])

    def find(scene, rules, _labelled=None):
        scene.nameless = next(lists)
        return []

    monkeypatch.setattr(symbols, "find", find)
    monkeypatch.setattr(pipeline, "_seq_coherent", lambda *_: False)
    result = pipeline.PageResult(Page(1, 297, 210))
    pipeline._read(result, KICAD, 1)
    assert result.scene.nameless == [[(1, 1)]]


def test_a_sign_with_no_name_found_puts_its_net_in_doubt():
    b = SceneBuilder()
    b.resistor(20, 20, "R1", "10k")
    b.resistor(40, 20, "R2", "10k")
    b.scene.wires += [((20, 17.46), (30, 17.46)), ((30, 17.46), (40, 17.46))]
    b.shape((30, 17.46), (30, 12), color=RED)
    b.shape((29, 10), (31, 10), (31, 12), (29, 12), (29, 10), color=RED)
    netlister = nets.Netlister()
    netlister.add_page(b.scene, symbols.find(b.scene, KICAD))
    (doubt,) = [i for i in netlister.result().issues if i.kind == "unnamed_part"]
    assert doubt.pins == [("R1", "1"), ("R2", "1")]


def test_a_supplys_name_may_start_a_little_before_its_sign():
    b = SceneBuilder()
    ring = [(101.9, 54.5), (103.3, 53.1), (104.7, 54.5), (103.3, 55.9), (101.9, 54.5)]
    b.shape(*ring, color=RED)
    b.shape((103.3, 58.3), (103.3, 55.8), color=RED)
    b.scene.wires.append(((103.3, 58.3), (103.3, 70)))
    b.scene.fields.append(_text("VDD_P3V3", 101.2, 52.9, 90, size=1.8))
    assert [s.power for s in symbols.find(b.scene, EAGLE)] == ["VDD_P3V3"]


@pytest.mark.parametrize("name_first", [True, False])
def test_stacked_parts_take_the_names_drawn_with_them(name_first):
    """Resistors 2.5 mm apart, each name nearer to the one above: the drawing order, value,
    name and part or part, value and name, tells whose it is."""
    b = SceneBuilder()

    def write(k, y):
        for word, up in (("0R", 2.5), (f"R{k}", 4.8)):
            b.seq += 1
            b.scene.fields.append(_text(word, 13.7, y - up + 0.8, b.seq, NAVY, size=1.6))

    for k in range(1, 6):
        y = 20 + 2.5 * k
        if name_first:
            write(k, y)
        b.shape((17.7, y), (20.2, y), color=(135, 0, 0))
        b.shape((12.6, y), (10.1, y), color=(135, 0, 0))
        box = [(12.6, y - 1), (17.7, y - 1), (17.7, y + 1), (12.6, y + 1), (12.6, y - 1)]
        b.shape(*box, color=(135, 0, 0))
        if not name_first:
            write(k, y)
        b.scene.wires += [((10.1, y), (2, y)), ((20.2, y), (40, y))]
    parts = [s for s in symbols.find(b.scene, EASYEDA) if s.pins]
    assert [s.ref for s in sorted(parts, key=lambda s: s.bbox[1])] == ["R1", "R2", "R3", "R4", "R5"]


def test_two_signs_side_by_side_stay_two():
    """On a small sheet a ground sign and a supply bar stand half a millimetre apart."""
    b = SceneBuilder()
    _supply(b, 94.3, 124.7, down=False)
    _supply(b, 90.7, 122.9, down=True)
    b.scene.wires += [((94.3, 124.7), (110, 124.7)), ((90.7, 122.9), (110, 122.9))]
    b.scene.labels.append(Label("+3V3", "local", (92.6, 128.6, 96, 129.7), 0.0))
    signs = [s for s in symbols.find(b.scene, ALTIUM) if s.power]
    assert sorted((s.power, round(s.bbox[0], 1)) for s in signs) == [("+3V3", 92.9), ("GND", 88.9)]


def test_a_supply_may_be_named_by_a_bare_voltage():
    b = SceneBuilder()
    b.shape((19, 20), (21, 20), width=0.17, color=RED)
    b.shape((20, 22), (20, 20), width=0.17, color=RED)
    b.scene.wires.append(((20, 22), (20, 40)))
    b.scene.labels.append(Label("+5", "local", (19.2, 18.3, 20.8, 19.4), 0.0))
    assert [s.power for s in symbols.find(b.scene, ALTIUM)] == ["+5"]


def test_a_part_a_variant_leaves_out_is_read():
    """Altium draws it dimmed, body, pins and texts in one grey."""
    grey = (191, 190, 188)
    box = [(10, 10), (16, 10), (16, 14), (10, 14), (10, 10)]
    paths = [
        Path(0, [box], 0.25, grey, None, seq=0),
        _line((10, 12), (7.46, 12), 1, grey, 0.25),
        _line((16, 12), (18.54, 12), 2, grey, 0.25),
        _line((0, 12), (7.46, 12), 4, NAVY, 0.25),
        _line((18.54, 12), (30, 12), 5, NAVY, 0.25),
    ]
    page = Page(1, 297, 210, paths=paths, texts=[_text("R1", 10, 9, 3, grey, size=1.3)])
    (part,) = [s for s in symbols.find(scenes.build(page, ALTIUM), ALTIUM) if s.pins]
    assert part.ref == "R1" and len(part.pins) == 2


def test_a_dot_in_a_name_marks_a_unit_only_where_units_are_written_so():
    def one():
        return symbols.Symbol([0], (0, 0, 3, 1), [], ref="T2", unit=".1")

    alone, unit = one(), one()
    fields.whole_names([[alone]])
    fields.whole_names([[unit]], EASYEDA.dotted_units)
    assert (alone.ref, unit.ref) == ("T2.1", "T2")


def test_a_pin_with_a_port_flag_on_its_tip_starts_from_its_part():
    b = SceneBuilder()
    zigzag = [(20, 21.2), (20.7, 21.6), (19.4, 22.3), (20.7, 22.9), (19.4, 23.4), (20, 25.1)]
    for a, c in zip(zigzag, zigzag[1:], strict=False):
        b.shape(a, c, width=0.13, color=(161, 0, 0))
    b.shape((20, 20.6), (20, 21.2), width=0.13, color=(135, 0, 0))
    b.shape((20, 25.7), (20, 25.1), width=0.13, color=(135, 0, 0))
    flag = [(20, 20.6), (19.4, 20), (19.4, 18.1), (20.7, 18.1), (20.7, 20), (20, 20.6)]
    b.shape(*flag, width=0.13, color=BLUE)
    b.scene.wires.append(((20, 25.7), (20, 40)))
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    pins = symbols._find_pins(b.scene, index, EASYEDA)
    assert sorted(p.at for p in pins.values()) == [(20, 20.6), (20, 25.7)]


def test_gates_with_names_of_their_own_belong_to_one_part():
    shown = ["IC1PORTA", "IC1PORTB_L", "U5A", "U5PWR", "U7PWR", "D1_P", "D1_N"]
    renamed = number_gates(shown)
    assert renamed == {"IC1PORTA": "IC1G1", "IC1PORTB_L": "IC1G2", "U5PWR": "U5G2"}
    for values in (["L78L05", "L78M05"], ["Q2N3904", "Q2N2222"], ["C0402KRX5R", "C0402KRX7R"]):
        assert number_gates(values) == {}


def test_values_drawn_together_are_no_gates():
    words = ["10k", "100n", "1u", "4k7", "22p", "3k3", "L293DNE", "L293DD"]
    words += ["1M", "2u2", "47k", "10n", "5k6", "0.1u"]
    texts = [_text(word, 10 + 20 * k, 20, k) for k, word in enumerate(words)]
    scene = scenes.Scene(page=1, fields=texts)
    fields._number_gates([], scene, EAGLE)
    assert [t.text for t in scene.fields] == words


def test_net_labels_and_pin_names_like_gates_keep_their_words():
    wires = [((10, 20), (30, 20)), ((10, 60), (30, 60))]
    drives = [_text("M1DIR", 12, 19.8, 50), _text("M1STEP", 12, 59.8, 51)]
    assert _labels(EAGLE, wires, drives) == ["M1DIR", "M1STEP"]
    pins = [symbols.Pin(k, ((40, y), (36, y))) for k, y in enumerate((42, 44, 46))]
    chip = symbols.Symbol([], (36, 40, 60, 50), pins, body=(40, 40, 60, 50))
    inside, beside = _text("T1IN", 40.5, 42.6, 1), _text("IC1PORTA", 45, 38, 3)
    words = [inside, replace(inside, text="T1OUT", seq=2), beside, replace(beside, text="IC1PWR")]
    scene = scenes.Scene(page=1, fields=words)
    fields._number_gates([chip], scene, EAGLE)
    assert [t.text for t in scene.fields] == ["T1IN", "T1OUT", "IC1G1", "IC1G2"]


def test_contacts_drawn_one_by_one_are_pins_of_their_connector():
    def one(k, ref, unit=None):
        pin = symbols.Pin(k, ((0, 0), (0, 1)))
        return symbols.Symbol([k], (0, 5 * k, 3, 5 * k + 1), [pin], ref=ref, unit=unit)

    units = [one(0, "U4", "-17"), one(1, "U4", "-18")]  # OrCAD's, of one large part
    fields.whole_names([units])
    assert [(s.ref, s.unit, s.pins[0].number) for s in units] == [
        ("U4", "-17", None),
        ("U4", "-18", None),
    ]
    found = [one(k, ref) for k, ref in enumerate(("BUS1-1", "BUS1-2", "GPIO7-3"))]
    fields.whole_names([found], pad_gates=True)
    assert [(s.ref, s.pins[0].number) for s in found] == [
        ("BUS1", "1"),
        ("BUS1", "2"),
        ("GPIO7-3", None),
    ]


def test_a_name_the_page_repeats_is_no_designator():
    """SW3 beside a capacitor is the switch's pin name, shown by every such switch."""
    b = SceneBuilder()
    b.capacitor(20, 20, "C20", "100n")
    b.scene.fields = [_text("SW3", 22.1, 21, 90), _text("C20", 24.5, 21, 91)]
    b.scene.fields += [_text("SW3", 60, 20 * k, 91 + k) for k in (1, 2, 3)]
    for shape in b.scene.shapes:
        shape.color = RED
    b.scene.wires += [((20, 10), (20, 17.2)), ((20, 24.3), (20, 30))]
    assert {s.ref for s in symbols.find(b.scene, EAGLE) if s.pins} == {"C20"}


def test_a_line_through_a_fuse_joins_nothing():
    """KiCad draws a fuse's element from tip to tip, under both its short pins."""
    b = SceneBuilder()
    b.shape((22, 19), (28, 19), (28, 21), (22, 21), (22, 19))
    b.shape((30, 20), (20, 20))
    b.shape((29, 20), (30, 20))
    b.shape((21, 20), (20, 20))
    b.field("F1", 24, 15)
    b.scene.wires.append(((30, 20), (40, 20)))
    (fuse,) = symbols.find(b.scene, KICAD)
    assert sorted(p.at for p in fuse.pins) == [(20, 20), (30, 20)]


def test_a_slanted_pin_on_another_pins_tip_is_a_pin():
    b = SceneBuilder()
    b.shape((10, 10), (14, 10), (14, 14), (10, 14), (10, 10))
    b.shape((12, 14), (12, 17))
    b.shape((9, 17), (12, 20), (9, 23), (6, 20), (9, 17))
    b.shape((10.5, 18.5), (12, 17))
    b.scene.wires.append(((12, 17), (30, 17)))
    b.scene.wires.clear()
    b.shape((12, 10), (12, 7))
    b.scene.wires.append(((12, 7), (12, 0)))
    rules = replace(KICAD, colors={**KICAD.colors, "pin": frozenset()}, fields_follow_symbol=False)
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    first = {1: symbols.Pin(1, ((12, 14), (12, 17)))}
    (slanted,) = symbols._set_on_tips(first, b.scene, index, rules).values()
    assert slanted.line == ((10.5, 18.5), (12, 17))


def test_the_slanted_arm_of_a_switch_is_no_ground_bar():
    b = SceneBuilder()
    b.shape((10, 10), (13, 11))
    b.shape((11.5, 10.5), (11.0, 12))
    slanted = symbols.Symbol([0, 1], (10, 10, 13, 12))
    assert not fields._is_tee(slanted, b.scene)
    b.shape((20, 10), (23, 10))
    b.shape((21.5, 10), (21.5, 12))
    assert fields._is_tee(symbols.Symbol([2, 3], (20, 10, 23, 12)), b.scene)


def test_a_pad_number_in_a_colour_of_its_own_may_look_like_a_value():
    b = SceneBuilder()
    b.shape((10, 10), (16, 10), (16, 14), (10, 14), (10, 10))
    b.shape((10, 12), (7.46, 12))
    b.scene.wires.append(((0, 12), (7.46, 12)))
    b.scene.pin_numbers.append(Text(90, "0.13", (7.6, 10.6, 9.6, 11.8), 1.27, 0.0, RED, 90))
    b.field("U1", 10, 7)
    (part,) = [s for s in symbols.find(b.scene, KICAD) if s.pins]
    assert [p.number for p in part.pins] == ["0.13"]


def test_kicad_writes_a_pins_name_right_before_its_number():
    """D3 then 14 on a microcontroller is a pin, however like a designator its name is."""
    teal = next(iter(KICAD.colors["field"]))
    number = next(iter(KICAD.colors["pin_number"]))
    texts = [_text("D3", 20, 20, 5, teal), _text("14", 16, 20, 6, number)]
    texts += [_text("D7", 40, 40, 7, teal), _text("1N4148", 40, 43, 8, teal)]
    built = scenes.build(Page(1, 297, 210, paths=[], texts=texts), KICAD)
    assert [t.text for t in built.pin_names] == ["D3"]
    assert [t.text for t in built.fields if t.text.startswith("D")] == ["D7"]


def test_altiums_off_sheet_connectors_join_their_nets_across_sheets():
    """Two chevrons, the name and a stub, in one colour; those of two rows touch."""

    def connector(y, seq, name):
        ends = [((12, y), (10.6, y + s)) for s in (1.4, -1.4)]
        ends += [((13.4, y), (12, y + s)) for s in (1.4, -1.4)]
        chevrons = [_line(a, b, seq + k, RED) for k, (a, b) in enumerate(ends)]
        stub = _line((14, y), (13.4, y), seq + 5, RED)
        return [*chevrons, stub], _text(name, 4, y, seq + 4, GREEN)

    (first, sda), (second, scl) = connector(20, 1, "SDA"), connector(22.8, 11, "SCL")
    wires = [_line((14, y), (30, y), seq, NAVY) for y, seq in ((20, 21), (22.8, 22))]
    page = Page(1, 297, 210, paths=[*first, *second, *wires], texts=[sda, scl])
    scene = scenes.build(page, ALTIUM)
    assert [(lb.text, lb.kind, lb.outline) for lb in scene.labels] == [
        ("SDA", "global", [(14, 20)]),
        ("SCL", "global", [(14, 22.8)]),
    ]
    assert len(scene.wires) == 2 and not scene.shapes


def test_easyeda_marks_where_a_net_label_meets_its_net():
    """By a small "+" drawn right after the name, here on the tip of a part's lead."""
    lead = _line((20, 20), (22.54, 20), 0, RED)
    mark = Path(1, [[(22.54, 19.75), (22.54, 20.25)], [(22.29, 20), (22.79, 20)]], 0.03, INK, None)
    for seq, labels, shapes in ((8, [("SDA", [(22.54, 20)])], 1), (9, [], 3)):
        page = Page(1, 297, 210, paths=[lead, replace(mark, seq=9)])
        page.texts = [_text("SDA", 23.3, 19, seq, BLUE)]
        built = scenes.build(page, EASYEDA)
        found = [
            (la.text, [tuple(round(v, 2) for v in p) for p in la.outline]) for la in built.labels
        ]
        assert found == labels and len(built.shapes) == shapes


def test_a_label_and_a_port_of_one_name_meet_across_sheets():
    """Where labels join their name on every sheet, a port or power sign has that name too."""
    for rules, joined in ((EASYEDA, True), (KICAD, False)):
        first, second = SceneBuilder(), SceneBuilder()
        first.resistor(10, 10, "R1", "10k")
        first.scene.wires.append(((10, 7.46), (20, 7.46)))
        first.scene.labels.append(Label("A1", "local", (13, 6.0, 16, 7.2), 0.0))
        second.scene.page = 2
        second.resistor(10, 10, "R2", "10k")
        second.scene.wires.append(((10, 7.46), (20, 7.46)))
        tip = [(20, 7.46), (21, 6.5), (24, 6.5), (24, 8.4), (21, 8.4), (20, 7.46)]
        second.scene.labels.append(Label("A1", "global", (21, 6.8, 23.8, 8.1), 0.0, tip))
        netlister = nets.Netlister(labels_span_pages=rules.labels_span_pages)
        for built in (first.scene, second.scene):
            netlister.add_page(built, symbols.find(built, KICAD))
        together = [n for n in netlister.result().nets if {"R1", "R2"} <= {p[0] for p in n.pins}]
        assert bool(together) == joined


@pytest.mark.parametrize(
    "names, parts", [(["R30", "R31", "R32"], 3), (["RN1"], 1), (["R30", "R30", "R31"], 1)]
)
def test_resistors_set_side_by_side_are_one_part_for_each_name(names, parts):
    """Their boxes share their sides; a network drawn so has one name."""
    b = SceneBuilder()
    pins, shapes = [], []
    for k in range(3):
        x = 10 + 2.54 * k
        left, right = x - 1.27, x + 1.27
        corners = [(left, 10), (right, 10), (right, 15), (left, 15), (left, 10)]
        for a, c in pairwise(corners):
            b.shape(a, c)
        b.shape((x, 10), (x, 7.46))
        b.shape((x, 15), (x, 17.54))
        first = len(b.scene.shapes) - 6
        shapes += range(first, first + 6)
        pins += [symbols.Pin(first + 4, ((x, 10), (x, 7.46)))]
        pins += [symbols.Pin(first + 5, ((x, 15), (x, 17.54)))]
    for k, name in enumerate(names):
        b.field(name, 10 + 2.54 * k, 13)
    block = symbols.Symbol(shapes, (8.73, 7.46, 16.35, 17.54), pins)
    out = symbols._side_by_side(block, b.scene)
    assert len(out) == parts
    if parts == 3:
        assert [round(s.bbox[0], 2) for s in out] == [8.73, 11.27, 13.81]
        assert all(len(s.pins) == 2 and len(s.shapes) == 6 for s in out)


@pytest.mark.parametrize("x, base", [(12, 9.8), (20.2, 10)])  # over the wire's end, or past it
def test_a_nets_name_known_from_another_page_names_a_wire(x, base):
    text = _text("BTN1", x, base, 1)
    wire = ((10, 10), (18 if x > 18 else 14, 10))
    scene = scenes.Scene(page=2, wires=[wire], fields=[text])
    scenes.recover_labels(scene, [], EAGLE)
    assert not scene.labels
    scenes.recover_labels(scene, [], EAGLE, {scenes.name_key("BTN1")})
    assert [(label.text, label.wire) for label in scene.labels] == [("BTN1", wire)]


def test_a_dash_of_a_frame_takes_no_parts_name():
    """5V_SATA_PWR over its connector, beside the dashed frame round that part of the sheet."""
    b = SceneBuilder()
    corners = [(20, 20), (25, 20), (25, 28), (20, 28), (20, 20)]
    for a, c in pairwise(corners):
        b.shape(a, c, color=RED)
    for y in (22.5, 25.0):
        b.shape((17, y), (20, y), color=RED)
        b.scene.wires.append(((10, y), (17, y)))
    b.shape((32.2, 15.7), (32.2, 18.5), color=RED)
    b.scene.fields.append(_text("5V_SATA_PWR", 18, 19, 90, size=1.4))
    assert [s.power for s in symbols.find(b.scene, EAGLE) if s.power] == []


def test_a_potentiometers_taper_and_value_is_no_designator():
    assert not split_ref("A25K") and not split_ref("B1M")
    assert split_ref("A25") and split_ref("C10")
