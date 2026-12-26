"""Text in Eagle's vector font read as a chain of letters in the order they are drawn."""

import pytest

from schem2net import pipeline, strokes
from schem2net.primitives import Path

GREY = (80, 80, 80)
EAGLE = strokes._eagle_font("eagle")
PLAIN = {char: points for char, points, *_ in EAGLE.windows if strokes._on_grid(points)}


def _written(text, x, y, height, seq=0, turned=False, strange=None):
    """A text as Eagle writes it: letters a third of their height apart, a path a line.
    Letters not in the table are drawn as `strange`. Returns the paths and the end."""
    paths = []
    for char in text:
        if char == " ":
            x += height
            continue
        points = PLAIN.get(char, strange)
        for ends in points:
            line = [(x + u * height, y - v * height) for u, v in ends.tolist()]
            paths.append(Path(seq, [line], 0.15, GREY, None, seq=seq))
            seq += 1
        x += (points[..., 0].max() + 1 / 3) * height
    if turned:  # a quarter turn, reading up the page
        for path in paths:
            path.subpaths = [[(b, 200 - a) for a, b in path.subpaths[0]]]
    return paths, x - height / 3


def _spelt(paths):
    return [
        t.text for found in strokes._spelt(paths, EAGLE)[0] for t in strokes._eagle_texts(*found)
    ]


def _texts(paths):
    return sorted(t.text for t in strokes.read(paths, "eagle")[0])


@pytest.mark.parametrize("turned", [False, True])
def test_names_that_touch_are_read_apart(turned):
    first, end = _written("LED11", 10, 20, 1.1, turned=turned)
    second, _ = _written("LED12", end, 20, 1.1, seq=len(first), turned=turned)
    assert _texts(first + second) == ["LED11", "LED12"]


def test_names_that_overlap_are_read_apart():
    first, end = _written("R10", 10, 20, 1.6)
    second, _ = _written("R11", end - 0.8, 20, 1.6, seq=len(first))
    assert _texts(first + second) == ["R10", "R11"]


def test_names_a_space_apart_are_two_texts():
    assert _texts(_written("C1 C2", 10, 20, 1.6)[0]) == ["C1", "C2"]
    assert _texts(_written("C1 near C2", 10, 20, 1.6)[0]) == ["C1 near C2"]


def test_large_letters_keep_their_long_strokes():
    """The slanted line of an N this tall is longer than those of small letters."""
    assert _texts(_written("GND", 10, 20, 2.8)[0]) == ["GND"]


def test_letters_tell_their_case_by_size():
    text = "Solder on SCK or MOSI"
    assert _texts(_written(text, 10, 20, 1.6)[0]) == [text]


def test_marks_are_read_with_their_word():
    """CAN_H and CAN_H' are two nets; 2.2k is not 2k."""
    for text in ("CAN_H'", "2.2k", "0.1uF", "I2C/SPI"):
        assert _spelt(_written(text, 10, 20, 1.6)[0]) == [text]


# As Eagle draws it: two uprights, the upper bar in two pieces, the lower bar.
HASH = [
    [[1 / 6, 0], [1 / 6, 1]],
    [[1 / 2, 1], [1 / 2, 0]],
    [[0, 2 / 3], [1 / 2, 2 / 3]],
    [[1 / 2, 2 / 3], [2 / 3, 2 / 3]],
    [[0, 1 / 3], [2 / 3, 1 / 3]],
]
BOX = [[[0, 0], [0, 1]], [[0, 1], [0.6, 1]], [[0.6, 1], [0.6, 0]]]


def test_a_word_with_an_unknown_letter_is_not_read_as_a_shorter_one():
    for word in ("CS%", "%CS", "RESET%", "%RESET", "DATA%10", "D6%/A7"):
        paths = _written(word, 10, 20, 1.6, strange=strokes.np.asarray(BOX, float))[0]
        assert _spelt(paths) == []


def test_the_hash_of_an_active_low_name_is_read():
    """Its bars alone are a plus and a minus: BUS_CS# and BUS_CS#_5V were one net."""
    table = {**PLAIN, "#": strokes.np.asarray(HASH, float)}
    for word in ("CS#", "BUS_CS#_5V", "D6#/A7"):
        paths, x, seq = [], 10, 0
        for char in word:
            piece, x = _written(char, x, 20, 1.6, seq, strange=table[char])
            paths, x, seq = paths + piece, x + 1.6 / 3, seq + len(piece)
        assert _spelt(paths) == [word]


def test_an_outline_beside_a_name_keeps_its_first_side():
    """The side of a box where a minus sign would follow is a piece of the box."""
    name, end = _written("GND", 10, 20, 1.6)
    x, y = end + 1.6 / 3, 20 - 0.5 * 1.6
    box = [(x, y), (x + 1.6 * 2 / 3, y), (x + 1.6 * 2 / 3, y + 3), (x, y + 3), (x, y)]
    outline = Path(99, [box], 0.15, GREY, None, seq=99)
    texts, used = strokes.read([*name, outline], "eagle")
    assert [t.text for t in texts] == ["GND"]
    assert 99 not in used


def test_names_further_than_a_space_apart_are_two_texts():
    for a, b in (("SDA", "SCL"), ("IN", "OUT")):
        first, end = _written(a, 10, 20, 1.6)
        second, _ = _written(b, end + 2.2 * 1.6, 20, 1.6, seq=len(first))
        assert _texts(first + second) == sorted([a, b])


def test_every_capital_of_the_table_is_a_text_height_tall():
    """In the font's narrow cut too, or it follows on from no other letter."""
    tops = {(c, round(float(p[..., 1].max()), 1)) for c, p, *_ in EAGLE.windows}
    assert {(c, top) for c, top in tops if "A" <= c <= "Z" and top != 1.0} == set()


def test_lines_that_are_no_letters_spell_nothing():
    zigzag = [(10 + k * 0.5, 20 + (k % 2)) for k in range(9)]
    pairs = list(zip(zigzag, zigzag[1:], strict=False))
    dashes = [((10 + k * 1.6, 20), (11.067 + k * 1.6, 20)) for k in range(12)]
    for lines in (pairs, dashes):  # LV below: too few strokes to tell from drawing
        paths = [Path(k, [[a, b]], 0.15, GREY, None, seq=k) for k, (a, b) in enumerate(lines)]
        assert strokes._spelt(paths, EAGLE) == ([], set())
    assert strokes._spelt(_written("LV", 10, 20, 1.6)[0], EAGLE) == ([], set())


def test_single_digits_turned_a_quarter_side_by_side_are_read():
    """The numbers at the pins below a part: together they look like one level line."""
    paths = []
    for k, digit in enumerate("1234"):
        paths += _written(digit, 10, 20 + 2.5 * k, 1.4, seq=len(paths), turned=True)[0]
    assert _texts(paths) == ["1", "2", "3", "4"]
    assert all(t.angle == 90 for t in strokes.read(paths, "eagle")[0])


def test_remembered_letters_do_not_outlive_the_file(tmp_path, monkeypatch, pdf_builder):
    """Shapes are remembered rounded; one file's must not decide another's letters."""
    table = [("l", [((0, 0), (0, 1))]), ("r", [((0.02, 0), (0.02, 1))])]

    def read(x):
        return strokes.match([((x, 0), (x, 1))], table)

    assert read(0.0096) == "l"
    assert read(0.0104) == "l"  # rounds alike, so remembered
    strokes.forget()
    assert read(0.0104) == "r"

    forgot = []
    monkeypatch.setattr(strokes, "forget", lambda: forgot.append(True))
    blank = pdf_builder()
    blank.line((10, 10), (20, 10))
    pipeline.extract(blank.save(tmp_path / "blank.pdf"))
    assert forgot
