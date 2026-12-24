"""Build the table of outlined letters, eagle_fills.json, from openly licensed fonts.

    uv run --with fonttools python -m bench.letters OUT FONT...

Eagle prints its proportional font through the system's sans serif, which a PDF printer may
turn into outlines: Arial on Windows, Helvetica on macOS. Their open counterparts have the
same letter forms: Liberation Sans (SIL Open Font License 1.1) and TeX Gyre Heros (GUST Font
License). Only coarse measurements of each letter are kept, no outlines.
"""

import json
import string
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

from schem2net import fills

# A small l and a bar are drawn as a capital I, which the word they stand in tells apart.
CHARS = [c for c in string.ascii_letters + string.digits + string.punctuation if c not in "l|"]
CHARS += "µΩ°±"
CURVE_POINTS = 8
SAME_OUTLINE = 0.07  # distance below which two fonts draw a letter alike


class _Outline(BasePen):
    """A letter's outlines as polygons, with y down the page."""

    def __init__(self, glyphs):
        super().__init__(glyphs)
        self.rings: list[list[tuple[float, float]]] = []

    def _moveTo(self, p):
        self.rings.append([(p[0], -p[1])])

    def _lineTo(self, p):
        self.rings[-1].append((p[0], -p[1]))

    def _curveToOne(self, b, c, d):
        a = self._getCurrentPoint()
        for t in np.linspace(0, 1, CURVE_POINTS + 1)[1:]:
            s = 1 - t
            x, y = (
                s**3 * a[k] + 3 * s * s * t * b[k] + 3 * s * t * t * c[k] + t**3 * d[k]
                for k in (0, 1)
            )
            self.rings[-1].append((float(x), float(-y)))


def letters(file: str) -> dict[str, fills.Shape]:
    """Each character of the font, measured in the height of its capitals."""
    font = TTFont(file)
    glyphs, names = font.getGlyphSet(), font.getBestCmap()
    found = {}
    for char in ["H", *CHARS]:
        if ord(char) not in names:
            continue
        pen = _Outline(glyphs)
        glyphs[names[ord(char)]].draw(pen)
        rings = [np.array(ring, dtype=float) for ring in pen.rings]
        points = np.concatenate(rings)
        found[char] = fills.Glyph(rings, (*points.min(axis=0), *points.max(axis=0)))
    height = -found["H"].box[1]
    line = fills.Line([], True, 0.0, height, None)
    return {char: fills.shape(glyph, line) for char, glyph in found.items()}


def build(files: list[str]) -> list[dict]:
    table, kept = defaultdict(list), defaultdict(list)
    for file in files:
        for char, shape in letters(file).items():
            if all(fills.distance(shape, other) >= SAME_OUTLINE for other in kept[char]):
                kept[char].append(shape)
                table[char].append(fills.to_json(shape))
    return [{"char": char, "shapes": shapes} for char, shapes in sorted(table.items())]


if __name__ == "__main__":
    out, *fonts = sys.argv[1:]
    entries = build(fonts)
    Path(out).write_text(json.dumps(entries, separators=(",", ":")) + "\n", encoding="utf-8")
    print(len(entries), "characters,", sum(len(e["shapes"]) for e in entries), "shapes")
