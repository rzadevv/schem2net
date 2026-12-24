"""Text printed as filled glyph outlines."""

import hashlib
from unittest import mock

from schem2net import fills, strokes
from schem2net.primitives import Path
from schem2net.profile import font_file

# Two letters as outlines one unit high: an O with its hole, and an L.
O_RINGS = [
    [(0.0, 0.0), (0.7, 0.0), (0.7, 1.0), (0.0, 1.0)],
    [(0.15, 0.15), (0.55, 0.15), (0.55, 0.85), (0.15, 0.85)],
]
L_RINGS = [[(0.0, 0.0), (0.15, 0.0), (0.15, 0.85), (0.6, 0.85), (0.6, 1.0), (0.0, 1.0)]]


def _path(word: str, x: float, y: float, height: float, seq: int, stroke=None) -> Path:
    """A word as one filled path, letters left to right, its baseline at y."""
    rings, left = [], x
    for char in word:
        for ring in {"O": O_RINGS, "L": L_RINGS}[char]:
            rings.append([(left + u * height, y - height + v * height) for u, v in ring])
        left += 0.85 * height
    return Path(seq, rings, 0.0, stroke, (80, 80, 80), curved=True, seq=seq)


def _table():
    """The two letters as a learned table would hold them."""
    found = []
    for char in "OL":
        line = fills.lines([_path(char, 0, 10, 1.5, 0)])[0]
        found.append((char, fills.shape(line.glyphs[0], line)))
    return fills.table_of(found)


def test_filled_text_is_read():
    paths = [_path("LOL", 10, 20, 1.6, 1), _path("OL", 30, 40, 2.0, 2)]
    with mock.patch.object(fills, "_font", lambda name: _table()):
        texts, used = fills.read(paths, "eagle")
    assert sorted(t.text for t in texts) == ["LOL", "OL"]  # the O's hole stays in the O
    assert used == {1, 2}


def test_hole_drawn_before_its_outline_stays_in_the_letter():
    path = _path("LO", 10, 20, 1.6, 1)
    path.subpaths[1:] = path.subpaths[:0:-1]  # the O's hole, then the O
    with mock.patch.object(fills, "_font", lambda name: _table()):
        texts, _ = fills.read([path], "eagle")
    assert [t.text for t in texts] == ["LO"]


def test_filled_and_stroked_shapes_are_drawing():
    with mock.patch.object(fills, "_font", lambda name: _table()):
        texts, used = fills.read([_path("LOL", 10, 20, 1.6, 1, stroke=(80, 80, 80))], "eagle")
    assert texts == [] and used == set()


def test_letters_told_apart_by_size_follow_the_word():
    by_word = strokes.by_word
    assert by_word("ReIeased PCIe I2C AIike", fills.BY_SIZE) == "Released PCIe I2C Alike"
    assert by_word("I2C_sCK MoUT NREsET Sensor", strokes.BY_SIZE) == "I2C_SCK MOUT NRESET Sensor"


def test_stroke_line_of_neighbouring_values_is_split_per_part():
    """Eagle draws neighbouring parts' values in turn: one line, two values."""

    def line(word, gaps):
        glyphs, x = [], 0.0
        for k, _ in enumerate(word):
            glyphs.append(strokes.Glyph([], (x, 0.0, x + 1.0, 1.6)))
            x += 1.0 + gaps.get(k, 0.2)
        return strokes.Line(glyphs, True, 1.6, 1.6)

    joined = strokes._values_apart(line("0.1uF2.2nF", {}), list("0.1uF2.2nF"))
    assert ["".join(chars) for _, chars in joined] == ["0.1uF", "2.2nF"]
    spaced = strokes._values_apart(line("10k10k", {2: 1.5}), list("10k10k"))
    assert ["".join(chars) for _, chars in spaced] == ["10k", "10k"]
    supply = strokes._values_apart(line("GNDGND", {}), list("GNDGND"))
    assert ["".join(chars) for _, chars in supply] == ["GND", "GND"]
    spaced_supply = strokes._values_apart(line("VCCIOVCCIO", {4: 1.5}), list("VCCIOVCCIO"))
    assert ["".join(chars) for _, chars in spaced_supply] == ["VCCIO", "VCCIO"]
    word = strokes._values_apart(line("VCC10k", {}), list("VCC10k"))
    assert ["".join(chars) for _, chars in word] == ["VCC10k"]


def test_the_font_tables_are_the_documented_ones():
    """docs/learned-assets.md says what each is built from; a new table needs a new entry."""
    hashes = {
        name: hashlib.sha256(font_file(name).read_bytes()).hexdigest()[:16]
        for name in ("eagle_fills.json", "kicad_font.json")
    }
    assert hashes == {
        "eagle_fills.json": "236f8232106bb6a4",
        "kicad_font.json": "fd6e5b1d7d1a3c26",
    }
