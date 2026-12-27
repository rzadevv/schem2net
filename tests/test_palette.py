"""Unit tests for Phase 2 scale-first polyline grid recovery and palette channel mapping."""

import pytest

from schem2net import grid, ingest, palette, profile
from schem2net.primitives import Document, Page, Path, Text

KICAD = profile.load("kicad")
ALTIUM = profile.load("altium")


def test_grid_scale_detects_scaled_factor_from_polyline_wires():
    """Multi-vertex orthogonal wire polylines at 0.37x scale recover factor ~0.37."""
    step = 1.27 * 0.37
    paths = [
        Path(
            i,
            [
                [
                    (i * step, 0.0),
                    (i * step, step * (i % 6 + 1)),
                    (i * step + 2 * step, step * (i % 6 + 1)),
                ]
            ],
            0.1,
            (0, 150, 0),
            None,
            seq=i,
        )
        for i in range(1, 20)
    ]
    page = Page(1, 100, 80, paths=paths)
    factor = grid.scale(page, KICAD, exported=False)
    assert factor == pytest.approx(0.37, abs=0.05)


def test_has_wires_counts_polyline_wires():
    paths = [
        Path(i, [[(0, i), (10, i), (10, i + 5)]], 0.15, (0, 150, 0), None, seq=i) for i in range(32)
    ]
    texts = [Text(i, f"T{i}", (0, i, 2, i + 1), 1.0, 0.0, (0, 0, 0), 100 + i) for i in range(55)]
    page = Page(1, 100, 100, paths=paths, texts=texts)
    assert ingest.has_wires(page, KICAD)


def test_palette_recolour_returns_none_for_monochrome_page():
    page = Page(
        1,
        50,
        50,
        paths=[
            Path(1, [[(0, 0), (10, 0)]], 0.15, (0, 0, 0), None, seq=1),
            Path(
                2, [[(10, -2), (14, -2), (14, 2), (10, 2), (10, -2)]], 0.25, (0, 0, 0), None, seq=2
            ),
        ],
        texts=[Text(1, "R1", (11, -4, 13, -2.5), 1.2, 0.0, (0, 0, 0), 3)],
    )
    assert palette.recolour_by_channels(page, KICAD) is None


def test_palette_recolour_maps_dark_theme_kicad_channels():
    wire_rgb = (255, 105, 255)  # rotated KiCad wire
    sym_rgb = (255, 255, 123)  # rotated KiCad body
    ref_rgb = (155, 255, 155)  # rotated KiCad field
    lbl_rgb = (240, 240, 240)  # rotated KiCad local label
    page = Page(
        1,
        100,
        80,
        paths=[
            Path(1, [[(0, 10), (20, 10)]], 0.15, wire_rgb, None, seq=1),
            Path(2, [[(10, 10), (10, 25)]], 0.15, wire_rgb, None, seq=2),
            Path(3, [[(20, 10), (35, 10)]], 0.15, wire_rgb, None, seq=3),
            Path(4, [[(35, 5), (45, 5), (45, 15), (35, 15), (35, 5)]], 0.25, sym_rgb, None, seq=4),
            Path(5, [[(50, 5), (60, 5), (60, 15), (50, 15), (50, 5)]], 0.25, sym_rgb, None, seq=5),
        ],
        texts=[
            Text(1, "R1", (36, 1, 40, 4), 1.3, 0.0, ref_rgb, 6),
            Text(2, "U2", (51, 1, 55, 4), 1.3, 0.0, ref_rgb, 7),
            Text(3, "CLK_IN", (2, 7.5, 12, 9.5), 1.2, 0.0, lbl_rgb, 8),
        ],
    )
    mapped = palette.recolour_by_channels(page, KICAD)
    assert mapped is not None
    assert KICAD.is_("wire", mapped.paths[0].stroke)
    assert KICAD.is_("symbol", mapped.paths[3].stroke)
    assert KICAD.is_("field", mapped.texts[0].color)
    assert KICAD.is_("local_label", mapped.texts[2].color)


def test_a_greyscale_print_gets_its_generators_colours_back():
    """Altium's navy wires print as 14, its blue bodies as 28, its maroon labels as 38."""

    def page(wire, body, label):
        paths = [
            Path(1, [[(0, 0), (10, 0)]], 0.2, wire, None, seq=1),
            Path(2, [[(10, 0), (12, 0)]], 0.2, (0, 0, 0), None, seq=2),
            Path(3, [[(12, -2), (16, -2), (16, 2), (12, 2)]], 0.2, body, None, seq=3),
        ]
        return Page(1, 50, 50, paths=paths, texts=[Text(1, "SDA", (2, -2, 5, 0), 1.2, 0, label, 4)])

    colours = ((0, 0, 128), (0, 0, 255), (128, 0, 0))
    greys = ((14, 14, 14), (28, 28, 28), (38, 38, 38))
    back = palette.ungreyed(page(*greys), ALTIUM)
    assert [p.stroke for p in back.paths] == [colours[0], (0, 0, 0), colours[1]]
    assert back.texts[0].color == colours[2]
    # Greys of other colours, and a page all in one ink, say nothing.
    assert palette.ungreyed(page((90, 90, 90), (30, 30, 30), (140, 140, 140)), ALTIUM) is None
    assert palette.ungreyed(page((14, 14, 14), (14, 14, 14), (14, 14, 14)), ALTIUM) is None


def test_kicads_labels_in_grey_are_no_bus_names():
    """They are drawn in (15, 15, 15), the grey its blue buses print as."""
    rules = profile.load("kicad")
    inks = (0, 132, 0), (0, 0, 132), (132, 0, 0)
    greys = [(round(0.59 * 132),) * 3, (15, 15, 15), (round(0.3 * 132),) * 3]
    paths = [Path(k, [[(0, k), (9, k)]], 0.2, grey, None, seq=k) for k, grey in enumerate(greys)]
    label = Text(1, "SDA", (2, -2, 5, 0), 1.2, 0, (15, 15, 15), 4)
    back = palette.ungreyed(Page(1, 50, 50, paths=paths, texts=[label]), rules)
    assert [p.stroke for p in back.paths] == list(inks)
    assert back.texts[0].color == (15, 15, 15)


def test_texts_of_one_ink_take_their_roles_from_what_they_stand_on():
    """An Altium drawing with black wires and texts, and pins and supply ports in red."""
    black, red, blue = (0, 0, 0), (255, 0, 0), (0, 0, 204)
    lines = [((0, 10), (20, 10), black), ((20, 10), (24, 10), red), ((0, 20), (20, 20), black)]
    lines += [((20, 20), (24, 20), red), ((0, 10), (0, 20), black)]
    paths = [Path(k, [[a, b]], 0.17, ink, None, seq=k) for k, (a, b, ink) in enumerate(lines)]
    body = [(24, 5), (40, 5), (40, 25), (24, 25), (24, 5)]
    paths.append(Path(9, [body], 0.17, blue, None, seq=9))
    # A round pad: its chords, however many, are no lines.
    ring = [(60 + k % 2 / 10, 60 + k / 100) for k in range(60)]
    paths.append(Path(10, [ring], 0.17, black, None, curved=True, seq=10))

    def text(k, word, box, ink=black):
        return Text(k, word, box, 1.5, 0.0, ink, 20 + k)

    texts = [text(0, "SDA", (5, 8, 9, 9.8)), text(1, "A01", (21, 8, 23, 9.8))]
    texts += [text(2, "SDA_IN", (25, 9, 30, 11)), text(3, "J1", (24, 2, 26, 4))]
    texts += [text(k, w, (12, 8, 15, 9.8)) for k, w in ((6, "10k"), (7, "DNP"), (8, "R99"))]
    texts += [text(4, "SCL", (5, 18, 9, 19.8)), text(5, "PP3300", (-8, 9, -2, 11), red)]
    mapped = palette.recolour_by_channels(Page(1, 100, 80, paths=paths, texts=texts), ALTIUM)
    assert ALTIUM.is_("wire", mapped.paths[0].stroke)
    assert ALTIUM.is_("pin", mapped.paths[1].stroke)
    assert [t.text for t in mapped.texts if ALTIUM.is_("local_label", t.color)] == [
        "SDA",
        "SCL",
        "PP3300",
    ]
    assert ALTIUM.is_("pin_number", mapped.texts[1].color)
    assert all(ALTIUM.is_("field", t.color) for t in mapped.texts[2:7])


def test_a_sheet_file_named_in_the_title_block_tells_the_generator():
    profiles = {name: profile.load(name) for name in ("altium", "easyeda", "kicad")}

    def named(*words):
        texts = [Text(k, w, (0, k, 9, k + 1), 1.0, 0.0, None, k) for k, w in enumerate(words)]
        doc = Document([Page(1, 50, 50, texts=texts)], {})
        return ingest.named_by_file(doc, profiles)

    assert named("REV1", "PCIE_ADP_V1.SchDoc") == "altium"
    assert named("REV1") is None
    assert named("A.SchDoc", "B.esch") is None


def test_one_large_connector_does_not_weigh_the_names_left_over():
    from schem2net.ir import Component, Issue, Pin
    from schem2net.pipeline import _reading_score

    def part(ref, pins):
        return Component(ref=ref, pins=[Pin(num=str(k)) for k in range(pins)])

    parts = [part("J1", 200), part("R1", 2), part("R2", 2)]
    lost = [Issue(kind="designator_without_part")] * 3
    assert _reading_score([], parts, lost) == -6


@pytest.mark.parametrize("name", ["NET", "D", "PA"])  # those of parts and pins alike
def test_a_theme_of_the_designers_own_is_told_by_drawing_order(name):
    """Capture draws the wires, each with its name, then each part: body, texts, pins. Here
    the signs for power are drawn in the ink of most wires, and one wire has its own."""
    black, green, brown, grey = (0, 0, 0), (0, 90, 0), (200, 120, 0), (120, 120, 120)
    items = []

    def line(ink, *points):
        items.append(Path(len(items), [list(points)], 0.2, ink, None, seq=len(items)))

    def text(word, x, y):
        box = (x, y - 1, x + len(word), y)
        items.append(Text(len(items), word, box, 1.2, 0, black, len(items)))

    for k, ink in enumerate((black, green, black, black)):  # from the first pin of each part
        line(ink, (10, 10 + 20 * k), (30, 10 + 20 * k))
        text(f"{name}{k}", 15, 10 + 20 * k)
    for k in range(9 if name == "PA" else 0):
        line(green, (40, 3 * k), (50, 3 * k))
        text(f"PA{k}", 42, 3 * k)
    wired = [item for item in items if isinstance(item, Path)]
    for k in range(5):
        y = 10 + 20 * k
        line(brown, (4, y - 2), (4, y + 2))
        text(f"U{k + 1}", 2, y - 3)
        text("LM358", 6, y + 3)
        text("OUT", 5, y - 1)
        text("7", 8, y - 1)
        line(grey, (7, y), (10, y))
        text("8", 2, y + 4)
        line(grey, (4, y + 2), (4, y + 5))
        line(black, (4, y + 5), (4, y + 6))  # a ground sign on the second pin
        line(black, (3, y + 6), (5, y + 6))
        text("GND", 3, y + 8)

    def page(items):
        return Page(
            1,
            60,
            110,
            paths=[i for i in items if isinstance(i, Path)],
            texts=[i for i in items if isinstance(i, Text)],
        )

    rules = profile.load("orcad")
    [back] = palette.recolour_by_order([page(items)], rules)
    wires, parts = back.paths[: len(wired)], back.paths[len(wired) :]
    assert all(rules.is_("wire", p.stroke) for p in wires)
    assert [p.stroke for p in parts] == [(0, 0, 255), *[(255, 0, 0)] * 4] * 5
    ink = {t.text: t.color for t in back.texts}
    assert ink[f"{name}2"] == ink["GND"] == (255, 0, 0)
    assert ink["U1"] == ink["LM358"] == (0, 0, 128)
    assert ink["OUT"] == (0, 64, 128)
    assert ink["7"] == ink["8"] == (0, 0, 0)

    # Without a wire it is no such sheet, whatever else fits.
    parts = page([i for i in items if i not in wired and i.seq > wired[-1].seq + 1])
    assert palette.recolour_by_order([parts], rules) is None

    # Programs that draw all the names together, after the lines, are not read so.
    apart = [i for i in items if isinstance(i, Path)] + [i for i in items if isinstance(i, Text)]
    for seq, item in enumerate(apart):
        item.seq = seq
    assert palette.recolour_by_order([page(apart)], rules) is None
