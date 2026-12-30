"""Stage 6: find pins and group symbol graphics into symbols.

A pin is a straight line with one end on its symbol's body and the other end
free. The free end is where it connects. Symbols are groups of graphics that
touch, but never through a pin's free end, so a power symbol placed directly
on a resistor pin stays a separate symbol.
"""

import bisect
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import pairwise

import numpy as np

from schem2net import designators, fields, geometry, roles
from schem2net.geometry import GridIndex, Segment, UnionFind, contains, dot, grown, longest_side
from schem2net.primitives import BBox, Point
from schem2net.profile import Profile, learned_file
from schem2net.refdes import PART_VALUE, is_common_ref, split_ref
from schem2net.scene import Scene, Shape, labels_on_tips, recover_labels

BUBBLE = 2.0  # mm, the widest circle on an inverted pin
TOUCH = 0.03  # mm, on top of half the stroke widths
HALF_GAP = 6.0  # mm between the two halves of a capacitor-like symbol
INWARD_PINS = 4  # leads drawn within their part's box, enough to show they are its pins
LEAD_STUB = 0.4  # of a lead's length, the most its part's drawing goes straight on
WIDTH_ROUNDING = 0.02  # mm by which the widths of a page's pins differ
PIECE_GAP = 2.6  # mm between pieces of one drawn symbol
SIGN_WIDTH = (1.5, 8.0)  # mm; the widest bar of a ground sign
PIECE_MAX_SIZE = 50.0  # mm; larger drawings without pins are frames and borders
FRAME_HOLDS = 3  # a drawing holding this many symbols is a frame
FRAME_MIN_SIZE = 100.0  # mm, both ways; a frame spans most of the page
EDGE_PIN_LENGTH = 2.54  # mm; how far out a pin with no line is laid along its wire
EDGE_PIN_GAP = 0.5  # mm from a drawn pin within which a wire end is that pin's
FLAG_SIZE = 10.0  # mm; a closed outline smaller than this may be a port flag
FLAG_POINTS = 8  # at most; a contact's ring has more
LABEL_ON_TIP = 1.0  # mm from a pin's tip to the text of a label set on it
PAD_SIZE = 5.0  # mm; a filled outline smaller than this may be a pad a pin leaves
BRIDGE_STEPS = 10  # points along a line tested for lying in a pad
BODY_OVER_FLAG = 3.0  # a body is this many times the size of a flag on a pin's tip
BIT_SIZE = 4.0  # mm; pinless pieces smaller than this may be bits of a neighbour
NAME_REACH = 3.0  # mm from a part to its designator
BIT_GAP = 0.8  # mm between such a bit and the piece drawn next to it
CROSS_LENGTHS = 1.5  # the strokes of a cross mark are about as long as each other
CROSS_MIDDLE = 0.2  # and meet within this share of their length of both middles
SAME_SIZE = 0.1  # mm by which contacts drawn alike may differ once printed
MIN_BOX = 1.0  # mm; narrower pinless pieces are lines, not boxes
ENTER_DEPTH = 2.54  # mm a pin crossing into a box ends inside its edge
DRAWN_TOGETHER_GAP = 5.0  # mm between a body and pins drawn with it
DRAWN_TOGETHER_SEQ = 3  # drawing steps between a body and pins drawn with it
DASH_VARIATION = 1.15  # maximum length/gap ratio in a regular dashed body edge
MARK_SIZE = (0.5, 3.5)  # mm across the ring or diamond of a test point
MARK_NAME_GAP = 4.0  # mm from it to its designator
BETWEEN_MAX = 60  # shapes drawn between two of a piece's own, when looking for its other pieces

# A group the rules made stays whole where a learned model links its shapes this surely.
GROUP_LINK = 0.5
LINK_BATCH = 20_000  # pairs judged at once
GROUP_REACH = 1.0  # mm between shapes for a pair the model judges, or
GROUP_STEPS, GROUP_STEP_REACH = 6, 5.0  # drawing steps apart within this many mm
GROUPS_FILE = "groups.npz"


@dataclass(slots=True)
class Pin:
    shape: int
    line: Segment  # from the body to the connection point
    number: str | None = None
    # How the number was found: the file's own "label", read beside the pin, counted along a
    # "row" from its marks, its "name", a "library" symbol, a diode's "pad names", or,
    # where the drawing shows none, the diode's "polarity", a transistor's "role" or
    # the pin's "position".
    how: str | None = None
    name: str | None = None  # drawn beside a pin that shows no pad number, or its role

    @property
    def at(self) -> Point:
        return self.line[1]


@dataclass
class Symbol:
    shapes: list[int]
    bbox: BBox
    pins: list[Pin] = field(default_factory=list)
    body: BBox | None = None  # graphics without pins
    ref: str | None = None
    unit: str | None = None
    value: str | None = None
    power: str | None = None  # net name, for power symbols
    power_hidden: bool = False  # no name was read: use the generator's usual one
    anchors: list[Point] = field(default_factory=list)  # where a power symbol connects
    power_ambiguous: bool = False  # an unread name on a bare tee could be another supply


def find(
    scene: Scene,
    profile: Profile,
    labelled: Callable[[list[Symbol]], list[Symbol]] | None = None,
) -> list[Symbol]:
    """The page's named symbols. `labelled` names them by labels the file itself holds."""
    index = GridIndex(boxes=(s.bbox for s in scene.shapes))

    signs, stems = (
        _signs_on_pins(scene, index, profile) if profile.fields_follow_symbol else ({}, {})
    )
    pins = _find_pins(scene, index, profile, signs, stems)
    apart = _text_seqs(scene, profile) if profile.fields_follow_symbol else None
    symbols = _merge_halves(_group(scene, index, pins, apart, profile.flags_on_pins, signs))
    runs = Runs(symbols, scene, profile, signs) if profile.fields_follow_symbol else None
    if runs:
        symbols = _without_frames(runs.join_pieces(symbols))
    else:  # a frame spans all the drawing: gone first, so no piece joins it
        symbols = _join_drawn_together(_without_frames(symbols), scene, profile)
    if profile.learned_grouping and (
        model := roles.forest(learned_file(GROUPS_FILE), profile.name)
    ):
        symbols = _split_unlinked(symbols, scene, model, pins)
    symbols = [part for s in symbols for part in _side_by_side(s, scene)]
    if profile.labels_in_outlines and profile.labels_on_wires:
        bodies = [grown(s.bbox, TOUCH) for s in symbols]
        recover_labels(scene, bodies, profile)
        labels_on_tips(scene, [p.at for s in symbols for p in s.pins], bodies, profile)
    if profile.pins_at_body_edge:
        _add_edge_pins(symbols, scene, profile if profile.pinless_at_body_edge else None)
    _drop_inner_pins(symbols, scene)
    _drop_tbar_pins(symbols, scene)
    fields.annotate(symbols, scene, profile, runs)
    symbols = _join_dashed_bodies(symbols, scene, profile)
    kept = [s for s in symbols if s.ref or s.power]
    found = _drawn_over(symbols, scene, lambda: designators.likelihood(scene, kept, runs, profile))
    if labelled:
        found = labelled(found)
    scene.nameless = [[p.at for p in s.pins] for s in found if s.pins and not (s.ref or s.power)]
    found = [s for s in found if s.ref or s.power]
    # The file's own labels, where it holds them, list every part.
    return found if labelled else found + _test_points(found, scene)


def _test_points(symbols: list[Symbol], scene: Scene) -> list[Symbol]:
    """The test points drawn as a small ring or diamond centred on a wire, by a free TP
    designator: their one pin has no length, so no line shows it."""
    drawn = {i for s in symbols for i in s.shapes}
    named = {s.ref for s in symbols}
    wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in scene.wires))
    marks: dict[tuple, Shape] = {}  # one for each place: a ring's fill may be drawn apart
    for shape in scene.shapes:
        centre = geometry.center(shape.bbox)
        if (
            shape.id not in drawn
            and shape.closed
            and MARK_SIZE[0] <= longest_side(shape.bbox) <= MARK_SIZE[1]
            and _on_wire(centre, scene.wires, wires)
        ):
            marks.setdefault(tuple(round(v, 1) for v in centre), shape)
    free = {
        ref: t
        for t in scene.fields
        if (match := split_ref(t.text))
        and match[1] == "TP"
        and (ref := match[1] + match[2]) not in named
    }
    refs = list(free)
    rings = list(marks.values())
    near = [
        (gap, k, j)
        for k, shape in enumerate(rings)
        for j, ref in enumerate(refs)
        if (gap := geometry.bbox_gap(shape.bbox, free[ref].bbox)) <= MARK_NAME_GAP
    ]
    found = []
    for k, j in geometry.best_pairs(near, 2 * MARK_NAME_GAP):
        shape, centre = rings[k], geometry.center(rings[k].bbox)
        pin = Pin(shape.id, (centre, centre), number="1", how="position")
        found.append(Symbol([shape.id], shape.bbox, [pin], shape.bbox, ref=refs[j]))
    return found


def _drop_inner_pins(symbols: list[Symbol], scene: Scene) -> None:
    """Drop unwired lines without a number that end inside their part once its pieces are
    joined, such as the arrow in a transistor, where other pins stick out."""
    wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in scene.wires))
    for symbol in symbols:
        if len(symbol.pins) < 3:
            continue
        leads = {p.shape for p in symbol.pins}
        body = [scene.shapes[i] for i in symbol.shapes if i not in leads]
        inner = {id(p) for p in symbol.pins if _in_body(p, body, scene)}
        if len(symbol.pins) - len(inner) > 1:
            symbol.pins = [
                p
                for p in symbol.pins
                if id(p) not in inner
                or _on_wire(p.at, scene.wires, wires)
                or fields.number_printed(p, scene)
            ]


def _drop_tbar_pins(symbols: list[Symbol], scene: Scene) -> None:
    """Drop unwired opposing collinear pin pairs meeting a perpendicular line, a pin or the
    stem one goes on from: split T-bars, as a capacitor's plate drawn in two halves."""
    wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in scene.wires))
    for symbol in symbols:
        pins = symbol.pins
        if len(pins) < 3:
            continue
        unwired = {id(p) for p in pins if not _on_wire(p.at, scene.wires, wires)}
        lines = [scene.shapes[i].points for i in symbol.shapes]
        stems = [(a, b) for ends in lines if len(ends) == 2 for a, b in (ends, ends[::-1])]
        drop: set[int] = set()
        for i, a in enumerate(pins):
            if id(a) not in unwired:
                continue
            ua = geometry.unit(*a.line)
            for b in pins[i + 1 :]:
                if id(b) not in unwired:
                    continue
                if geometry.distance(a.line[0], b.line[0]) > 0.15:
                    continue
                ub = geometry.unit(*b.line)
                if geometry.dot(ua, ub) >= -0.99:
                    continue
                if any(
                    geometry.distance(a.line[0], stem[0]) <= 0.15
                    and abs(geometry.dot(ua, geometry.unit(*stem))) < 0.05
                    for stem in stems + [c.line for c in pins]
                ):
                    drop.add(id(a))
                    drop.add(id(b))
        if drop:
            symbol.pins = [p for p in pins if id(p) not in drop]


def _join_dashed_bodies(symbols: list[Symbol], scene: Scene, profile: Profile) -> list[Symbol]:
    """Sections of one outline separated by matching dashed sides are one body.

    Both sides must continue between equally wide bodies, with at least three
    regular dashes per side. A lone dashed annotation cannot join components.
    """
    bodies = [
        s
        for s in symbols
        if s.pins and s.shapes and not s.power and s.body and min(_sides(s.body)) > MIN_BOX
    ]
    index = GridIndex()
    for shape in scene.shapes:
        if len(shape.points) == 2 and not shape.filled:
            index.add(shape.id, shape.bbox)
    joined = UnionFind()
    for k in range(len(symbols)):
        joined.find(k)
    owner = {i: k for k, s in enumerate(symbols) for i in s.shapes}

    def dashes(axis, cross, lo, hi):
        ends = ((lo, cross), (hi, cross)) if axis == 0 else ((cross, lo), (cross, hi))
        found = []
        for i in index.within(grown(geometry.bbox_of(ends), TOUCH)):
            if i not in owner:
                continue  # frames and other discarded graphics have no symbol
            shape = scene.shapes[i]
            a, b = sorted(p[axis] for p in shape.points)
            if (
                lo + TOUCH < a < b < hi - TOUCH
                and all(abs(p[1 - axis] - cross) <= TOUCH for p in shape.points)
                and not symbols[owner[i]].pins
                and not symbols[owner[i]].power
            ):
                found.append((a, b, i))
        found.sort()
        if len(found) < 3:
            return []
        lengths = [b - a for a, b, _ in found]
        gaps = [found[0][0] - lo, hi - found[-1][1]]
        gaps += [b[0] - a[1] for a, b in pairwise(found)]
        if (
            min(gaps) <= TOUCH
            or max(gaps) > min(lengths)
            or max(lengths) > DASH_VARIATION * min(lengths)
            or max(gaps) > DASH_VARIATION * min(gaps)
        ):
            return []
        return found

    for k, a in enumerate(bodies):
        for b in bodies[k + 1 :]:
            for axis in (0, 1):
                cross = 1 - axis
                if any(abs(a.body[j] - b.body[j]) > TOUCH for j in (cross, cross + 2)):
                    continue
                first, last = sorted((a, b), key=lambda s: s.body[axis])
                lo, hi = first.body[axis + 2], last.body[axis]
                if not TOUCH < hi - lo < min(_sides(first.body) + _sides(last.body)):
                    continue
                left = dashes(axis, a.body[cross], lo, hi)
                right = dashes(axis, a.body[cross + 2], lo, hi)
                if not left or len(left) != len(right):
                    continue
                if any(
                    abs(u - v) > TOUCH
                    for dash, other in zip(left, right, strict=True)
                    for u, v in zip(dash[:2], other[:2], strict=True)
                ):
                    continue
                strokes = [scene.shapes[i] for _, _, i in left + right]
                if len({s.color for s in strokes}) > 1 or max(
                    s.width for s in strokes
                ) > DASH_VARIATION * min(s.width for s in strokes):
                    continue
                together = [owner[a.shapes[0]], owner[b.shapes[0]], *[owner[s.id] for s in strokes]]
                for i in together[1:]:
                    joined.union(together[0], i)
    groups = {}
    for k, s in enumerate(symbols):
        groups.setdefault(joined.find(k), []).append(s)
    out = []
    for parts in groups.values():
        if len(parts) == 1:
            out.extend(parts)
            continue
        whole = _combine(parts)
        # The reference for an outlined part sits beyond the whole outline.
        # Labels along a section's pins must not become component references.
        axis = (
            0
            if _sides(whole.body)[0] > max(_sides(p.body)[0] for p in parts if p.body) + TOUCH
            else 1
        )
        names = [
            (part, t)
            for part in parts
            if part.ref
            for t in scene.fields
            if t.text.strip() == part.ref
            and (t.bbox[axis + 2] < part.bbox[axis] or t.bbox[axis] > part.bbox[axis + 2])
        ]
        if len({part.ref for part, _ in names}) != 1 or not all(
            t.bbox[axis + 2] < whole.bbox[axis] or t.bbox[axis] > whole.bbox[axis + 2]
            for _, t in names
        ):
            out.extend(parts)
            continue
        source = names[0][0]
        whole.ref, whole.unit, whole.value = source.ref, source.unit, source.value
        taken = {id(t) for _, t in names}
        for pin in whole.pins:
            pin.number = pin.how = pin.name = None
        fields._number_pins([whole], scene, profile, taken)
        out.append(whole)
    return out


def _side_by_side(symbol: Symbol, scene: Scene) -> list[Symbol]:
    """Two-pin parts drawn alike and touching, row by row, with a designator for each: the
    capacitors or pull-ups of a column. A resistor network drawn so has one name."""
    pins = symbol.pins
    if len(pins) < 4 or len(pins) % 2:
        return [symbol]
    across = 1 if geometry.is_horizontal(pins[0].line) else 0
    if any(geometry.is_horizontal(p.line) != bool(across) for p in pins):
        return [symbol]
    rows: dict[float, list[Pin]] = {}
    for pin in sorted(pins, key=lambda p: p.at[across]):
        at = next((r for r in rows if abs(pin.at[across] - r) <= TOUCH), pin.at[across])
        rows.setdefault(at, []).append(pin)
    # Several networks show pins called R1, R2; a designator is on the page once.
    times = Counter(t.text for t in scene.fields if is_common_ref(t.text))
    names = {
        t.text
        for t in scene.fields
        if times[t.text] == 1 and geometry.bbox_gap(t.bbox, symbol.bbox) <= NAME_REACH
    }
    if any(len(pair) != 2 for pair in rows.values()) or len(names) < len(rows):
        return [symbol]
    half = min(b - a for a, b in pairwise(rows)) / 2 + TOUCH
    own = {p.shape for p in pins}
    drawn: dict[float, dict[tuple, int]] = {row: {} for row in rows}  # by place from the axis
    left = {i: scene.shapes[i].bbox for i in symbol.shapes if i not in own}
    used: set[int] = set()
    for row, held in drawn.items():
        for i, box in left.items():
            if abs((box[across] + box[across + 2]) / 2 - row) <= half:
                place = (round(v - row * (k % 2 == across), 1) + 0.0 for k, v in enumerate(box))
                held.setdefault((len(scene.shapes[i].points), *place), i)
                used.add(i)
    alike = {frozenset(held) for held in drawn.values()}
    if len(alike) != 1 or not alike.pop() or used != left.keys():
        return [symbol]
    out = []
    for row, pair in rows.items():
        body = geometry.union_bboxes(scene.shapes[i].bbox for i in drawn[row].values())
        box = geometry.union_bboxes([body, *(geometry.bbox_of(p.line) for p in pair)])
        out.append(Symbol([*drawn[row].values(), *(p.shape for p in pair)], box, pair, body))
    return out


def _drawn_over(symbols: list[Symbol], scene: Scene, chances) -> list[Symbol]:
    """A part drawn several times over itself, as alternative parts for one place, with a
    name for each stacked by its own: one part per name, on the same pins. A name is a
    text the designator model, `chances()`, finds likely, or of the usual form where no
    model was learned."""
    # A part's value is no name, though a printer that draws everything twice writes
    # it by its designator.
    references = {s.ref for s in symbols if s.ref}
    claimed = references | {s.value for s in symbols if s.value}
    written: dict[str, list] = {}
    for t in scene.fields:
        written.setdefault(t.text.strip(), []).append(t)
    out, likely = list(symbols), None
    for symbol in symbols:
        if not symbol.ref or symbol.power or not symbol.shapes:
            continue
        times = min(scene.shapes[i].copies for i in symbol.shapes)
        own = written.get(symbol.ref)
        if times < 2 or not own:
            continue
        here = min(own, key=lambda t: geometry.bbox_gap(t.bbox, symbol.bbox))
        stacked = [
            t
            for t in _stacked(here, scene.fields, references)
            if all(
                geometry.bbox_gap(t.bbox, symbol.body or symbol.bbox)
                <= geometry.bbox_gap(t.bbox, other.body) + TOUCH
                for other in symbols
                if other is not symbol and other.body and other.pins and not other.power
            )
        ]
        # A complete column of related names accounts for every drawing copy.
        # Values may have taken one of these names before the copies were restored.
        names = [here, *stacked]
        stems = {t.text.strip().split("_", 1)[0] for t in names}
        complete = (
            len(names) == times
            and len({t.text.strip() for t in names}) == times
            and len(stems) == 1
            and all("_" in t.text and fields._name_like(t.text.strip()) for t in names)
            and all(geometry.bbox_gap(t.bbox, symbol.body or symbol.bbox) > 0 for t in names)
            and all(
                t.text.strip() not in claimed or t.text.strip() == symbol.value for t in stacked
            )
        )
        if stacked and likely is None:
            likely = chances() or {}
        stacked = [
            t
            for t in stacked
            if complete
            or (
                t.text.strip() not in claimed
                and (
                    likely.get(id(t), 0.0) >= fields.WORD_FLOOR if likely else is_common_ref(t.text)
                )
            )
        ]
        for text in stacked[: times - 1]:
            name = text.text.strip()
            pins = [replace(p) for p in symbol.pins]
            out.append(Symbol(symbol.shapes, symbol.bbox, pins, body=symbol.body, ref=name))
            claimed.add(name)
            references.add(name)
            if symbol.value == name:
                symbol.value = None
    return out


def _stacked(text, texts, claimed: set[str]) -> list:
    """Unclaimed texts of one size and colour written in a column with this one, a line
    apart, nearest first."""
    alike = [
        t
        for t in texts
        if t is not text
        and t.color == text.color
        and abs(t.size - text.size) <= 0.1 * text.size
        and abs(t.bbox[0] - text.bbox[0]) <= 0.5
    ]
    out, top, bottom = [], text.bbox[1], text.bbox[3]
    while True:
        gaps = [
            (min(g for g in (top - t.bbox[3], t.bbox[1] - bottom) if g >= 0), k)
            for k, t in enumerate(alike)
            if t not in out and (top - t.bbox[3] >= 0 or t.bbox[1] - bottom >= 0)
        ]
        gap, k = min(gaps, default=(None, None))
        if gap is None or gap > 1.5 * text.size:
            break
        out.append(alike[k])
        top, bottom = min(top, alike[k].bbox[1]), max(bottom, alike[k].bbox[3])
    return [
        t for t in out if t.text.strip() not in claimed and not PART_VALUE.match(t.text.strip())
    ]


def _split_unlinked(
    symbols: list[Symbol], scene: Scene, model, candidates: dict[int, Pin] | None = None
) -> list[Symbol]:
    """Each group split where the learned model links none of its shapes across: two
    parts drawn touching, as a supply sign set on a part's pin, are two."""
    pins = {p.shape: p.line for s in symbols for p in s.pins}
    owner = {i: k for k, s in enumerate(symbols) for i in s.shapes}
    # A reconstructed pin is one object even when its lines were drawn apart.
    # Keep only candidates that survived grouping as real pins.
    for i, pin in (candidates or {}).items():
        if pin.shape in pins and owner.get(i) == owner.get(pin.shape):
            pins[i] = pin.line
    # The shapes linked with each shape, itself among them: one set, shared by them all.
    linked = {i: {i} for i in owner}

    def link(i: int, j: int) -> None:
        few, many = sorted((linked[i], linked[j]), key=len)
        if few is not many:
            many |= few
            linked.update(dict.fromkeys(few, many))

    for i, pin in (candidates or {}).items():
        if i in pins and owner.get(i) == owner.get(pin.shape):
            link(i, pin.shape)
    seqs = [t.seq for t in scene.fields]
    group = [set(s.shapes) for s in symbols]
    # In batches, leaving out pairs earlier ones already linked: they cannot change which
    # shapes are linked, and a group of thousands of shapes has millions of pairs.
    judged, batch = set(), set()

    def judge() -> None:
        pairs = sorted((i, j) for i, j in batch if linked[i] is not linked[j])
        judged.update(pairs)
        batch.clear()
        if pairs:
            rows = np.array([pair_features(scene, pins, i, j, seqs) for i, j in pairs])
            for (i, j), p in zip(pairs, designators.probability(model, rows), strict=True):
                if p >= GROUP_LINK:
                    link(i, j)

    for i, near in _near(scene):
        if i not in owner:
            continue
        for j in (near & group[owner[i]]) - linked[i]:
            pair = (min(i, j), max(i, j))
            if pair not in judged:
                batch.add(pair)
        if len(batch) >= LINK_BATCH:
            judge()
    judge()
    # No pin is a part without the body it starts from. A sign's stem may end on a port flag,
    # an outline of five corners, that lies beside it.
    for i, (inner, _) in pins.items():
        if linked[i] <= pins.keys():
            for j in group[owner[i]] - pins.keys():
                shape = scene.shapes[j]
                sides = list(geometry.segments(shape.points))
                gap = min(geometry.distance_to_segment(inner, side) for side in sides)
                if gap <= shape.width + TOUCH and not (shape.closed and len(sides) == 5):
                    link(i, j)
    out = []
    for symbol in symbols:
        pieces: dict[int, list[int]] = {}
        for i in symbol.shapes:
            pieces.setdefault(id(linked[i]), []).append(i)
        if len(pieces) == 1:
            out.append(symbol)
            continue
        for shapes in pieces.values():
            body = [scene.shapes[i].bbox for i in shapes if i not in pins]
            out.append(
                Symbol(
                    sorted(shapes),
                    geometry.union_bboxes(scene.shapes[i].bbox for i in shapes),
                    [p for p in symbol.pins if p.shape in shapes],
                    body=geometry.union_bboxes(body) if body else None,
                )
            )
    return out


def near_pairs(scene: Scene) -> list[tuple[int, int]]:
    """Pairs of shapes the grouping model judges: close together, or drawn a few steps
    apart and near."""
    return sorted({(min(i, j), max(i, j)) for i, near in _near(scene) for j in near if i != j})


def _near(scene: Scene) -> Iterator[tuple[int, set[int]]]:
    """Each shape with those drawn a few steps after it and near, then each with those
    close to it, which may include itself."""
    by_seq = sorted(scene.shapes, key=lambda s: s.seq)
    for k, s in enumerate(by_seq):
        after = by_seq[k + 1 : k + 1 + GROUP_STEPS]
        yield s.id, {t.id for t in after if geometry.bbox_gap(s.bbox, t.bbox) <= GROUP_STEP_REACH}
    index = GridIndex(cell=2.0, boxes=(s.bbox for s in scene.shapes))
    for s in scene.shapes:
        yield s.id, index.within(grown(s.bbox, GROUP_REACH))


def pair_features(scene: Scene, pins: dict, i: int, j: int, seqs: list[int]) -> list[float]:
    """What the grouping model sees of two shapes: how close, how they touch, how far
    apart they were drawn and with how many texts between, and what each is."""
    a, b = scene.shapes[i], scene.shapes[j]
    ends_a, ends_b = (a.points[0], a.points[-1]), (b.points[0], b.points[-1])
    lo, hi = sorted((a.seq, b.seq))

    def tip_on(pin: int, other: Shape) -> bool:
        line = pins.get(pin)
        return line is not None and min(geometry.distance(line[1], q) for q in other.points) <= 0.1

    return [
        min(_reach(a, b), _reach(b, a)),
        min(geometry.distance(p, q) for p in ends_a for q in ends_b),
        abs(a.seq - b.seq),
        bisect.bisect_left(seqs, hi) - bisect.bisect_right(seqs, lo),  # seqs are sorted
        float(a.color == b.color),
        min(a.width, b.width) / max(a.width, b.width, 1e-6),
        geometry.distance(a.bbox[:2], a.bbox[2:]),
        geometry.distance(b.bbox[:2], b.bbox[2:]),
        float(a.closed),
        float(b.closed),
        float(i in pins),
        float(j in pins),
        float(tip_on(i, b) or tip_on(j, a)),
        len(a.points),
        len(b.points),
    ]


def _reach(a: Shape, b: Shape) -> float:
    """How far the points of one shape lie from the other's lines, at the closest."""
    segs = list(geometry.segments(b.points)) or [(b.points[0], b.points[0])]
    return min(geometry.distance_to_segment(p, s) for p in a.points for s in segs)


_POWER_LABEL = re.compile(
    r"^(?:[APD]?GND|GND[A-Z0-9_]*|VCC[A-Z0-9_]*|VDD[A-Z0-9_]*|VSS[A-Z0-9_]*|VBAT|VBUS|[+-]?\d+(?:\.\d+)?V\d*)$",
    re.I,
)


def _text_seqs(scene: Scene, profile: Profile) -> list[int]:
    """Where the texts that end one symbol's drawing are drawn: its fields, and the
    names of flags where each is drawn right after its flag."""
    labels = scene.label_seqs if profile.labels_follow_flags else []
    return sorted([t.seq for t in scene.fields] + labels)


def _crossed_interior(line: Shape, scene: Scene, index: GridIndex) -> bool:
    """Whether a two-point line passes through the middle of another shape in the body."""
    a, b = line.points
    length = geometry.distance(a, b)
    if length <= 0.4:
        return False
    dx, dy = b[0] - a[0], b[1] - a[1]
    for j in index.near(geometry.center(line.bbox), length / 2 + 0.5):
        if j == line.id:
            continue
        other = scene.shapes[j]
        for c, d in geometry.segments(other.points):
            ex, ey = d[0] - c[0], d[1] - c[1]
            denom = dx * ey - dy * ex
            if abs(denom) < 1e-6:
                continue
            t = ((c[0] - a[0]) * ey - (c[1] - a[1]) * ex) / denom
            u = ((c[0] - a[0]) * dy - (c[1] - a[1]) * dx) / denom
            if -1e-4 <= u <= 1.0 + 1e-4 and 0.15 < t * length < length - 0.15:
                return True
    return False


def _signs_on_pins(
    scene: Scene, index: GridIndex, profile: Profile
) -> tuple[dict[int, int], dict[int, Pin]]:
    """The lines of ground signs and supply bars set straight on a pin's tip, with no wire
    between: a stem and three bars or more that shrink away from it, or one bar with a
    name beyond it, in the colour of ports. With no text between it and the part drawn
    next, a sign would pass for a piece of it. Returns the sign each line is of, by
    its stem, and each stem as the sign's pin."""
    pin_colours = profile.colors.get("pin", frozenset())
    straight = {
        s.id: s
        for s in scene.shapes
        if len(s.points) == 2 and geometry.is_axis_aligned(tuple(s.points))
    }
    # Where a pin has its wire at one end, an earth at the other is drawn inside its part.
    wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in scene.wires))
    tips = [
        tip
        for s in straight.values()
        if s.color in pin_colours
        for tip, inner in (s.points, s.points[::-1])
        if not _on_wire(inner, scene.wires, wires)
    ]
    at_tips = GridIndex(boxes=((*tip, *tip) for tip in tips))
    signs: dict[int, int] = {}
    stems: dict[int, Pin] = {}
    for stem in straight.values():
        if stem.color in pin_colours:
            continue
        for end, foot in (stem.points, stem.points[::-1]):
            if not any(geometry.distance(end, tips[i]) <= TOUCH for i in at_tips.near(end, TOUCH)):
                continue
            upright = not geometry.is_horizontal(tuple(stem.points))
            away = geometry.unit(end, foot)
            bars = []
            for i in index.within(grown((*foot, *foot), SIGN_WIDTH[1])):
                bar = straight.get(i)
                if not bar or bar.color != stem.color or i == stem.id:
                    continue
                x, y = geometry.center(bar.bbox)
                off = (x - foot[0], y - foot[1])
                centred = abs(off[0] * away[1] - off[1] * away[0]) <= TOUCH
                if geometry.is_horizontal(tuple(bar.points)) == upright and centred:
                    bars.append((dot(off, away), longest_side(bar.bbox), i))
            bars = sorted(b for b in bars if b[0] >= -TOUCH)
            shrinking = bars[:1]
            for bar in bars[1:]:
                if bar[1] >= shrinking[-1][1]:
                    break  # another sign's
                shrinking.append(bar)
            if not shrinking or shrinking[0][0] > TOUCH:
                continue
            beyond = (foot[0] + away[0], foot[1] + away[1])
            supply = (
                profile.power_names_in_labels
                and profile.is_("local_label", stem.color)
                and any(geometry.in_bbox(beyond, grown(t.bbox, 1.0)) for t in scene.labels)
            )
            if (len(shrinking) >= 3 or supply) and (
                SIGN_WIDTH[0] <= shrinking[0][1] <= SIGN_WIDTH[1]
            ):
                drawn = shrinking if len(shrinking) >= 3 else bars[:1]
                signs |= dict.fromkeys([stem.id, *(i for *_, i in drawn)], stem.id)
                stems[stem.id] = Pin(stem.id, (foot, end))
    return signs, stems


def _find_pins(
    scene: Scene,
    index: GridIndex,
    profile: Profile,
    signs: Collection[int] = (),
    stems: dict[int, Pin] | None = None,
) -> dict[int, Pin]:
    wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in scene.wires))
    closed_boxes = [s.bbox for s in scene.shapes if s.closed]

    def _is_break(text) -> bool:
        if is_common_ref(text.text):
            return True
        if (
            not profile.pins_after_fields
            and max(text.bbox[2] - text.bbox[0], text.bbox[3] - text.bbox[1]) >= 0.5
            and _POWER_LABEL.match(text.text.strip())
        ):
            c = geometry.center(text.bbox)
            return not any(_inside(c, box) for box in closed_boxes)
        return False

    # Reference designators (and external power names where fields follow symbols)
    # end one symbol's drawing and start the next.
    breaks = sorted(t.seq for t in scene.fields if _is_break(t))
    # Ends are told first by what is not in the pins' colour, which a sign set on a pin's tip
    # may have. The one a part has whole, texts too, is no sign's.
    none = frozenset()
    pin_colours = profile.colors.get("pin", none) - profile.colors.get("designator", none)
    pin_only = pin_colours if profile.colors.get("symbol", none) - pin_colours else None

    lines = [
        s
        for s in scene.shapes
        if s.id not in signs
        and _is_pin_like(s, profile, scene.wires, wires)
        and (
            not _in_cross(s, scene, index)
            # Eagle's diode: a lead crosses its triangle's base, but no "+" ends on a wire.
            or (
                profile.pins_of_one_width and any(_on_wire(p, scene.wires, wires) for p in s.points)
            )
        )
        and not _under_leads(s, scene, index)
    ]
    if profile.pins_of_one_width:
        lines = _of_pin_width(lines, scene, wires)
    if profile.fields_follow_symbol:
        # Pieces of one pin are drawn with no text at all between them.
        chains = _chains(lines, scene, index, sorted(t.seq for t in scene.fields))
    else:
        chains = [[line] for line in lines]

    pins = dict(stems or {})
    unsure = []
    for chain in chains:
        a, b = _chain_ends(chain)
        a_inner = _inner_end(
            chain,
            a,
            b,
            scene,
            index,
            profile,
            breaks,
            None,
            skip_colors=pin_only if pin_only else None,
            signs=signs,
        )
        if a_inner is None and pin_only:
            a_inner = _inner_end(chain, a, b, scene, index, profile, breaks, None, signs=signs)
        if a_inner is None and profile.drawn_by_part:
            # Graphics drawn apart from the pin belong to another symbol.
            a_inner = _inner_end(chain, a, b, scene, index, profile, breaks, breaks, signs=signs)
        if a_inner is not None and profile.flags_on_pins:
            inner, outer = (a, b) if a_inner else (b, a)
            if _starts_at_flag(chain, inner, outer, scene, index):
                a_inner = not a_inner
        diagonal = not geometry.is_axis_aligned((a, b))
        if diagonal:
            # Diagonal pins must attach to the body at their inner end and protrude to a
            # wire at their outer end with no other symbol strokes meeting the outer tip
            # (keeps chevron/arrow/polygon edges touching a wire out).
            if a_inner is None:
                continue
            inner, outer = (a, b) if a_inner else (b, a)
            outer_body, outer_tips = _contacts(outer, {s.id for s in chain}, scene, index)
            if (
                _on_wire(inner, scene.wires, wires)
                or not _on_wire(outer, scene.wires, wires)
                or outer_body
                or outer_tips
            ):
                continue
        elif a_inner is None:
            wired_a, wired_b = (_on_wire(p, scene.wires, wires) for p in (a, b))
            if wired_a != wired_b:
                a_inner = wired_b
            elif profile.flags_on_pins:
                a_inner = _flag_on_tip(chain, a, b, scene, index)
            elif not profile.fields_follow_symbol:
                # A label straight on the tip, where the pin starts on no body's outline.
                at_a, at_b = (_on_label(p, scene) for p in (a, b))
                if at_a != at_b and _contacts(a if at_b else b, {chain[0].id}, scene, index)[1]:
                    a_inner = at_b
            if a_inner is None:
                unsure += chain if len(chain) == 1 else []
                continue
        pin = Pin(chain[0].id, (a, b) if a_inner else (b, a))
        for shape in chain:
            pins[shape.id] = pin
    if not profile.flags_on_pins:  # there `_flag_on_tip` has judged them
        pins |= _beside_pins(unsure, pins, scene, index)
    pins |= _tip_to_tip(pins, scene, index, profile)
    pins |= _set_on_tips(pins, scene, index, profile)
    # Only where drawing order keeps neighbouring symbols apart, so the lines made
    # body join nothing of another symbol.
    if profile.fields_follow_symbol:
        return _without_bodies(pins, scene, index, breaks)
    return _continued_pins(pins, scene, index, wires, profile)


def _on_label(end: Point, scene: Scene) -> bool:
    return any(
        geometry.bbox_gap((*end, *end), label.bbox) <= LABEL_ON_TIP for label in scene.labels
    )


def _of_pin_width(lines: list[Shape], scene: Scene, wires: GridIndex) -> list[Shape]:
    """The lines as wide as those on the page's wires, its pins, or on a wire themselves."""
    wired = {s.id for s in lines if any(_on_wire(p, scene.wires, wires) for p in s.points)}
    widths = Counter(round(s.width, 2) for s in lines if s.id in wired)
    if not widths:
        return lines
    usual = widths.most_common(1)[0][0]
    return [s for s in lines if s.id in wired or abs(s.width - usual) <= WIDTH_ROUNDING]


def _under_leads(line: Shape, scene: Scene, index: GridIndex) -> bool:
    """Whether a shorter line lies along this one from each of its ends: the element of a
    fuse is drawn from tip to tip, under both its pins."""

    def lead(end: Point) -> bool:
        return any(
            len(points := scene.shapes[j].points) == 2
            and any(
                geometry.distance(tip, end) <= TOUCH
                and geometry.is_interior(inner, tuple(line.points), TOUCH)
                for inner, tip in (points, points[::-1])
            )
            for j in index.near(end, TOUCH)
            if j != line.id
        )

    return len(line.points) == 2 and all(map(lead, line.points))


def _tip_to_tip(
    pins: dict[int, Pin], scene: Scene, index: GridIndex, profile: Profile
) -> dict[int, Pin]:
    """The leads of two parts set end to end with no wire between, as inductors in series
    may be: in line, of one length, alone where they meet, each from its part's graphics.
    Those run straight on for a short stub at most, not as far as a switch's spine does."""

    def starts_a_part(at: Point, lead: Shape) -> bool:
        body, tips = _contacts(at, {lead.id}, scene, index)
        axis, length = geometry.is_horizontal(tuple(lead.points)), geometry.distance(*lead.points)
        # One line met at a square corner is the next side of a box.
        started = body or len(tips) > 1 or _goes_on(lead, at, tips, scene, index)
        return started and not any(
            _may_be_lead(line := scene.shapes[k], profile)
            and geometry.is_horizontal(tuple(line.points)) == axis
            and geometry.distance(*line.points) > LEAD_STUB * length
            for k in tips
        )

    found = {}
    for shape in scene.shapes:
        if shape.id in pins or not _may_be_lead(shape, profile):
            continue
        for inner, tip in (shape.points, shape.points[::-1]):
            crossed, met = _contacts(tip, {shape.id}, scene, index)
            if crossed or len(met) != 1 or met[0] in pins:
                continue
            other = scene.shapes[met[0]]
            if not _may_be_lead(other, profile):
                continue
            far = max(other.points, key=lambda p: geometry.distance(p, tip))
            middle = geometry.distance(((inner[0] + far[0]) / 2, (inner[1] + far[1]) / 2), tip)
            if middle <= TOUCH and starts_a_part(inner, shape) and starts_a_part(far, other):
                found[shape.id] = Pin(shape.id, (inner, tip))
    return found


def _may_be_lead(shape: Shape, profile: Profile) -> bool:
    return (
        len(shape.points) == 2
        and geometry.is_axis_aligned(tuple(shape.points))
        and shape.width <= profile.pin_max_width
        and geometry.distance(*shape.points) >= profile.pin_min_length
        and (not profile.colors.get("pin") or profile.is_("pin", shape.color))
    )


def _beside_pins(
    lines: list[Shape], pins: dict[int, Pin], scene: Scene, index: GridIndex
) -> dict[int, Pin]:
    """Those of the lines, with a drawing at both ends, that are pins as their neighbours
    are: as long, the same way, from the same side of a body. A supply arrow set straight
    on a pin's tip looks like a body too."""
    pins_once = list({id(p): p for p in pins.values()}.values())
    starts = GridIndex(boxes=((*p.line[0], *p.line[0]) for p in pins_once))

    def touched(p: Point, line: Shape, across: Point | None = None) -> list[Shape]:
        """The shapes a line's end lies on; given its way, only on sides square to it."""
        return [
            scene.shapes[j]
            for j in index.near(p, TOUCH)
            if j != line.id
            and any(
                geometry.distance_to_segment(p, seg) <= TOUCH
                for seg in geometry.segments(scene.shapes[j].points)
                if across is None or abs(dot(across, geometry.unit(*seg))) <= TOUCH
            )
        ]

    @cache
    def ways(side: int) -> set[Point]:
        """How far along and up the known pins go from this side, each way once."""
        shape = scene.shapes[side]
        return {
            (round(p.at[0] - p.line[0][0], 3), round(p.at[1] - p.line[0][1], 3))
            for p in (pins_once[k] for k in starts.within(grown(shape.bbox, TOUCH)))
            if any(
                geometry.distance_to_segment(p.line[0], seg) <= TOUCH
                for seg in geometry.segments(shape.points)
            )
        }

    found = {}
    for line in lines:
        for inner, outer in (line.points, line.points[::-1]):
            signs = touched(outer, line)
            # A title block's rule ends on the frame: no sign is so large.
            if not signs or any(longest_side(s.bbox) >= FLAG_SIZE for s in signs):
                continue
            way = (outer[0] - inner[0], outer[1] - inner[1])
            sides = touched(inner, line, way)
            if any(math.dist(way, known) <= TOUCH for s in sides for known in ways(s.id)):
                found[line.id] = Pin(line.id, (inner, outer))
    return found


def _set_on_tips(
    pins: dict[int, Pin], scene: Scene, index: GridIndex, profile: Profile
) -> dict[int, Pin]:
    """Pins set straight on another part's pin with no wire between them, as a ground sign
    is on its capacitor or a key switch, drawn at 45 degrees, on its diode: from the part's
    own graphics to that pin's tip."""
    found, meets = {}, {}
    for shape in scene.shapes:
        if (
            shape.id in pins
            or len(shape.points) != 2
            or shape.width > profile.pin_max_width
            or geometry.distance(*shape.points) < profile.pin_min_length
            or (profile.colors.get("pin") and not profile.is_("pin", shape.color))
        ):
            continue
        level = geometry.is_axis_aligned(tuple(shape.points))
        for inner, outer in (shape.points, shape.points[::-1]):
            on_tip = any(
                j in pins and geometry.distance(outer, pins[j].at) <= TOUCH
                for j in index.near(outer, TOUCH)
            )
            if not on_tip:
                continue
            crossed, met = _contacts(outer, {shape.id}, scene, index)
            if crossed:
                continue
            body, tips = _contacts(inner, {shape.id}, scene, index)
            # A stub from the body, taken for a pin, that a longer line of the pins' own width
            # goes on from is the drawing's: the pin is where both end.
            drawn_on = level and not any(
                j in pins
                and (
                    not profile.pins_of_one_width
                    or geometry.distance(inner, pins[j].at) > TOUCH
                    or geometry.distance(*pins[j].line) >= geometry.distance(inner, outer) - TOUCH
                    or dot(geometry.unit(*pins[j].line), geometry.unit(inner, outer)) < 0.99
                )
                for j in tips
            )
            if body or (drawn_on and _goes_on(shape, inner, tips, scene, index)):
                found[shape.id] = Pin(shape.id, (inner, outer))
                meets[shape.id] = met if level else []
    # Where a line that is no pin meets them too, the end is within a drawing.
    while inside := [k for k in found if any(j not in pins and j not in found for j in meets[k])]:
        for k in inside:
            del found[k]
    return found


def _goes_on(lead: Shape, at: Point, tips: list[int], scene: Scene, index: GridIndex) -> bool:
    """Whether the lines met at a lead's end are more of it, as the lever of a switch, or
    the two halves of a sign's bar or arrow, with no other level line at their far ends.
    One line that turns a square corner is a line of the drawing."""

    def free(k: int) -> bool:
        far = max(scene.shapes[k].points, key=lambda p: geometry.distance(p, at))
        body, others = _contacts(far, {k}, scene, index)
        return not body and not any(
            geometry.is_axis_aligned(tuple(scene.shapes[j].points[:2])) for j in others
        )

    if len(tips) == 1:
        other = scene.shapes[tips[0]].points
        return abs(dot(geometry.unit(*lead.points), geometry.unit(other[0], other[-1]))) > 0.1
    return len(tips) == 2 and all(free(k) for k in tips)


def _continued_pins(
    pins: dict[int, Pin], scene: Scene, index: GridIndex, wires: GridIndex, profile: Profile
) -> dict[int, Pin]:
    """A pin can be drawn before a collinear extension that reaches its wire.

    A printed pad number anchors the pin. Follow only an unbranched chain from
    body graphics to a wire; a connection between two bodies is not such a chain.
    """
    numbers = fields._Texts([t for t in scene.pin_numbers if t.text.strip().isdecimal()])
    for first in list(pins.values()):
        if pins.get(first.shape) is not first or _on_wire(first.at, scene.wires, wires):
            continue
        own = {first.shape}
        if not _contacts(first.line[0], own, scene, index)[0] or not any(
            fields._number_gap(
                numbers.texts[i].bbox,
                first.line,
                profile.pin_numbers_above,
                profile.pin_numbers_overhang,
            )
            is not None
            for _, i in numbers.near(geometry.bbox_of(first.line), fields.PIN_NUMBER_GAP)
        ):
            continue
        end, last = first.at, scene.shapes[first.shape]
        extended = False
        while not _on_wire(end, scene.wires, wires):
            body, neighbours = _contacts(end, own, scene, index)
            if body or len(neighbours) != 1:
                break
            other = scene.shapes[neighbours[0]]
            if (
                len(other.points) != 2
                or other.width > profile.pin_max_width
                or not continues(last, other, end)
            ):
                break
            own.add(other.id)
            a, b = other.points
            end = b if geometry.distance(a, end) <= TOUCH else a
            last, extended = other, True
        if (
            extended
            and _on_wire(end, scene.wires, wires)
            and not _contacts(end, own, scene, index)[0]
        ):
            first.line = (first.line[0], end)
            for i in own:
                pins[i] = first
    return pins


def _without_bodies(
    pins: dict[int, Pin], scene: Scene, index: GridIndex, breaks: list[int]
) -> dict[int, Pin]:
    """A line another pin starts on square, at its middle, is body when it was only
    taken for a pin by starting on a line it runs along: the plate of a capacitor whose
    end overlaps its neighbour's plate, the parts set a grid step apart. The same
    applies to a plate ending on a closed body drawn after another reference."""
    started = set()
    for k, pin in pins.items():
        for j in index.near(pin.line[0], TOUCH):
            square = (
                j in pins and abs(dot(geometry.unit(*pin.line), geometry.unit(*pins[j].line))) < 0.1
            )
            if j != k and square and pins[j] is not pin and _starts_on(pin, scene, k, j):
                started.add(j)
    body = set()
    for k in started:
        pin = pins[k]
        for j in index.near(pin.line[0], TOUCH):
            other = scene.shapes[j]
            along = (
                len(other.points) == 2
                and abs(dot(geometry.unit(*pin.line), geometry.unit(*other.points))) > 0.99
            )
            separate = other.closed and not _drawn_together(scene.shapes[k], other, breaks)
            if j != k and (along or separate) and _starts_on(pin, scene, k, j):
                body.add(id(pin))
    return {k: p for k, p in pins.items() if id(p) not in body}


def _starts_on(pin: Pin, scene: Scene, k: int, j: int) -> bool:
    """Whether pin k starts inside a segment of shape j."""
    tol = (scene.shapes[k].width + scene.shapes[j].width) / 2 + TOUCH
    return any(
        geometry.is_interior(pin.line[0], line, tol)
        for line in geometry.segments(scene.shapes[j].points)
    )


def _inner_end(
    chain: list[Shape],
    a: Point,
    b: Point,
    scene: Scene,
    index: GridIndex,
    profile: Profile,
    breaks: list[int],
    apart: list[int] | None,
    skip_colors: frozenset | None = None,
    signs: Collection[int] = (),
) -> bool | None:
    """True if a is the end on the body, False if b is, None if the ends look alike. The
    `signs` set on pins say nothing of it."""
    ids = {s.id for s in chain}
    body_a, tips_a = _contacts(a, ids, scene, index, apart, skip_colors, signs)
    body_b, tips_b = _contacts(b, ids, scene, index, apart, skip_colors, signs)
    if body_a != body_b:
        return body_a
    if body_a:
        return None
    return _inner_by_neighbours(chain[0], tips_a, tips_b, scene, profile, breaks, skip_colors)


def _inner_by_neighbours(
    line: Shape,
    tips_a: list[int],
    tips_b: list[int],
    scene: Scene,
    profile: Profile,
    breaks: list[int],
    skip_colors: frozenset | None = None,
) -> bool | None:
    """When neither end sits on a body, tell which end belongs to the symbol, if possible.

    With pins in their own colour, the inner end meets body graphics tip to tip.
    Otherwise, with parts drawn one at a time, it meets graphics drawn with it.
    """
    pin_colour = skip_colors or profile.colors.get("pin")
    if not pin_colour and not profile.drawn_by_part:
        return None

    def own(tips: list[int]) -> bool:
        if pin_colour:
            return any(scene.shapes[j].color not in pin_colour for j in tips)
        return any(_drawn_together(line, scene.shapes[j], breaks) for j in tips)

    own_a, own_b = own(tips_a), own(tips_b)
    return own_a if own_a != own_b else None


def _chains(
    lines: list[Shape], scene: Scene, index: GridIndex, breaks: list[int]
) -> list[list[Shape]]:
    """Join straight pieces that continue each other, such as a pin drawn in two parts."""
    ids = {s.id for s in lines}
    joined = UnionFind()
    for line in lines:
        joined.find(line.id)
        if _crossed_interior(line, scene, index):
            continue
        for end in line.points:
            for j in index.near(end, TOUCH):
                other = scene.shapes[j]
                if j <= line.id or j not in ids or not _drawn_together(line, other, breaks):
                    continue
                if not continues(line, other, end) or _crossed_interior(other, scene, index):
                    continue
                # Only where nothing else meets them, so a pin never runs through a body.
                on_body, others = _contacts(end, {line.id, j}, scene, index)
                inside = any(
                    scene.shapes[k].closed and _inside(end, scene.shapes[k].bbox)
                    for k in index.near(end, 0.0)
                )
                if not on_body and not others and not inside:
                    joined.union(line.id, j)
    return [[scene.shapes[i] for i in group] for group in joined.groups().values()]


def continues(a: Shape, b: Shape, end: Point) -> bool:
    """True if b starts where a ends and carries on in the same direction."""
    far_a = a.points[1] if geometry.distance(a.points[0], end) <= TOUCH else a.points[0]
    near_b, far_b = b.points if geometry.distance(b.points[0], end) <= TOUCH else b.points[::-1]
    if geometry.distance(near_b, end) > TOUCH:
        return False
    d, e = geometry.unit(far_a, end), geometry.unit(end, far_b)
    return dot(d, e) > 0.999


def _chain_ends(chain: list[Shape]) -> tuple[Point, Point]:
    points = [p for s in chain for p in s.points]
    a = max(points, key=lambda p: geometry.distance(p, chain[0].points[0]))
    b = max(points, key=lambda p: geometry.distance(p, a))
    return a, b


def _is_pin_like(
    shape: Shape, profile: Profile, wire_segs: list[Segment], wires: GridIndex
) -> bool:
    if len(shape.points) != 2 or shape.width > profile.pin_max_width:
        return False
    # Some libraries draw pins in the body colour; those count only where a wire meets them.
    if (
        profile.colors.get("pin")
        and not profile.is_("pin", shape.color)
        and not any(_on_wire(p, wire_segs, wires) for p in shape.points)
    ):
        return False
    a, b = shape.points
    if geometry.distance(a, b) < profile.pin_min_length:
        return False
    if geometry.is_axis_aligned((a, b)):
        return True
    # Diagonal/rotated pins (e.g. 45-degree parts, bridge rectifiers): require exactly
    # one end on a wire so internal zig-zags, arrows, and triangle edges stay body art.
    return _on_wire(a, wire_segs, wires) != _on_wire(b, wire_segs, wires)


def _in_cross(shape: Shape, scene: Scene, index: GridIndex) -> bool:
    """Whether the line is one stroke of a cross, as a "+" polarity mark is: another
    line of about its length crosses it, the two meeting at both their middles."""
    a, b = shape.points
    length = geometry.distance(a, b)
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    for j in index.near(mid, CROSS_MIDDLE * length):
        other = scene.shapes[j]
        if j == shape.id or len(other.points) != 2:
            continue
        c, d = other.points
        other_mid = ((c[0] + d[0]) / 2, (c[1] + d[1]) / 2)
        ratio = geometry.distance(c, d) / length
        if (
            1 / CROSS_LENGTHS <= ratio <= CROSS_LENGTHS
            and geometry.distance(mid, other_mid) <= CROSS_MIDDLE * length
            and abs(dot(geometry.unit(a, b), geometry.unit(c, d))) < 0.5
        ):
            return True
    return False


def _pad(shape: Shape) -> bool:
    """A small filled outline, as a pad drawn in a symbol is."""
    return shape.filled and shape.closed and longest_side(shape.bbox) < PAD_SIZE


def _flag(shape) -> bool:
    """A small closed outline, as a port flag is."""
    return shape.closed and longest_side(shape.bbox) < FLAG_SIZE


def _starts_at_flag(chain, inner: Point, outer: Point, scene: Scene, index: GridIndex) -> bool:
    """Whether what a pin seems to start from is a port flag set on its tip: an outline met
    at a corner, in a colour neither the pin has nor the lines that go on from its other
    end, as the zigzag of a resistor does."""
    flags = {
        scene.shapes[j].color
        for j in index.near(inner, TOUCH)
        if scene.shapes[j].closed
        and min(geometry.distance(inner, p) for p in scene.shapes[j].points) <= TOUCH
    }
    body, tips = _contacts(outer, {s.id for s in chain}, scene, index)
    own = {chain[0].color} | {scene.shapes[j].color for j in tips}
    return bool(flags) and not body and bool(tips) and not flags & own


def _flag_on_tip(chain, a: Point, b: Point, scene: Scene, index: GridIndex) -> bool | None:
    """Both ends on closed outlines and neither on a wire: a port or label flag set on
    the pin's tip is small beside the body the pin starts from."""
    ids = {s.id for s in chain}
    size_a, size_b = (_body_size(e, ids, scene, index) for e in (a, b))
    if min(size_a, size_b) > 0 and max(size_a, size_b) >= BODY_OVER_FLAG * min(size_a, size_b):
        return size_a > size_b
    ring = any(
        scene.shapes[j].closed and len(scene.shapes[j].points) > FLAG_POINTS
        for end in (a, b)
        for j in index.near(end, TOUCH)
    )
    if (size_a > 0) != (size_b > 0) and not ring:  # a body drawn as four lines
        side = _body_size(b if size_a else a, ids, scene, index, closed=False)
        return size_a == 0 if side >= BODY_OVER_FLAG * max(size_a, size_b) else None
    if min(size_a, size_b) > 0:
        # Compact connectors can be under 3x a net port flag's width: tell a real
        # part body by the other pins or internal markings attached to its outline.
        def _extra_contacts(end: Point) -> int:
            hits = set()
            for j in index.near(end, 1.0):
                other = scene.shapes[j]
                if (
                    j in ids
                    or not other.closed
                    or not any(
                        geometry.distance_to_segment(end, seg) <= TOUCH
                        for seg in geometry.segments(other.points)
                    )
                ):
                    continue
                for k in index.within(grown(other.bbox, TOUCH)):
                    if (
                        k != j
                        and k not in ids
                        and geometry.bbox_gap(other.bbox, scene.shapes[k].bbox) <= TOUCH
                    ):
                        hits.add(k)
            return len(hits)

        extra_a, extra_b = _extra_contacts(a), _extra_contacts(b)
        if (extra_a > 0) != (extra_b > 0):
            return extra_a > extra_b
        # A resistor's box is as small as a flag, which points at the tip it is set on.
        points_a, points_b = (_flag_points_at(e, chain, scene, index) for e in (a, b))
        if points_a != points_b:
            return points_b
    return None


def _flag_points_at(end: Point, chain, scene: Scene, index: GridIndex) -> bool:
    """Whether a pin ends on a corner of an outline in a colour not its own, as a flag's is
    and the arrowhead of a potentiometer's wiper is not."""
    return any(
        geometry.distance(end, p) <= TOUCH
        for shape in (scene.shapes[j] for j in index.near(end, TOUCH))
        if shape.closed and shape.color != chain[0].color
        for p in shape.points
    )


def _body_size(
    end: Point, own: set[int], scene: Scene, index: GridIndex, closed: bool = True
) -> float:
    """The size of the largest closed outline this end lands on, or, unless `closed`, of
    the longest line it lands on partway, 0 if none."""
    width = max(scene.shapes[i].width for i in own)
    best = 0.0
    for j in index.near(end, 1.0):
        other = scene.shapes[j]
        if j in own or other.closed != closed:
            continue
        tol = (width + other.width) / 2 + TOUCH
        if not closed and any(
            geometry.distance(end, p) <= tol for p in (other.points[0], other.points[-1])
        ):
            continue
        if any(
            geometry.distance_to_segment(end, seg) <= tol for seg in geometry.segments(other.points)
        ):
            best = max(best, longest_side(other.bbox))
    return best


def _contacts(
    end: Point,
    own: set[int],
    scene: Scene,
    index: GridIndex,
    apart: list[int] | None = None,
    skip_colors: frozenset | None = None,
    signs: Collection[int] = (),
) -> tuple[bool, list[int]]:
    """Whether this end sits on body graphics, and which open shapes it meets tip to tip.

    Meeting another open shape tip to tip says nothing alone: it may be a second
    symbol, such as a power symbol placed on the pin. Landing on the middle of a
    line, on a corner of a polyline or on a closed outline is body. Shapes
    separated from this one by the `apart` breaks in drawing order are ignored.
    """
    tips = []
    width = max(scene.shapes[i].width for i in own)
    first = scene.shapes[min(own)]
    for j in index.near(end, 1.0):
        if j in own or j in signs:
            continue
        other = scene.shapes[j]
        if skip_colors and other.color in skip_colors:
            continue
        if apart is not None and not _drawn_together(first, other, apart):
            continue
        tol = (width + other.width) / 2 + TOUCH
        if not geometry.in_bbox(end, grown(other.bbox, tol)):
            continue
        for seg in geometry.segments(other.points):
            if geometry.distance_to_segment(end, seg) > tol:
                continue
            at_vertex = min(geometry.distance(end, seg[0]), geometry.distance(end, seg[1])) <= tol
            at_tip = (
                min(geometry.distance(end, p) for p in (other.points[0], other.points[-1])) <= tol
            )
            if not at_vertex or other.closed or not at_tip:
                return True, []
            tips.append(j)
    return False, tips


def _drawn_together(a: Shape, b: Shape, breaks: list[int]) -> bool:
    lo, hi = sorted((a.seq, b.seq))
    return not _between(breaks, lo, hi)


def _on_wire(p: Point, wires: list[Segment], index: GridIndex) -> bool:
    return any(geometry.distance_to_segment(p, wires[k]) <= TOUCH for k in index.near(p, TOUCH))


def _group(
    scene: Scene,
    index: GridIndex,
    pins: dict[int, Pin],
    apart: list[int] | None = None,
    flags_apart: bool = False,
    signs: dict[int, int] | None = None,
) -> list[Symbol]:
    """Join touching graphics into symbols. Graphics with field text drawn between them
    belong to different symbols, though a pin may follow the texts of the pin before. The
    lines of each of the `signs` go together, and with no others."""
    uf = UnionFind()
    stubs: set[int] = set()
    for shape in scene.shapes:  # groups come out in the order of their first shape
        uf.find(shape.id)
    signs = signs or {}
    for i, sign in signs.items():
        uf.union(sign, i)
    # Asked about for every pair of near shapes, so worked out once.
    flag = [flags_apart and _flag(s) for s in scene.shapes]
    # An inverted pin's circle is drawn with the pin, so it too may follow the part's texts.
    inner = {scene.shapes[k].seq: p.line[0] for k, p in pins.items()}
    bubbles = {
        s.id
        for s in scene.shapes
        if s.closed
        and s.id not in pins
        and s.seq + 1 in inner
        and max(s.bbox[2] - s.bbox[0], s.bbox[3] - s.bbox[1]) <= BUBBLE
        and geometry.bbox_gap(s.bbox, inner[s.seq + 1] * 2) <= s.width + TOUCH
    }
    lines = geometry.Polylines([s.points for s in scene.shapes])
    for shape in scene.shapes:
        pin = pins.get(shape.id)
        joined = {shape.id}  # found in the shape's group: nothing more to ask of them
        for v in [pin.line[0]] if pin else shape.points:
            x, y = v
            for j in index.near(v, 1.0):
                other = scene.shapes[j]
                tol = (shape.width + other.width) / 2 + TOUCH
                if j not in pins:  # too far from all of it to touch: true of most
                    x0, y0, x1, y1 = other.bbox
                    if not (x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol):
                        continue
                if j in joined or (pin and pins.get(j) is pin):
                    continue
                if signs and signs.get(shape.id) != signs.get(j):
                    continue
                # A pin belongs to a body only through its inner end.
                if j in pins:
                    if geometry.distance(v, pins[j].line[0]) <= tol:
                        uf.union(shape.id, j)
                    elif pin and geometry.distance(v, pins[j].at) <= tol:
                        # A pin starting where another ends: the other is a stub of
                        # the body, which pins of two parts meeting never look like.
                        uf.union(shape.id, j)
                        stubs.add(id(pins[j]))
                    elif apart is None and not pin and geometry.is_interior(v, pins[j].line, TOUCH):
                        # The tip of a diode's triangle lies on the lead that crosses it.
                        uf.union(shape.id, j)
                    continue
                if uf.find(shape.id) == uf.find(j):
                    joined.add(j)
                    continue
                loose = pin or shape.id in bubbles
                if not loose and apart is not None and not _drawn_together(shape, other, apart):
                    continue
                if flag[shape.id] and flag[j]:
                    continue  # port flags stacked edge to edge name nets of their own
                # A pin may also end inside a filled pad it leaves.
                if any(
                    geometry.distance_to_segment(v, s) <= tol for s in lines.near(j, v, tol)
                ) or (pin and _pad(other) and geometry.in_polygon(v, other.points)):
                    uf.union(shape.id, j)
        if pin or len(shape.points) != 2:
            continue
        # A line from one filled pad into another is drawn with them and any pad it
        # crosses, as the bridge of a solder jumper is with its pads.
        pads = [
            j
            for j in index.within(shape.bbox)
            if j != shape.id
            and j not in pins
            and _pad(scene.shapes[j])
            and (apart is None or _drawn_together(shape, scene.shapes[j], apart))
        ]
        ends = [
            {j for j in pads if geometry.in_polygon(v, scene.shapes[j].points)}
            for v in shape.points
        ]
        if all(ends) and ends[0] != ends[1]:
            for j in pads:
                if _runs_into(shape.points, scene.shapes[j].points):
                    uf.union(shape.id, j)

    symbols = []
    for members in uf.groups().values():
        body = [scene.shapes[m] for m in members if m not in pins or id(pins[m]) in stubs]
        body_box = geometry.union_bboxes(s.bbox for s in body) if body else None
        own = {id(pins[m]): pins[m] for m in members if m in pins}
        own = [p for p in own.values() if id(p) not in stubs]
        # A line that ends inside the body is drawing, not a pin, unless all the part's
        # are drawn so, each from its name inside to the edge, where it connects.
        outward = [p for p in own if not _in_body(p, body, scene)]
        if not outward and len(own) >= INWARD_PINS:
            for pin in own:
                pin.line = pin.line[::-1]
        else:
            own = outward
        box = geometry.union_bboxes(scene.shapes[m].bbox for m in members)
        symbols.append(Symbol(sorted(members), box, own, body=body_box))
    return symbols


def _runs_into(line: list[Point], outline: list[Point]) -> bool:
    (x0, y0), (x1, y1) = line
    steps = [k / BRIDGE_STEPS for k in range(BRIDGE_STEPS + 1)]
    return any(
        geometry.in_polygon((x0 + t * (x1 - x0), y0 + t * (y1 - y0)), outline) for t in steps
    )


def _join_drawn_together(symbols: list[Symbol], scene: Scene, profile: Profile) -> list[Symbol]:
    """Without text between symbols to tell them apart, join a body drawn with no pins
    to the pieces with pins drawn along with it, nearby: a connector's box and its
    pins, drawn apart."""
    spans = {
        id(s): (
            min(scene.shapes[i].seq for i in s.shapes),
            max(scene.shapes[i].seq for i in s.shapes),
        )
        for s in symbols
        if s.shapes
    }
    # A box has area; a bare line drawn with no pin found on it is an unwired pin.
    boxes = [
        s
        for s in symbols
        if not s.pins and not s.power and id(s) in spans and min(_sides(s.bbox)) > MIN_BOX
    ]
    pieces = [s for s in symbols if s.pins and not s.power and id(s) in spans]
    joined = UnionFind()
    for s in symbols:
        joined.find(id(s))
    index = GridIndex(boxes=(s.bbox for s in symbols))

    def around(s: Symbol, gap: float, among) -> list[Symbol]:
        """The symbols of ids `among` whose boxes may lie within `gap` of the symbol's."""
        found = index.within(grown(s.bbox, gap))
        return [symbols[k] for k in sorted(found) if id(symbols[k]) in among]

    piece_ids = {id(p) for p in pieces}
    refs = [t for t in scene.fields if is_common_ref(t.text)]
    # Enclosed contacts belong to their connector. Its last pin can be drawn right
    # before the next connector's box, close enough to join the two by accident.
    contacts = set()
    for box in boxes:
        held = [p for p in around(box, 0, piece_ids) if contains(box.bbox, p.bbox)]
        # Parts of one pin with names of their own, as mounting holes in a frame, stay apart.
        if _contacts_alike(held) and (
            sum(_inside(geometry.center(t.bbox), box.bbox) for t in refs) < 2
        ):
            for piece in held:
                joined.union(id(box), id(piece))
                contacts.add(id(piece))
    piece_ids -= contacts
    for box in boxes:
        lo, hi = spans[id(box)]
        # A piece that enters the box overlaps it, so it is near too.
        for piece in around(box, DRAWN_TOGETHER_GAP, piece_ids):
            a, b = spans[id(piece)]
            drawn_with = a <= hi + DRAWN_TOGETHER_SEQ and lo <= b + DRAWN_TOGETHER_SEQ
            # Near the box's edge. A box's pins connect outside it: a part whose pins all
            # end inside a section frame is not the frame's.
            near = geometry.bbox_gap(box.bbox, piece.bbox) <= DRAWN_TOGETHER_GAP
            near = near and not all(_inside(p.at, box.bbox) for p in piece.pins)
            if (drawn_with and near) or _enters(piece, box):
                joined.union(id(box), id(piece))
    # Where parts are drawn one at a time, close pieces drawn interleaved are one part
    # drawn in pieces: a MOSFET's gate stands apart from its channel. Eagle draws by
    # layer, so there the drawing of neighbours interleaves. A bare line with no pin
    # found on it is an unwired pin, not a piece of body.
    if profile.drawn_by_part:
        drawn = [s for s in symbols if id(s) in spans and (s.pins or min(_sides(s.bbox)) > MIN_BOX)]
        order = {id(s): i for i, s in enumerate(drawn)}
        for i, a in enumerate(drawn):
            seqs = sorted(scene.shapes[k].seq for k in a.shapes)
            for b in (b for b in around(a, PIECE_GAP, order.keys()) if order[id(b)] > i):
                lo, hi = spans[id(b)]
                k = bisect.bisect_left(seqs, lo)
                interleaved = k < len(seqs) and seqs[k] < hi
                if interleaved and geometry.bbox_gap(a.bbox, b.bbox) <= PIECE_GAP:
                    joined.union(id(a), id(b))
    else:
        woven = _woven(symbols, scene)
        for a, b in woven:
            joined.union(id(a), id(b))
        # So is a slanted line touching one of them, the hook at the end of a diode's bar.
        for piece in {id(s): s for pair in woven for s in pair}.values():
            for hook in around(piece, TOUCH, spans.keys()):
                line = scene.shapes[hook.shapes[0]].points
                slanted = len(line) == 2 and 0.05 < min(_sides(hook.bbox)) < 1
                if slanted and not hook.pins and len(hook.shapes) == 1:
                    joined.union(id(piece), id(hook))
    # Small pinless bits drawn right after or before a neighbour and almost touching it
    # are more of it: the separate bars of a ground sign under its stem.
    small = [
        s for s in symbols if not s.pins and id(s) in spans and longest_side(s.bbox) < BIT_SIZE
    ]
    bits = small if profile.symbols_in_pieces else []
    for bit in bits:
        lo, hi = spans[id(bit)]
        for other in around(bit, BIT_GAP, spans.keys()):
            a, b = spans[id(other)]
            if other is bit or not (a <= hi + 1 and lo <= b + 1):
                continue
            if geometry.bbox_gap(bit.bbox, other.bbox) <= BIT_GAP:
                joined.union(id(bit), id(other))
    groups: dict[int, list[Symbol]] = {}
    for s in symbols:
        groups.setdefault(joined.find(id(s)), []).append(s)
    if profile.drawn_by_part:
        return [_combine(parts) for parts in groups.values()]
    whole = {id(s) for pair in woven for s in pair}
    wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in scene.wires))
    out = []
    for parts in groups.values():
        symbol = _combine(parts)
        if len(parts) > 1 and any(id(p) in whole for p in parts):
            # Lines taken for pins of a piece that end within the whole drawing, on no
            # wire, are drawing: an arrow's stem, the lead of a body diode.
            own = {pin.shape for pin in symbol.pins}
            drawing = [scene.shapes[i].bbox for i in symbol.shapes if i not in own]
            if drawing:
                body = geometry.union_bboxes(drawing)
                symbol.pins = [
                    pin
                    for pin in symbol.pins
                    if not _inside(pin.at, body) or _on_wire(pin.at, scene.wires, wires)
                ]
        out.append(symbol)
    return out


def _woven(symbols: list[Symbol], scene: Scene) -> list[tuple[Symbol, Symbol]]:
    """Pieces of one part where drawing goes layer by layer: between two shapes of a
    piece, only shapes of pieces close to it were drawn, as a MOSFET's gate, channel
    and arrow are drawn in turn. Pins drawn in a pass of their own, after every body,
    have the rest of the page between them and their body, so nothing is joined."""
    order = sorted(
        (scene.shapes[i].seq, k) for k, s in enumerate(symbols) if not s.power for i in s.shapes
    )
    places: dict[int, list[int]] = {}
    for at, (_, k) in enumerate(order):
        places.setdefault(k, []).append(at)
    pairs = []
    for k, at in places.items():
        piece = symbols[k]
        for lo, hi in pairwise(at):
            if not 1 < hi - lo <= BETWEEN_MAX:
                continue
            between = {order[j][1] for j in range(lo + 1, hi)}
            if all(geometry.bbox_gap(piece.bbox, symbols[j].bbox) <= PIECE_GAP for j in between):
                pairs += [(piece, symbols[j]) for j in between]
    return pairs


def _contacts_alike(pieces: list[Symbol]) -> bool:
    """The contacts of a connector drawn within its box: pieces of one pin and a circle
    or so each, all of one size. A frame around parts holds parts of several kinds."""
    sizes = [sorted(_sides(p.bbox)) for p in pieces]
    return len(pieces) > 1 and all(
        len(p.pins) == 1
        and len(p.shapes) > 1
        and all(abs(a - b) <= SAME_SIZE for a, b in zip(size, sizes[0], strict=True))
        for p, size in zip(pieces, sizes, strict=True)
    )


def _enters(piece: Symbol, box: Symbol) -> bool:
    """Every pin of the piece crosses the box's edge, ending just inside it."""
    x0, y0, x1, y1 = box.bbox
    for pin in piece.pins:
        (x, y), outer = pin.line[0], pin.at
        depth = min(x - x0, x1 - x, y - y0, y1 - y)
        if not _inside((x, y), box.bbox) or depth > ENTER_DEPTH or _inside(outer, box.bbox):
            return False
    return True


def _add_edge_pins(symbols: list[Symbol], scene: Scene, pinless: Profile | None = None) -> None:
    """Pins drawn with no line: a wire that ends on a symbol's outline is a pin there,
    on any symbol or, given a profile (`pinless`), only on parts drawn in body colours
    with no pin at all, as a test point is; power symbols there share the pin colour.

    The pin is laid along the wire, out to where its number is written.
    """

    def body_only(symbol: Symbol) -> bool:
        colours = {scene.shapes[i].color for i in symbol.shapes}
        return not symbol.pins and not any(pinless.is_("pin", c) for c in colours)

    index = GridIndex()
    for k, symbol in enumerate(symbols):
        if symbol.body and not symbol.power and (pinless is None or body_only(symbol)):
            index.add(k, symbol.body)
    next_id = -1
    for a, b in scene.wires:
        for end, other in ((a, b), (b, a)):
            for k in index.near(end, TOUCH):
                symbol = symbols[k]
                if any(
                    geometry.distance(end, p) <= EDGE_PIN_GAP
                    for pin in symbol.pins
                    for p in pin.line
                ):
                    continue
                if _inside(other, symbol.body):
                    continue
                on_outline = any(
                    geometry.distance_to_segment(end, seg) <= TOUCH + shape.width
                    for shape in (scene.shapes[i] for i in symbol.shapes)
                    if geometry.contains(
                        geometry.grown(shape.bbox, TOUCH + shape.width), (*end, *end)
                    )
                    for seg in geometry.segments(shape.points)
                )
                if not on_outline:
                    continue
                out = geometry.unit(end, other)
                length = min(EDGE_PIN_LENGTH, geometry.distance(end, other))
                tip = (end[0] + out[0] * length, end[1] + out[1] * length)
                symbol.pins.append(Pin(next_id, (end, tip)))
                next_id -= 1


def _without_frames(symbols: list[Symbol]) -> list[Symbol]:
    """Drop the page frame and title block: drawings that hold whole symbols."""

    def frame(s: Symbol) -> bool:
        x0, y0, x1, y1 = s.bbox
        # Whole parts inside a pinless outline establish that it is a section
        # border. Single-pin fragments can be drawing inside a transistor's body.
        if (
            not s.pins
            and min(x1 - x0, y1 - y0) > MIN_BOX
            and sum(len(t.pins) > 1 and contains(s.bbox, t.bbox) for t in symbols if t is not s)
            >= FRAME_HOLDS
        ):
            return True
        if min(x1 - x0, y1 - y0) <= FRAME_MIN_SIZE:
            return False
        held = sum(contains(s.bbox, t.bbox) for t in symbols if t is not s)
        return held >= max(FRAME_HOLDS, len(symbols) / 2)  # it holds most of the page

    return [s for s in symbols if not frame(s)]


def _merge_halves(symbols: list[Symbol]) -> list[Symbol]:
    """Join two-pin parts drawn as two separate pieces, such as capacitor plates.

    The halves have one pin each, on the same axis, pointing away from each other.
    """
    singles = [s for s in symbols if len(s.pins) == 1]
    index = GridIndex(HALF_GAP, boxes=((*s.pins[0].line[0], *s.pins[0].line[0]) for s in singles))
    pairs = []
    for i, a in enumerate(singles):
        for b in (singles[j] for j in sorted(index.near(a.pins[0].line[0], HALF_GAP)) if j > i):
            (a0, _), (b0, _) = a.pins[0].line, b.pins[0].line
            out, back = geometry.unit(*a.pins[0].line), geometry.unit(*b.pins[0].line)
            gap = (b0[0] - a0[0], b0[1] - a0[1])
            length = geometry.distance(a0, b0)
            opposite = dot(out, back) < -0.99
            on_axis = abs(out[0] * gap[1] - out[1] * gap[0]) <= 0.05
            behind = dot(out, gap) < 0
            if length <= HALF_GAP and opposite and on_axis and behind:
                pairs.append((length, i, id(a), id(b)))

    merged: set[int] = set()
    by_id = {id(s): s for s in singles}
    out = [s for s in symbols if len(s.pins) != 1]
    for _, _, ia, ib in sorted(pairs):
        if ia not in merged and ib not in merged:
            merged |= {ia, ib}
            out.append(_combine([by_id[ia], by_id[ib]]))
    return out + [s for s in singles if id(s) not in merged]


class Runs:
    """Symbols drawn back to back, with no field text between them.

    Some generators draw each symbol's texts right after its graphics. Drawing
    order then ties texts to symbols, and rejoins symbols drawn in pieces.
    """

    def __init__(
        self, symbols: list[Symbol], scene: Scene, profile: Profile, signs: Collection[int] = ()
    ):
        self.scene = scene
        self.profile = profile
        self.signs = signs
        spans = sorted(
            (min(seqs), max(seqs), id(s))
            for s in symbols
            if (seqs := [scene.shapes[i].seq for i in self._drawn_first(s)])
        )
        text_seqs = _text_seqs(scene, profile)

        self.run: dict[int, int] = {}
        run, last_end = -1, None
        for start, end, key in spans:
            if last_end is None or _between(text_seqs, last_end, start):
                run += 1
            self.run[key] = run
            last_end = end

        ends = sorted((end, key) for _, end, key in spans)
        end_seqs = [e for e, _ in ends]
        self.text_run: dict[int, int] = {}  # by text seq
        self.first: dict[int, int] = {}  # seq of the first text after each run
        bodies = {id(s): s.body for s in symbols}
        for text in sorted(scene.fields, key=lambda t: t.seq):
            k = bisect.bisect_left(end_seqs, text.seq) - 1
            if k >= 0:
                self.text_run[text.seq] = run = self.run[ends[k][1]]
                # The name of the last pin drawn comes before the fields; it sits inside.
                body = bodies[ends[k][1]]
                if not body or not _inside(geometry.center(text.bbox), body):
                    self.first.setdefault(run, text.seq)

    def _drawn_first(self, symbol: Symbol) -> list[int]:
        """The shapes drawn before the symbol's texts: all, or its body where the pins
        come after the texts."""
        if not self.profile.pins_after_fields:
            return symbol.shapes
        pins = {p.shape for p in symbol.pins}
        return [i for i in symbol.shapes if i not in pins] or symbol.shapes

    def join_pieces(self, symbols: list[Symbol]) -> list[Symbol]:
        """Join nearby pieces drawn in one run, such as the bars of a ground symbol."""
        joined = UnionFind()
        by_run: dict[int, list[Symbol]] = {}
        for s in symbols:
            joined.find(id(s))
            by_run.setdefault(self.run[id(s)], []).append(s)
        wires = GridIndex(boxes=(geometry.bbox_of(seg) for seg in self.scene.wires))
        for parts in by_run.values():
            parts = [
                p
                for p in parts
                if (p.pins or longest_side(p.bbox) <= PIECE_MAX_SIZE)
                and p.shapes[0] not in self.signs  # whole already
            ]
            # A piece on a wire without real pins is a power port, never part of a symbol
            # with pins. Its stem may pass for a pin drawn in the body colour.
            ports = {id(p) for p in parts if not self._real_pins(p) and self._wired(p, wires)}
            signs = {id(p) for p in parts if self._closed_sign(p, wires)}
            stems = {id(p): self._stem(p) for p in parts}
            for i, a in enumerate(parts):
                for b in parts[i + 1 :]:
                    if (id(a) in ports and id(b) not in ports and b.pins) or (
                        id(b) in ports and id(a) not in ports and a.pins
                    ):
                        continue
                    if {id(a), id(b)} <= signs:
                        continue
                    if geometry.bbox_gap(a.bbox, b.bbox) <= PIECE_GAP and not self._beside(
                        a, stems[id(a)], b, stems[id(b)]
                    ):
                        joined.union(id(a), id(b))

        groups: dict[int, list[Symbol]] = {}
        for s in symbols:
            groups.setdefault(joined.find(id(s)), []).append(s)
        out = []
        for parts in groups.values():
            whole = _combine(parts)
            if len(parts) > 1:
                # A piece's line that ends inside another piece's outline is drawing.
                outlines = [
                    self.scene.shapes[i].bbox for i in whole.shapes if self.scene.shapes[i].closed
                ]
                whole.pins = [p for p in whole.pins if not any(_inside(p.at, b) for b in outlines)]
                # A bare line drawn over the end of a pin is no other pin.
                bare = {id(p) for part in parts if not part.body for p in part.pins}
                whole.pins = [
                    p
                    for p in whole.pins
                    if id(p) not in bare
                    or not any(
                        geometry.distance(p.at, q.at) <= TOUCH
                        and geometry.is_interior(p.line[0], q.line, TOUCH)
                        for q in whole.pins
                    )
                ]
                if len(whole.pins) > 2:
                    # Drop floating switch-actuator stems (e.g. SW_Push plunger on an open bar).
                    n_idx = GridIndex(boxes=((*pt, *pt) for pt in self.scene.no_connects))
                    p_idx = GridIndex(boxes=(t.bbox for t in self.scene.pin_numbers))
                    drop = set()
                    for part in parts:
                        if (
                            len(part.pins) == 1
                            and len(part.shapes) == 2
                            and not any(self.scene.shapes[i].closed for i in part.shapes)
                        ):
                            pin = part.pins[0]
                            if (
                                geometry.distance(*pin.line) <= 2.2
                                and not _on_wire(pin.at, self.scene.wires, wires)
                                and not n_idx.near(pin.at, 0.5)
                                and not p_idx.near(pin.at, 2.0)
                            ):
                                drop.add(id(pin))
                    if len(whole.pins) - len(drop) >= 2:
                        whole.pins = [p for p in whole.pins if id(p) not in drop]
            self.run[id(whole)] = self.run[id(parts[0])]
            out.append(whole)
        return out

    def _beside(self, a: Symbol, stem_a: Point | None, b: Symbol, stem_b: Point | None) -> bool:
        """Whether two pieces, one a sign at least, are of signs side by side. Two bars on
        stems that point one way are, where the plates of a capacitor face each other; a
        bar alone belongs to the sign whose stem points through its middle."""
        if stem_a and stem_b:
            return dot(stem_a, stem_b) > 0.99
        if not stem_a and not stem_b:
            return False
        sign, stem, bar = (a, stem_a, b) if stem_a else (b, stem_b, a)
        line = self.scene.shapes[bar.shapes[0]].points
        if bar.pins or len(bar.shapes) != 1 or len(line) != 2:
            return False
        (x, y), (u, v) = geometry.center(sign.bbox), geometry.center(bar.bbox)
        off = abs((u - x) * stem[1] - (v - y) * stem[0])
        return off > SAME_SIZE and abs(dot(stem, geometry.unit(*line))) < 0.01

    def _closed_sign(self, symbol: Symbol, wires: GridIndex) -> bool:
        """Whether a drawing with no pins is a whole sign, as a ground's triangle is: an
        outline with a wire that ends on it."""
        return not symbol.pins and any(
            shape.closed
            and longest_side(shape.bbox) < FLAG_SIZE
            and any(
                geometry.distance_to_segment(end, side) <= TOUCH
                for k in wires.within(shape.bbox)
                for end in self.scene.wires[k]
                for side in geometry.segments(shape.points)
            )
            for shape in (self.scene.shapes[i] for i in symbol.shapes)
        )

    def _stem(self, symbol: Symbol) -> Point | None:
        """Which way the stem of a power or ground sign points, if the drawing is a bar with
        a stem on its middle and no more."""
        lines = [self.scene.shapes[i].points for i in symbol.shapes]
        if len(lines) != 2 or any(len(line) != 2 for line in lines) or self._real_pins(symbol):
            return None
        for stem, bar in (lines, lines[::-1]):
            middle = ((bar[0][0] + bar[1][0]) / 2, (bar[0][1] + bar[1][1]) / 2)
            for foot, tip in (stem, stem[::-1]):
                if geometry.distance(foot, middle) <= SAME_SIZE:
                    return geometry.unit(foot, tip)
        return None

    def _real_pins(self, symbol: Symbol) -> list[Pin]:
        if not self.profile.colors.get("pin"):
            return symbol.pins
        return [p for p in symbol.pins if self.profile.is_("pin", self.scene.shapes[p.shape].color)]

    def _wired(self, symbol: Symbol, wires: GridIndex) -> bool:
        shapes = [self.scene.shapes[i] for i in symbol.shapes]
        ends = [p for shape in shapes for p in (shape.points[0], shape.points[-1])]
        return any(_on_wire(p, self.scene.wires, wires) for p in ends)

    def owns(self, symbol: Symbol, text_seq: int) -> bool:
        return self.text_run.get(text_seq) == self.run[id(symbol)]

    def first_text(self, symbol: Symbol) -> int | None:
        return self.first.get(self.run[id(symbol)])


def _combine(parts: list[Symbol]) -> Symbol:
    if len(parts) == 1:
        return parts[0]
    bodies = [p.body for p in parts if p.body]
    return Symbol(
        shapes=[i for p in parts for i in p.shapes],
        bbox=geometry.union_bboxes(p.bbox for p in parts),
        pins=[pin for p in parts for pin in p.pins],
        body=geometry.union_bboxes(bodies) if bodies else None,
    )


def _sides(box: BBox) -> tuple[float, float]:
    return box[2] - box[0], box[3] - box[1]


def _in_body(pin: Pin, body: list[Shape], scene: Scene) -> bool:
    """Whether the pin ends inside the body, as a line of drawing does. A closed
    outline the pin starts on counts by its shape, the rest of the body by its box:
    a pin leaving the slanted side of a triangle ends within the triangle's box."""
    starts_on = [
        s
        for s in body
        if s.closed
        and any(
            geometry.distance_to_segment(pin.line[0], seg) <= s.width + TOUCH
            for seg in geometry.segments(s.points)
        )
    ]
    if any(geometry.in_polygon(pin.at, s.points) for s in starts_on):
        return True
    rest = [s.bbox for s in body if s.id not in {t.id for t in starts_on}]
    if not rest:
        return False
    box = geometry.union_bboxes(rest)
    # Along the side of the box, short of its corner: a hook at the bar of a Schottky diode.
    way = geometry.unit(*pin.line)
    beyond = dot(pin.at, way) - geometry.extent(box, way)[1]
    return _inside(pin.at, box) or (
        beyond < -TOUCH
        and geometry.in_bbox(pin.at, grown(box, TOUCH))
        and not fields.number_printed(pin, scene)
    )


def _inside(p: Point, box: BBox) -> bool:
    return box[0] + TOUCH < p[0] < box[2] - TOUCH and box[1] + TOUCH < p[1] < box[3] - TOUCH


def _between(sorted_values: list[int], lo: int, hi: int) -> bool:
    k = bisect.bisect_right(sorted_values, lo)
    return k < len(sorted_values) and sorted_values[k] < hi
