"""Build the table of KiCad's stroke font, kicad_font.json, from the font's own source.

    python -m bench.newstroke DIR OUT

DIR holds font.lib, symbol.lib and charlist.txt of the NewStroke font by Vladimir Uryvaev,
which its README releases under CC0 1.0:
http://vovanium.ru/_media/sledy/newstroke/newstroke-font.tgz
Each letter's strokes are kept in the order they are drawn, with its left and right edge.
Lengths are in heights of a capital, y up from the baseline.
"""

import json
import sys
from itertools import pairwise
from pathlib import Path

CAPITAL = 1050  # font.lib's units
X_HEIGHT, SYMBOL = 700, 800
FIRST, LAST = 0x20, 0x7E
OTHERS = "°±µΩ"
# A sign before a glyph's name turns it over, by this much across, up and down.
TURNED = {
    "!": (-1, 1, 0),
    "-": (1, -1, X_HEIGHT),
    "=": (1, -1, CAPITAL),
    "~": (1, -1, SYMBOL),
    "+": (-1, -1, X_HEIGHT),
    "%": (-1, -1, CAPITAL),
    "*": (-1, -1, SYMBOL),
}


def glyphs(source: Path) -> dict[str, tuple[list, dict]]:
    """Each named glyph's strokes and anchors, its edges among them."""
    found: dict[str, tuple[list, dict]] = {}
    for line in source.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["DEF"]:
            strokes, anchors = found[words[1]] = ([], {})
        elif words[:1] == ["P"]:
            at = [int(w) for w in words[5 : 5 + 2 * int(words[1])]]
            points = list(zip(at[::2], at[1::2], strict=True))
            strokes.append([p for p, before in pairwise([*points, None]) if p != before])
        elif words[:1] == ["X"]:
            x, y = int(words[3]), int(words[4])
            edge = {"~": "right" if x > 0 else "left", "S": "right", "P": "left"}.get(words[1])
            anchors[edge or words[1]] = (x, y)
    return found


def _placed(name: str, known: dict) -> tuple[list, dict]:
    sx, sy, up = TURNED.get(name[0], (1, 1, 0))
    strokes, anchors = known[name[1:] if name[0] in TURNED else name]
    turned = {k: (sx * x, sy * y + up) for k, (x, y) in anchors.items()}
    if sx < 0:
        turned["left"], turned["right"] = turned["right"], turned["left"]
    return [[(sx * x, sy * y + up) for x, y in s] for s in strokes], turned


def letter(words: list[str], known: dict) -> dict:
    """A letter as a line of charlist.txt composes it: a glyph, then accents, each set with
    an anchor of its own on one of the glyph's."""
    strokes, anchors = _placed(words[0], known)
    strokes = list(strokes)
    rest = [w for w in words[1:] if w != "#"]
    while rest:
        accent, own = _placed(rest.pop(0), known)
        dx = dy = 0
        if rest:
            on, _, by = rest.pop(0).partition("=")
            (ax, ay), (bx, by_) = anchors[on], own[by or on]
            dx, dy = ax - bx, ay - by_
        strokes += [[(x + dx, y + dy) for x, y in s] for s in accent]
    return {
        "left": round(anchors["left"][0] / CAPITAL, 4),
        "right": round(anchors["right"][0] / CAPITAL, 4),
        "strokes": [[[round(v / CAPITAL, 4) for v in p] for p in s] for s in strokes],
    }


def build(folder: Path) -> list[dict]:
    known = {**glyphs(folder / "symbol.lib"), **glyphs(folder / "font.lib")}
    code, table = 0, {}
    for line in (folder / "charlist.txt").read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] in (["startchar"], ["skipcodes"]):
            code = int(words[1]) + (code if words[0] == "skipcodes" else 0)
        elif words[:1] and words[0] in ("+", "+w", "+p", "+)"):
            char = chr(code)
            if words[0] == "+" and (
                FIRST <= code <= LAST or char in OTHERS or code in (0x3BC, 0x3A9)
            ):
                table.setdefault({"μ": "µ", "Ω": "Ω"}.get(char, char), letter(words[1:], known))
            code += 1
    return [{"char": char, **table[char]} for char in sorted(table)]


if __name__ == "__main__":
    entries = build(Path(sys.argv[1]))
    lines = ",\n".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in entries)
    Path(sys.argv[2]).write_text(f"[\n{lines}\n]\n", encoding="utf-8")
    print(len(entries), "characters")
