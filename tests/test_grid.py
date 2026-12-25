"""The scale a page was printed at, from its wire grid."""

import random

import pytest

from schem2net import grid, profile
from schem2net.primitives import Page, Path, Text

WIRE = (13, 171, 118)


def _page(factor: float, steps: float = 1.0) -> Page:
    """Wires between random points of a 2.54 mm grid (or a finer one), printed at factor."""
    rng = random.Random(1)
    paths = []
    for k in range(60):
        x = rng.randrange(10, 120) * 2.54 * steps
        y = rng.randrange(10, 80) * 2.54 * steps
        end = (x + rng.randrange(1, 8) * 2.54, y) if k % 2 else (x, y + rng.randrange(1, 8) * 2.54)
        points = [(7 + x * factor, 5 + y * factor), (7 + end[0] * factor, 5 + end[1] * factor)]
        paths.append(Path(k, [points], 0.15 * factor, WIRE, None, seq=k))
    return Page(1, 279.4, 215.9, paths=paths)


@pytest.mark.parametrize("factor", [1.0, 0.63, 1.085])
def test_scale_is_found(factor):
    assert grid.scale(_page(factor), profile.load("eagle")) == pytest.approx(factor, abs=0.002)


def test_a_weak_fit_does_not_rescale_an_altium_sheet():
    """Over half the ends on one grid: enough for Eagle, not where fine grids are common."""
    altium = profile.load("altium")
    page = _page(0.7)
    rng = random.Random(2)
    for k in range(45):
        x, y = rng.uniform(20, 250), rng.uniform(20, 180)
        page.paths.append(Path(100 + k, [[(x, y), (x + rng.uniform(2, 9), y)]], 0.1, WIRE, None))
    assert grid.scale(page, profile.load("eagle")) == pytest.approx(0.7, abs=0.002)
    assert grid.scale(_recoloured(page, min(altium.colors["wire"])), altium) == 1.0
    page = _recoloured(_page(0.7), min(altium.colors["wire"]))
    assert grid.scale(page, altium) == pytest.approx(0.7, abs=0.002)


def test_half_grid_is_not_half_scale():
    page = _page(1.0, steps=0.5)  # most ends on the 1.27 mm half grid
    page.paths += _page(1.0).paths
    assert grid.scale(page, profile.load("eagle")) == 1.0


def test_rescale():
    page = grid.rescale(_page(0.5), 2.0)
    assert page.width == pytest.approx(558.8)
    assert page.paths[0].width == pytest.approx(0.15)
    short = Text(0, "A", (0, 0, 1, 1), 1.0, 0.0, (0, 0, 0), shrink=0.4)
    assert grid.rescale(Page(1, 10, 10, texts=[short]), 2.0).texts[0].shrink == 0.8


def _recoloured(page: Page, colour) -> Page:
    for path in page.paths:
        path.stroke = colour
    return page


def test_a_coarser_grid_is_not_read_as_a_smaller_scale():
    """Ends on 2.54 mm fit KiCad's 1.27 mm grid at 0.4 as well as at 1: it is 1:1."""
    kicad = profile.load("kicad")
    page = _recoloured(_page(1.0), min(kicad.colors["wire"]))
    assert grid.scale(page, kicad) == 1.0


def test_a_sheet_printed_to_fit_smaller_paper():
    kicad = profile.load("kicad")
    page = _recoloured(_page(0.7071, steps=0.5), min(kicad.colors["wire"]))  # 1.27 mm ends
    assert grid.scale(page, kicad) == pytest.approx(0.7071, abs=0.002)


def test_pin_pitch_tells_a_page_read_at_twice_its_size():
    """Rows of pins 5.08 mm apart: the page is twice the size it was drawn at."""
    from schem2net.symbols import Pin, Symbol

    def chip(x, pitch):
        part = Symbol([], (x, 0, x + 10, 40))
        part.pins = [Pin(0, ((x, k * pitch), (x - 2 * pitch, k * pitch))) for k in range(8)]
        return part

    assert grid.pitch_factor([chip(20 * k, 5.08) for k in range(4)]) == 2.0
    wide = [chip(20 * k, 10.16) for k in range(4)]
    assert grid.pitch_factor(wide, 4.4) == 4.0
    assert grid.pitch_factor(wide, 2.3) == 1.0  # lettered at true size: parts of wide pitch
    assert grid.pitch_factor([chip(20 * k, 1.3) for k in range(4)]) == 0.5
    assert grid.pitch_factor([chip(20 * k, 2.54) for k in range(4)]) == 1.0
    assert grid.pitch_factor([chip(0, 5.08)]) == 1.0  # too few pins to judge
    assert grid.pitch_factor([chip(20 * k, 13.9) for k in range(4)]) == 1.0  # no whole number
