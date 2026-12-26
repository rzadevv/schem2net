"""Read text drawn as strokes, such as Eagle's vector font.

Some generators draw text with a stroke font: every letter is a handful of
short lines, with no text object in the PDF. The font's letters are always drawn in
the same order and set at the same gaps, so text is first spelt: read as a chain of
letters of the table, one after another, of one size on one baseline. That needs no
space between texts, and says where one ends and the next begins.

What does not spell, as letters a PDF writer has redrawn, is read by its shapes:
strokes drawn one after another in one style are grouped into lines of text and split
into glyphs; each glyph is compared with the table in a frame set by its line's
baseline and height.
"""

import itertools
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
from schem2net.profile import font_file, learned_file
from schem2net.refdes import PART_VALUE, is_common_ref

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

# Spelling. Lengths are in text heights where not said to be in mm.
MAX_LETTER_STROKE = 12.0  # mm
TEXT_SIZES = (0.4, 12.0)  # mm
ROUNDING = 0.03  # mm a point may be off by, as PDF writers round
SLANT = 0.16  # a stroke's drift from its letter's, by its length
FIT = 0.06  # a point's distance from its letter's
SAME_SIZE = 0.04
SAME_BASE = 0.06
LETTER_GAP = (0.2, 0.5)  # between the ink of two letters of a word: 1/3, or 2/7
CELL = (0.857, 1.0)  # what a space adds to that, in the font's narrow and wide cut
NEW_TEXT = 1.2  # strokes a text must explain to be worth starting
MISFIT_COST = 4.0  # strokes for a point off by a text height
MIN_SPELT = 5  # strokes; fewer spell letters by chance
SMALL_COST = 0.05  # strokes, so that a word small or capital alike is taken as capital
DEEPEST, TALLEST = 0.4, 1.2  # how far letters reach below their baseline, and above it
DOT_RISE = 7 / 6  # how high the dots of i and j reach
GRID = 6  # steps to a text height of the grid the font's plain cut is drawn on
ON_GRID = 0.15  # steps

Segment = tuple[Point, Point]
Shape = list[Segment]


@dataclass(frozen=True)
class _Font:
    """What a font's texts are spelt from. Lengths are in text heights."""

    windows: list[tuple]
    gaps: tuple[tuple[float, float], ...]  # from a letter's edge to the next one's
    fewest: int  # strokes; fewer spell letters by chance
    alone: bool = False  # whether a single letter can be told


# KiCad's letters stand edge to edge, and a space is as wide as its own edges.
KICAD_SPACE = 16 / 21
KICAD_EDGE = 0.05
KICAD_SPACES = 4
KICAD_CAPITAL = 0.718  # a capital's height by the size KiCad's own PDFs give the text
THICK = 0.16  # by a letter's height, lines that a letter alone is not drawn with
MOST_POINTS = 32  # in a stroke of a letter
FONT_LETTERS = 20  # a page's strokes must spell so many to be taken for its text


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
    spelt_out, used = _spelt(paths, _eagle_font(font))
    texts = [text for found in spelt_out for text in _eagle_texts(*found)]
    paths = [p for p in paths if p.seq not in used]

    def characters(line: Line) -> list[str | None]:
        return [match(normalise(g, line), shapes) for g in line.glyphs]

    def spelt(line: Line) -> bool:
        chars = characters(line)
        if not line.glyphs or sum(c is not None for c in chars) < 0.8 * len(chars):
            return False
        # Outlines and arrows read as strings of signs; text is mostly letters.
        if sum(bool(c and c.isalnum()) for c in chars) < 0.5 * len(chars):
            return False
        if len(chars) == 1 and chars[0].isalpha():  # drawn thick, a contact or a cross
            strokes = line.glyphs[0].strokes
            if strokes[0].width > THICK * longest_side(line.glyphs[0].box):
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
            if spelt(line):
                continue
            if line.horizontal:
                # Numbers of one digit turned a quarter, side by side, as at pins below a part.
                turned = [_lines(glyph.strokes, upright=False) for glyph in line.glyphs]
                if all(len(ls) == 1 and all(map(_digit, characters(ls[0]))) for ls in turned):
                    for (level,) in turned:
                        spelt(level)
                continue
            # Short upright texts set one under another, as pin numbers down a
            # connector, are taller together than wide and look like one turned text.
            # Where that spells nothing, each level is read as a line of its own.
            levels = [lv for g in line.glyphs for lv in _lines(g.strokes, upright=True)]
            if not any([spelt(level) for level in levels]):
                # The halves of an 8 or a 3 drawn apart look like two letters of a turned text.
                for level in _lines(run, upright=True):
                    spelt(level)
    return texts, used


def _digit(char: str | None) -> bool:
    return char is not None and char.isdigit()


@dataclass
class _Letter:
    """A window of strokes that draws a letter of the table, in text coordinates."""

    first: int
    count: int
    char: str
    size: float
    start: float
    end: float
    base: float
    misfit: float
    reach: float  # its longer side, in text heights


def _spelt(paths: list[Path], font: _Font) -> tuple[list[tuple], set[int]]:
    """What the strokes spell in the order they are drawn: the letters of each text, the
    strokes of each letter and whether it is level. A letter alone counts only in fonts
    whose letters are told by their size, where it has that of a longer text."""
    styles: dict[tuple, list[Path]] = {}
    for s in sorted(_strokes(paths, MAX_LETTER_STROKE), key=lambda s: s.seq):
        styles.setdefault((s.stroke, round(s.width, 3)), []).append(s)
    found, alone = [], []
    for strokes in styles.values():
        if len(strokes) < font.fewest:
            continue
        ends = np.asarray([s.subpaths[0] for s in strokes], dtype=float)
        for horizontal in (True, False):
            x, y = ends[..., 0], ends[..., 1]
            turned = np.stack((x, -y) if horizontal else (-y, -x), axis=-1)
            chains = _chains(_letters(turned, font.windows), len(strokes), font.gaps)
            if font.alone:
                alone += [(horizontal, c, strokes) for c in chains if len(c) == 1]
            chains = [letters for letters in chains if len(letters) > 1]
            spelt = {a.first + k for letters in chains for a in letters for k in range(a.count)}
            for letters in chains:
                size = sum(a.count for a in letters)
                known = sum(a.char.isalnum() for a in letters)
                if size < font.fewest or known < 0.5 * len(letters) or size == len(letters):
                    continue
                if not _goes_on(letters, turned, spelt):
                    found.append((size, horizontal, letters, strokes))
    texts, used = [], set()
    sizes = {round(float(np.median([a.size for a in letters])), 2) for _, _, letters, _ in found}
    for horizontal, (letter,), strokes in alone:
        usual = any(abs(letter.size - size) < SAME_SIZE * size for size in sizes)
        if usual and letter.count > 1 and letter.char.isalnum():
            found.append((letter.count, horizontal, [letter], strokes))
    # A stroke is part of one text: the longer spelling has it.
    for _, horizontal, letters, strokes in sorted(found, key=lambda f: -f[0]):
        drawn = [strokes[a.first : a.first + a.count] for a in letters]
        seqs = {s.seq for glyph in drawn for s in glyph}
        # Nor does a letter end within a path: that is an outline's side.
        first, end = letters[0].first, letters[-1].first + letters[-1].count
        beside = {s.seq for s in strokes[max(first - 1, 0) : first] + strokes[end : end + 1]}
        if seqs.isdisjoint(used) and seqs.isdisjoint(beside):
            used |= seqs
            texts.append((letters, drawn, horizontal))
    return texts, used


def _eagle_texts(letters: list[_Letter], drawn: list[list[Path]], horizontal: bool) -> list[Text]:
    glyphs = [Glyph(g, geometry.bbox_of([p for s in g for p in s.subpaths[0]])) for g in drawn]
    size = float(np.median([a.size for a in letters]))
    base = float(np.median([a.base for a in letters]))
    line = Line(glyphs, horizontal, -base, size)
    return [
        _text(part, chars, drawn[0], by_size={})
        for part, chars in _values_apart(line, [a.char for a in letters])
    ]


def lines_apart(page: Page) -> Page:
    """The page with a path for each line. Eagle draws them so, and macOS joins those drawn
    in turn, the letters of a word among them, as pieces of one path."""

    def joined(path: Path) -> bool:
        return bool(path.stroke) and not (path.fill or path.dashed) and len(path.subpaths) > 1

    if not any(map(joined, page.paths)):
        return page
    paths, texts, seq = [], [], itertools.count()
    for item in sorted([*page.paths, *page.texts], key=lambda item: item.seq):
        if isinstance(item, Text):
            texts.append(replace(item, seq=next(seq)))
            continue
        for lines in [[sub] for sub in item.subpaths] if joined(item) else [item.subpaths]:
            paths.append(replace(item, id=len(paths), subpaths=lines, seq=next(seq)))
    return replace(page, paths=paths, texts=texts)


def in_eagles_font(page: Page) -> bool:
    """Whether the page's text is bare strokes that spell words in Eagle's font."""
    spelt, _ = _spelt(lines_apart(page).paths, _eagle_font("eagle"))
    return sum(len(letters) for letters, *_ in spelt) >= FONT_LETTERS


def printed(page: Page) -> Page | None:
    """A page of KiCad's, printed through a driver that leaves its text as bare strokes,
    with the texts they spell; None if the strokes are not of KiCad's font."""
    spelt, used = _spelt(_with_points_back(page.paths), _kicad_font())
    if sum(len(letters) for letters, *_ in spelt) < FONT_LETTERS:
        return None
    texts = []
    for letters, drawn, horizontal in spelt:
        size = max(letters, key=lambda a: a.reach).size
        text = letters[0].char
        for a, b in pairwise(letters):
            text += " " * round((b.start - a.end) / size / KICAD_SPACE) + b.char
        strokes = [s for glyph in drawn for s in glyph]
        box = geometry.bbox_of([p for s in strokes for p in s.subpaths[0]])
        angle = 0.0 if horizontal else 90.0
        ink, seq = strokes[0].stroke, strokes[0].seq
        texts.append(Text(-1, text, box, size / KICAD_CAPITAL, angle, ink, seq))
    return replace(page, paths=[p for p in page.paths if p.seq not in used], texts=texts)


def _with_points_back(paths: list[Path]) -> list[Path]:
    """The paths, with the points a printer's driver left out of the curves of KiCad's
    letters put back: it draws no point that lies almost on the line past it."""
    fonts = [_kicad_strokes(turned) for turned in (False, True)]
    tallest = float(fonts[0][2].max())
    out = []
    for path in paths:
        points = path.subpaths[0] if len(path.subpaths) == 1 else []
        box = path.bbox
        if (
            path.stroke
            and path.fill is None
            and 3 <= len(points) <= MOST_POINTS
            and longest_side(box) < tallest * TEXT_SIZES[1]
        ):
            whole = _whole_stroke(np.asarray(points, dtype=float), fonts)
            if whole is not None:
                path = replace(path, subpaths=[[(float(x), float(y)) for x, y in whole]])
        out.append(path)
    return out


def _whole_stroke(drawn: np.ndarray, fonts: list[tuple]) -> np.ndarray | None:
    """The stroke of a letter that the drawn points are some of, all of its points in the
    drawing's place and size. None if no point is missing, or no stroke has them."""
    low, extent = drawn.min(axis=0), np.ptp(drawn, axis=0)
    middle = low + extent / 2
    sides = list(pairwise(map(tuple, drawn)))
    best, found = np.inf, None
    for strokes, counts, wide, ends in fonts:
        sizes = wide @ extent / (wide**2).sum(axis=1)
        slacks = ROUNDING + FIT * sizes / 2
        far = np.hypot(*(ends * sizes[:, None, None] + middle - drawn[[0, -1]]).transpose(2, 0, 1))
        fits = (
            (counts >= len(drawn))
            & (sizes >= TEXT_SIZES[0])
            & (np.abs(extent - sizes[:, None] * wide).max(axis=1) <= slacks)
            & (far.max(axis=1) <= slacks)
        )
        for s in np.flatnonzero(fits):
            points, size, slack = strokes[s], float(sizes[s]), float(slacks[s])
            placed = points * size + middle
            away = np.hypot(*(drawn[:, None] - placed[None]).transpose(2, 0, 1))
            at, k, off = [], 0, 0.0
            for row, left in zip(away, range(len(drawn) - 1, -1, -1), strict=True):
                k += int(row[k : len(points) - left].argmin())  # in order, one each
                at.append(k)
                off = max(off, float(row[k]))
                k += 1
            if at[0] != 0 or at[-1] != len(points) - 1 or off > slack or off / size >= best:
                continue
            skipped = [
                geometry.distance_to_segment(tuple(placed[m]), side)
                for side, (a, b) in zip(sides, pairwise(at), strict=True)
                for m in range(a + 1, b)
            ]
            if max(skipped, default=0.0) <= slack:
                best, found = off / size, placed
    return None if found is None or len(found) == len(drawn) else found


@cache
def _kicad_strokes(turned: bool) -> tuple:
    """The curves of KiCad's letters as a page draws them, y down, level or reading up, each
    about its middle; and their points' number, their extents and their two ends."""
    letters = json.loads(font_file("kicad_font.json").read_text(encoding="utf-8"))
    curves = sorted({tuple(map(tuple, s)) for e in letters for s in e["strokes"] if len(s) >= 4})
    drawn = [np.asarray(s, dtype=float) * (1, -1) for s in curves]
    if turned:
        drawn = [np.stack((p[:, 1], -p[:, 0]), axis=1) for p in drawn]
    drawn = [p - (p.min(axis=0) + p.max(axis=0)) / 2 for p in drawn]
    return (
        drawn,
        np.array([len(p) for p in drawn]),
        np.array([np.ptp(p, axis=0) for p in drawn]),
        np.array([p[[0, -1]] for p in drawn]),
    )


def _goes_on(letters: list[_Letter], ends: np.ndarray, spelt: set[int]) -> bool:
    """Whether a stroke that spells nothing stands where the text's letter before or next
    would: the text holds a letter the table lacks, and is not read whole."""
    a, b = letters[0], letters[-1]
    largest = max(letters, key=lambda c: c.reach)
    size, base = largest.size, largest.base
    for k, near in ((a.first - 1, a.start), (b.first + b.count, b.end)):
        if not 0 <= k < len(ends) or k in spelt:
            continue
        (left, low), (right, high) = ends[k].min(axis=0), ends[k].max(axis=0)
        gap = near - right if k < a.first else left - near
        level = base - DEEPEST * size <= low and high <= base + TALLEST * size
        if level and abs(gap) <= size and right - left <= size:
            return True
    return False


def _letters(ends: np.ndarray, windows: list[tuple]) -> dict[int, list[_Letter]]:
    """Every letter the strokes could draw, by its first stroke. ends: (n, 2, 2)."""
    steps = ends[:, 1] - ends[:, 0]
    sx, sy = steps[:, 0].copy(), steps[:, 1].copy()  # side by side in memory

    @cache  # letters share ways, and most are ruled out by their first
    def goes(dx: float, dy: float) -> np.ndarray:
        """Which strokes go this way."""
        along = sx * dx + sy * dy
        return (along > 0) & (np.abs(sx * dy - sy * dx) <= ROUNDING + SLANT * along)

    out: dict[int, list[_Letter]] = {}
    for char, points, centred, spread, ways, (left, right) in windows:
        if len(points) > len(ends):
            continue
        fit, last = True, len(ends) - len(points) + 1
        for k, way in enumerate(ways):
            fit = goes(*way)[k : k + last] & fit
            if not fit.any():
                break
        else:
            at = np.flatnonzero(fit)
            window = ends[at[:, None] + np.arange(len(points))]
            middle = window.mean(axis=(1, 2))
            window = window - middle[:, None, None]
            size = np.maximum((window * centred).sum(axis=(1, 2, 3)) / spread, 1e-6)
            gaps = np.abs(window - size[:, None, None, None] * centred).max(axis=(1, 2, 3)) / size
            fits = (gaps < FIT + ROUNDING / size) & (TEXT_SIZES[0] < size) & (size < TEXT_SIZES[1])
            reach = np.ptp(points, axis=(0, 1)).max()
            mx, my = points.mean(axis=(0, 1))
            for i, z, (x, y), gap in zip(
                at[fits], size[fits], middle[fits], gaps[fits], strict=True
            ):
                start, end = x + (left - mx) * z, x + (right - mx) * z
                letter = _Letter(int(i), len(points), char, z, start, end, y - my * z, gap, reach)
                out.setdefault(int(i), []).append(letter)
    return out


def _chains(
    letters: dict[int, list[_Letter]], count: int, gaps: tuple[tuple[float, float], ...]
) -> list[list[_Letter]]:
    """The texts that explain the most strokes, each a run of letters that follow on."""
    # A state is (score, letter, the state before it, whether it is of the same text,
    # the text's largest letter so far, which tells its size and baseline best).
    ending: list[list[tuple]] = [[] for _ in range(count + 1)]
    best: tuple = (0.0, None, None, False, None)
    for i in range(count + 1):
        best = max([best, *ending[i]], key=lambda state: state[0])
        for b in letters.get(i, ()):
            score, before, joined, largest = best[0] - NEW_TEXT, best, False, b
            for state in ending[i]:
                if state[0] > score and _follows(state[1], b, state[4], gaps):
                    score, before, joined = state[0], state, True
                    largest = max(state[4], b, key=lambda a: a.reach)
            gain = b.count - MISFIT_COST * b.misfit - SMALL_COST * (b.char in BY_SIZE)
            ending[i + b.count].append((score + gain, b, before, joined, largest))
    texts, text = [], []
    while best[1] is not None:
        _, letter, before, joined, _ = best
        text.append(letter)
        if not joined:
            texts.append(text[::-1])
            text = []
        best = before
    return texts


def _follows(a: _Letter, b: _Letter, largest: _Letter, gaps) -> bool:
    """Whether b is the next letter of a's text, or the first after a space. The text's
    size is its largest letter's: a dot's own is mostly rounding."""
    size = largest.size
    slack = SAME_SIZE * size + 2 * ROUNDING / min(b.reach, largest.reach)
    if abs(size - b.size) > slack or abs(largest.base - b.base) > SAME_BASE * size + slack / 2:
        return False
    gap = (b.start - a.end) / size
    return any(low <= gap <= high for low, high in gaps)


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
    gaps = _gaps(a, b)

    def one_way(rows: np.ndarray) -> float:
        return max(rows.mean(), rows.max() / 2)

    return float(max(one_way(gaps.min(axis=1)), one_way(gaps.min(axis=0))))


def _gaps(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """How far each segment of a is from each of b, whichever way they were drawn."""
    # Compute endpoint distances together, then compare each segment pair in
    # both directions. The compiled kernel avoids four broadcast temporaries.
    ends = cdist(a.reshape(-1, 2), b.reshape(-1, 2))
    same = np.maximum(ends[::2, ::2], ends[1::2, 1::2])
    flipped = np.maximum(ends[::2, 1::2], ends[1::2, ::2])
    return np.minimum(same, flipped)


def _strokes(paths: list[Path], longest: float = MAX_STROKE) -> list[Path]:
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
        if not pairs or not all(0 < geometry.distance(a, b) < longest for a, b in pairs):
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


def _lines(run: list[Path], upright: bool | None = None) -> list[Line]:
    x0, y0, x1, y1 = geometry.bbox_of([p for s in run for p in s.subpaths[0]])
    first, last = run[0].subpaths[0][0], run[-1].subpaths[0][0]
    horizontal = not (abs(last[1] - first[1]) > abs(last[0] - first[0]) and y1 - y0 > x1 - x0)
    horizontal = horizontal if upright is None else upright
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
    segments: np.ndarray  # of all shapes, end to end
    starts: np.ndarray  # where each shape's begin
    counts: np.ndarray
    aspects: np.ndarray
    lengths: np.ndarray
    seen: dict = field(default_factory=dict)  # shapes already read: letters repeat


_TABLES: dict[int, tuple[list, _Table]] = {}


def forget() -> None:
    """Drop the shapes remembered from the last file, so that a reading depends on its
    own file alone: shapes are remembered rounded, and two that round alike can differ."""
    for _, table in _TABLES.values():
        table.seen.clear()


def _prepared(shapes: list[tuple[str, Shape]]) -> _Table:
    """The table ready for matching, made once for each list of shapes."""
    entry = _TABLES.get(id(shapes))
    if entry is None or entry[0] is not shapes:  # kept alive here, so the id stays its own
        arrays = [np.asarray(known, dtype=float) for _, known in shapes]
        entry = (
            shapes,
            _Table(
                [c for c, _ in shapes],
                np.concatenate(arrays),
                np.cumsum([0, *map(len, arrays[:-1])]),
                np.asarray([len(a) for a in arrays]),
                np.asarray([_aspect(a) for a in arrays]),
                np.asarray([np.linalg.norm(a[:, 1] - a[:, 0], axis=1).sum() for a in arrays]),
            ),
        )
        _TABLES[id(shapes)] = entry
    return entry[1]


def _nearest(shape: np.ndarray, table: _Table) -> str | None:
    best, found = MAX_MATCH, None
    near = np.abs(table.aspects - _aspect(shape)) <= MAX_ASPECT_GAP
    alike = np.abs(table.counts - len(shape)) <= 4
    candidates = np.flatnonzero(near & alike)
    tried = []
    for scale in SCALES:
        tried.append(_distances(shape * scale, table))
        if len(candidates):
            k = candidates[np.argmin(tried[-1][candidates])]
            if tried[-1][k] < best:
                best, found = tried[-1][k], table.chars[k]
        if best < MAX_MATCH / 2:
            return found

    # Segment counts change with PDF curve decomposition. For weak or absent
    # matches, also try excluded shapes whose ink length fits the existing scales.
    length = float(np.linalg.norm(shape[:, 1] - shape[:, 0], axis=1).sum())
    possible: dict[str, float] = {}
    if length:
        stretch = table.lengths / length
        fits = (min(SCALES) <= stretch) & (stretch <= max(SCALES))
        closest = np.min(tried, axis=0)
        for k in np.flatnonzero(near & ~alike & fits & (closest < MAX_MATCH)):
            char = table.chars[k]
            possible[char] = min(closest[k], possible.get(char, MAX_MATCH))
    strong = {char for char, d in possible.items() if d < MAX_MATCH / 2}
    if len(strong) == 1:
        return strong.pop()
    if found is None and len(possible) == 1:
        return next(iter(possible))
    return found


def _distances(shape: np.ndarray, table: _Table) -> np.ndarray:
    """distance() of a shape to every one of the table, at once."""
    gaps = _gaps(shape, table.segments)
    there = np.minimum.reduceat(gaps, table.starts, axis=1)  # each stroke's nearest in each
    back = gaps.min(axis=0)
    return np.maximum.reduce(
        [
            there.mean(axis=0),
            there.max(axis=0) / 2,
            np.add.reduceat(back, table.starts) / table.counts,
            np.maximum.reduceat(back, table.starts) / 2,
        ]
    )


def _window(char: str, points: np.ndarray, edges: tuple[float, float]) -> tuple:
    """A letter ready for spelling: its points, about their middle too, their spread, the
    way of each stroke, and its edges."""
    centred = points - points.mean(axis=(0, 1))
    steps = points[:, 1] - points[:, 0]
    ways = steps / np.linalg.norm(steps, axis=1)[:, None]
    return char, points, centred, float((centred**2).sum()), ways.tolist(), edges


@cache
def _kicad_font() -> _Font:
    windows = [
        _window(
            letter["char"],
            np.asarray([pair for s in letter["strokes"] for pair in pairwise(s)], dtype=float),
            (letter["left"], letter["right"]),
        )
        for letter in json.loads(font_file("kicad_font.json").read_text(encoding="utf-8"))
        if letter["strokes"]
    ]
    spaces = [n * KICAD_SPACE for n in range(KICAD_SPACES + 1)]
    return _Font(
        windows, tuple((s - KICAD_EDGE, s + KICAD_EDGE) for s in spaces), fewest=3, alone=True
    )


@cache
def _eagle_font(font: str) -> _Font:
    windows = []
    for char, shape in _glyphs(learned_file(f"{font}_font.json")):
        points = np.asarray(shape, dtype=float)
        # The table's unit is its line's tallest ink. In a line with an i or a j that is
        # their dot, so its letters are kept too small: put right, they are on the grid.
        # A capital of full height is right as it is.
        full = char.isupper() and points[..., 1].max() > (1 + 1 / DOT_RISE) / 2
        if not full and not _on_grid(points) and _on_grid(points * DOT_RISE):
            points = points * DOT_RISE
        if not np.ptp(points[..., 0]):  # an upright line, left of a cross
            continue
        ink = (points[..., 0].min(), points[..., 0].max())
        windows.append(_window(char, points, ink))
    low, high = LETTER_GAP
    space = (low + CELL[0], high + CELL[1])
    return _Font(windows, (LETTER_GAP, space), fewest=MIN_SPELT)


def _on_grid(points: np.ndarray) -> bool:
    return bool(np.abs(points * GRID - np.round(points * GRID)).max() < ON_GRID)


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
        or all(is_common_ref(read_word(ks)) for ks in words)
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


def _text(
    line: Line, chars: list[str | None], run: list[Path], by_size: dict[str, str] = BY_SIZE
) -> Text:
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
    return Text(-1, by_word(out, by_size), box, line.height, angle, run[0].stroke, seq)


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
