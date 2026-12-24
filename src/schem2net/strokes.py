"""Read text drawn as strokes, such as Eagle's vector font.

Some generators draw text with a stroke font: every letter is a handful of
short lines, with no text object in the PDF. Strokes drawn one after another in
one style are grouped into lines of text and split into glyphs; each glyph is
compared with a table of known glyph shapes in a frame set by its line's
baseline and height.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import pairwise

import numpy as np
from scipy.spatial.distance import cdist

from schem2net import geometry
from schem2net.geometry import contains, longest_side
from schem2net.primitives import BBox, Page, Path, Point, Text
from schem2net.profile import learned_file
from schem2net.refdes import PART_VALUE

TRACE_SLACK = 0.4  # text heights a traced letter may reach past its copy's box
TRACE_RUN = 1.0  # the same, past either end of the line
LETTER = 1.2  # text heights; a longer stroke is not part of a letter
FLAG_POINTS = 7  # most points of a flag's outline, its first one drawn again at the end
TRACE_SHORT = (0.4, 0.13)  # text heights a copy may fall short of the drawn word, and per letter
TRACE_SPREAD = 0.6  # share of a text's length its letters' ink spans
MAX_STROKE = 3.0  # mm; longer lines are not parts of letters
MIN_WIDTH = 0.05  # mm; hairlines are fills and artwork
JUMP = 6  # a jump this many times the usual stroke length starts another text
MAX_MATCH = 0.12  # glyph distance, in text heights, still taken as a match
SPACE = 0.5  # a gap this many text heights wide between glyphs is a space
NEXT_LETTER = 0.6  # text heights at most from a letter to the next one of its word
LEVEL = 0.1  # text heights two letters' feet may differ by on one line
UPRIGHT = 1.6  # a letter, or a line of them, is at most this much taller than wide
TALLER = 1.2  # the next letter is at most this much taller than the one before
PEN_DOWN = 0.02  # mm between the end of a stroke and the start of the next of one pen line
SCALES = (1.0, 1.15, 0.87, 1.3, 0.77)  # tried in this order
BY_SIZE = {c: c.upper() for c in "cosvwxz"}  # small letters drawn as their capitals, smaller
MAX_ASPECT_GAP = 0.35  # radians between a glyph's shape and a candidate's

Segment = tuple[Point, Point]
Shape = list[Segment]


@dataclass
class Glyph:
    strokes: list[Path]
    box: BBox


@dataclass
class Line:
    glyphs: list[Glyph]
    horizontal: bool
    base: float  # the baseline, across the reading direction
    height: float


def read(paths: list[Path], font: str) -> tuple[list[Text], set[int]]:
    """Texts found among the strokes, and the seq of every stroke they use."""
    shapes = _glyphs(learned_file(f"{font}_font.json"))
    texts, used = [], set()

    def spelt(line: Line) -> bool:
        chars = [match(normalise(g, line), shapes) for g in line.glyphs]
        if not line.glyphs or sum(c is not None for c in chars) < 0.8 * len(chars):
            return False
        # Outlines and arrows read as strings of signs; text is mostly letters.
        if sum(bool(c and c.isalnum()) for c in chars) < 0.5 * len(chars):
            return False
        texts.extend(_text(part, letters, run) for part, letters in _values_apart(line, chars))
        used.update(s.seq for g in line.glyphs for s in g.strokes)
        return True

    for run in _runs(_strokes(paths)):
        for line in _lines(run):
            # One letter alone is taller than wide when upright, whichever way its
            # strokes were drawn: read so first.
            alone = not line.horizontal and len(line.glyphs) == 1
            if alone and any([spelt(level) for level in _lines(run, upright=True)]):
                continue
            if spelt(line) or line.horizontal:
                continue
            # Short upright texts set one under another, as pin numbers down a
            # connector, are taller together than wide and look like one turned text.
            # Where that spells nothing, each level is read as a line of its own.
            for glyph in line.glyphs:
                for level in _lines(glyph.strokes, upright=True):
                    spelt(level)
    return texts, used


def traced(page: Page) -> Page:
    """Text drawn as strokes, with an invisible copy laid over it for search, as KiCad 7
    and 8 write it: the copy is the text, and the strokes under it are its letters.

    An invisible text counts only if ink of its own colour lies within its box, so
    hidden markers laid over other drawing, such as a Smart PDF's, stay hidden.
    """
    hidden = [t for t in page.texts if not t.visible and t.text.strip()]
    if not hidden:
        return page
    index = geometry.GridIndex(cell=3.0, boxes=(p.bbox for p in page.paths))
    letters: set[int] = set()
    shown = set()
    for t in hidden:
        # The copy's font is not the drawn one: its box can miss the letters' edges, and
        # over a long string their ends, as the two fonts' letters differ in width.
        size = max(t.size, 0.5)
        across, along = TRACE_SLACK * size, TRACE_RUN * size
        sx, sy = (along, across) if round(t.angle) % 180 == 0 else (across, along)
        x0, y0, x1, y1 = t.bbox
        box = (x0 - sx, y0 - sy, x1 + sx, y1 + sy)
        under = [
            k
            for k in index.within(box)
            if (page.paths[k].stroke or page.paths[k].fill) == t.color
            and contains(box, page.paths[k].bbox)
            and longest_side(page.paths[k].bbox) <= LETTER * max(t.size, 0.5)
            and not _is_flag(page.paths[k])
        ]
        if _spells(t, [page.paths[k].bbox for k in under]):
            letters.update(under)
            shown.add(id(t))
    if not shown:
        return page

    def drawn(t: Text) -> Text:
        base, each = TRACE_SHORT
        return replace(t, visible=True, shrink=(base + each * len(t.text.strip())) * t.size)

    return replace(
        page,
        paths=[p for k, p in enumerate(page.paths) if k not in letters],
        texts=[drawn(t) if id(t) in shown else t for t in page.texts],
    )


def _is_flag(path: Path) -> bool:
    """A closed outline of a few corners, as the flag at a label's end is; the closed
    strokes of letters are round, with many more, and letters drawn as areas are filled."""
    points = path.subpaths[0]
    return (
        not path.fill
        and 4 <= len(points) <= FLAG_POINTS
        and geometry.distance(points[0], points[-1]) < PEN_DOWN
    )


def _spells(text: Text, boxes: list[BBox]) -> bool:
    """Ink that could draw the text: a stroke or more for each letter, spread along it.
    A pin line under a hidden pin marker is not."""
    letters = sum(not c.isspace() for c in text.text)
    if not boxes or len(boxes) < letters:
        return False
    k = 0 if round(text.angle) % 180 == 0 else 1  # along the reading direction
    ink = max(b[k + 2] for b in boxes) - min(b[k] for b in boxes)
    return ink >= TRACE_SPREAD * (text.bbox[k + 2] - text.bbox[k])


def runs_and_lines(paths: list[Path]) -> list[Line]:
    """Every line of stroke glyphs, for building the font table."""
    return [line for run in _runs(_strokes(paths)) for line in _lines(run)]


def normalise(glyph: Glyph, line: Line) -> Shape:
    """A glyph's strokes, with the line's baseline at y=0 and its height as unit."""
    out = []
    for stroke in glyph.strokes:
        pts = []
        for x, y in stroke.subpaths[0]:
            if line.horizontal:
                pts.append(((x - glyph.box[0]) / line.height, (line.base - y) / line.height))
            else:  # turned a quarter: reading up the page
                pts.append(((glyph.box[3] - y) / line.height, (line.base - x) / line.height))
        out.append((pts[0], pts[1]))
    return out


def distance(a: Shape, b: Shape) -> float:
    """How far apart two glyph shapes are: each stroke against its nearest in the other.

    The typical gap counts, and so does the worst one, so that a stroke with no
    counterpart, the leg that makes P an R, is not averaged away.
    """
    if not a or not b:
        return float("inf")
    return _distance(np.asarray(a, dtype=float), np.asarray(b, dtype=float))


def _distance(a: np.ndarray, b: np.ndarray) -> float:
    """distance() on arrays of segments, shaped (n, 2, 2)."""

    # Compute endpoint distances together, then compare each segment pair in
    # both directions. The compiled kernel avoids four broadcast temporaries.
    ends = cdist(a.reshape(-1, 2), b.reshape(-1, 2))
    same = np.maximum(ends[::2, ::2], ends[1::2, 1::2])
    flipped = np.maximum(ends[::2, 1::2], ends[1::2, ::2])
    gaps = np.minimum(same, flipped)

    def one_way(rows: np.ndarray) -> float:
        return max(rows.mean(), rows.max() / 2)

    return float(max(one_way(gaps.min(axis=1)), one_way(gaps.min(axis=0))))


def _strokes(paths: list[Path]) -> list[Path]:
    """Every short line that could be part of a letter, one per segment. Some PDFs draw a
    letter's strokes one line at a time, others as polylines; a segment keeps the seq
    of the path it came from."""
    out = []
    for path in paths:
        if not path.stroke or path.width < MIN_WIDTH or len(path.subpaths) != 1:
            continue
        points = path.subpaths[0]
        if path.fill is not None and len(points) > 2:  # a filled shape; a line has no inside
            continue
        pairs = list(pairwise(points))
        if not pairs or not all(0 < geometry.distance(a, b) < MAX_STROKE for a, b in pairs):
            continue
        for a, b in pairs:
            out.append(Path(path.id, [[a, b]], path.width, path.stroke, None, seq=path.seq))
    return out


def _runs(strokes: list[Path]) -> list[list[Path]]:
    """Strokes drawn one after another in one style, cut where the pen jumps far."""
    runs: list[list[Path]] = []
    for s in sorted(strokes, key=lambda s: s.seq):
        last = runs[-1][-1] if runs else None
        same = last and s.seq in (last.seq, last.seq + 1) and s.stroke == last.stroke
        if not (same and abs(s.width - last.width) < 1e-3):
            runs.append([])
        runs[-1].append(s)
    out = []
    for run in runs:
        # Measured by pen stroke: a curve cut into many short pieces is still one.
        drawn: dict[int, float] = {}
        for s in run:
            drawn[s.id] = drawn.get(s.id, 0.0) + geometry.distance(*s.subpaths[0])
        lengths = sorted(drawn.values())
        step = JUMP * max(lengths[len(lengths) // 2], 0.2)
        piece = [run[0]]
        for prev, s in pairwise(run):
            gap = geometry.bbox_gap(
                geometry.bbox_of(prev.subpaths[0]), geometry.bbox_of(s.subpaths[0])
            )
            if gap > step:
                out.append(piece)
                piece = []
            piece.append(s)
        out.append(piece)
    # A letter of short strokes, as S is, makes the jump to the next letter look far.
    joined = out[:1]
    for piece in out[1:]:
        last = joined[-1]
        if last[-1].seq + 1 >= piece[0].seq and _next_letter(last, piece):
            joined[-1] = last + piece
        else:
            joined.append(piece)
    return joined


def _next_letter(a: list[Path], b: list[Path]) -> bool:
    """Whether b carries on a's line of text: level with a's last letter, no taller, and
    right after it, along the page or, for text turned on its side, up it. The last
    letter is known by its last line of the pen, which for a letter of short strokes is
    all of it. Texts turned on their sides and set side by side, as the pad numbers
    along a part's edge are, are level too, but each is a line as tall as it is long."""
    tail = [a[-1]]
    for stroke in reversed(a[:-1]):
        if geometry.distance(stroke.subpaths[0][-1], tail[0].subpaths[0][0]) > PEN_DOWN:
            break
        tail.insert(0, stroke)
    ax0, ay0, ax1, ay1 = geometry.bbox_of([p for s in tail for p in s.subpaths[0]])
    bx0, by0, bx1, by1 = geometry.bbox_of([p for s in b for p in s.subpaths[0]])
    wide, tall = ax1 - ax0, ay1 - ay0
    if (
        tall <= UPRIGHT * wide
        and by1 - by0 <= TALLER * tall
        and abs(ay1 - by1) <= LEVEL * tall
        and -LEVEL * tall <= bx0 - ax1 <= NEXT_LETTER * tall
    ):
        return True
    return (
        wide <= UPRIGHT * tall
        and bx1 - bx0 <= TALLER * wide
        and abs(ax1 - bx1) <= LEVEL * wide
        and -LEVEL * wide <= ay0 - by1 <= NEXT_LETTER * wide
    )


def _lines(run: list[Path], upright: bool = False) -> list[Line]:
    x0, y0, x1, y1 = geometry.bbox_of([p for s in run for p in s.subpaths[0]])
    first, last = run[0].subpaths[0][0], run[-1].subpaths[0][0]
    horizontal = not (abs(last[1] - first[1]) > abs(last[0] - first[0]) and y1 - y0 > x1 - x0)
    horizontal = horizontal or upright
    k, sign = (0, 1) if horizontal else (1, -1)  # turned text reads up: y decreases

    # A polyline is one pen stroke: its pieces stay in one glyph.
    pieces: list[list[Path]] = []
    for s in run:
        if pieces and pieces[-1][-1].id == s.id:
            pieces[-1].append(s)
        else:
            pieces.append([s])

    glyphs: list[list[Path]] = []
    lo = hi = 0.0
    for piece in pieces:
        ends = [sign * p[k] for s in piece for p in s.subpaths[0]]
        start, end = min(ends), max(ends)
        if glyphs and lo - 0.02 <= end and start <= hi + 0.02:
            glyphs[-1] += piece
            lo, hi = min(lo, start), max(hi, end)
        else:
            glyphs.append(piece)
            lo, hi = start, end

    lines: list[list[Glyph]] = []
    prev = None
    for strokes in glyphs:
        box = geometry.bbox_of([p for s in strokes for p in s.subpaths[0]])
        start = box[0] if horizontal else -box[3]
        if prev is None or start < prev - 0.02:  # the pen went back: a new line
            lines.append([])
        lines[-1].append(Glyph(strokes, box))
        prev = start

    out = []
    for line in lines:
        bottoms = Counter(round(g.box[3] if horizontal else g.box[2], 2) for g in line)
        base = bottoms.most_common(1)[0][0]
        tops = [g.box[1] if horizontal else g.box[0] for g in line]
        out.append(Line(line, horizontal, base, max(base - t for t in tops)))
    return [line for line in out if line.height > 0]


def match(shape: Shape, shapes: list[tuple[str, Shape]]) -> str | None:
    """The character whose shape is nearest. The line's height is only an estimate (a
    bracket or a tall letter stretches it), so a few scales around it are tried."""
    key = tuple((round(a, 2), round(b, 2), round(c, 2), round(d, 2)) for (a, b), (c, d) in shape)
    table = _prepared(shapes)
    if key not in table.seen:
        table.seen[key] = _nearest(np.asarray(shape, dtype=float), table)
    return table.seen[key]


@dataclass
class _Table:
    chars: list[str]
    arrays: list[np.ndarray]
    aspects: list[float]
    lengths: list[float]
    seen: dict = field(default_factory=dict)  # shapes already read: letters repeat


_TABLES: dict[int, tuple[list, _Table]] = {}


def _prepared(shapes: list[tuple[str, Shape]]) -> _Table:
    """The table ready for matching, made once for each list of shapes."""
    entry = _TABLES.get(id(shapes))
    if entry is None or entry[0] is not shapes:  # kept alive here, so the id stays its own
        arrays = [np.asarray(known, dtype=float) for _, known in shapes]
        entry = (
            shapes,
            _Table(
                [c for c, _ in shapes],
                arrays,
                [_aspect(a) for a in arrays],
                [float(np.linalg.norm(a[:, 1] - a[:, 0], axis=1).sum()) for a in arrays],
            ),
        )
        _TABLES[id(shapes)] = entry
    return entry[1]


def _nearest(shape: np.ndarray, table: _Table) -> str | None:
    best, found = MAX_MATCH, None
    aspect = _aspect(shape)
    nearby = [
        k for k in range(len(table.arrays)) if abs(table.aspects[k] - aspect) <= MAX_ASPECT_GAP
    ]
    candidates = [k for k in nearby if abs(len(table.arrays[k]) - len(shape)) <= 4]
    scaled_shapes = []
    for scale in SCALES:
        scaled = shape * scale
        scaled_shapes.append(scaled)
        for k in candidates:
            d = _distance(scaled, table.arrays[k])
            if d < best:
                best, found = d, table.chars[k]
        if best < MAX_MATCH / 2:
            return found

    # Segment counts change with PDF curve decomposition. For weak or absent
    # matches, also try excluded shapes whose ink length fits the existing scales.
    length = float(np.linalg.norm(shape[:, 1] - shape[:, 0], axis=1).sum())
    possible = {}
    for k in nearby:
        if abs(len(table.arrays[k]) - len(shape)) <= 4 or not length:
            continue
        if not min(SCALES) <= table.lengths[k] / length <= max(SCALES):
            continue
        d = min(_distance(scaled, table.arrays[k]) for scaled in scaled_shapes)
        if d < MAX_MATCH:
            char = table.chars[k]
            possible[char] = min(d, possible.get(char, MAX_MATCH))
    strong = {char for char, d in possible.items() if d < MAX_MATCH / 2}
    if len(strong) == 1:
        return strong.pop()
    if found is None and len(possible) == 1:
        return next(iter(possible))
    return found


def _aspect(segments: np.ndarray) -> float:
    """Width over height of a glyph, which scaling does not change."""
    points = segments.reshape(-1, 2)
    width, height = np.ptp(points[:, 0]), np.ptp(points[:, 1])
    return float(np.arctan2(width, height))  # an angle: stays finite for flat glyphs


_SUPPLY_WORD = re.compile(
    r"^(?:[APD]?GND|VCC[A-Z0-9_]*|VDD[A-Z0-9_]*|VSS[A-Z0-9_]*|[+-]?\d+(?:\.\d+)?V\d*)$",
    re.I,
)


def _values_apart(line: Line, chars: list[str | None]) -> list[tuple[Line, list[str | None]]]:
    """A line that reads as parts' values or repeated supply names side by side, as
    Eagle draws neighbouring texts in turn, split into one per item: at its spaces
    where every word is a value with its unit or the same supply name, or where no
    space is left, at the one place that leaves such values or identical supply names
    either side (0.1uF2.2nF, GNDGND)."""
    words = [[0]]
    for i in range(1, len(line.glyphs)):
        prev, box = line.glyphs[i - 1].box, line.glyphs[i].box
        gap = (box[0] - prev[2]) if line.horizontal else (prev[1] - box[3])
        if gap > SPACE * line.height:
            words.append([])
        words[-1].append(i)

    def read_word(ks: list[int]) -> str:
        return by_word("".join(chars[k] or "?" for k in ks), BY_SIZE)

    def whole(ks: list[int]) -> bool:
        word = read_word(ks)
        return bool(PART_VALUE.match(word)) and any(c.isalpha() for c in word)

    def is_supply(ks: list[int]) -> bool:
        return bool(_SUPPLY_WORD.match(read_word(ks)))

    if len(words) > 1 and (
        all(whole(ks) for ks in words)
        or (len({read_word(ks) for ks in words}) == 1 and is_supply(words[0]))
    ):
        cuts = words
    elif len(words) == 1:
        ks = words[0]
        at = [k for k in range(1, len(ks)) if whole(ks[:k]) and whole(ks[k:])]
        if not at:
            at = [
                k
                for k in range(1, len(ks))
                if read_word(ks[:k]) == read_word(ks[k:]) and is_supply(ks[:k])
            ]
        cuts = [ks[: at[0]], ks[at[0] :]] if len(at) == 1 else [ks]
    else:
        cuts = [list(range(len(line.glyphs)))]
    return [
        (
            Line([line.glyphs[k] for k in ks], line.horizontal, line.base, line.height),
            [chars[k] for k in ks],
        )
        for ks in cuts
    ]


def _text(line: Line, chars: list[str | None], run: list[Path]) -> Text:
    out = ""
    for i, (glyph, char) in enumerate(zip(line.glyphs, chars, strict=True)):
        if i:
            prev = line.glyphs[i - 1].box
            gap = (glyph.box[0] - prev[2]) if line.horizontal else (prev[1] - glyph.box[3])
            if gap > SPACE * line.height:
                out += " "
        out += char or "?"
    box = geometry.bbox_of([p for g in line.glyphs for s in g.strokes for p in s.subpaths[0]])
    seq = min(s.seq for g in line.glyphs for s in g.strokes)
    angle = 0.0 if line.horizontal else 90.0
    return Text(-1, by_word(out, BY_SIZE), box, line.height, angle, run[0].stroke, seq)


def by_word(text: str, pairs: dict[str, str]) -> str:
    """Letters that only size tells from another, given as small: capital pairs, take
    the case of the rest of their word. A word may start with a capital, so its first
    letter is never made small."""
    capitals = {v: k for k, v in pairs.items()}
    words = []
    for word in text.split(" "):
        others = [c for c in word if c.isalpha() and c not in pairs and c not in capitals]
        small = sum(c.islower() for c in others) > sum(c.isupper() for c in others)
        if others:
            word = "".join(
                (capitals.get(c, c) if small and k else pairs.get(c, c)) for k, c in enumerate(word)
            )
        words.append(word)
    return " ".join(words)


@cache
def _glyphs(path) -> list[tuple[str, Shape]]:
    text = path.read_text(encoding="utf-8")
    return [
        (entry["char"], [tuple(map(tuple, seg)) for seg in shape])
        for entry in json.loads(text)
        for shape in entry["shapes"]
    ]
