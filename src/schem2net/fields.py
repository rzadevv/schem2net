"""Stage 6, continued: attach texts to symbols.

Power symbols get their net name, parts get a reference designator and a
value, and pins get their numbers.
"""

from __future__ import annotations

import bisect
import heapq
import itertools
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from schem2net import designators, geometry
from schem2net.geometry import (
    GridIndex,
    Segment,
    UnionFind,
    contains,
    dot,
    grown,
    in_bbox,
    longest_side,
)
from schem2net.primitives import BBox, Point, Text
from schem2net.profile import Profile
from schem2net.refdes import (
    COMMON_PREFIXES,
    GATE,
    PART_VALUE,
    PIN_NAME,
    REFDES,
    SUPPLY_LIKE,
    TWO_TERMINAL_PREFIXES,
    is_common_ref,
    is_part_value,
    number_gates,
    split_ref,
)
from schem2net.scene import Scene, Shape, name_key, values_run

if TYPE_CHECKING:
    from schem2net.symbols import Pin, Runs, Symbol

WORDED_GATE = re.compile(r"^([A-Z]+\d+)([._]\w*[A-Z]{2}.*)$")  # U9_MCU_PWR, U2.PWR
SUPPLY_STEM = 2.0  # mm; the ring of an older library's VCC is on a shorter one
REF_SEARCH = 10.0  # mm around a symbol body
PLUS_SIZE = (0.3, 2.0)  # mm; the strokes of a + in a symbol
POLARISED = re.compile(r"^(C|BT|BAT)\d")  # of these pin 1 is the positive
PLUS_SLACK = 0.06  # mm between their middles, and in length
PLUS_REACH = 0.6  # mm by which it is nearer one pin
PLUS_GAP = 1.5  # mm between a polarised part and the + printed by its pin
FAR_REF_SEARCH = 40.0  # mm, for a large part and a designator that are all that is left
POWER_NAME_GAP = 2.5  # mm between a power symbol and its name
PRINT_SCALES = (1.0, 0.5, 2.0, math.sqrt(0.5), math.sqrt(2.0))  # A-series steps
FLAG_CLEAR = 0.5  # mm by which a flag's own name is plainly nearer than any other
ORDER_VOTES = 3  # flags that must show which side of its mark a name is drawn
ORDER_SHARE = 0.8  # of them, the share that must agree
POWER_MAX_SIZE = 8.0  # mm
POWER_GROUND_MAX_SIZE = 12.0  # mm; allows wider shrinking-bar / chassis ground signs
PIN_NUMBER_GAP = 2.0  # mm between a pin and its number
SHORT_PIN = 2.54  # mm; the shortest pin a number is set over
PIN_NUMBER_CLOSE = 0.6  # mm; where it can be no other pin's
MIN_COVER = 1.0  # mm of a pin a number past its tip covers; on a stub a label covers half
MAX_OVERHANG = 1.0  # mm by which a pin number's middle may lie past the pin's end
MAX_VALUE_WORDS = 4  # a longer text beside a part is a note, not its value
OTHER_SIDE_COST = 0.5  # mm added for a pin number on its unusual side
PIN_NAME_GAP = 1.5  # mm between a pin's inner end and its name, unless the profile says
SIDE_BEARING = 0.15  # of the text size, the most a letter's ink may fall short of its box
INSIDE_BODY_COST = REF_SEARCH  # a designator inside a part's outline, where profiles say
UNKNOWN_PREFIX_COST = REF_SEARCH  # "LM358" looks like a designator but is a value
ODD_PREFIX_COST = 2.5  # mm; "MAX619" that the model finds likely, against "IC2" further off
MANY_PINS_COST = REF_SEARCH  # "L298" by a part of many pins is its value, not an inductor
MANY_PINS = 4  # more pins than a resistor, capacitor or inductor has
OTHER_SYMBOL_COST = REF_SEARCH  # text drawn after a different symbol
NEAR_SHARE = 0.75  # of the texts drawn in turn with parts, those that must be near theirs
LATER_FIELD_COST = 5.0  # where the designator is the first text drawn after its symbol
VALUE_FIRST_COST = REF_SEARCH  # "Z80" drawn right before "U1" is the value
UNLIKELY_COST = REF_SEARCH  # for a text the learned model is sure is no designator
REPEATED = 3  # times a page shows a name that is a pin's or a net's; Eagle numbers gates
SURE_DESIGNATOR = 0.9  # the model's certainty that admits a name of no usual form
UNUSUAL_FORM_COST = 1.0  # mm; a name of no usual form gives way at the same distance
WORD_FLOOR = 0.1  # the model's belief below which a word of no usual form names no part
AMONG_VALUES_COST = 2.5  # mm; "A20" drawn among values is likely one too
FUNCTION_NAME_GAP = 5.0  # mm from a part to a name such as I2C or PWR
FUNCTION_ODDS = -4  # order of magnitude of the model's odds; less likely words are part numbers
LAYER_NEIGHBOURS = 6  # texts drawn either side of a name, among which other names are
UNPAIRED_COST = 3 * REF_SEARCH + 1
PIECE_GAP = 1.27  # mm between pieces of one drawn symbol; parts sit a grid step apart
MARK_SLACK = 0.5  # mm a symbol may pass its bookmark's box, which is in whole points
CORNER_GAP = 0.1  # mm between lines that meet in a drawing
MIN_GROUND_BASE = 0.5  # mm; a ground triangle's base is a grid step or so wide
ROW_HEAD_REACH = 2.0  # pitches past a row's end pin within which its first number sits
MIN_ROW = 3  # pins in a row numbered from its head
# A row's numbers follow a progression, a + k * step, when this share of its pins do;
# the rest are then filled from it. Steps of two are the rows of a two-row header.
ROW_FIT = 0.8
ROW_STEPS = (1, -1, 2, -2)
ARROW_SIZE = 4.0  # mm; a transistor's arrowhead is smaller than this
BAR_REACH = 3.0  # mm from a transistor's base or gate pin to its bar
MAX_HEADS = 8  # triangles of lines in one part; more are hatching, not an arrowhead
TRANSISTOR = re.compile(r"^(Q|T|TR|VT)\d")  # a transistor's designator
LEADED = re.compile(r"^2N\d", re.I)  # 2N3904, in TO-92; those in SOT-23 are named otherwise
BAR_THIN = 4  # a filled rectangle this many times as long as it is wide is a bar
MEET = 0.15  # mm between lines that meet in a symbol's drawing

# A tolerance, voltage, power or current rating; "1A" may name a pad, "1.5A" does not.
RATING = re.compile(r"^\d+([./]\d+)?\s*(%|[mkuμµ]?[VW])$|^\d+[./]\d+\s*[muμµ]?A$")
SIGN_REACH = 0.3  # mm from a supply sign to the wire or pin it is on
SUPPLY_NAME_GAP = 1.2  # mm between a supply sign and its name, whichever side it is on
SUPPLY = re.compile(r"^[+-]\d+([.,]\d+)?V\d*$|^V[+-]$|^V(CC|DD|EE|SS)\w*$")  # usual supply names
BARE_VOLTAGE = re.compile(r"^[+-]\d+([.,]\d+)?$")  # +5, -12
BALL_NUMBER = re.compile(r"^[A-Z]{1,2}\d{1,2}$")  # of a pin in a grid array, as D2 or AB14
PAD_COUNT = re.compile(r"\*\d+$")  # Eagle writes a pin on several pads as "A6*2"
# Pins labelled by these are known by a name, not by a pad number.
NAMED = ("name", "role")
CONTACT = re.compile(r"^([A-Z][A-Z\d_$]*)(-\d{1,2})$")  # of a connector: SV5-1, IN-12
COUNTED_SHARE = 0.75  # of a part's pins, those whose names must count them
ROW_NUMBER = re.compile(r"^([A-Za-z]*)(\d+)$")


def annotate(symbols: list[Symbol], scene: Scene, profile: Profile, runs: Runs | None) -> None:
    if profile.names_by_layer:
        _number_gates(symbols, scene, profile)
    texts = _Texts(scene.fields)
    _name_power_symbols(symbols, texts, scene, profile, runs)
    if profile.power_names_in_labels:
        if profile.labels_follow_flags:
            _name_flags_by_labels_after(symbols, scene, profile)
        _name_power_from_labels(symbols, scene, profile, _could_be_power)
    elif profile.labels_on_wires:
        # Over a wire, a label may lie beside any small drawing, such as a piece of a part
        # read apart from it: only a flag or a ground sign takes it.
        def takes(symbol: Symbol) -> bool:
            return _could_be_power(symbol) and _is_flag_or_ground(symbol, scene)

        _name_power_from_labels(symbols, scene, profile, takes)
    if profile.unnamed_ground:
        named = {id(s): s.power for s in symbols if s.power}
        # Bars and other pinless bits of one sign, each beside the next.
        pieces = _pieces([s for s in symbols if not s.pins and (s.power or _could_be_power(s))])
        wired = [end for wire in scene.wires for end in wire]
        landing = GridIndex(boxes=((*end, *end) for end in wired))
        for symbol in symbols:
            if not _could_be_power(symbol, max_size=POWER_GROUND_MAX_SIZE):
                continue
            if _pin_is_ground_bar(symbol, scene):
                symbol.pins = []
            # A part with a real pin is a component, such as a mounting hole.
            if (
                not _has_real_pin(symbol, scene, profile)
                and (
                    _looks_like_ground(symbol, scene)
                    or ("two_bars" in profile.ground_signs and _is_two_bars(symbol, scene))
                )
                and not _wired_apart(symbol, scene, wired, landing)
            ):
                # A piece drawn beside it, or further along its bits, may have taken its name;
                # one with a stem of its own, where this has one, is another sign.
                near = [
                    s
                    for s in symbols
                    if geometry.bbox_gap(s.bbox, symbol.bbox) <= PIECE_GAP
                    and not (s.pins and symbol.pins)
                ]
                along = [k for s in near for k in [id(s), *pieces.get(id(s), ())]]
                taken = [named[k] for k in along if k in named and k != id(symbol)]
                if taken:
                    symbol.power = taken[0]
                else:
                    symbol.power = _ground_name(symbol, scene, profile)
                    symbol.power_hidden = True
        if profile.labels_on_wires or profile.power_names_in_labels:
            _name_grounds_from_labels(symbols, scene, profile, pieces)
    # Drawn like a power symbol but joining nothing by name, as PWR_FLAG: named last, so
    # it takes no symbol another name or the usual ground's would.
    if profile.not_power_nets:
        _name_by_texts(symbols, texts, profile, runs, lambda t: t.text in profile.not_power_nets)
    # Where each power symbol connects; a flag may sit straight on a part's pin.
    wired = [end for wire in scene.wires for end in wire]
    ends = wired + [p.at for s in symbols if not s.power for p in s.pins]
    index = GridIndex(boxes=((*end, *end) for end in ends))
    for symbol in symbols:
        if symbol.power:
            symbol.power_ambiguous = symbol.power_hidden and _is_tee(symbol, scene)
            symbol.anchors = _anchors(symbol, scene, ends, len(wired), index)
    values = _values_by_order(scene, profile)
    likely = designators.likelihood(scene, symbols, runs, profile)
    ordered = _designators_by_order(symbols, scene, profile)
    if likely and profile.names_by_layer:
        beside = _names_beside_pin_texts(symbols, scene, profile)
        likely |= dict.fromkeys(beside, 1.0)
    named_by = _assign_refs(
        symbols, texts, runs, profile, values, _among_values(scene, profile), likely, ordered
    )
    if scene.marks and (marks := _fit_marks(scene.marks, scene.fields)):
        _refs_from_marks(symbols, marks, texts, named_by)
    _number_pins(symbols, scene, profile, {id(texts.texts[i]) for i in texts.used})
    _assign_values(symbols, texts, runs, profile.pin_name_gap, profile, named_by, values)
    if profile.pin_roles:
        _apply_pin_roles(symbols, profile.pin_roles)


def _number_gates(symbols: list[Symbol], scene: Scene, profile: Profile) -> None:
    """Write gates called by a word as numbered ones, among the texts that may name parts:
    net labels are taken by now, T1IN and T1OUT within a driver are its pins, and values,
    such as L293DNE, are drawn together."""
    values = values_run(scene.fields)
    texts = [t for t in scene.fields if id(t) not in values]
    gates = number_gates([t.text for t in texts])
    named = {
        id(t): replace(t, text=gates[t.text])
        for t in texts
        if t.text in gates and not any(is_pin_name(s, t, profile.pin_name_gap) for s in symbols)
    }
    scene.fields = [named.get(id(t), t) for t in scene.fields]
    scene.pin_numbers = [named.get(id(t), t) for t in scene.pin_numbers]


class _Texts:
    """Field texts with a spatial index. Each text is used once."""

    def __init__(self, texts: list[Text]):
        self.texts = texts
        self.used: set[int] = set()
        self.index = GridIndex(cell=5.0, boxes=(t.bbox for t in texts))

    def near(self, box: BBox, radius: float) -> list[tuple[float, int]]:
        found = []
        for i in self.index.within(grown(box, radius)):
            gap = geometry.bbox_gap(box, self.texts[i].bbox)
            if gap <= radius and i not in self.used:
                found.append((gap, i))
        return sorted(found)


def _name_power_symbols(
    symbols: list[Symbol], texts: _Texts, scene: Scene, profile: Profile, runs: Runs | None
) -> None:
    """Power symbols are small, have at most one pin and a net name next to them."""
    if profile.drawn_by_part and not runs:
        _name_flags_by_order(symbols, texts, scene, profile)
    # Without drawing order, a part of one pin looks like one but for the pin's number.
    drawn = symbols
    if not runs:
        drawn = [s for s in symbols if len(s.pins) != 1 or not number_printed(s.pins[0], scene)]
        # A line that meets no wire or pin, as a dash of a dashed frame, supplies nothing.
        meets = [geometry.bbox_of(wire) for wire in scene.wires]
        meets += [(*p.at, *p.at) for s in symbols for p in s.pins]
        index = GridIndex(boxes=meets)
        drawn = [
            s
            for s in drawn
            if s.pins
            or any(
                geometry.bbox_gap(meets[k], s.bbox) <= SIGN_REACH
                for k in index.within(grown(s.bbox, SIGN_REACH))
            )
        ]
    if profile.names_by_layer:
        _name_contacts(symbols, texts)
        drawn = [s for s in drawn if not s.ref]
    if profile.ground_stems and not runs:
        # A section heading can sit beyond an arrow whose supply runs along the stem.
        # Try single names in line and then stem labels before multiword captions.
        _name_by_texts(
            drawn, texts, profile, runs, lambda t: " " not in t.text and _is_power_name(t, profile)
        )
        _name_arrows_beside(symbols, texts, scene, profile)
    _name_by_texts(drawn, texts, profile, runs, lambda text: _is_power_name(text, profile))


def name_test_points(pages: list[tuple[Scene, list[Symbol]]]) -> None:
    """Make parts of the outlines on a drawn pin that were taken for power symbols, as test
    points called +5V1 or GPIO26, where nothing else in the design has the name: as power
    symbols they would join nothing."""
    uses = Counter(name_key(s.power) for _, symbols in pages for s in symbols if s.power)
    uses.update(name_key(label.text) for scene, _ in pages for label in scene.labels)
    for scene, symbols in pages:
        for symbol in symbols:
            if (
                symbol.power
                and uses[name_key(symbol.power)] == 1
                and len(symbol.pins) == 1
                and geometry.distance(*symbol.pins[0].line) > SUPPLY_STEM
                and any(scene.shapes[i].closed for i in symbol.shapes)
            ):
                symbol.ref, symbol.power, symbol.anchors = symbol.power, None, []
                symbol.pins[0].number = symbol.pins[0].number or "1"
                symbol.pins[0].how = symbol.pins[0].how or "position"


def _contacts(texts: list[Text]) -> set[str]:
    """The names of a connector's contacts, each drawn apart: SV5-1, SV5-2. A supply is not
    numbered so."""
    stems = defaultdict(set)
    for text in texts:
        if (match := CONTACT.match(text.text)) and not SUPPLY_LIKE.search(match[1]):
            stems[match[1]].add(text.text)
    return {name for names in stems.values() if len(names) > 1 for name in names}


def _by_plus(parts: list[Symbol], pluses: list[Text], symbols: list[Symbol]) -> Pin | None:
    """The pin of a two-pin part that a printed + marks."""
    if len(parts) != 1 or len(parts[0].pins) != 2:
        return None
    signs = {
        t.bbox
        for t in pluses
        if geometry.bbox_gap(t.bbox, parts[0].bbox) <= PLUS_GAP
        and min(symbols, key=lambda s: geometry.bbox_gap(t.bbox, s.bbox)) is parts[0]
    }
    if len(signs) != 1:
        return None
    x0, y0, x1, y1 = signs.pop()
    centre = ((x0 + x1) / 2, (y0 + y1) / 2)
    return min(parts[0].pins, key=lambda p: geometry.distance(p.at, centre))


def _plus_of(symbol: Symbol, scene: Scene) -> Point | None:
    """Where a polarised two-pin part draws its one +, a level and an upright stroke alike,
    if clearly by one of its pins."""
    if not POLARISED.match(symbol.ref or ""):  # a meter's + is its pin 2
        return None
    strokes = [
        s
        for s in (scene.shapes[i] for i in symbol.shapes)
        if len(s.points) == 2 and PLUS_SIZE[0] < geometry.longest_side(s.bbox) < PLUS_SIZE[1]
    ]
    pluses = [
        geometry.center(a.bbox)
        for a, b in itertools.permutations(strokes, 2)
        if geometry.is_horizontal(a.points)
        and abs(b.points[0][0] - b.points[1][0]) < PLUS_SLACK
        and geometry.distance(geometry.center(a.bbox), geometry.center(b.bbox)) < PLUS_SLACK
        and abs(geometry.longest_side(a.bbox) - geometry.longest_side(b.bbox)) < PLUS_SLACK
    ]
    if len(pluses) != 1:
        return None
    a, b = (geometry.distance(pin.at, pluses[0]) for pin in symbol.pins)
    return pluses[0] if abs(a - b) >= PLUS_REACH else None


def _numbered_as_text(symbol: Symbol) -> bool:
    """Whether the numbers read on a symbol show its pins drawn in the order of text, 10
    before 2, as older files have them."""
    drawn = [p.number for p in sorted(symbol.pins, key=lambda p: p.shape)]
    if not all(n and n.isdigit() for n in drawn):
        return False
    return drawn == sorted(drawn) != sorted(drawn, key=int)


def _number_in_order(drawn: list[Pin], by_text: bool = False) -> None:
    count = [str(k) for k in range(1, len(drawn) + 1)]
    for number, pin in zip(sorted(count) if by_text else count, drawn, strict=True):
        pin.number, pin.how = number, "position"


def _in_turn(two: Pin, ends: list[Pin]) -> list[Pin]:
    """A jumper's pads 1 and 3, as they turn about its pad 2: with 2 to the right, 3 is
    above and 1 below."""
    (ax, ay), (bx, by) = ends[0].at, ends[1].at
    side = (two.at[0] - (ax + bx) / 2, two.at[1] - (ay + by) / 2)
    return ends if side[0] * (by - ay) < side[1] * (bx - ax) else ends[::-1]


def _name_contacts(symbols: list[Symbol], texts: _Texts) -> None:
    """Take each contact of a connector drawn pin by pin for the connector's pin on that
    pad: the one by SV5-2 is pad 2 of SV5."""
    contacts = _contacts(texts.texts)
    single = [s for s in symbols if len(s.pins) == 1 and not s.ref and not s.power]
    options = [
        (gap, k, i)
        for k, symbol in enumerate(single)
        for gap, i in texts.near(symbol.bbox, POWER_NAME_GAP)
        if texts.texts[i].text in contacts
    ]
    for k, i in geometry.best_pairs(options, UNPAIRED_COST):
        ref, pad = CONTACT.match(texts.texts[i].text).groups()
        single[k].ref, single[k].unit = ref, pad
        single[k].pins[0].number, single[k].pins[0].how = pad[1:], "read"
        texts.used.add(i)


def _name_arrows_beside(
    symbols: list[Symbol], texts: _Texts, scene: Scene, profile: Profile
) -> None:
    """A supply arrow, drawn in bare lines with one pin, whose voltage is written along its
    stem rather than past its head, as Eagle's +3V3 is."""
    options = []
    for k, symbol in enumerate(symbols):
        if not (_could_be_power(symbol) and symbol.pins):
            continue
        if any(len(scene.shapes[i].points) != 2 for i in symbol.shapes):
            continue
        along = int(not geometry.is_horizontal(symbol.pins[0].line))  # 1 for an upright stem
        lo, hi = symbol.bbox[along], symbol.bbox[along + 2]
        for gap, i in texts.near(symbol.bbox, POWER_NAME_GAP):
            text = texts.texts[i]
            start, end = text.bbox[along], text.bbox[along + 2]
            level = round(text.angle) % 180 == 90 * along
            if level and SUPPLY.match(text.text) and min(hi, end) - max(lo, start) > (hi - lo) / 2:
                options.append((gap, k, i))

    # Last, however they are turned: the name, close by, of another sign drawn the same.
    def drawing(symbol: Symbol) -> tuple:
        shapes = [scene.shapes[i] for i in symbol.shapes]
        return tuple(sorted((len(s.points), s.closed) for s in shapes))

    known = {(s.power, drawing(s)) for s in symbols if s.power}
    close = [
        (gap, k, i)
        for k, symbol in enumerate(symbols)
        if symbol.pins and _could_be_power(symbol)
        for gap, i in texts.near(symbol.bbox, SUPPLY_NAME_GAP)
        if (texts.texts[i].text, drawing(symbol)) in known
    ]
    for _, k, i in sorted(options) + sorted(close):
        if not symbols[k].power and i not in texts.used:
            symbols[k].power = texts.texts[i].text
            texts.used.add(i)


def _name_by_texts(
    symbols: list[Symbol],
    texts: _Texts,
    profile: Profile,
    runs: Runs | None,
    names: Callable[[Text], bool],
) -> None:
    """Each symbol that may be a power symbol named by a text `names` accepts beside it:
    a name in line with the symbol first; only then one that overhangs it. Each name
    goes to the nearest symbol it may name: a printer may draw two in one path."""
    reach = profile.power_name_gap or POWER_NAME_GAP
    for loose in (False, True):
        options = []
        for k, symbol in enumerate(symbols):
            if not _could_be_power(symbol):
                continue
            for gap, i in texts.near(symbol.bbox, reach):
                text = texts.texts[i]
                if not names(text):
                    continue
                # The first text drawn after the symbol, or else one in line with it.
                if runs.first_text(symbol) == text.seq if runs else _in_line(symbol, text, loose):
                    options.append((gap, k, i))
        for _, k, i in sorted(options):
            if not symbols[k].power and i not in texts.used:
                symbols[k].power = texts.texts[i].text
                texts.used.add(i)


def _name_power_from_labels(
    symbols: list[Symbol], scene: Scene, profile: Profile, takes: Callable[[Symbol], bool]
) -> None:
    """A power symbol's name may have been read as a net label: some generators write
    it in the net label colour, and where labels are names laid along wires, a name set
    past its symbol over a wire passing there reads as one. Each symbol that `takes`
    a name takes the first such label in line with it."""
    for symbol, name in _labels_in_line(symbols, scene, profile, takes):
        symbol.power = name


def _name_flags_by_labels_after(symbols: list[Symbol], scene: Scene, profile: Profile) -> None:
    """Where each flag's name is drawn right after it, in the label colour, as an off-page
    connector's is in OrCAD, the label drawn right after a flag and in line with it names
    it, though it may sit farther off than a name found by distance alone."""
    seqs = sorted([t.seq for t in scene.fields] + [lb.seq for lb in scene.labels])
    after = {lb.seq: lb for lb in scene.labels if lb.kind == "local" and not lb.outline}
    claimed = set()
    for symbol in filter(_could_be_power, symbols):
        k = bisect.bisect_right(seqs, max(scene.shapes[i].seq for i in symbol.shapes))
        label = after.get(seqs[k]) if k < len(seqs) else None
        if label is None or id(label) in claimed or _is_ground_triangle(symbol, scene, profile):
            continue
        text = Text(0, label.text, label.bbox, 0.0, label.angle, None)
        near = geometry.bbox_gap(symbol.bbox, label.bbox) <= REF_SEARCH
        if near and _is_power_name(text, profile) and _in_line(symbol, text):
            symbol.power = label.text
            claimed.add(id(label))
    scene.labels = [label for label in scene.labels if id(label) not in claimed]


def _name_grounds_from_labels(
    symbols: list[Symbol], scene: Scene, profile: Profile, pieces: dict[int, list[int]]
) -> None:
    """A ground sign given the usual name may show its own past it, read as a label on a
    wire passing there: the name is the sign's. A sign drawn in pieces, a stem and bars
    apart, is judged and named whole."""
    loose = [s for s in symbols if not s.pins and (s.power_hidden or _could_be_power(s))]
    signs: dict[int, tuple[Symbol, list[Symbol]]] = {}
    for symbol in symbols:
        if not symbol.power_hidden or not symbol.pins:
            continue  # the pieces of a sign are found from its stem
        near = [s for s in loose if geometry.bbox_gap(s.bbox, symbol.bbox) <= PIECE_GAP]
        ids = {k for s in near for k in [id(s), *pieces.get(id(s), ())]}
        members = [symbol, *(s for s in loose if id(s) in ids)]
        shapes = sorted({i for s in members for i in s.shapes})
        box = geometry.union_bboxes(s.bbox for s in members)
        whole = replace(symbol, shapes=shapes, bbox=box)
        if _is_flag_or_ground(whole, scene):
            signs[id(whole)] = whole, members
    wholes = [whole for whole, _ in signs.values()]
    for whole, name in _labels_in_line(wholes, scene, profile, lambda _: True):
        for member in signs[id(whole)][1]:
            if member.power_hidden:
                member.power, member.power_hidden = name, False


def _labels_in_line(
    symbols: list[Symbol], scene: Scene, profile: Profile, takes: Callable[[Symbol], bool]
) -> list[tuple[Symbol, str]]:
    """Each symbol that `takes` a name, with the first unclaimed outline-less net label
    that may name it, in line with it; the labels taken are no labels any more."""
    local = [label for label in scene.labels if label.kind == "local" and not label.outline]
    pool = _Texts([Text(i, lb.text, lb.bbox, 0.0, lb.angle, None) for i, lb in enumerate(local)])
    # A net label in this colour may name a wire passing beside a pinless sign: the sign's
    # own name lies along the axis from where it is joined.
    tips = [e for wire in scene.wires for e in wire] + [
        p.at for s in symbols for p in s.pins if not _could_be_power(s)
    ]
    ends = GridIndex(boxes=((*end, *end) for end in tips))
    found = []
    for symbol in filter(takes, symbols):
        if _is_ground_triangle(symbol, scene, profile):
            continue
        joined = None
        if not symbol.pins:
            box = grown(symbol.bbox, CORNER_GAP)
            on = {
                (round(tips[k][0], 1), round(tips[k][1], 1))
                for k in ends.within(box)
                if _on_outline(tips[k], symbol.bbox)
            }
            joined = on.pop() if len(on) == 1 else None
        for _, i in pool.near(symbol.bbox, profile.label_name_gap or POWER_NAME_GAP):
            text = pool.texts[i]
            if _is_power_name(text, profile) and _in_line(symbol, text, joined=joined):
                found.append((symbol, text.text))
                pool.used.add(i)
                break
    claimed = {id(local[i]) for i in pool.used}
    scene.labels = [label for label in scene.labels if id(label) not in claimed]
    return found


def _on_outline(p: Point, box: BBox) -> bool:
    x0, y0, x1, y1 = ring = grown(box, CORNER_GAP)
    return in_bbox(p, ring) and min(p[0] - x0, x1 - p[0], p[1] - y0, y1 - p[1]) <= 2 * CORNER_GAP


def _is_flag_or_ground(symbol: Symbol, scene: Scene) -> bool:
    """A pinless closed outline, or a ground sign of more than a bar across a stem, which
    two lines of any small drawing may make."""
    if not symbol.pins and any(scene.shapes[i].closed for i in symbol.shapes):
        return True
    return _looks_like_ground(symbol, scene) and not _is_tee(symbol, scene)


def _name_flags_by_order(
    symbols: list[Symbol], texts: _Texts, scene: Scene, profile: Profile
) -> None:
    """Drawn one at a time, a flag's name comes right before its mark or right after
    it: EasyEDA draws a net label's text and then the cross where it meets the wire,
    and another export the other way round. The cross sits by the text's corner, as
    near the next label's text as its own, so the order names it. Which way round the
    page draws is told by the flags whose name is plain by distance."""
    by_seq = {t.seq: i for i, t in enumerate(texts.texts)}
    flags = []
    for symbol in filter(_could_be_power, symbols):
        seqs = [scene.shapes[k].seq for k in symbol.shapes]
        sides = {"before": by_seq.get(min(seqs) - 1), "after": by_seq.get(max(seqs) + 1)}
        sides = {
            side: i
            for side, i in sides.items()
            if i is not None
            and _is_power_name(texts.texts[i], profile)
            and geometry.bbox_gap(symbol.bbox, texts.texts[i].bbox) <= POWER_NAME_GAP
        }
        if sides:
            flags.append((symbol, sides))
    votes = Counter()
    for symbol, sides in flags:
        gaps = sorted(
            (geometry.bbox_gap(symbol.bbox, texts.texts[i].bbox), i)
            for _, i in texts.near(symbol.bbox, POWER_NAME_GAP)
            if _is_power_name(texts.texts[i], profile)
        )
        if len(gaps) == 1 or (len(gaps) > 1 and gaps[1][0] > 2 * gaps[0][0] + FLAG_CLEAR):
            for side, i in sides.items():
                votes[side] += i == gaps[0][1]
    side, count = max(votes.items(), key=lambda kv: kv[1], default=("", 0))
    if count < ORDER_VOTES or count < ORDER_SHARE * sum(votes.values()):
        return
    for symbol, sides in flags:
        i = sides.get(side)
        if i is not None and i not in texts.used:
            symbol.power = texts.texts[i].text
            texts.used.add(i)


def _pieces(symbols: list[Symbol]) -> dict[int, list[int]]:
    """By symbol id, the ids of the symbols it is drawn in pieces with: a chain of small
    symbols each beside the next, as the bars of a ground sign under its stem are."""
    joined = UnionFind()
    for k in range(len(symbols)):
        joined.find(k)
    index = GridIndex(boxes=(s.bbox for s in symbols))
    for k, symbol in enumerate(symbols):
        for j in index.within(grown(symbol.bbox, PIECE_GAP)):
            if geometry.bbox_gap(symbol.bbox, symbols[j].bbox) <= PIECE_GAP:
                joined.union(k, j)
    return {
        id(symbols[k]): [id(symbols[j]) for j in group if j != k]
        for group in joined.groups().values()
        for k in group
    }


def _could_be_power(symbol: Symbol, max_size: float = POWER_MAX_SIZE) -> bool:
    small = longest_side(symbol.bbox) <= max_size
    return (
        not (symbol.power or symbol.ref) and len(symbol.pins) <= 1 and bool(symbol.body) and small
    )


def number_printed(pin: Pin, scene: Scene) -> bool:
    """Whether a number stands right over the pin's line."""
    box, along = geometry.bbox_of(pin.line), 0 if geometry.is_horizontal(pin.line) else 1
    return any(
        t.text.isdigit()
        and geometry.bbox_gap(t.bbox, box) <= PIN_NUMBER_CLOSE
        and box[along] <= geometry.center(t.bbox)[along] <= box[along + 2]
        for t in scene.pin_numbers
    )


def _is_power_name(text: Text, profile: Profile) -> bool:
    # A designator nearby means a one-pin part, such as a test point. Where designators
    # have a colour of their own, a name in another colour, such as A15, is not one, and
    # one in theirs, such as SW1SEL, is, unless only a supply is called that.
    names_a_part = is_common_ref(text.text)
    if profile.colors.get("designator") and text.color is not None:
        names_a_part = profile.is_("designator", text.color) and not SUPPLY_LIKE.search(text.text)
    return (
        _is_net_name(text.text)
        and text.text not in profile.not_power_nets
        and not names_a_part
        and not is_part_value(text.text)
    )


def _has_real_pin(symbol: Symbol, scene: Scene, profile: Profile) -> bool:
    """A pin in the pin colour, or any pin where pins have no colour of their own,
    unless the generator's ground sign has a stem that reads as one."""
    if not profile.colors.get("pin"):
        return bool(symbol.pins) and not profile.ground_stems
    return any(profile.is_("pin", scene.shapes[p.shape].color) for p in symbol.pins)


def _ground_name(symbol: Symbol, scene: Scene, profile: Profile) -> str | None:
    """The net of a ground sign whose name is hidden: the generator's usual ground, or
    the name its library gives that sign, where it names signs apart."""
    signs = profile.ground_signs
    if "triangle" in signs and (
        _has_triangle(symbol, scene) or _bare_triangle_base(symbol, scene) is not None
    ):
        return signs["triangle"]
    if "rake" in signs and _is_rake(symbol, scene):
        return signs["rake"]
    if "two_bars" in signs and _is_two_bars(symbol, scene):
        return signs["two_bars"]
    return profile.unnamed_ground


def _looks_like_ground(symbol: Symbol, scene: Scene) -> bool:
    """The ground sign: shrinking parallel bars, a triangle pointing away from the stem
    or the wire, a chassis rake, or a single bar across the stem with its name hidden."""
    return (
        _has_bars(symbol, scene)
        or _has_triangle(symbol, scene)
        or _is_rake(symbol, scene)
        or _is_tee(symbol, scene)
        or _bare_triangle_base(symbol, scene) is not None
    )


def _is_two_bars(symbol: Symbol, scene: Scene) -> bool:
    """A stem and two bars across it, one shorter."""
    lines = all(len(scene.shapes[i].points) == 2 for i in symbol.shapes)
    return lines and len(symbol.shapes) == 3 and _has_bars(symbol, scene, least=2)


def _is_rake(symbol: Symbol, scene: Scene) -> bool:
    """The chassis sign: a bar with short parallel strokes slanting from one side of it."""
    segs = [seg for i in symbol.shapes for seg in geometry.segments(scene.shapes[i].points)]
    bar = max(segs, key=lambda seg: geometry.distance(*seg), default=None)
    if bar is None or not geometry.is_axis_aligned(bar, 0.01):
        return False
    along = geometry.unit(*bar)
    normal = (-along[1], along[0])
    strokes, sides = [], set()
    for seg in segs:
        if seg is bar or geometry.is_axis_aligned(seg, 0.01):
            continue
        on, off = sorted(seg, key=lambda p: geometry.distance_to_segment(p, bar))
        if geometry.distance_to_segment(on, bar) > CORNER_GAP:
            return False
        if geometry.distance(*seg) >= geometry.distance(*bar):
            return False
        strokes.append(geometry.unit(on, off))
        sides.add(dot((off[0] - on[0], off[1] - on[1]), normal) > 0)
    parallel = all(abs(dot(a, b)) > 0.99 for a in strokes for b in strokes)
    return len(strokes) >= 2 and len(sides) == 1 and parallel


def _bare_triangle_base(symbol: Symbol, scene: Scene) -> Point | None:
    """The middle of the base of a symbol drawn as a lone triangle, base square to the
    page: one closed outline, or three lines meeting at three corners."""
    segs = [seg for i in symbol.shapes for seg in geometry.segments(scene.shapes[i].points)]
    corners = list(dict.fromkeys((round(x, 2), round(y, 2)) for seg in segs for x, y in seg))
    if len(segs) != 3 or len(corners) != 3:
        return None
    for k in range(3):
        a, b, apex = corners[k], corners[(k + 1) % 3], corners[(k + 2) % 3]
        mid = geometry.center(geometry.bbox_of((a, b)))
        along = geometry.unit(a, b)
        dx, dy = apex[0] - mid[0], apex[1] - mid[1]
        centred = abs(dot((dx, dy), along)) <= CORNER_GAP
        if geometry.is_axis_aligned((a, b), 0.01) and centred:
            return mid
    return None


def _is_ground_triangle(symbol: Symbol, scene: Scene, profile: Profile) -> bool:
    """Whether a net label cannot name the symbol: a ground sign, where the generator's
    library names those itself, and not in the labels' colour."""
    return "triangle" in profile.ground_signs and _bare_triangle_base(symbol, scene) is not None


def _is_tee(symbol: Symbol, scene: Scene) -> bool:
    lines = [scene.shapes[i].points for i in symbol.shapes]
    if len(lines) != 2 or any(len(ln) != 2 for ln in lines):
        return False
    if not geometry.is_axis_aligned(tuple(lines[0]), 0.01):
        return False  # signs are placed square to the page; a switch's arm may slant
    for bar, stem in (lines, lines[::-1]):
        mid = geometry.center(geometry.bbox_of(bar))
        a, b = geometry.unit(*bar), geometry.unit(*stem)
        square = abs(dot(a, b)) < 0.1
        if square and min(geometry.distance(p, mid) for p in stem) <= CORNER_GAP:
            return True
    return False


def _has_triangle(symbol: Symbol, scene: Scene) -> bool:
    """A stem meeting the middle of a base, with two sides closing at an apex beyond it."""
    # Curves are drawn with many points; a triangle and its stem need few.
    straight = [scene.shapes[i].points for i in symbol.shapes if len(scene.shapes[i].points) <= 8]
    segs = _merge_collinear([seg for points in straight for seg in geometry.segments(points)])
    corners = list(dict.fromkeys(p for seg in segs for p in seg))

    def at(p: Point, among: list[Segment]) -> list[Segment]:
        return [seg for seg in among if geometry.distance_to_segment(p, seg) <= CORNER_GAP]

    for base in segs:
        if geometry.distance(*base) < MIN_GROUND_BASE:
            continue  # within the corner gap of everything near it
        mid = geometry.center(geometry.bbox_of(base))
        along = geometry.unit(*base)
        for stem in segs:
            near, far = sorted(stem, key=lambda p: geometry.distance(p, mid))
            if stem is base or geometry.distance(near, mid) > CORNER_GAP:
                continue
            up = geometry.unit(mid, far)
            if abs(dot(up, along)) > 0.1:
                continue
            for apex in corners:
                dx, dy = apex[0] - mid[0], apex[1] - mid[1]
                beyond = -dot((dx, dy), up) > CORNER_GAP
                centred = abs(dot((dx, dy), along)) <= CORNER_GAP
                if beyond and centred and all(at(apex, at(end, segs)) for end in base):
                    return True
    return False


def _merge_collinear(segs: list[Segment]) -> list[Segment]:
    """Join segments that continue each other, such as a base drawn in two halves."""
    segs: list[Segment | None] = list(segs)
    merged = True
    while merged:
        merged = False
        ends = GridIndex(cell=1.0)
        for k, seg in enumerate(segs):
            for p in seg:
                ends.add(k, (p[0], p[1], p[0], p[1]))
        for i in range(len(segs)):
            if segs[i] is None:
                continue  # joined to an earlier one in this pass
            for j in sorted(ends.near(segs[i][0], CORNER_GAP) | ends.near(segs[i][1], CORNER_GAP)):
                if j <= i or segs[j] is None:
                    continue
                joined = _straight_on(segs[i], segs[j])
                if joined:
                    segs[i], segs[j], merged = joined, None, True
        segs = [seg for seg in segs if seg is not None]
    return segs


def _straight_on(a: Segment, b: Segment) -> Segment | None:
    """The two as one segment, where b carries straight on from an end of a."""
    for p, q in ((a[0], a[1]), (a[1], a[0])):
        for r, t in ((b[0], b[1]), (b[1], b[0])):
            if geometry.distance(p, r) > CORNER_GAP:
                continue
            u, v = geometry.unit(p, q), geometry.unit(r, t)
            if dot(u, v) < -0.999:  # straight on through p
                return (q, t)
    return None


def _has_bars(symbol: Symbol, scene: Scene, least: int = 3) -> bool:
    lines = [scene.shapes[i].points for i in symbol.shapes if len(scene.shapes[i].points) == 2]
    for horizontal in (True, False):
        bars = [ln for ln in lines if geometry.is_horizontal(tuple(ln)) == horizontal]
        across = 1 if horizontal else 0
        by_offset = sorted(bars, key=lambda ln: ln[0][across])
        lengths = [geometry.distance(*ln) for ln in by_offset]
        shrinking = lengths in (sorted(lengths), sorted(lengths, reverse=True))
        distinct = len({round(v, 2) for v in lengths}) == len(lengths)
        # One above another, centred on the stem's axis.
        offsets = [ln[0][across] for ln in by_offset]
        apart = all(b - a > CORNER_GAP for a, b in itertools.pairwise(offsets))
        centres = [(ln[0][1 - across] + ln[1][1 - across]) / 2 for ln in by_offset]
        centred = max(centres, default=0) - min(centres, default=0) <= CORNER_GAP
        if len(lengths) >= least and shrinking and distinct and apart and centred:
            return True
    return False


def _pin_is_ground_bar(symbol: Symbol, scene: Scene) -> bool:
    """True when a bare shrinking-bar ground symbol's top bar was misclassified as a pin
    and a wire actually lands on its widest bar."""
    if len(symbol.pins) != 1 or len(symbol.shapes) < 3:
        return False
    segs = [scene.shapes[i].points for i in symbol.shapes if len(scene.shapes[i].points) == 2]
    if len(segs) != len(symbol.shapes):
        return False
    all_parallel = all(geometry.is_horizontal(tuple(ln)) for ln in segs) or all(
        not geometry.is_horizontal(tuple(ln)) for ln in segs
    )
    if not (all_parallel and _has_bars(symbol, scene)):
        return False
    top = max(segs, key=lambda ln: geometry.distance(*ln))
    mid = ((top[0][0] + top[1][0]) / 2, (top[0][1] + top[1][1]) / 2)
    return any(geometry.distance(end, mid) <= 0.4 for wire in scene.wires for end in wire)


def _wired_apart(symbol: Symbol, scene: Scene, wired: list[Point], index: GridIndex) -> bool:
    """Whether wires end at two places on one connected drawing, as on a transistor whose
    leads are lines of its body: a sign connects at one. A wire may pass the bars of a
    ground, though, and two signs side by side are met each at its own."""
    segs = [(i, seg) for i in symbol.shapes for seg in geometry.segments(scene.shapes[i].points)]
    level = {geometry.is_horizontal(seg) for _, seg in segs}
    if len(level) == 1 and all(geometry.is_axis_aligned(seg) for _, seg in segs):
        return False
    joined = UnionFind()
    for (i, a), (j, b) in itertools.combinations(segs, 2):
        if i != j and any(
            geometry.distance_to_segment(end, other) <= CORNER_GAP
            for ends, other in ((a, b), (b, a))
            for end in ends
        ):
            joined.union(i, j)
    landed: dict[int, Point] = {}  # by connected drawing, the first place a wire ends on it
    box = grown(symbol.bbox, CORNER_GAP)
    for k in sorted(index.within(box)):
        if in_bbox(wired[k ^ 1], box):
            continue  # a wire drawn over the sign itself, as along its stem
        for i, seg in segs:
            if geometry.distance_to_segment(wired[k], seg) <= CORNER_GAP:
                first = landed.setdefault(joined.find(i), wired[k])
                if geometry.distance(first, wired[k]) > PIECE_GAP:
                    return True
    return False


def _anchors(
    symbol: Symbol, scene: Scene, ends: list[Point], wired: int, index: GridIndex
) -> list[Point]:
    """A power symbol connects at its pin, or else at a loose end of its drawing, or
    at the middle of its base when it is a lone triangle; a port flag, a closed outline,
    at the corner its wire ends on, or the corner set on a pin's tip. An arrow of lines may
    be set on one by the middle of its base. `ends` are the wire ends, the first `wired`,
    then the pin tips, in `index`."""
    if symbol.pins:
        return [p.at for p in symbol.pins]
    shapes = [scene.shapes[i] for i in symbol.shapes]
    # A wire ending on it, as on the middle of a ground's top bar or in the mouth of an
    # off-page arrow: at one point, for a symbol with wires at two is no power symbol.
    box = grown(symbol.bbox, CORNER_GAP)
    landed = [
        end
        for end in (ends[k] for k in sorted(index.within(box)) if k < wired)
        if in_bbox(end, box)
    ]
    if landed and all(geometry.distance(end, landed[0]) <= CORNER_GAP for end in landed):
        return landed[:1]
    if _has_bars(symbol, scene):
        segs = [scene.shapes[i].points for i in symbol.shapes if len(scene.shapes[i].points) == 2]
        if len(segs) == len(symbol.shapes) and (
            all(geometry.is_horizontal(tuple(ln)) for ln in segs)
            or all(not geometry.is_horizontal(tuple(ln)) for ln in segs)
        ):
            top = max(segs, key=lambda ln: geometry.distance(*ln))
            mid = ((top[0][0] + top[1][0]) / 2, (top[0][1] + top[1][1]) / 2)
            on_mid = [ends[k] for k in index.within(box) if geometry.distance(ends[k], mid) <= 0.4]
            return on_mid[:1]
    loose = [p for shape in shapes if not shape.closed for p in (shape.points[0], shape.points[-1])]
    segs = [seg for shape in shapes for seg in geometry.segments(shape.points)]
    tips = [ends[k] for k in index.within(box) if k >= wired]
    tips = [t for t in tips if any(geometry.distance_to_segment(t, s) <= CORNER_GAP for s in segs)]
    if tips and all(geometry.distance(t, p) > CORNER_GAP for t in tips for p in loose):
        middle = geometry.center(symbol.bbox)  # of several, the one it is centred on
        return [min(tips, key=lambda t: (round(geometry.distance(t, middle), 3), t))]
    base = _bare_triangle_base(symbol, scene)
    if loose or base:
        return loose or [base]
    corners = {p for shape in shapes for p in shape.points}
    return [
        c
        for c in corners
        if any(geometry.distance(c, ends[k]) <= CORNER_GAP for k in index.near(c, CORNER_GAP))
    ]


def _in_line(symbol: Symbol, text: Text, loose: bool = False, joined: Point | None = None) -> bool:
    """True if the text sits beyond the symbol along its pin axis, not beside it. Loosely,
    a name anchored at one end may overhang the symbol: it need only cross the pin's axis.
    A symbol without pins has its axis from `joined`, where a wire meets its outline, if
    known."""
    x0, y0, x1, y1 = symbol.bbox
    cx, cy = geometry.center(text.bbox)
    above_or_below = x0 - 0.5 <= cx <= x1 + 0.5 and not y0 < cy < y1
    left_or_right = y0 - 0.5 <= cy <= y1 + 0.5 and not x0 < cx < x1
    if symbol.pins:
        (ax, ay), horizontal = symbol.pins[0].at, geometry.is_horizontal(symbol.pins[0].line)
    elif joined:  # a wire on its left or right side gives a horizontal axis
        across = min(abs(joined[0] - x0), abs(joined[0] - x1))
        (ax, ay), horizontal = joined, across < min(abs(joined[1] - y0), abs(joined[1] - y1))
    else:
        return above_or_below or left_or_right
    tx0, ty0, tx1, ty1 = text.bbox

    upright = round(text.angle) % 180 == 0

    def overhangs(lo: float, hi: float, axis: float, a: float, b: float) -> bool:
        """Runs across the axis, as a name turned with its symbol does, with one end over
        the symbol, which spans a to b."""
        across = upright != horizontal
        ends = (a - 1 <= lo <= b + 1) or (a - 1 <= hi <= b + 1)
        return loose and across and lo - 0.5 <= axis <= hi + 0.5 and ends

    # The name sits past the end away from where the wire meets the pin.
    if horizontal:
        far = cx < x0 if ax > (x0 + x1) / 2 else cx > x1
        return (left_or_right or overhangs(ty0, ty1, ay, y0, y1)) and far
    far = cy < y0 if ay > (y0 + y1) / 2 else cy > y1
    return (above_or_below or overhangs(tx0, tx1, ax, x0, x1)) and far


def _assign_refs(
    symbols: list[Symbol],
    texts: _Texts,
    runs: Runs | None,
    profile: Profile,
    values: set[int],
    among_values: set[int],
    likely: dict[int, float] | None = None,
    ordered: dict | None = None,
) -> dict[int, int]:
    """Returns, by part id, the index of the text that names it.

    `values` holds the ids of texts drawn where a value goes, `among_values` those
    of texts drawn among values, and `likely`, by id, how likely each text is to be a
    designator, where a model was learned for the generator."""
    parts = [s for s in symbols if s.pins and not s.power and not s.ref]
    times = Counter(t.text for t in texts.texts)
    # A word that is some part's value is a value wherever it stands, as in a caption.
    value_words = {t.text for t in texts.texts if id(t) in values and not is_common_ref(t.text)}
    first_reach = profile.designator_first and runs
    lengths = Counter(len(split_ref(t.text)[2]) for t in texts.texts if is_common_ref(t.text))
    balls = [_ball_numbers(s, texts, profile) for s in parts]
    # One that two parts show, as each of several buttons its pad SW2, names no other either.
    shown = Counter(word for own in balls for word in {texts.texts[i].text for i in own})
    common = {i for own in balls for i in own if shown[texts.texts[i].text] > 1}
    candidates = []

    def _own_ref(symbol: Symbol) -> bool:
        return any(
            split_ref(texts.texts[ti].text) and runs.owns(symbol, texts.texts[ti].seq)
            for _, ti in texts.near(symbol.body or symbol.bbox, 3 * REF_SEARCH)
        )

    def _usual_nearby(symbol: Symbol) -> bool:
        """A designator of the usual form near the part that the model finds likely."""
        return any(
            split_ref(texts.texts[ti].text)
            and likely.get(id(texts.texts[ti]), 1.0) >= 0.5
            and not is_pin_name(symbol, texts.texts[ti], profile.pin_name_gap)
            for _, ti in texts.near(symbol.body or symbol.bbox, REF_SEARCH)
        )

    for si, symbol in enumerate(parts):
        # Where the designator is drawn first, that text may sit further away.
        reach = 3 * REF_SEARCH if first_reach else REF_SEARCH
        for gap, ti in texts.near(symbol.body or symbol.bbox, reach):
            if gap > REF_SEARCH and texts.texts[ti].seq != runs.first_text(symbol):
                continue
            if ti in balls[si] or ti in common:
                continue
            text = texts.texts[ti]
            if profile.colors.get("designator") and not profile.is_("designator", text.color):
                continue  # where designators have a colour of their own, only that
            match = split_ref(text.text)
            unit_suffix = bool(match and match.group(3) and match.group(3).startswith("."))
            p = likely.get(id(text)) if likely else None
            designator_coloured = bool(profile.colors.get("designator")) and profile.is_(
                "designator", text.color
            )
            if is_pin_name(symbol, text, profile.pin_name_gap) and not (
                unit_suffix
                or (
                    designator_coloured
                    and is_common_ref(text.text)
                    and (p is None or p >= SURE_DESIGNATOR)
                )
            ):
                continue
            # Where the designator is drawn first, the first text after a part names it,
            # whatever its form: GPIO1-1, USB-Serial/JTAG1.
            # Clear of the part: a text on it is drawing, such as a connector's caption.
            # And only where the part's own texts hold no usual designator: a unit with
            # its own reference may draw a pin name such as V+ first.
            first = first_reach and runs.first_text(symbol) == text.seq and gap > 0
            # A name of no usual form the model is sure of, for a part with no likely
            # designator of the usual form beside it: LCD_CON, not a net name by U1.
            surely = p is not None and p >= SURE_DESIGNATOR and gap > 0
            surely = surely and not match and not _usual_nearby(symbol)
            # Where each part is drawn right after its designator, that text names it
            # whatever its form: MOUSE, KEYBOARD.
            first = first or (ordered or {}).get(id(symbol)) is text
            # Any other word the model gives some chance competes too, at the cost of its
            # doubt: LCD_CON beside its connector, against LCD_D1, a net name there.
            weighed = p is not None and p >= WORD_FLOOR and gap > 0
            if not match and not (
                _name_like(text.text)
                and (surely or weighed or (first and not (runs and _own_ref(symbol))))
            ):
                continue
            cost = gap
            prefix = match.group(1).rstrip("$") if match else None
            if p is not None:  # the model weighs what the text says, and how it sits
                # Only its doubt counts: certain designators keep the distances they have.
                cost += UNLIKELY_COST * max(0.0, 1 - 2 * p)
                if prefix not in COMMON_PREFIXES:
                    cost += UNKNOWN_PREFIX_COST if p < 0.5 else ODD_PREFIX_COST
                if not match:  # at one distance, the usual form first
                    cost += UNUSUAL_FORM_COST
            elif prefix not in COMMON_PREFIXES:  # a pin name may be drawn first too
                cost += UNKNOWN_PREFIX_COST
                if not match:  # never ahead of a usual designator at the same distance
                    cost += LATER_FIELD_COST
            if prefix in TWO_TERMINAL_PREFIXES and len(symbol.pins) > MANY_PINS:
                cost += MANY_PINS_COST
            if profile.designators_outside and _belongs_to_a_pin(symbol, text, profile, texts):
                cost += INSIDE_BODY_COST
            if profile.names_by_layer and times[text.text] >= REPEATED:
                cost += UNLIKELY_COST
            if id(text) in values or text.text in value_words:
                cost += VALUE_FIRST_COST
            drawn_before = (ordered or {}).get(id(symbol))
            if drawn_before and drawn_before is not text and is_common_ref(drawn_before.text):
                cost += LATER_FIELD_COST  # names of parts set close may lie nearer than its own
            if id(text) in among_values and is_common_ref(text.text):
                cost += AMONG_VALUES_COST
            if runs and not runs.owns(symbol, text.seq):
                cost += OTHER_SYMBOL_COST
            elif runs and profile.designator_first and runs.first_text(symbol) != text.seq:
                cost += LATER_FIELD_COST
            # The only number so long on the page, as DS3231 beside U9, is a part number,
            # where U1201 has a C1201. It still names a part that has no other name.
            if prefix in COMMON_PREFIXES and len(match[2]) >= 4 and lengths[len(match[2])] == 1:
                cost = max(cost, min(cost + UNKNOWN_PREFIX_COST, UNPAIRED_COST - 1))
            candidates.append((cost, si, ti))
    candidates.sort()

    def weak_value(si: int, ti: int) -> bool:
        text = texts.texts[ti]
        first = (ordered or {}).get(id(parts[si])) is text or (
            first_reach and runs.first_text(parts[si]) == text.seq
        )
        return (
            not is_common_ref(text.text)
            and id(text) in among_values
            and likely is not None
            and likely.get(id(text), 1.0) < WORD_FLOOR
            and not first
        )

    pairs = geometry.best_pairs(candidates, UNPAIRED_COST)
    weak = {si for si, ti in pairs if weak_value(si, ti)} if profile.names_by_layer else set()
    if weak:
        # A device value can make it cheaper to give the part's real reference
        # to a distant drawing. Reserve nearby references for these weak owners;
        # equally close pieces and isolated distant fields remain in competition.
        nearest = {}
        gaps = {}
        for _, si, ti in candidates:
            gap = geometry.bbox_gap(parts[si].body or parts[si].bbox, texts.texts[ti].bbox)
            gaps[si, ti] = gap
            nearest[ti] = min((gap, si), nearest.get(ti, (gap, si)))
        kept = [
            (cost, si, ti)
            for cost, si, ti in candidates
            if not (
                nearest[ti][1] in weak
                and nearest[ti][0] <= FUNCTION_NAME_GAP
                and gaps[si, ti] > max(FUNCTION_NAME_GAP, nearest[ti][0] + PIECE_GAP)
                and id(texts.texts[ti]) not in among_values
                and (ordered or {}).get(id(parts[si])) is not texts.texts[ti]
            )
        ]
        if len(kept) != len(candidates):
            candidates = kept
            pairs = geometry.best_pairs(candidates, UNPAIRED_COST)

    # One text per symbol, minimising total cost. Then symbols drawn in pieces
    # (diode arrays, relay coils) share the text of the piece that got it.
    taken, used = set(), {}
    for si, ti in pairs:
        _set_ref(parts[si], texts.texts[ti].text)
        taken.add(si)
        used[ti] = si
    for _, si, ti in candidates:
        if si in taken or ti not in used:
            continue
        # Body pieces can share a reference; separate parts touching through their
        # pin tips cannot. Include pins only where a piece has no body graphics.
        other = parts[used[ti]]
        beside = (
            geometry.bbox_gap(parts[si].body or parts[si].bbox, other.body or other.bbox)
            <= PIECE_GAP
        )
        if runs.owns(parts[si], texts.texts[ti].seq) if runs else beside:
            _set_ref(parts[si], texts.texts[ti].text)
            taken.add(si)
    texts.used |= set(used)
    if profile.names_by_layer:
        # Keep the joint assignment stable before replacing a weak part number
        # from the value pass. Only an unused functional name may replace it;
        # removing candidates earlier can shift neighbouring parts' references.
        suspects = [(si, ti) for ti, si in used.items() if weak_value(si, ti)]
        replacements = _name_by_function(
            [parts[si] for si, _ in suspects],
            texts,
            profile,
            among_values,
            likely or {},
            {
                id(parts[si]): round(math.log10(likely[id(texts.texts[ti])] + 1e-12))
                for si, ti in suspects
            },
        )
        for k, ti in replacements.items():
            si, old = suspects[k]
            parts[si].unit = None
            del used[old]
            texts.used.discard(old)
            used[ti] = si
    if likely or profile.names_by_layer:
        unnamed = [p for k, p in enumerate(parts) if k not in taken]
        _name_by_function(unnamed, texts, profile, among_values, likely or {})
    named = {id(parts[si]): ti for ti, si in used.items()}
    return named | _name_from_afar(
        parts, texts, values | among_values, likely or {}, set().union(*balls)
    )


def _name_from_afar(
    parts: list[Symbol],
    texts: _Texts,
    values: set[int],
    likely: dict[int, float],
    balls: set[int],
) -> dict[int, int]:
    """Name each large part left without a name by the designator no part took that is
    nearest to it, if of all such parts it is the nearest to that one: a designator is set
    clear of the labels on the part's pins, or was left where the part once stood.
    Returns what _assign_refs() does."""
    unnamed = [s for s in parts if not s.ref and len(s.pins) >= MANY_PINS]
    options = []
    for k, symbol in enumerate(unnamed):
        for gap, ti in texts.near(symbol.body or symbol.bbox, FAR_REF_SEARCH):
            text = texts.texts[ti]
            sure = likely.get(id(text), 1.0) >= 0.5 and id(text) not in values and ti not in balls
            if sure and is_common_ref(text.text) and not is_pin_name(symbol, text):
                options.append((gap, k, ti))
    nearest_text = {k: ti for _, k, ti in sorted(options, reverse=True)}
    nearest_part = {ti: k for _, k, ti in sorted(options, reverse=True)}
    named = {}
    for k, ti in nearest_text.items():
        if nearest_part[ti] == k:
            _set_ref(unnamed[k], texts.texts[ti].text)
            texts.used.add(ti)
            named[id(unnamed[k])] = ti
    return named


def _fit_marks(marks: list[tuple[str, BBox]], texts: list[Text]) -> list[tuple[str, BBox]]:
    """The list's boxes at the scale the page is read at, found from where it prints their
    names: KiCad may give them at the size drawn though the page is printed smaller. Empty
    where most names are printed outside their boxes, as then the list is not of this print.
    A sheet that prints none of them leaves nothing to find a scale by, or to doubt."""
    printed = defaultdict(list)
    for text in texts:
        printed[text.text].append(geometry.center(text.bbox))
    ends, known = [], 0  # of the scales at which a name falls in its box
    for name, (x0, y0, x1, y1) in marks:
        if len(printed.get(name, ())) == 1 and x1 > 0 and y1 > 0:
            (x, y), known = printed[name][0], known + 1
            low = max(x / x1, y / y1)
            high = min(x / x0 if x0 > 0 else math.inf, y / y0 if y0 > 0 else math.inf)
            if low <= high:
                ends += [(low, -1), (high, 1)]  # -1 first: ends that meet overlap
    if not known:
        return marks
    ends.sort()
    depths = list(itertools.accumulate(-end for _, end in ends))
    most = max(depths, default=0)
    if most * 2 <= known:
        return []
    at = depths.index(most)
    low, high = ends[at][0], ends[at + 1][0]
    # The usual scales of a print first: the middle of the range is only near the true one.
    scale = next((s for s in PRINT_SCALES if low <= s <= high), (low + high) / 2)
    return [(name, tuple(v * scale for v in box)) for name, box in marks]


def _refs_from_marks(
    symbols: list[Symbol],
    marks: list[tuple[str, BBox]],
    texts: _Texts,
    named_by: dict[int, int],
) -> None:
    """Put right the designators read by those of the file's own list of symbols, `marks`:
    each has the box of its symbol and texts, so a part is the one whose box it fills most.
    A part in no box keeps a name the list has for no other part: it lists every symbol, so
    a name it lacks, such as +3V3, was misread."""
    parts = [s for s in symbols if s.pins and not s.power]
    index = GridIndex(cell=5.0, boxes=(box for _, box in marks))

    def area(box: BBox) -> float:
        return (box[2] - box[0] + 1) * (box[3] - box[1] + 1)  # of flat ones too

    around = [
        [m for m in index.within(s.bbox) if contains(grown(marks[m][1], MARK_SLACK), s.bbox)]
        for s in parts
    ]
    if sum(map(bool, around)) * 2 < len(parts):
        return  # most parts lie in no box: not the list of this drawing
    # A name read and listed alike comes first: a neighbour's box may fit as closely.
    fits = [
        (
            (marks[m][0] not in (part.ref, f"{part.ref}{part.unit}"))
            + 1
            - area(part.bbox) / area(grown(marks[m][1], MARK_SLACK)),
            k,
            m,
        )
        for k, (part, ms) in enumerate(zip(parts, around, strict=True))
        for m in ms
    ]
    own = dict(geometry.best_pairs(fits, UNPAIRED_COST))
    taken = set(own.values())
    left = {name for m, (name, _) in enumerate(marks) if m not in taken}
    renamed, let_go = [], []
    for k, part in enumerate(parts):
        if k not in own and around[k]:  # a piece of a part, apart from the rest of it
            own[k] = min(around[k], key=lambda m: (area(marks[m][1]), m))
        shown = f"{part.ref}{part.unit}"
        name = marks[own[k]][0] if k in own else part.ref if left & {part.ref, shown} else None
        # KiCad 7.0.0 to 7.0.2 list a unit as it is shown, U1A. "R?" is what every part not
        # numbered yet is listed as. Either way, what was read stands.
        if name in (part.ref, shown) or (name and "?" in name):
            continue
        if (old := named_by.pop(id(part), None)) is not None:
            texts.used.discard(old)
            let_go.append(old)
        part.ref, part.unit = name, None
        if name:
            renamed.append(part)
    # Once all have let go of theirs: of two that swap names, each held the other's text.
    for part in renamed:
        for _, ti in texts.near(part.body or part.bbox, REF_SEARCH):
            match, text = split_ref(texts.texts[ti].text), texts.texts[ti].text
            if text == part.ref or (match and "".join(match.group(1, 2)) == part.ref):
                part.unit = match.group(3) if match and text != part.ref else None
                texts.used.add(ti)
                named_by[id(part)] = ti
                break
    # A text let go of that names a listed part is still no value.
    names = {name for name, _ in marks}
    texts.used.update(i for i in let_go if texts.texts[i].text in names)


def _name_by_function(
    parts: list[Symbol],
    texts: _Texts,
    profile: Profile,
    among_values: set[int],
    likely: dict[int, float],
    previous_odds: dict[int, int] | None = None,
) -> dict[int, int]:
    """Editors take any name for a part, and designers name jumpers and connectors by
    what they do: I2C, PWR, LCD_CON. A part left without a designator takes an unused
    word beside it that is not one of its pin names, a value, a number or a note: the
    one the designator model finds likeliest by an order of magnitude, as HDMI is against
    its connector's part number HDMI-SWM-19, and the nearest of those alike. A word that
    stands elsewhere too is a value."""
    times = Counter(t.text for t in texts.texts)
    options = []
    for si, symbol in enumerate(parts):
        if len(symbol.pins) < 2:
            continue
        near = list(texts.near(symbol.body or symbol.bbox, 2 * FUNCTION_NAME_GAP))
        balls = _ball_numbers(symbol, texts, profile)
        here = Counter(texts.texts[ti].text for _, ti in near)
        for gap, ti in near:
            text = texts.texts[ti]
            word = text.text
            if (
                gap > FUNCTION_NAME_GAP
                or ti in balls
                or here[word] < times[word]
                or not _name_like(word)
                or word[:1].isdigit()
                or (profile.colors.get("designator") and not profile.is_("designator", text.color))
                or id(text) in among_values
                or _within_outline(symbol, text)
                or is_pin_name(symbol, text, profile.pin_name_gap)
            ):
                continue
            odds = round(math.log10(likely.get(id(text), 0.0) + 1e-12))
            if likely and odds < FUNCTION_ODDS:
                continue
            if previous_odds is not None and odds <= previous_odds[id(symbol)]:
                continue
            options.append((-odds, gap, si, ti))
    named = {}
    for _, _, si, ti in sorted(options):
        if si in named or ti in texts.used:
            continue
        parts[si].ref = texts.texts[ti].text
        named[si] = ti
        texts.used.add(ti)
    return named


def _designators_by_order(symbols: list[Symbol], scene: Scene, profile: Profile) -> dict:
    """By part id, the text in the designators' colour drawn right before the part's
    drawing, or right after it, where the generator draws each part's value, then its
    designator, together with the part. Exports differ in which comes first: the page's
    is the one that leaves nearly every such text near its part; none, if neither does."""
    if not profile.value_before_designator:
        return {}
    drawn = sorted(s.seq for s in scene.shapes)
    named = sorted(
        (t.seq, k) for k, t in enumerate(scene.fields) if profile.is_("designator", t.color)
    )
    seqs = [seq for seq, _ in named]
    before, after = {}, {}
    for part in symbols:
        if not part.pins or part.power or not part.shapes:
            continue
        start = min(scene.shapes[i].seq for i in part.shapes)
        end = max(scene.shapes[i].seq for i in part.shapes)
        k = bisect.bisect_left(seqs, start) - 1
        if k >= 0 and drawn[bisect.bisect_right(drawn, seqs[k])] == start:
            before[id(part)] = scene.fields[named[k][1]]
        j = bisect.bisect_right(drawn, end)
        k = bisect.bisect_left(seqs, drawn[j] if j < len(drawn) else math.inf) - 1
        if k >= 0 and seqs[k] > end:
            after[id(part)] = scene.fields[named[k][1]]
    parts = {id(s): s for s in symbols}

    def near(found: dict) -> int:
        return sum(
            geometry.bbox_gap(parts[i].bbox, t.bbox) <= REF_SEARCH / 2 for i, t in found.items()
        )

    # The right direction leaves no part at either end of the page without a text; and
    # designators set far off, nearer the next part, say nothing against the usual one.
    best = max((before, after), key=lambda found: (len(found), near(found)))
    usual = len(before) > len(after)
    return best if usual or near(best) >= NEAR_SHARE * len(best) else {}


def _names_beside_pin_texts(symbols: list[Symbol], scene: Scene, profile: Profile) -> set[int]:
    """Ids of the texts that name a part, whatever their form, by the drawing order: the one
    word near the part but clear of it and its pins that is drawn right before or after the
    block of its pins' names and numbers, as Eagle draws a part's name."""
    texts = sorted(scene.fields + scene.pin_numbers, key=lambda t: t.seq)
    index = GridIndex(boxes=(t.bbox for t in texts))
    values = values_run(scene.fields) | values_run(scene.fields, LAYER_NEIGHBOURS)
    out = set()
    for part in symbols:
        if part.power or len(part.pins) <= 2:
            continue
        own = [
            k
            for k in sorted(index.within(grown(part.bbox, PIN_NAME_GAP)))
            if id(texts[k]) not in values
            and (texts[k].text.isdigit() or is_pin_name(part, texts[k], profile.pin_name_gap))
        ]
        # All in turn, but for a few no pin was read for.
        if len(own) <= 2 or own[-1] - own[0] >= 1.5 * len(own):
            continue
        ends = [texts[k] for k in (own[0] - 1, own[-1] + 1) if 0 <= k < len(texts)]
        near = [
            t
            for t in ends
            if 0 < geometry.bbox_gap(t.bbox, part.bbox) <= REF_SEARCH and id(t) not in values
        ]
        if len(near) == 1 and _name_like(near[0].text):
            out.add(id(near[0]))
    return out


def _values_by_order(scene: Scene, profile: Profile) -> set[int]:
    """Ids of the texts that drawing order shows are values, where each part's value
    is drawn right before its designator: in a run of designator-coloured texts drawn
    back to back, every second one counting back from the last."""
    if not profile.value_before_designator:
        return set()
    order = sorted(
        [(t.seq, 0, k) for k, t in enumerate(scene.fields)]
        + [(s.seq, 1, k) for k, s in enumerate(scene.shapes)]
    )
    values, run = set(), []
    for _, kind, k in [*order, (0, 1, -1)]:
        if kind == 0 and profile.is_("designator", scene.fields[k].color):
            run.append(scene.fields[k])
            continue
        values |= {id(t) for t in run[-2::-2]}
        run = []
    return values


def _among_values(scene: Scene, profile: Profile) -> set[int]:
    """Where all part names are drawn together, and all values, as Eagle draws layer by
    layer: ids of texts that look like designators but are drawn among values, as A20
    is among 10k and 3.3V."""
    if not profile.names_by_layer:
        return set()
    run = values_run(scene.fields, LAYER_NEIGHBOURS)
    return {id(t) for t in scene.fields if id(t) in run and split_ref(t.text)}


def _set_ref(symbol: Symbol, text: str) -> None:
    match = split_ref(text)
    if not match:  # a name of the designer's own, taken whole
        symbol.ref, symbol.unit = text, None
        return
    prefix, number, unit = match.groups()
    symbol.ref = prefix + number
    symbol.unit = unit or None


def _name_like(word: str) -> bool:
    """One word with a letter in it that is not a value or a lone letter, as a pin
    name such as K is: it may name a part."""
    return (
        len(word) > 1
        and any(c.isalpha() for c in word)
        and not any(c.isspace() for c in word)
        and not PART_VALUE.match(word)
        and not PIN_NAME.match(word)
    )


def whole_names(
    pages: list[list[Symbol]], dotted_units: bool = False, pad_gates: bool = False
) -> None:
    """A designator of no usual prefix with a unit after its number is a name, such as
    I2C or GPIO1-1, and so is T2.1 but for a generator that writes units so, unless the
    document shows it in other units too, as CM1A and CM1B. Units of one part share no
    pads, so where every unit shows the same pin numbers, as R11A and R11B do, each is a
    part of its own. With `pad_gates`, as in Eagle, a gate of one unnumbered pin, such as
    J1-3, is the connector's pin on that pad; OrCAD numbers a part's units so."""
    contacts: dict[str, list[tuple[Symbol, str]]] = {}
    for s in (s for symbols in pages if pad_gates for s in symbols if s.ref and len(s.pins) == 1):
        match = GATE.match(s.ref + (s.unit or ""))
        if match and match.group(2)[0] == "-" and s.pins[0].how in (None, "position"):
            contacts.setdefault(match.group(1), []).append((s, match.group(2)))
    for ref, gates in contacts.items():
        if len({unit for _, unit in gates}) > 1:
            for s, unit in gates:
                s.ref, s.unit = ref, unit
                s.pins[0].number, s.pins[0].how = unit[1:], "read"
    units: dict[str, dict[str, set[str]]] = {}
    for symbols in pages:
        for s in symbols:
            if s.ref and s.unit:
                numbers = units.setdefault(s.ref, {}).setdefault(s.unit, set())
                numbers |= {p.number for p in s.pins if p.number}
    for symbols in pages:
        for s in symbols:
            if not (s.ref and s.unit):
                continue
            drawn = list(units[s.ref].values())
            if len(drawn) > 1:
                if drawn[0] and all(numbers == drawn[0] for numbers in drawn):
                    s.ref, s.unit = s.ref + s.unit, None
                continue
            match = REFDES.match(s.ref)
            usual = match and match.group(1).rstrip("$") in COMMON_PREFIXES
            if match and (not usual or (s.unit.startswith(".") and not dotted_units)):
                s.ref, s.unit = s.ref + s.unit, None
    if pad_gates:
        _join_worded_gates([s for symbols in pages for s in symbols if s.ref])


def _join_worded_gates(symbols: list[Symbol]) -> None:
    """Gates called by words after their part's name, as Eagle prints them: U9_MCU_PWR and
    U9_MCU_IO, where nothing is U9, and U2.PWR beside a U2. Units of one part share no
    pads, as R1_USB and R1_EPD do."""
    pads: dict[str, set[str]] = {}
    gates: dict[str, set[str]] = {}
    for s in symbols:
        pads.setdefault(s.ref, set()).update(p.number for p in s.pins if p.number)
        if (match := WORDED_GATE.match(s.ref)) and is_common_ref(match[1]):
            gates.setdefault(match[1], set()).add(s.ref)
    joined = set()
    for ref, names in gates.items():
        if ref in pads:
            names = {name for name in names if name[len(ref)] == "."} | {ref}
        shown = [pads[name] for name in names]
        if len(names) > 1 and all(shown) and len(set().union(*shown)) == sum(map(len, shown)):
            joined |= names - {ref}
    for s in symbols:
        if s.ref in joined:
            s.ref, s.unit = WORDED_GATE.match(s.ref).groups()


def _number_pins(symbols: list[Symbol], scene: Scene, profile: Profile, taken: set[int]) -> None:
    """Pin numbers from the texts beside pins, leaving out texts already taken as
    designators or net names (`taken` holds their ids)."""
    # In a colour of their own they are pad numbers whatever they say: 3V3, 0.13.
    own_colour = not profile.colors["pin_number"] & profile.colors["field"]
    texts = [
        t for t in scene.pin_numbers if id(t) not in taken and (own_colour or not _is_value(t.text))
    ]
    # Where pads are always numbered, a sign or a word by a pin is its name.
    numbered = not profile.pin_numbers_have_digits
    numbers = [t for t in texts if numbered or any(c.isdigit() for c in t.text)]
    words = [t for t in texts if not (numbered or any(c.isdigit() for c in t.text))]
    # The contacts of a connector drawn apart are numbered already, by their labels.
    owned = [(p, s) for s in symbols if s.ref for p in s.pins if p.how != "read"]
    pins = [p for p, _ in owned]
    # A wire drawn over most of a pin hides its length, but the number stays over all of it.
    wires = GridIndex(boxes=(geometry.bbox_of(wire) for wire in scene.wires))

    def whole(pin: Pin) -> Segment:
        inner, tip = pin.line
        if not 0 < geometry.distance(inner, tip) < SHORT_PIN:
            return pin.line
        x, y = geometry.unit(inner, tip)
        end = (inner[0] + SHORT_PIN * x, inner[1] + SHORT_PIN * y)
        over = (scene.wires[k] for k in wires.near(tip, CORNER_GAP))
        covered = any(
            all(geometry.distance_to_segment(p, wire) <= CORNER_GAP for p in (tip, end))
            for wire in over
        )
        return (inner, end) if covered else pin.line

    long = profile.pin_numbers_above
    lines = [whole(pin) if long else pin.line for pin in pins]
    index = GridIndex(boxes=(geometry.bbox_of(line) for line in lines))

    options = []
    edges = {id(s): _body_edges(s) for s in symbols if s.ref and len(s.pins) > 2 and s.body}
    for t, text in enumerate(numbers):
        vertical_text = round(text.angle) % 180 == 90
        for i in index.near(geometry.center(text.bbox), PIN_NUMBER_GAP + 1):
            if _inside_edges(edges.get(id(owned[i][1])), text):
                continue  # a pin name
            gap = _number_gap(
                text.bbox, lines[i], profile.pin_numbers_above, profile.pin_numbers_overhang
            )
            if gap is not None:
                # A number usually reads along its pin; one turned across it costs more.
                across = geometry.is_horizontal(lines[i]) == vertical_text
                options.append((gap + OTHER_SIDE_COST * across, i, t))

    # Each number names one pin and each pin has one number: the pairing of least total
    # gap, so a number between two pins goes where it leaves no other unpaired.
    named, used = set(), set()
    for i, t in geometry.best_pairs(options, UNPAIRED_COST):
        pins[i].number = PAD_COUNT.sub("", numbers[t].text)  # "A6*2": pin A6, two pads
        pins[i].how = "read"
        named.add(i)
        used.add(t)

    # A part that shows pad numbers shows them on its pins alike: a number by one pin
    # only of a two-pin part is its value, as 33 printed over a resistor's end is.
    count: dict[str, list[int]] = {}
    for i, (_, symbol) in enumerate(owned):
        count.setdefault(symbol.ref, []).append(i)
    for mine in count.values():
        read = [i for i in mine if i in named]
        if len(read) == 1 and (
            len(mine) == 2
            or (
                len(mine) == 3
                and pins[read[0]].number
                and len(pins[read[0]].number) == 1
                and not pins[read[0]].number.isdigit()
            )
        ):
            pins[read[0]].number = pins[read[0]].how = None
            named.discard(read[0])

    rest = [k for k in range(len(numbers)) if k not in used]
    used |= {rest[k] for k in _number_rows(symbols, [numbers[k] for k in rest])}
    _number_inside_connectors(
        symbols,
        numbers,
        used,
        profile.pin_name_gap,
        include_headers=not profile.pin_numbers_have_digits,
    )

    # Small parts often hide pin numbers. Diodes are numbered from one end of
    # the triangle, other parts from the top or bottom, then the left.
    signs = [*scene.fields, *numbers, *scene.pin_names] if profile.plus_pin_names else []
    pluses = [t for t in signs if t.text == "+"]
    by_ref: dict[str, list[Symbol]] = {}
    for s in symbols:
        if s.ref:
            by_ref.setdefault(s.ref, []).append(s)
    for parts in by_ref.values():
        part_pins = [p for s in parts for p in s.pins]
        if any(p.number for p in part_pins):
            continue
        drawn = sorted(part_pins, key=lambda p: p.shape)
        in_order = profile.pins_in_order and len(parts) == 1 and not parts[0].unit
        if in_order and len(drawn) == 2:
            _number_in_order(drawn)
            continue
        if len(part_pins) > 2:
            continue
        plus = _by_plus(parts, pluses, symbols)
        if plus:  # pads named for the + drawn at one of them
            minus = next(p for p in part_pins if p is not plus)
            plus.number, minus.number = profile.plus_pin_names
            plus.how = minus.how = "pad names"
            continue
        triangles = [t for s in parts for t in _diode_triangles(s, scene)]
        tips = [] if triangles else [v for s in parts for v in _triangle_corners(s, scene)]
        # Two that face each other, as in a bidirectional suppressor, show no cathode.
        both_ways = len(part_pins) == 2 and _opposed(triangles)
        triangle = triangles[0] if triangles and not both_ways else None
        is_diode = len(part_pins) == 2 and bool(triangle or tips)
        if is_diode:

            def from_cathode(pin: Pin, triangle=triangle, tips=tips) -> list[float]:
                if triangle:  # it points at the cathode
                    apex, base = triangle
                    return [geometry.distance(pin.at, apex) - geometry.distance(pin.at, base)]
                return [round(min(geometry.distance(end, v) for v in tips), 1) for end in pin.line]

            order = sorted(part_pins, key=from_cathode, reverse=profile.diode_pin_one_is_anode)
            if profile.diode_pin_names:  # pads named for the cathode and the anode
                cathode, anode = order[::-1] if profile.diode_pin_one_is_anode else order
                cathode.number, anode.number = profile.diode_pin_names
                cathode.how = anode.how = "pad names"
                continue
        elif both_ways and not profile.hidden_pin_one_at_bottom:
            # Turned or not, pin 1 is drawn first.
            order = sorted(part_pins, key=lambda p: p.shape)
        else:
            down = -1 if profile.hidden_pin_one_at_bottom else 1
            order = sorted(part_pins, key=lambda p: (down * p.at[1], p.at[0]))
            if len(parts) == 1 and len(order) == 2:
                letters = re.match(r"[A-Z]*", parts[0].ref).group()
                if at := _plus_of(parts[0], scene):  # pin 1 is the positive
                    order.sort(key=lambda p: geometry.distance(p.at, at))
                elif one := profile.pin_one_drawn.get(letters):
                    order = drawn if one == "first" else drawn[::-1]
        for number, pin in enumerate(order, 1):
            pin.number = str(number)
            pin.how = "polarity" if is_diode else "position"

    unused = [t for k, t in enumerate(numbers) if k not in used] + words
    # Texts in a colour both roles share are in both lists; each names one pin at most.
    seen = {id(t) for t in unused}
    _name_pins(
        symbols,
        unused + [t for t in scene.fields if id(t) not in seen] + scene.pin_names,
        profile.pin_name_gap,
    )

    # Last, a transistor with neither numbers nor names shown: its pins by role. A
    # potentiometer or a three-way jumper has two ends facing apart and a wiper or
    # common pad square to them, which is pin 2; its ends count as two-pin parts do.
    by_text = any(_numbered_as_text(s) for s in symbols)
    down = -1 if profile.hidden_pin_one_at_bottom else 1
    for parts in by_ref.values():
        part_pins = [p for s in parts for p in s.pins]
        if any(p.number for p in part_pins):
            continue
        # A unit shows only its own share of the numbers.
        in_order = profile.pins_in_order and len(parts) == 1 and not parts[0].unit
        if in_order and not any(p.name for p in part_pins):
            _number_in_order(sorted(part_pins, key=lambda p: p.shape), by_text)
            continue
        roles = _transistor_roles(parts, scene)
        how = "role"
        package = next((p for s in parts if (p := _package(s.value, profile.pin_roles))), None)
        if roles and package:  # a package whose pads the profile knows by role
            roles = [(pin, package[role]) for pin, role in roles if role in package]
            how = "package"
        middle = _middle_pin(part_pins) if not roles else None
        own = {p.shape for p in part_pins}
        body = [scene.shapes[i] for s in parts for i in s.shapes if i not in own]
        lines = [s for s in body if len(s.points) == 2]
        pads = [s for s in body if s.filled and s.closed]
        if middle and not _bars_ahead(middle, lines, pads):  # a transistor's is its control
            ends = sorted(
                (p for p in part_pins if p is not middle), key=lambda p: (down * p.at[1], p.at[0])
            )
            roles = [(ends[0], "1"), (middle, "2"), (ends[1], "3")]
            how = "position"
            # A solder jumper's ends lie in pads alike: which is 1 depends on how it was
            # turned. A wrong guess joins nets wrongly, so only the common pad is named
            # where the generator's symbols do not all turn alike.
            if all(_in_any(p.line[0], pads) for p in ends):
                roles = [(middle, "2")]
                if profile.pads_turn_from_two:
                    roles += zip(_in_turn(middle, ends), ("1", "3"), strict=True)
        for pin, role in roles:
            pin.number = role
            pin.how = how


def _package(value: str | None, packages: dict[str, dict[str, str]]) -> dict[str, str] | None:
    """The pads by role of the first package named in a part's value, if any."""
    value = (value or "").casefold()
    return next((pads for name, pads in packages.items() if name.casefold() in value), None)


def _apply_pin_roles(symbols: list[Symbol], packages: dict[str, dict[str, str]]) -> None:
    """Map transistor pins labelled by role to pad numbers once values are assigned."""
    by_ref: dict[str, list[Symbol]] = {}
    for s in symbols:
        if s.ref:
            by_ref.setdefault(s.ref, []).append(s)
    for parts in by_ref.values():
        package = next((p for s in parts if (p := _package(s.value, packages))), None)
        if not package:
            continue
        for s in parts:
            for pin in s.pins:
                if pin.how == "role" and pin.number in package:
                    pin.number, pin.how = package[pin.number], "package"


def names_apart(symbols: list[Symbol], role_pads: dict[str, str] | None = None) -> None:
    """A pin known by the name drawn beside it, or by a transistor's role, shows no pad
    number: the name is kept as its name and its number left unknown, for a netlist
    that a board is read with must not give it a pad that may not exist. A transistor's
    roles take their usual pads where the generator has some, and are flagged; not where the
    part has other units, whose pads they would be taken for, or is a leaded transistor by
    its value, whose order differs. Names that count
    a part's pins from 1, as on a header, are taken for its numbers, and flagged, though a
    few be unread or words; not where the part has other units, whose numbers they may
    repeat. Takes every page's
    symbols at once."""
    drawn = Counter(symbol.ref for symbol in symbols)
    pins_of = Counter(symbol.ref for symbol in symbols for _ in symbol.pins)
    for symbol in symbols:
        usual = pins_of[symbol.ref] == 3 and not LEADED.match(symbol.value or "")
        named = [pin.number for pin in symbol.pins if pin.how == "name"]
        count = {str(k) for k in range(1, len(symbol.pins) + 1)}
        digits = [name for name in named if name.isdecimal()]
        counted = (
            drawn[symbol.ref] == 1
            and len(digits) > 1
            and len(digits) >= COUNTED_SHARE * len(symbol.pins)
            and len(set(digits)) == len(digits)
            and count.issuperset(digits)
            and all(pin.number is None or pin.how == "name" for pin in symbol.pins)
        )
        # A letter over its lead reads as a number; one past the end of its lead, as a name.
        letters = {pin.number or pin.name for pin in symbol.pins}
        if (
            usual
            and role_pads
            and letters in ({"B", "C", "E"}, {"G", "D", "S"})
            and "name" in {pin.how for pin in symbol.pins}
        ):
            for pin in symbol.pins:
                pin.number, pin.how = pin.number or pin.name, "role"
        for pin in symbol.pins:
            if counted and pin.number in count:
                pin.name = pin.number
            elif pin.how == "role" and role_pads and usual:
                pin.name, pin.number, pin.how = pin.number, role_pads[pin.number], "position"
            elif pin.how in NAMED:
                pin.name, pin.number, pin.how = pin.number, None, None


def _middle_pin(pins: list[Pin]) -> Pin | None:
    """Of three pins, the one square to the other two, which face apart on one axis."""
    if len(pins) != 3:
        return None
    for k, middle in enumerate(pins):
        a, b = (p for j, p in enumerate(pins) if j != k)
        u, v, w = (geometry.unit(*p.line) for p in (middle, a, b))
        apart = dot(v, w) < -0.99
        on_axis = abs(v[0] * (b.at[1] - a.at[1]) - v[1] * (b.at[0] - a.at[0])) < 0.1
        if apart and on_axis and abs(dot(u, v)) < 0.1:
            return middle
    return None


def _transistor_roles(parts: list[Symbol], scene: Scene) -> list[tuple[Pin, str]]:
    """Names for the pins of a transistor drawn without numbers. The base or gate is
    the pin square to the other two, leading to a bar; the emitter or
    source is the one nearer the arrowhead along the drawing, and a body diode, which
    joins both, is not taken for it. A bipolar transistor leaves its bar on slants. In a part
    named as a transistor the bar may be a filled rectangle and the arrowhead three lines,
    as Eagle draws them; elsewhere those are a potentiometer's, a jumper's or a diode's."""
    pins = [p for s in parts for p in s.pins]
    if len(pins) != 3:
        return []
    own = {p.shape for p in pins}
    body = [scene.shapes[i] for s in parts for i in s.shapes if i not in own]
    lines = [s for s in body if len(s.points) == 2 and not s.closed]
    pads = [s for s in body if s.filled and s.closed]
    named = any(TRANSISTOR.match(s.ref or "") for s in parts)
    heads = _line_triangles(lines) if named else []
    if len(heads) <= MAX_HEADS:
        body += heads
    for k, control in enumerate(pins):
        a, b = (p for j, p in enumerate(pins) if j != k)
        u, v, w = (geometry.unit(*p.line) for p in (control, a, b))
        if abs(dot(v, w)) < 0.99 or abs(dot(u, v)) > 0.1:
            continue
        bars = _bars_ahead(control, lines, pads, filled=named)
        if not bars:
            continue
        arrows = [s for s in body if s.closed and len(_corners(s)) in (3, 4)]
        arrows = [s for s in arrows if longest_side(s.bbox) < ARROW_SIZE]
        best = None
        for arrow in arrows:
            da, db = _path_lengths(body, arrow, (a.line[0], b.line[0]))
            if abs(da - db) > MEET and (best is None or abs(da - db) > best[0]):
                best = (abs(da - db), a if da < db else b)
        if best is None:
            return []
        emitter = best[1]
        other = b if emitter is a else a
        # A bipolar transistor's emitter and collector leave its base bar on slants. A
        # MOSFET has slants too, in its arrowhead and body diode, but none on its gate.
        slants = any(
            not geometry.is_axis_aligned(tuple(s.points), 0.01)
            and any(geometry.distance_to_segment(p, bar) <= 0.1 for p in s.points for bar in bars)
            for s in lines
        )
        names = ("B", "E", "C") if slants else ("G", "S", "D")
        return list(zip((control, emitter, other), names, strict=True))
    return []


def _bars_ahead(
    pin: Pin, lines: list[Shape], pads: list[Shape], filled: bool = False
) -> list[tuple[Point, ...]]:
    """Bars the pin meets when carried inwards, square to its lead, at their middle
    or end, as a transistor's base or gate does; with `filled`, thin rectangles too."""
    (x, y), (dx, dy) = pin.line[0], geometry.unit(pin.line[1], pin.line[0])
    ahead = [(x + dx * t / 10, y + dy * t / 10) for t in range(int(BAR_REACH * 10) + 1)]
    bars = [
        tuple(s.points)
        for s in lines
        if abs(dot(geometry.unit(s.points[0], s.points[-1]), geometry.unit(*pin.line))) < 0.1
    ]
    # The edge of a filled pad, drawn over its outline, is no bar.
    edges = [seg for s in pads for seg in geometry.segments(s.points)]
    bars = [b for b in bars if not all(_on_any(p, edges) for p in b)]
    # Nor is the bridge of a solder jumper, which runs from one pad into another.
    bars = [b for b in bars if not _bridges(b, pads)]
    if filled:
        bars += [edge for s in pads for edge in _bar_edges(s, geometry.unit(*pin.line))]
    return [bar for bar in bars if any(geometry.distance_to_segment(q, bar) <= 0.1 for q in ahead)]


def _bar_edges(pad: Shape, lead: Point) -> list[Segment]:
    """The long edges of a filled rectangle thin along a lead and long across it, as Eagle
    draws a transistor's base."""
    x0, y0, x1, y1 = pad.bbox
    if len(_corners(pad)) != 4 or longest_side(pad.bbox) < BAR_THIN * min(x1 - x0, y1 - y0):
        return []
    if y1 - y0 > x1 - x0:
        edges = [((x0, y0), (x0, y1)), ((x1, y0), (x1, y1))]
    else:
        edges = [((x0, y0), (x1, y0)), ((x0, y1), (x1, y1))]
    return edges if abs(dot(geometry.unit(*edges[0]), lead)) < 0.1 else []


def _line_triangles(lines: list[Shape]) -> list[Shape]:
    """Small triangles of three lines that meet end to end, each as one closed shape."""
    joined: dict[Point, set[Point]] = {}
    for s in lines:
        if longest_side(s.bbox) < ARROW_SIZE:
            p, q = (tuple(round(v, 2) for v in end) for end in s.points)
            joined.setdefault(p, set()).add(q)
            joined.setdefault(q, set()).add(p)
    return [
        replace(lines[0], points=[p, q, r, p], bbox=geometry.bbox_of((p, q, r)))
        for p in joined
        for q in joined[p]
        for r in joined[p] & joined[q]
        if p < q < r
    ]


def _in_any(p: Point, pads: list[Shape]) -> bool:
    return any(geometry.in_polygon(p, s.points) for s in pads)


def _bridges(line: tuple[Point, ...], pads: list[Shape]) -> bool:
    """Whether a line's two ends lie in two different pads."""
    ends = [{k for k, s in enumerate(pads) if geometry.in_polygon(p, s.points)} for p in line]
    return all(ends) and len(ends[0] | ends[1]) >= 2 and ends[0] != ends[1]


def _on_any(p: Point, segs: list[Segment]) -> bool:
    return any(geometry.distance_to_segment(p, seg) <= MEET for seg in segs)


def _corners(shape: Shape) -> set[Point]:
    return {(round(x, 2), round(y, 2)) for x, y in shape.points}


def _path_lengths(
    body: list[Shape], start: Shape, ends: tuple[Point, Point]
) -> tuple[float, float]:
    """Distances along the drawing's lines from one of its shapes to two points on it."""
    offsets = list(itertools.accumulate((len(s.points) for s in body), initial=0))
    nodes = [p for s in body for p in s.points] + list(ends)
    edges: dict[int, list[tuple[float, int]]] = {k: [] for k in range(len(nodes))}

    def link(i: int, j: int) -> None:
        length = geometry.distance(nodes[i], nodes[j])
        edges[i].append((length, j))
        edges[j].append((length, i))

    segs = [
        (o + n, o + n + 1)
        for s, o in zip(body, offsets[:-1], strict=True)
        for n in range(len(s.points) - 1)
    ]
    heads = [
        (s, o)
        for s, o in zip(body, offsets[:-1], strict=True)
        if s.closed and longest_side(s.bbox) < ARROW_SIZE
    ]
    for i, j in segs:
        link(i, j)
    for p in range(len(nodes)):
        for i, j in segs:
            if (
                p not in (i, j)
                and geometry.distance_to_segment(nodes[p], (nodes[i], nodes[j])) <= MEET
            ):
                link(p, i)
                link(p, j)
        # A line ending under an arrowhead, inside it, meets it.
        for s, o in heads:
            if geometry.in_polygon(nodes[p], s.points):
                for n in range(o, o + len(s.points)):
                    link(p, n)
    k = body.index(start)
    best = {n: 0.0 for n in range(offsets[k], offsets[k + 1])}
    queue = [(0.0, n) for n in best]
    while queue:
        d, n = heapq.heappop(queue)
        if d > best[n]:
            continue
        for length, m in edges[n]:
            if d + length < best.get(m, float("inf")):
                best[m] = d + length
                heapq.heappush(queue, (d + length, m))
    far = float("inf")
    return best.get(len(nodes) - 2, far), best.get(len(nodes) - 1, far)


def _number_inside_connectors(
    symbols: list[Symbol],
    numbers: list[Text],
    used: set[int],
    name_gap: float,
    include_headers: bool = True,
) -> None:
    """Read a complete, unambiguous 1..N inventory printed inside a connector.

    Other parts may use numeric signal names. Existing pad readings take priority.
    """
    prefixes = (
        {"J", "P", "CN", "CON", "H", "JP", "HDR", "X"}
        if include_headers
        else {"J", "P", "CN", "CON"}
    )
    index = GridIndex(cell=5.0, boxes=(t.bbox for t in numbers))
    for symbol in symbols:
        ref = REFDES.match(symbol.ref or "")
        pins = symbol.pins
        if not ref or ref.group(1).rstrip("$") not in prefixes:
            continue
        if not symbol.body or len(pins) < 2 or any(p.number for p in pins):
            continue
        wanted = {str(k) for k in range(1, len(pins) + 1)}
        printed = [
            (t, numbers[t])
            for t in sorted(index.within(symbol.body))
            if t not in used and numbers[t].text in wanted and _within_outline(symbol, numbers[t])
        ]
        if len(printed) != len(pins) or {text.text for _, text in printed} != wanted:
            continue
        pairs = []
        for t, text in printed:
            c = geometry.center(text.bbox)
            vertical = round(text.angle) % 180 == 90
            reach = name_gap + SIDE_BEARING * text.size + longest_side(text.bbox) / 2
            fits = []
            for pin in pins:
                inward = geometry.unit(pin.at, pin.line[0])
                side = (-inward[1], inward[0])
                lo, hi = geometry.extent(text.bbox, side)
                across = geometry.dot(pin.line[0], side)
                ahead = geometry.dot((c[0] - pin.line[0][0], c[1] - pin.line[0][1]), inward)
                if (
                    geometry.is_horizontal(pin.line) != vertical
                    and ahead > 0
                    and geometry.distance(c, pin.line[0]) <= reach
                    and lo - SIDE_BEARING * text.size <= across <= hi + SIDE_BEARING * text.size
                ):
                    fits.append(pin)
            if len(fits) != 1:
                break
            pairs.append((fits[0], t))
        if len(pairs) != len(pins) or len({id(pin) for pin, _ in pairs}) != len(pins):
            continue
        for pin, t in pairs:
            pin.number, pin.how = numbers[t].text, "read"
            used.add(t)


def _number_rows(symbols: list[Symbol], numbers: list[Text]) -> set[int]:
    """Number each row of unnumbered pins from the numbers at its ends: card sockets
    and headers may mark only the first pin of a row, past it or as pin 1 beside it,
    or the first and last. With one mark the count goes up from it. Returns the
    indices of the numbers used."""
    used: set[int] = set()
    for symbol in symbols:
        if not symbol.ref:
            continue
        for row in _rows(symbol.pins):
            numbered = [p for p in row if p.number]
            if len(numbered) >= 2:
                _fill_row(row, symbol, numbers, used)
                continue
            if numbered:
                # Only an end pin numbered, and as the first: its mark sits beside it.
                end = numbered[0]
                if end not in (row[0], row[-1]) or end.number != "1":
                    continue
                row = row if end is row[0] else row[::-1]
                a, step = 1, 1
            else:
                first = _row_mark(row, numbers, used)
                last = _row_mark(row[::-1], numbers, used)
                if first is None and last is None:
                    continue
                if first is not None and last is not None:
                    a, b = (int(numbers[k].text) for k in (first, last))
                    if abs(a - b) != len(row) - 1:
                        continue
                    step = 1 if b > a else -1
                else:
                    row = row if first is not None else row[::-1]
                    a, step = int(numbers[first if first is not None else last].text), 1
                used |= {k for k in (first, last) if k is not None}
            for n, pin in enumerate(row):
                pin.number = str(a + step * n)
                pin.how = "row"
    return used


def _row_mark(row: list[Pin], numbers: list[Text], used: set[int]) -> int | None:
    """The number set past the first pin of a row, in line with its pins."""
    end, inner = row[0], row[1]
    out = geometry.unit(inner.at, end.at)
    pitch = geometry.distance(inner.at, end.at)
    (x0, y0), (x1, y1) = end.line
    flat = geometry.is_horizontal(end.line)
    lo, hi = sorted((x0, x1) if flat else (y0, y1))
    marks = []
    for k, text in enumerate(numbers):
        if k in used or not text.text.isdigit():
            continue
        cx, cy = geometry.center(text.bbox)
        ahead = dot((cx - end.at[0], cy - end.at[1]), out)
        t0, _, t1, _ = text.bbox if flat else (text.bbox[1], 0, text.bbox[3], 0)
        if 0 < ahead <= ROW_HEAD_REACH * pitch and t0 <= hi and lo <= t1:
            marks.append((ahead, k))
    return min(marks)[1] if marks else None


def _row_fit(row: list[Pin]) -> tuple[str, int, int, int] | None:
    """The progression prefix + (a + k * step) most of a row's numbers follow, as
    (prefix, a, step, how many follow it), tried through each pair of numbered pins
    sharing a prefix; None for no pair."""
    by_prefix: dict[str, list[tuple[int, int]]] = {}
    for k, pin in enumerate(row):
        if pin.number and (m := ROW_NUMBER.match(pin.number)):
            by_prefix.setdefault(m.group(1), []).append((k, int(m.group(2))))
    best = None
    for prefix, known in by_prefix.items():
        for (i, x), (j, y) in itertools.combinations(known, 2):
            step, off = divmod(y - x, j - i)
            if off or step not in ROW_STEPS:
                continue
            a = x - step * i
            fits = sum(n == a + step * k for k, n in known)
            if best is None or fits > best[3]:
                best = (prefix, a, step, fits)
    return best


def _fill_row(row: list[Pin], symbol: Symbol, numbers: list[Text], used: set[int]) -> None:
    """Number the pins of a row whose numbers mostly follow a progression: a pin read with
    none takes its place in it, and one read otherwise takes it where an unused text of
    that number lies beside it. Where fewer follow it, only a pin with none beside such a
    text does."""
    fit = _row_fit(row)
    if fit is None or fit[3] < MIN_ROW:
        return
    mostly = fit[3] >= ROW_FIT * len(row)
    prefix, a, step, _ = fit
    taken = {p.number for p in symbol.pins if p.number}
    for k, pin in enumerate(row):
        num = a + step * k
        want = f"{prefix}{num}"
        if pin.number == want or num < 1 or want in taken:
            continue
        if pin.number is None and mostly:
            pin.number, pin.how = want, "row"
            taken.add(want)
            continue
        if pin.number and not mostly:
            continue
        beside = [
            t
            for t, text in enumerate(numbers)
            if t not in used
            and text.text == want
            and geometry.distance_to_segment(c := geometry.center(text.bbox), pin.line)
            <= PIN_NUMBER_GAP
            # Beside this pin, not the next: a pin may show no number.
            and min(row, key=lambda p, c=c: geometry.distance_to_segment(c, p.line)) is pin
        ]
        if beside:
            taken.discard(pin.number)
            pin.number, pin.how = want, "row"
            taken.add(want)
            used.add(beside[0])


def _rows(pins: list[Pin]) -> list[list[Pin]]:
    """Evenly spaced pins pointing one way with their ends in line, in order along it."""
    lines: dict[tuple, list[Pin]] = {}
    for pin in pins:
        dx, dy = geometry.unit(*pin.line)
        horizontal = abs(dx) > abs(dy)
        across = pin.at[0] if horizontal else pin.at[1]
        key = (round(dx), round(dy), round(across, 1))
        lines.setdefault(key, []).append(pin)
    rows = []
    for (dx, _, _), row in lines.items():
        row.sort(key=lambda p: p.at[1] if dx else p.at[0])
        steps = [geometry.distance(a.at, b.at) for a, b in itertools.pairwise(row)]
        if len(row) >= MIN_ROW and max(steps) - min(steps) <= max(0.05, 0.04 * min(steps)):
            rows.append(row)
    return rows


def _name_pins(symbols: list[Symbol], texts: list[Text], name_gap: float) -> None:
    """A pin drawn with its name but no number is known by its name."""
    index = GridIndex(boxes=(t.bbox for t in texts))
    reach = name_gap + max((longest_side(t.bbox) for t in texts), default=1.0) + 1.0
    options = []
    for symbol in symbols:
        unnamed = [p for p in symbol.pins if p.number is None]
        if not symbol.ref or not unnamed:
            continue
        ends = geometry.bbox_of([p.line[0] for p in symbol.pins])
        near = index.within(grown(ends, reach))
        for t in sorted(near):
            text = texts[t]
            if not is_pin_name(symbol, text, name_gap):
                continue
            c = geometry.center(text.bbox)
            for pin in symbol.pins:
                inward = geometry.unit(pin.line[1], pin.line[0])
                ahead = dot((c[0] - pin.line[0][0], c[1] - pin.line[0][1]), inward)
                gap = geometry.distance(c, pin.line[0])
                if ahead > 0 and gap <= name_gap + max(longest_side(text.bbox), 1.0):
                    options.append((gap, t, id(pin), pin))
    taken, named = set(), set()
    for _, t, key, pin in sorted(options, key=lambda o: o[0]):
        if t not in taken and key not in named:
            # A numbered pin still owns its printed name. Reserving it prevents
            # an unnumbered neighbour from taking that name instead of its own.
            if pin.number is None:
                pin.number = texts[t].text
                pin.how = "name"
            taken.add(t)
            named.add(key)


def _triangle_corners(symbol: Symbol, scene: Scene) -> list[Point]:
    """Corners of closed three-sided outlines, such as the body of a diode."""
    corners = []
    for i in symbol.shapes:
        shape = scene.shapes[i]
        unique = {(round(x, 2), round(y, 2)) for x, y in shape.points}
        if shape.closed and len(unique) == 3:
            corners += sorted(unique)
    return corners


def _opposed(triangles: list[tuple[Point, Point]]) -> bool:
    """Whether some of the triangles, each its tip and its base's middle, point back."""
    ways = [geometry.unit(base, apex) for apex, base in triangles]
    return any(geometry.dot(way, ways[0]) < 0 for way in ways)


def _diode_triangles(symbol: Symbol, scene: Scene) -> list[tuple[Point, Point]]:
    """The tip and the middle of the base of each triangle current runs through from one pin
    of a two-pin part to the other: closed outlines, or one of lines that meet end to end, as
    a printer may draw it."""
    found = []
    corners = _triangle_corners(symbol, scene)
    for k in range(0, len(corners), 3):
        for apex in corners[k : k + 3]:
            base = geometry.center(geometry.bbox_of([c for c in corners[k : k + 3] if c != apex]))
            if _on_axis(symbol.pins, apex, base):
                found.append((apex, base))
    if found:
        return found
    lines = [
        tuple(scene.shapes[i].points) for i in symbol.shapes if len(scene.shapes[i].points) == 2
    ]
    lines = [ln for ln in lines if geometry.distance(*ln) > MIN_GROUND_BASE]

    def meet(p: Point, q: Point) -> bool:
        return geometry.distance(p, q) <= CORNER_GAP

    # Two lines meeting at one end, and a third joining their other ends.
    for i, first in enumerate(lines):
        for second in lines[i + 1 :]:
            shared = [(p, q) for p in first for q in second if meet(p, q)]
            if len(shared) != 1:
                continue
            apex = shared[0][0]
            e1 = next(p for p in first if not meet(p, apex))
            e2 = next(q for q in second if not meet(q, apex))
            base = geometry.center(geometry.bbox_of((e1, e2)))
            if meet(apex, base) or not _on_axis(symbol.pins, apex, base):
                continue  # both leads in one line, or no way for current through it
            for third in lines:
                c, d = third
                closes = (meet(c, e1) and meet(d, e2)) or (meet(c, e2) and meet(d, e1))
                if closes:
                    return [(apex, base)]
            # Eagle may draw the base as two collinear half-segments meeting at its midpoint.
            left = any(
                (meet(c, e1) and meet(d, base)) or (meet(d, e1) and meet(c, base)) for c, d in lines
            )
            right = any(
                (meet(c, e2) and meet(d, base)) or (meet(d, e2) and meet(c, base)) for c, d in lines
            )
            if left and right:
                return [(apex, base)]
    return []


def _on_axis(pins: list[Pin], apex: Point, base: Point) -> bool:
    """Whether a two-pin part's triangle has its tip and the middle of its base on the line
    from one pin to the other: current runs through it."""
    if len(pins) != 2:
        return False
    line = (pins[0].at, pins[1].at)
    return all(geometry.distance_to_segment(p, line) <= 2 * CORNER_GAP for p in (apex, base))


def _within_outline(symbol: Symbol, text: Text) -> bool:
    if not symbol.body:
        return False
    x0, y0, x1, y1 = symbol.body
    cx, cy = geometry.center(text.bbox)
    return x0 < cx < x1 and y0 < cy < y1


def _belongs_to_a_pin(symbol: Symbol, text: Text, profile: Profile, texts: _Texts) -> bool:
    """Where designators sit outside the box: a text inside it is a pin name, one by a
    pin outside it a pad number. Two-pin parts are left out, as their designator can
    come near the pin ends."""
    if len(symbol.pins) <= 2:
        return False
    return _within_outline(symbol, text) or _numbers_a_pin(symbol, text, profile, texts)


def _numbers_a_pin(symbol: Symbol, text: Text, profile: Profile, texts: _Texts) -> bool:
    """True if the text sits where a pin of the part has its number, and another pin
    has a text where its own goes: a part that shows pad numbers shows them on its pins
    alike, so a lone text by one pin of a transistor is its designator."""
    above = profile.pin_numbers_above
    mine = [p for p in symbol.pins if _number_gap(text.bbox, p.line, above) is not None]
    if not mine:
        return False
    around = grown(symbol.bbox, 5)
    others = [texts.texts[i] for i in texts.index.within(around) if texts.texts[i] is not text]
    return any(
        _number_gap(other.bbox, pin.line, above) is not None
        for pin in symbol.pins
        if pin not in mine
        for other in others
    )


def _ball_numbers(symbol: Symbol, texts: _Texts, profile: Profile) -> set[int]:
    """The texts such as D2 over the pins of a part in a grid array, which do not name it:
    at least half of its pins carry one."""
    if len(symbol.pins) < MANY_PINS:
        return set()
    found = []
    for pin in symbol.pins:
        gaps = [
            (gap, i)
            for i in texts.index.within(grown(geometry.bbox_of(pin.line), PIN_NUMBER_GAP))
            if BALL_NUMBER.match(texts.texts[i].text)
            and (gap := _number_gap(texts.texts[i].bbox, pin.line, profile.pin_numbers_above))
            is not None
        ]
        if gaps:
            found.append(min(gaps))
    # They sit at one distance from their pins; the part's name over a pin, farther off.
    usual = sorted(found)[len(found) // 2][0] if found else 0.0
    balls = {i for gap, i in found if gap <= usual + 0.5}
    return balls if len(balls) >= max(MANY_PINS, len(symbol.pins) / 2) else set()


def _number_gap(
    box: BBox, line: tuple[Point, Point], above: bool, overhang_ok: bool = False
) -> float | None:
    """Distance from a pin to a number placed beside it, or None if it is not beside it.

    With `above`, numbers usually sit above horizontal pins and left of vertical
    ones; mirrored symbols put them on the other side, at a small extra cost. With
    `overhang_ok`, a number on a short pin may overhang its tip a little; by how much
    its middle does counts against it. A long one that covers half the pin always may, but
    a label at the tip does not cover it, and one along the wire runs past both its ends.
    """
    (ax, ay), (bx, by) = line
    if geometry.is_horizontal(line):
        start, end, lo, hi, at = box[0], box[2], min(ax, bx), max(ax, bx), ay
        near, far = at - box[3], box[1] - at
    else:
        start, end, lo, hi, at = box[1], box[3], min(ay, by), max(ay, by), ax
        near, far = at - box[2], box[0] - at
    along = (start + end) / 2
    overhang = max(lo - 0.5 - along, along - hi - 0.5, 0.0)
    covers = min(end, hi) - max(start, lo) >= max((hi - lo) / 2, MIN_COVER)
    past_both = start < lo - 0.5 and end > hi + 0.5
    limit = MAX_OVERHANG if overhang_ok or (covers and not past_both) else 0.0
    # Its ink may fall short of the box, so a box just clear of the tip still reaches it.
    bearing = SIDE_BEARING * (box[3] - box[1] if geometry.is_horizontal(line) else box[2] - box[0])
    if overhang > limit or (overhang and (end < lo - bearing or start > hi + bearing)):
        return None
    gap = _side_gap(near, far, above)
    return gap + overhang if gap is not None else None


def _side_gap(near: float, far: float, above: bool) -> float | None:
    """The gap across the pin to its number, by the side the number is on."""
    if not above:
        gap = min(abs(near), abs(far))
    elif near >= -0.3:
        gap = near
    elif far >= -0.3:
        gap = far + OTHER_SIDE_COST
    else:  # across the pin's line: written over the pin
        gap = OTHER_SIDE_COST
    return gap if -0.3 <= gap <= PIN_NUMBER_GAP else None


def _assign_values(
    symbols: list[Symbol],
    texts: _Texts,
    runs: Runs | None,
    name_gap: float,
    profile: Profile | None = None,
    named_by: dict[int, int] | None = None,
    values: set[int] = frozenset(),
) -> None:
    """The value is the next text drawn after the designator, or else the nearest one,
    each text the value of one part. A pin's name or number is no value, nor is a note
    written as a sentence. Where designators have a colour of their own, values share
    it; where each part's value is drawn right before its designator, that text is it."""
    named = [s for s in symbols if s.ref]
    if profile and profile.value_before_designator and named_by:
        by_seq = {t.seq: i for i, t in enumerate(texts.texts)}
        for symbol in named:
            ti = named_by.get(id(symbol))
            vi = by_seq.get(texts.texts[ti].seq - 1) if ti is not None else None
            if vi is not None and vi not in texts.used and id(texts.texts[vi]) in values:
                symbol.value = texts.texts[vi].text
                texts.used.add(vi)
        named = [s for s in named if not s.value]
    own_colour = bool(profile and profile.colors.get("designator"))
    candidates = []
    for si, symbol in enumerate(named):
        for gap, ti in texts.near(symbol.bbox, REF_SEARCH / 2):
            text = texts.texts[ti]
            if own_colour and not profile.is_("designator", text.color):
                continue
            if is_pin_name(symbol, text, name_gap) or _read_as_number(symbol, text):
                continue
            if len(text.text.split()) > MAX_VALUE_WORDS:
                continue
            if runs and not runs.owns(symbol, text.seq):
                continue
            candidates.append((text.seq if runs else gap, si, ti))
    if runs:  # drawn in turn: the first text after the designator, part by part
        pairs = []
        # Candidates were appended component by component.
        for si, choices in itertools.groupby(candidates, key=lambda c: c[1]):
            mine = [(cost, ti) for cost, _, ti in choices if ti not in texts.used]
            if mine:
                _, ti = min(mine)
                pairs.append((si, ti))
                texts.used.add(ti)
    else:
        pairs = geometry.best_pairs(sorted(candidates), UNPAIRED_COST)
    for si, ti in pairs:
        named[si].value = texts.texts[ti].text
        texts.used.add(ti)


def _read_as_number(symbol: Symbol, text: Text) -> bool:
    """Whether the text labels one of the part's pins beside it: the number read for
    it, or a single sign such as a diode's A and K or a capacitor's +."""
    c = geometry.center(text.bbox)
    word = text.text.strip()
    return any(
        (pin.number == word or len(word) == 1)
        and geometry.distance_to_segment(c, pin.line) <= PIN_NUMBER_GAP + longest_side(text.bbox)
        for pin in symbol.pins
    )


def _inside_edges(edges: list[tuple[float, float]] | None, text: Text) -> bool:
    """Inside the edge the pins start from, which markers drawn outside it do not move."""
    if not edges:
        return False
    c = geometry.center(text.bbox)
    return all(lo + 0.3 <= c[k] <= hi - 0.3 for k, (lo, hi) in enumerate(edges))


def _body_edges(symbol: Symbol) -> list[tuple[float, float]]:
    """Where a part's body begins and ends, across and down: pins that point right start
    at its right edge, most of them, as one read the wrong way round starts outside it. Of
    lines that end at one tip the longest is the pin. A side with no pins is taken from
    the drawing, markers beside it and all."""
    edges = []
    for k in (0, 1):
        level = [p for p in symbol.pins if geometry.is_horizontal(p.line) == (k == 0)]
        if not level:
            starts = [p.line[0][k] for p in symbol.pins]
            wide = max(starts) - min(starts) >= 1
            edges.append((min(starts), max(starts)) if wide else symbol.body[k::2])
            continue
        by_length = sorted(level, key=lambda p: geometry.distance(*p.line))
        level = list({(round(p.at[0], 1), round(p.at[1], 1)): p for p in by_length}.values())
        ends = []
        for way, side in ((-1, k), (1, k + 2)):
            starts = Counter(
                round(p.line[0][k], 1) for p in level if way * (p.at[k] - p.line[0][k]) > 0
            )
            ends.append(max(starts, key=lambda v: (starts[v], way * v), default=symbol.body[side]))
        edges.append(tuple(ends))
    return edges


def _is_value(text: str) -> bool:
    """A part value with a unit or a decimal point, such as 10k or 0.1uF, or a rating,
    such as 5%, 50V or 1/10W: never a pad."""
    return (is_part_value(text) and not text.isdigit()) or bool(RATING.match(text))


def _is_net_name(text: str) -> bool:
    return any(c.isalpha() for c in text) or bool(BARE_VOLTAGE.match(text))


def is_pin_name(symbol: Symbol, text: Text, gap: float = PIN_NAME_GAP) -> bool:
    """Pin names sit inside the body, next to the inner end of a pin, written along it."""
    if len(symbol.pins) <= 2 or not symbol.body:
        return False
    c = geometry.center(text.bbox)
    x0, y0, x1, y1 = symbol.body
    if not (x0 + 0.3 <= c[0] <= x1 - 0.3 and y0 + 0.3 <= c[1] <= y1 - 0.3):
        return False
    # The ink of a narrow last letter, such as 1, stops short of where the text is set.
    reach = gap + SIDE_BEARING * text.size + longest_side(text.bbox) / 2
    vertical_text = round(text.angle) % 180 == 90
    return any(
        geometry.distance(c, pin.line[0]) <= reach
        and geometry.is_horizontal(pin.line) != vertical_text
        for pin in symbol.pins
    )
