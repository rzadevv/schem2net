"""Unit tests for Phase 2 scale-first polyline grid recovery and palette channel mapping."""

import pytest

from schem2net import grid, ingest, palette, profile
from schem2net.primitives import Page, Path, Text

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
