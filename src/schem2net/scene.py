"""Stages 3-4: sort a page's primitives into wires, symbol graphics and texts."""

import bisect
import itertools
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from itertools import dropwhile
from typing import Literal

import numpy as np

from schem2net import fills, geometry, strokes
from schem2net.geometry import GridIndex, Segment, UnionFind
from schem2net.primitives import BBox, Color, Page, Path, Point, Text
from schem2net.profile import Profile
from schem2net.refdes import PART_VALUE, SUPPLY_LIKE, is_common_ref

LABEL_REACH = 0.2  # share of its length a cross-reference may end away from its wire
LABEL_OUTLINE_MAX_HEIGHT = 4.0  # mm, across the text direction
LABEL_RISE = 0.6  # text heights between a label laid on a wire and the wire
DESCENT = 0.32  # text heights a tail or an underscore reaches below the baseline
LABEL_UNDER = 0.9  # share of the label's length the wire runs under
SIGN_REACH = 1.5  # mm; an upright supply name this near a sign is the sign's
STUB = 6.0  # mm; a longer line in a symbol's colour is no stub between two wires
ANCHOR_REACH = 1.5  # mm between a label's anchor and its name, or its wire's end
HAIRLINE = 0.1  # mm; wider than the "+" that marks an anchor, narrower than any part's line
LABEL_END = 0.5  # mm between a wire's open end and the label set at it
LABEL_ASIDE = 0.4  # the same in text heights, where the wire runs across the label
LABEL_AHEAD = 2.6  # mm, a grid step, between a wire's open end and a name in line with it
LABEL_TRUE = 0.15  # text heights by which that name's baseline may miss the wire's line
HATCH_GAP = 0.2  # mm between two lines an area is hatched with, at the most
HATCH_SHIFT = 0.5  # mm the ends of one may be off those of the next
HATCHED = 5  # lines side by side that make an area
BAR_INK = 3  # colour steps by which a printer may tell the bar's ink from the label's
BAR_STEPS = 3  # objects drawn after a label among which the bar over it may be
LABEL_NEIGHBOURS = 4  # texts drawn before and after one that tell whether it is a net name
MAX_LEAD_GAP = 30.0  # mm between the two leads of a part, across its body
MIN_COLOUR_HITS = 5  # pin ends a colour must reach to be taken as a wire or body colour
BUS_WIDTH_RATIO = 1.8  # a wire-coloured line this much thicker than usual is a bus
SHEET_TEXT_GAP = 2.0  # mm between a sheet box and its name or file text
SHEET_PIN_GAP = 1.5  # mm between a sheet pin's flag and its name
EDGE = 0.05  # mm between a sheet pin's side and the box edge it is on
FLAG_GAP = 1.0  # mm between a label's flag and its text
PIN_TEXT_GAP = 0.5  # mm at most between a pin's line and its number
NO_CONNECT_MAX_SIZE = 3.0  # mm, the length of one stroke of a no-connect cross
CROSS_EXACT = 0.05  # mm by which the strokes of a cross as drawn may differ
CROSS_SLACK = 0.1  # of a no-connect stroke's length, by which its two strokes may miss
CROSS_SLANT = 0.4  # share by which a stroke may be steeper or longer than the other


@dataclass(slots=True)
class Shape:
    id: int
    points: list[Point]
    width: float
    bbox: BBox
    seq: int = 0
    color: Color | None = None
    filled: bool = False
    copies: int = 1  # times it is drawn, one over another

    @property
    def closed(self) -> bool:
        return _closed(self.points)


@dataclass(slots=True)
class Label:
    text: str
    kind: Literal["local", "global", "hier", "bus"]
    bbox: BBox
    angle: float
    outline: list[Point] = field(default_factory=list)
    seq: int = 0  # where its text is in the page's drawing order
    wire: Segment | None = None  # the one a bare label was found laid on


@dataclass(slots=True)
class SheetPin:
    name: str
    at: Point


@dataclass
class Sheet:
    """A box on a parent page standing for a child page."""

    name: str
    bbox: BBox
    pins: list[SheetPin] = field(default_factory=list)


@dataclass
class Scene:
    page: int
    path: str | None = None  # hierarchical path of this page, such as "/Power/"
    wires: list[Segment] = field(default_factory=list)
    buses: list[Segment] = field(default_factory=list)
    junctions: list[Point] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    fields: list[Text] = field(default_factory=list)
    pin_numbers: list[Text] = field(default_factory=list)
    pin_names: list[Text] = field(default_factory=list)  # where drawing order tells them
    name_of: dict[int, str] = field(default_factory=dict)  # by the seq of its pin's number
    labels: list[Label] = field(default_factory=list)
    label_seqs: list[int] = field(default_factory=list)  # where label texts are drawn
    sheets: list[Sheet] = field(default_factory=list)
    no_connects: list[Point] = field(default_factory=list)  # centres of no-connect crosses
    nameless: list[list[Point]] = field(default_factory=list)  # pin tips of each unnamed part
    marks: list[tuple[str, BBox]] = field(default_factory=list)  # as the page's


def name_key(text: str) -> str:
    """A name as compared between labels.

    Whitespace is dropped because text extraction does not keep it reliably, and
    some fonts map the minus sign to a control character.
    """
    return "".join(text.replace("\x02", "-").split())


TWICE = re.compile(r"([A-Z]?GND|V(?:CC|DD|EE|SS)) ?\1")  # two signs, but DATDAT is a word
LOW_TAILED = re.compile(r"^(?=.*[gpqy])[acegm-su-z]+$")
SHEET_REFERENCE = re.compile(r"\s*/\s*(\d+)(\.\d+[A-Z])?$")  # "/2" or "/2.3B" after a name
SHEET_LIST = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")  # "[2,10,11]" written beside a name
BARE_SHEET_LIST = re.compile(r"\s(\d+(?:\s*,\s*\d+)*)$")  # or after it, "4,6", unbracketed


def drop_sheet_references(scene: Scene, sheets: int) -> None:
    """Cross-reference labels show, after the net name, the sheet the net goes on to and
    where on it, or beside it the list of sheets it is on. That is not part of the
    name; it is told by naming sheets of the document, as a name like TX/1 does not."""

    def bare(text: str, whole: bool = False) -> str:
        found = SHEET_REFERENCE.search(text)
        other = found and int(found.group(1)) != scene.page and 1 <= int(found.group(1)) <= sheets
        named = other and found.start() > 0 and (found.group(2) or not whole)
        # 5V/2.1A and 10R/1.5W are ratings.
        rated = whole and named and re.search(r"[VW]$|\dV\s*/.*A$", text)
        return text[: found.start()] if named and not rated else text

    # Among other texts, which a "1/2" may end, only a sheet and a place on it tell.
    scene.fields = [
        replace(t, text=name) if (name := bare(t.text, whole=True)) != t.text else t
        for t in scene.fields
    ]
    for label in scene.labels:
        label.text = bare(label.text)
        # The list of sheets may be written in the same text, after the name.
        listed = SHEET_LIST.search(label.text) or BARE_SHEET_LIST.search(label.text)
        if (
            listed
            and listed.end() == len(label.text.rstrip())
            and listed.start() > 0
            and all(1 <= int(n) <= sheets for n in listed.group(1).split(","))
        ):
            label.text = label.text[: listed.start()].rstrip()
    scene.labels = [
        label
        for label in scene.labels
        if not (
            (found := SHEET_LIST.fullmatch(label.text.strip()))
            and all(1 <= int(n) <= sheets for n in found.group(1).split(","))
        )
    ]


def _two_apart(text: Text, profile: Profile) -> list[Text]:
    """Two texts set side by side that read as one, its box shared by the letters of each:
    a designator and its value, such as "R22 0", where designators have a colour of their
    own, or a supply's name twice, such as GNDGND, the names of two signs."""
    first, _, rest = text.text.partition(" ")
    if twice := TWICE.fullmatch(text.text):
        first = rest = twice[1]
    elif not (rest.strip() and profile.is_("designator", text.color) and is_common_ref(first)):
        return [text]
    if round(text.angle) % 90:
        return [text]
    (ux, uy), _ = geometry.reading_frame(text.angle)
    lo, hi = _along(text.bbox, text.angle)
    cut = lo + (0.5 + (len(first) - len(rest)) / len(text.text) / 2) * (hi - lo)
    x0, y0, x1, y1 = text.bbox
    if ux:  # the reading direction is along x, one way or the other
        a, b = sorted((ux * lo, ux * cut)), sorted((ux * cut, ux * hi))
        boxes = (a[0], y0, a[1], y1), (b[0], y0, b[1], y1)
    else:
        a, b = sorted((uy * lo, uy * cut)), sorted((uy * cut, uy * hi))
        boxes = (x0, a[0], x1, a[1]), (x0, b[0], x1, b[1])
    return [
        replace(text, text=first, bbox=boxes[0]),
        replace(text, text=rest.strip(), bbox=boxes[1]),
    ]


def build(page: Page, profile: Profile) -> Scene:
    # EasyEDA fills each no-connect cross under its strokes: lines alone, which show nothing.
    # Those with no strokes over them mark where a power name is.
    stroked = {repr(p.subpaths) for p in page.paths if p.stroke and len(p.subpaths) == 2}
    seen = [p for p in page.paths if p.stroke or repr(p.subpaths) not in stroked]
    page = replace(page, paths=_hatching_filled(seen))
    scene = Scene(page=page.number, marks=page.marks)
    outlines: dict[str, list[list[Point]]] = {"global": [], "hier": []}
    pin_outlines: list[list[Point]] = []

    keys = [_path_key(p) for p in page.paths]  # once each: a path may hold thousands of points
    copies = Counter(keys)
    copies_of = {id(p): copies[key] for p, key in zip(page.paths, keys, strict=True)}
    first: dict[tuple, Path] = {}
    for key, path in zip(keys, page.paths, strict=True):
        first.setdefault(key, path)
    paths = list(first.values())
    crosses, scene.no_connects = _no_connect_crosses(paths)
    paths = [p for p in paths if p.seq not in crosses]
    off_sheet = _off_sheet_connectors(paths) if profile.off_sheet_connectors else []
    if off_sheet:
        strokes_of = {p.seq for connector, _ in off_sheet for p in connector}
        paths = [p for p in paths if p.seq not in strokes_of]
    drawn: list[Text] = []  # text drawn as strokes or as filled outlines
    if profile.text_font:
        drawn, used = strokes.read(paths, profile.text_font)
        paths = [p for p in paths if p.seq not in used]
        filled, used = fills.read(paths, profile.text_font)
        paths = [p for p in paths if p.seq not in used]
        drawn += filled
    profile = own_colours(paths, profile)
    thick = _thick_lines(paths, profile) if profile.thick_wires_are_buses else set()
    wire_like, dot_like = set(), set()
    if profile.wires_drawn_together:
        wire_like = _drawn_with_wires(paths, page.texts, profile, _is_line)
        dot_like = _drawn_with_wires(paths, page.texts, profile, _is_dot)

    anchors: list[Point] = []  # marks where a net label meets its wire
    own_anchors: list[tuple[Point, Color]] = []  # maybe the same, in the label's own colour
    marked = _marked_texts(paths, page.texts) if profile.colors.get("label_anchor") else {}
    for path in paths:
        if path.dashed or path.seq - 1 in marked:
            continue  # a note's or a frame's line: never a wire, a bus or a pin
        color = path.stroke or path.fill
        if path.seq in dot_like or (profile.is_("wire", color) and is_dot_or_ring(path)):
            scene.junctions.append(geometry.center(path.bbox))
        elif profile.is_("label_anchor", color) and _is_dot(path):
            anchors.append(geometry.center(path.bbox))
        elif path.seq in thick or profile.is_("bus", path.stroke):
            scene.buses.extend(_segments(path))
        elif _is_wire(path, wire_like, profile):
            scene.wires.extend(_chords(path) if _is_hop(path) else _segments(path))
        elif profile.is_("symbol", color) or profile.is_("pin", color):
            for sub in path.subpaths:
                box = geometry.bbox_of(sub)
                if box[2] - box[0] > 1e-3 or box[3] - box[1] > 1e-3:  # skip zero-length dots
                    shape = Shape(len(scene.shapes), sub, path.width, box, path.seq, color)
                    shape.filled = path.fill is not None
                    shape.copies = copies_of[id(path)]
                    scene.shapes.append(shape)
        elif profile.is_("hier_label", path.stroke):
            outlines["hier"].extend(path.subpaths)
        elif profile.is_("sheet_pin", path.stroke):
            pin_outlines.extend(path.subpaths)
        elif profile.colors.get("label_anchor") and _is_dot(path):
            own_anchors.append((geometry.center(path.bbox), color))

    label_texts = {"local": [], "global": [], "hier": []}
    recoloured = []  # texts in a colour no role has, such as labels given their own
    sheet_files, bus_texts = [], []
    visible = [t for t in page.texts if t.visible] + drawn
    if profile.attribute_texts:
        visible = [t for t in visible if not re.fullmatch(profile.attribute_texts, t.text.strip())]
    known = set().union(*profile.colors.values())
    joined = _join_runs(_unique_texts(visible))
    for connector, tip in off_sheet:
        for t in joined:
            if connector[0].seq < t.seq < connector[-1].seq:
                scene.labels.append(Label(t.text, "global", t.bbox, t.angle, [tip], t.seq))
    named = {label.seq for label in scene.labels}
    joined = [t for t in joined if t.seq not in named]
    in_pin_colour = profile.designators_in_pin_colour
    if profile.designators_in_any_colour:
        # They have the pin texts' colour where most words like one do, but for those set on
        # a pin's line: the pads of a ball grid, A4 and C2.
        lines = [p.bbox for p in paths if profile.is_("pin", p.stroke) and len(p.subpaths[0]) == 2]
        pins = GridIndex(boxes=lines)

        def on_pin(box: BBox) -> bool:
            close = pins.within(geometry.grown(box, PIN_TEXT_GAP))
            return any(geometry.bbox_gap(lines[k], box) <= PIN_TEXT_GAP for k in close)

        alike = Counter(
            profile.is_("pin_number", t.color) and not profile.is_("field", t.color)
            for t in joined
            if is_common_ref(t.text) and not on_pin(t.bbox)
        )
        in_pin_colour = alike[True] > alike[False]
    numbers_in = _pin_number_role(joined, profile)
    for text in [part for t in joined for part in _two_apart(t, profile)]:
        if profile.sheet_path_prefix and text.text.startswith(profile.sheet_path_prefix):
            scene.path = name_key(text.text.removeprefix(profile.sheet_path_prefix))
        elif profile.sheet_file_prefix and text.text.startswith(profile.sheet_file_prefix):
            if profile.is_("hier_label", text.color):
                sheet_files.append(text)
        elif profile.sheet_file_suffixes and text.text.strip().lower().endswith(
            profile.sheet_file_suffixes
        ):
            sheet_files.append(text)
        elif profile.is_("field", text.color):
            scene.fields.append(text)
            # One colour for both: let either use it.
            guessed = numbers_in == "field" and PAD_NAME.match(text.text)
            if guessed or profile.is_("pin_number", text.color):
                scene.pin_numbers.append(text)
        elif profile.is_("pin_number", text.color):
            scene.pin_numbers.append(text)
            if in_pin_colour and is_common_ref(text.text):
                scene.fields.append(text)  # a designator in the pin number colour
        elif profile.is_("local_label", text.color):
            label_texts["local"].append(text)
        elif profile.is_("hier_label", text.color):
            label_texts["hier"].append(text)
        elif profile.is_("global_label", text.color):
            if numbers_in == "global_label" and PAD_NAME.match(text.text):
                scene.pin_numbers.append(text)
            if numbers_in != "global_label" or not text.text.isdigit():
                label_texts["global"].append(text)
        elif profile.is_("bus", text.color):
            bus_texts.append(text)
        elif (
            profile.designators_in_any_colour
            and text.color not in known
            and is_common_ref(text.text)
        ):
            scene.fields.append(text)  # a designator given a colour of its own
        elif profile.names_by_layer and text.color not in known:
            # Texts take their roles from where they sit, whatever colour their layer has.
            scene.fields.append(text)
            scene.pin_numbers.append(text)
        elif text.color not in known:
            recoloured.append(text)

    by_seq = {p.seq: p for p in page.paths}
    if not profile.bars_follow_labels:
        by_seq = {}
    label_texts = {kind: [_barred(t, by_seq) for t in texts] for kind, texts in label_texts.items()}
    bus_texts = [_barred(t, by_seq) for t in bus_texts]
    if profile.pin_names_first and numbers_in != "field":  # any field may look like a number
        order = sorted([t.seq for t in visible] + [p.seq for p in page.paths])
        numbers = {t.seq for t in scene.pin_numbers}

        def named_number(text: Text) -> int | None:
            after = bisect.bisect_right(order, text.seq)
            return order[after] if after < len(order) and order[after] in numbers else None

        named = [(t, named_number(t)) for t in scene.fields]
        scene.pin_names = [t for t, seq in named if seq is not None]
        scene.fields = [t for t, seq in named if seq is None]
        scene.name_of = {seq: t.text for t, seq in named if seq is not None}
    scene.label_seqs = sorted(t.seq for texts in label_texts.values() for t in texts)
    # Global labels share the symbol colour, so their outlines are found among the shapes.
    outlines["global"] = [s.points for s in scene.shapes if s.closed]
    # Sheet borders can have any colour, so every closed outline is a candidate.
    outlines_any = [
        sub for p in paths if p.stroke and not p.fill for sub in p.subpaths if _closed(sub)
    ] + _outlines_from_lines(page.paths)  # before dropping copies: flags share sides
    used = _find_sheets(scene, sheet_files, pin_outlines, bus_texts, outlines_any, by_seq)
    for at, color in own_anchors:
        named = [
            t
            for t in recoloured + scene.fields
            if t.color == color and geometry.bbox_gap((*at, *at), t.bbox) <= ANCHOR_REACH
        ]
        if named:
            anchors.append(at)
            held = {id(t) for t in scene.fields}
            scene.fields += [t for t in named if id(t) not in held]
    if anchors:
        _anchored_labels(scene, anchors, profile)
    _to_labels(scene, [(t, marked[t.seq]) for t in scene.fields if t.seq in marked])
    wire_index = GridIndex(boxes=(geometry.bbox_of(wire) for wire in scene.wires))
    if profile.labels_in_outlines:
        # Labels share the field colour; they are the ones in an outline on a wire.
        on_wires = [
            o
            for o in outlines_any
            if _meets_wire(o, scene.wires, wire_index)
            or (profile.labels_show_sheet and _is_arrow(o))
        ]
        boxed = list(_outlined(scene.fields, on_wires))
        for text, outline in boxed:
            used.add(id(outline))
            if _is_arrow(outline):
                outline = [*outline, *_wire_end_at(outline, scene, wire_index)]
            scene.labels.append(
                Label(text.text, "global", text.bbox, text.angle, outline, text.seq)
            )
        taken = {id(text) for text, _ in boxed}
        if profile.labels_on_wires:
            # The others name the wire they sit on, as a label laid along it.
            # Where values are drawn together, one of them is no label, however long.
            values = values_run(scene.fields) if profile.names_by_layer else set()
            drawn, meets = _met(scene)
            of_signs = _sign_names(scene.fields, paths) if "label_anchor" in profile.colors else ()

            eligible = []
            found = []
            for text in scene.fields:
                if id(text) in taken or PART_VALUE.match(text.text):
                    continue  # a value drawn over a passing wire
                if profile.is_("designator", text.color):
                    continue  # a colour kept for designators and values names no net
                if id(text) in values or id(text) in of_signs:
                    continue
                eligible.append(text)
                angle = text.angle
                wire = _on_wire(text, scene.wires, wire_index, meets)
                if not wire:
                    # Eagle turns an upright name that would read downwards half a turn,
                    # so it hangs from its wire by its letter tops: read it as stored.
                    turned = (angle + 180) % 360
                    if (
                        profile.labels_hang
                        and round(angle) % 180 == 90
                        and not (
                            SUPPLY_LIKE.search(text.text)
                            and any(
                                not scene.shapes[k].closed
                                and geometry.bbox_gap(scene.shapes[k].bbox, text.bbox) <= SIGN_REACH
                                for k in drawn.within(geometry.grown(text.bbox, SIGN_REACH))
                            )
                        )
                    ):
                        hung = replace(text, angle=turned)
                        wire = _on_wire(hung, scene.wires, wire_index, meets)
                    if wire:
                        angle = turned
                sure = wire is not None and not is_common_ref(text.text)
                on = wire is not None
                if on and _set_low(replace(text, angle=angle), wire):
                    sure = on = False  # so may a note beside a wire's end be
                wire = wire or _ahead(text, scene.wires, wire_index, meets)
                if wire:
                    found.append((text, angle, wire, sure, on))
            # A designator may be drawn over a passing wire, or a value ahead of one; the
            # name of a net, such as D9, is on two, or drawn among other names on wires.
            times = Counter(text.text for text, *_ in found)
            # A step ahead of a wire, DNP may be a note on each of two parts.
            repeated = {id(t) for t, *_ in found if times[t.text] > 1}
            sure_ones = {id(t) for t, *_, sure, on in found if sure or (on and id(t) in repeated)}
            if profile.names_by_layer:
                texts = {id(t): t for t in scene.fields + scene.pin_numbers}  # many are in both
                on_wires = {id(t) for t, *_ in found}
                sure_ones |= _drawn_among(list(texts.values()), on_wires, sure_ones, repeated)
            known = defaultdict(set)
            for t, _, wire, *_ in found:
                if id(t) in sure_ones:
                    known[t.text].add(wire)
            placed = {id(t): (angle, wire) for t, angle, wire, *_ in found if t.text in known}
            for text in eligible:
                angle, wire = placed.get(id(text), (text.angle, None))
                # Values hang under rails too. Require the same name on another wire.
                if (
                    profile.labels_hang
                    and round(angle) % 360 == 0
                    and known.get(text.text)
                    and known[text.text] != {wire}
                    and (above := _hanging_end(text, wire, scene.wires, wire_index, meets))
                ):
                    angle, wire = 180.0, above
                if wire:
                    scene.labels.append(
                        Label(text.text, "local", text.bbox, angle, seq=text.seq, wire=wire)
                    )
                    taken.add(id(text))
        scene.fields = [t for t in scene.fields if id(t) not in taken]
        scene.pin_numbers = [t for t in scene.pin_numbers if id(t) not in taken]
    global_buses = set()
    for text, outline in _outlined(label_texts["global"] + bus_texts, outlines["global"]):
        scene.labels.append(Label(text.text, "global", text.bbox, text.angle, outline, text.seq))
        used.add(id(outline))
        global_buses.add(id(text))
    # A net label text inside an outline is a port, which reaches other sheets. So is
    # text given a colour of its own, when its outline meets a wire.
    wired = [o for o in outlines["global"] if _meets_wire(o, scene.wires, wire_index)]
    ported = set()
    pairs = [*_outlined(label_texts["local"], outlines["global"]), *_outlined(recoloured, wired)]
    for text, outline in pairs:
        scene.labels.append(Label(text.text, "global", text.bbox, text.angle, outline, text.seq))
        used.add(id(outline))
        ported.add(id(text))
    for text in label_texts["local"]:
        if id(text) not in ported:
            scene.labels.append(Label(text.text, "local", text.bbox, text.angle, seq=text.seq))
    # Bus names are drawn in the bus colour, whether they are labels or hierarchical labels.
    flagged = set(global_buses)
    remaining = [t for t in bus_texts if id(t) not in global_buses]
    for text, anchor in _flagged(label_texts["hier"] + remaining, outlines["hier"]):
        scene.labels.append(Label(text.text, "hier", text.bbox, text.angle, [anchor], text.seq))
        flagged.add(id(text))
    for text in bus_texts:
        if id(text) not in flagged:
            scene.labels.append(Label(text.text, "bus", text.bbox, text.angle, seq=text.seq))
    scene.shapes = [s for s in scene.shapes if id(s.points) not in used]
    for i, shape in enumerate(scene.shapes):
        shape.id = i
    if profile.symbols_in_pieces and profile.ground_stems:
        _join_by_stubs(scene)
    return scene


def _no_connect_crosses(paths: list[Path]) -> tuple[set[int], list[Point]]:
    """Small crosses of two equal diagonal strokes: the no-connect flags on pins. A
    printer may draw one stroke longer or flatter than the other, their middles apart;
    such a cross still marks a pin, but its strokes are kept, as letters such as X
    drawn in strokes look the same."""
    strokes = []
    for p in paths:
        if p.fill or not p.stroke or len(p.subpaths) != 1 or len(p.subpaths[0]) != 2:
            continue
        (x0, y0), (x1, y1) = p.subpaths[0]
        dx, dy = x1 - x0, y1 - y0
        diagonal = min(abs(dx), abs(dy)) > (1 - CROSS_SLANT) * max(abs(dx), abs(dy))
        if 0.5 < math.hypot(dx, dy) < NO_CONNECT_MAX_SIZE and diagonal:
            exact = abs(abs(dx) - abs(dy)) < CROSS_EXACT
            strokes.append((p, ((x0 + x1) / 2, (y0 + y1) / 2), dx * dy > 0, exact))
    seqs, centres = set(), []
    middles = GridIndex(cell=2.0, boxes=((*mid, *mid) for _, mid, *_ in strokes))
    for i, (a, mid_a, down_a, exact_a) in enumerate(strokes):
        size = geometry.distance(*a.subpaths[0])
        for j in sorted(middles.near(mid_a, max(CROSS_EXACT, CROSS_SLACK * size))):
            b, mid_b, down_b, exact_b = strokes[j]
            if j <= i or down_a == down_b:
                continue
            apart = geometry.distance(mid_a, mid_b)
            unequal = abs(size - geometry.distance(*b.subpaths[0]))
            if exact_a and exact_b and apart < CROSS_EXACT and unequal < CROSS_EXACT:
                seqs |= {a.seq, b.seq}
            elif not (apart < CROSS_SLACK * size and unequal < CROSS_SLANT * size):
                continue
            centres.append(((mid_a[0] + mid_b[0]) / 2, (mid_a[1] + mid_b[1]) / 2))
    return seqs, centres


def _touched(scene: Scene, box: BBox, own: Shape) -> bool:
    """Whether a line of a shape other than `own` meets the box."""
    return any(
        geometry.bbox_gap(geometry.bbox_of(line), box) <= 0.05
        for other in scene.shapes
        if other is not own and geometry.bbox_gap(other.bbox, box) <= 0.05
        for line in geometry.segments(other.points)
    )


def _join_by_stubs(scene: Scene) -> None:
    """Make a wire of each short line in a symbol's colour that starts where one wire ends
    and stops where another does, as a ground sign's stem split from its bars: a pin's far
    end meets its part."""
    ends = GridIndex(cell=2.0, boxes=((*e, *e) for wire in scene.wires for e in wire))
    points = [e for wire in scene.wires for e in wire]
    for shape in scene.shapes:
        if len(shape.points) != 2 or not 0.5 < geometry.distance(*shape.points) <= STUB:
            continue
        met = [
            [k for k in ends.near(end, 0.05) if geometry.distance(end, points[k]) <= 0.05]
            for end in shape.points
        ]
        # The stem is a short wire on to the sign's bars; the stub itself touches nothing
        # else, or it would be a part's, as the line through a fuse's box is.
        stems = [k ^ 1 for found in met for k in found]
        if (
            all(met)
            and not _touched(scene, shape.bbox, shape)
            and any(
                geometry.distance(points[k], points[k ^ 1]) <= STUB
                and _touched(scene, (*points[k], *points[k]), shape)
                for k in stems
            )
        ):
            scene.wires.append(tuple(shape.points))


PAD_NAME = re.compile(r"^[A-Z]{0,2}\d{0,3}$")  # 7, A12, MP


def _pin_number_role(texts: list[Text], profile: Profile) -> str | None:
    """Where no text has the pin numbers' colour, the role whose colour they are in: that
    of parts in KiCad's classic theme, which its global labels share, or that of fields."""
    if not profile.colors.get("pin_number") or any(
        profile.is_("pin_number", t.color) for t in texts
    ):
        return None
    numbers = [t for t in texts if t.text.isdigit()]
    share = {r: sum(profile.is_(r, t.color) for t in numbers) for r in ("field", "global_label")}
    role = max(share, key=lambda r: share[r])
    return role if share[role] else None


def own_colours(paths: list[Path], profile: Profile) -> Profile:
    """The profile with the page's own wire and body colours added, where the generator
    lets designers choose them."""
    if not profile.infer_wire_colour:
        return profile
    return _with_body_colours(paths, _with_wire_colour(paths, profile))


def _with_wire_colour(paths: list[Path], profile: Profile) -> Profile:
    """Add the page's own wire colours: those of the lines that end on pin ends.

    Some designers change the wire colour, so the default one finds nothing, or give each
    group of nets a colour of its own. Power signs in such a colour join nothing falsely.
    Where the pins go on to a wire from their other ends, the lines are those of parts, as
    a transistor's in a colour of its own, and it is a body colour.
    """
    on_pin = _pin_ends(paths, profile)
    from_wire = _pin_ends(paths, profile, wired=True)
    known = set().union(*profile.colors.values())
    hits, inner = Counter(), Counter()
    for p in paths:
        if p.fill or not p.stroke or p.stroke in known:
            continue
        for sub in p.subpaths:
            if not all(map(geometry.is_axis_aligned, geometry.segments(sub))):
                continue  # as a resistor's zigzag, which its leads end on too
            hits[p.stroke] += on_pin(sub[0]) + on_pin(sub[-1])
            inner[p.stroke] += from_wire(sub[0]) + from_wire(sub[-1])
    found = {c for c, n in hits.items() if n >= MIN_COLOUR_HITS}
    bodies = {c for c in found if inner[c] > hits[c] / 2}
    colors = {
        **profile.colors,
        "wire": profile.colors["wire"] | (found - bodies),
        "symbol": profile.colors["symbol"] | bodies,
    }
    return replace(profile, colors=colors)


def _pin_ends(paths: list[Path], profile: Profile, wired: bool = False) -> Callable[[Point], bool]:
    """Tells whether a point is an end of a line that may be a pin, or with `wired`, of one
    whose other end is a wire's."""
    pin = "pin" if profile.colors.get("pin") else "symbol"  # the colour pins are drawn in
    ends = [
        end
        for p in paths
        if profile.is_(pin, p.stroke) and len(p.subpaths[0]) == 2
        for end in p.subpaths[0]
    ]
    if wired:
        # At a wire's end, not along it: a body in the wires' colour is met partway.
        tips = [
            tip
            for p in paths
            if profile.is_("wire", p.stroke)
            for sub in p.subpaths
            for tip in (sub[0], sub[-1])
        ]
        near = GridIndex(cell=1.0, boxes=((*tip, *tip) for tip in tips))
        # The ends lie in pairs, two to a line.
        ends = [
            end
            for k, end in enumerate(ends)
            if any(
                geometry.distance(ends[k ^ 1], tips[j]) < 0.05 for j in near.near(ends[k ^ 1], 0.05)
            )
        ]
    index = GridIndex(cell=1.0, boxes=((*end, *end) for end in ends))
    return lambda at: any(geometry.distance(at, ends[k]) < 0.05 for k in index.near(at, 0.05))


def _with_body_colours(paths: list[Path], profile: Profile) -> Profile:
    """Add body colours of the page: colours of outlines that pins start from.

    Pins meet a body square on, partway along its edge, which a wire never does,
    nor the diagonal cross of a no-connect mark.
    """
    known = set().union(*profile.colors.values())
    candidates = [p for p in paths if p.stroke and p.stroke not in known]
    outlines = GridIndex(boxes=(p.bbox for p in candidates))
    hits = Counter()
    pin = "pin" if profile.colors.get("pin") else "symbol"
    for p in paths:
        if not profile.is_(pin, p.stroke) or len(p.subpaths[0]) != 2:
            continue
        along = geometry.unit(*p.subpaths[0])
        for end in p.subpaths[0]:
            for k in outlines.near(end, 0.05):
                other = candidates[k]
                if any(
                    geometry.is_interior(end, seg, 0.05) and _square(along, geometry.unit(*seg))
                    for sub in other.subpaths
                    for seg in geometry.segments(sub)
                ):
                    hits[other.stroke] += 1
    # A part all in a colour of its own has its pins in it too: two leads in line that go on
    # from wires' open ends towards each other. A mark on a wire has a stem on one side only.
    ends = Counter(
        (round(x, 1), round(y, 1))
        for p in paths
        if profile.is_("wire", p.stroke) and not p.fill
        for sub in p.subpaths
        for x, y in (sub[0], sub[-1])
    )
    rows = defaultdict(list)
    for p in candidates:
        line = p.subpaths[0]
        if p.fill or p.dashed or len(p.subpaths) > 1 or len(line) != 2:
            continue
        tips = [k for k, (x, y) in enumerate(line) if ends[round(x, 1), round(y, 1)] == 1]
        if len(tips) == 1 and geometry.is_axis_aligned((line[0], line[1])):
            along = int(not geometry.is_horizontal((line[0], line[1])))
            tip, inner = line[tips[0]], line[1 - tips[0]]
            rows[p.stroke, along, round(tip[1 - along], 1)].append((tip[along], inner[along]))
    for (stroke, _, _), row in rows.items():
        for (a, a_inner), (b, b_inner) in itertools.pairwise(sorted(row)):
            facing = a < a_inner < b_inner < b
            hits[stroke] += 2 * (facing and b_inner - a_inner <= MAX_LEAD_GAP)
    found = {c for c, n in hits.items() if n >= MIN_COLOUR_HITS}
    if not found:
        return profile
    return replace(profile, colors={**profile.colors, "symbol": profile.colors["symbol"] | found})


def _square(a: Point, b: Point) -> bool:
    return abs(geometry.dot(a, b)) < 0.1


def _is_wire(path: Path, drawn_with_wires: set[int], profile: Profile) -> bool:
    if profile.is_("wire", path.stroke):
        return True
    return path.seq in drawn_with_wires and not profile.is_("note", path.stroke)


def _segments(path: Path) -> list[Segment]:
    return [s for sub in path.subpaths for s in geometry.segments(sub) if s[0] != s[1]]


def _is_hop(path: Path) -> bool:
    """A small arc drawn where a wire crosses another without joining it."""
    return path.curved and geometry.longest_side(path.bbox) < 2.0 and not _closed(path.subpaths[0])


def _chords(path: Path) -> list[Segment]:
    return [(sub[0], sub[-1]) for sub in path.subpaths if sub[0] != sub[-1]]


def _thick_lines(paths: list[Path], profile: Profile) -> set[int]:
    """Wire-coloured lines much thicker than the usual wire on the page: buses, but for
    a supply's, which ends on a pin.

    Pages are often scaled to fit the paper, so only relative thickness means anything.
    """
    wires = [p for p in paths if profile.is_("wire", p.stroke) and not p.fill and not p.curved]
    if not wires:
        return set()
    usual = Counter(round(p.width, 3) for p in wires).most_common(1)[0][0]
    thick = [p for p in wires if p.width > BUS_WIDTH_RATIO * usual]
    on_pin = _pin_ends(paths, profile) if thick else None
    return {p.seq for p in thick if not any(on_pin(end) for s in p.subpaths for end in s)}


def texts_last(texts: list[Text], drawing: list) -> bool:
    """Whether most texts are drawn after nearly all the graphics, as KiCad prints them:
    then none stands between the graphics of two parts."""
    drawn = sorted(d.seq for d in drawing)
    if not drawn or not texts:
        return False
    last = drawn[int(0.95 * (len(drawn) - 1))]
    return sum(t.seq > last for t in texts) > 0.5 * len(texts)


def _drawn_with_wires(paths: list[Path], texts: list[Text], profile: Profile, kind) -> set[int]:
    """Paths of one kind drawn in an unbroken run with wire-coloured ones.

    Wires take the colour of their net class, so colour alone misses some. A
    generator that draws all wires in one run lets drawing order find them. Lines in the
    parts' colour at its start end the last part drawn before it.
    """
    items = sorted([(p.seq, p) for p in paths] + [(t.seq, None) for t in texts], key=lambda i: i[0])
    found, run = set(), []
    for _, path in [*items, (None, None)]:
        if path is not None and kind(path):
            run.append(path)
            continue
        if any(profile.is_("wire", p.stroke or p.fill) for p in run):
            wires = dropwhile(lambda p: profile.is_("symbol", p.stroke), run)
            found |= {p.seq for p in wires}
        run = []
    return found


def _is_line(path: Path) -> bool:
    return (
        path.stroke is not None
        and path.fill is None
        and len(path.subpaths) == 1
        and len(path.subpaths[0]) == 2
        and path.subpaths[0][0] != path.subpaths[0][1]
    )


def _off_sheet_connectors(paths: list[Path]) -> list[tuple[list[Path], Point]]:
    """The strokes of each of Altium's off-sheet connectors, and the point it connects at:
    two chevrons one before the other, then, its name written between, a stub that goes on
    from the first or the second."""
    found = []
    for i in range(len(paths) - 4):
        strokes = paths[i : i + 5]
        if len({p.stroke for p in strokes}) > 1 or not all(map(_is_line, strokes)):
            continue
        (a, b), (a2, c), (d, e), (d2, f), stub = (p.subpaths[0] for p in strokes)
        size = geometry.distance(a, b)
        same = 0.05 * size

        def at(p: Point, q: Point, same: float = same) -> bool:
            return geometry.distance(p, q) <= same

        step = (d[0] - a[0], d[1] - a[1])
        if (
            at(a, a2)
            and at(d, d2)
            and same < math.hypot(*step) <= size
            and at((b[0] + step[0], b[1] + step[1]), e)
            and at((c[0] + step[0], c[1] + step[1]), f)
            and abs(geometry.distance(a, c) - size) <= same < geometry.distance(b, c)
        ):
            ends = [q for p, q in (stub, stub[::-1]) if at(p, a) or at(p, d)]
            if len(ends) == 1:
                found.append((strokes, ends[0]))
    return found


def is_dot_or_ring(path: Path) -> bool:
    """A junction dot, or the outline some generators draw around it."""
    return (
        path.curved
        and geometry.longest_side(path.bbox) < 2.0
        and (path.fill or _closed(path.subpaths[0]))
    )


def _is_dot(path: Path) -> bool:
    return path.fill is not None and path.curved and geometry.longest_side(path.bbox) < 2.0


def _find_sheets(
    scene: Scene,
    files: list[Text],
    pin_outlines: list[list[Point]],
    bus_texts: list[Text],
    outlines: list[list[Point]],
    paths: dict[int, Path],
) -> set[int]:
    """Find sheet boxes by their file text, and take their names and pins out of the texts.

    Returns the ids of the box outlines, which are not symbol graphics.
    """
    boxes = [(geometry.bbox_of(o), o) for o in outlines]
    # Profiles without a dedicated sheet_pin outline colour use small closed shapes on the box edge.
    edge_pins = [geometry.bbox_of(o) for o in pin_outlines] or [
        b for b, _ in boxes if geometry.longest_side(b) <= 8.0 and (b[2] - b[0]) > 0.3
    ]
    edges = np.asarray(edge_pins, dtype=float).reshape(-1, 4)

    def names_above(box: BBox, top: float) -> list[Text]:
        # Large names leave a wider gap when no letter reaches below the line.
        return [
            t
            for t in scene.fields
            if abs(t.bbox[0] - box[0]) < 1
            and 0 <= top - t.bbox[3] < max(SHEET_TEXT_GAP, 0.75 * t.size)
        ]

    used = set()
    for file in files:
        fx0, fy0, _, fy1 = file.bbox
        # The file name sits below the box's left corner, or above it for short sheets.
        # A text's box reaches up to the font's ascent, which can cross the line.
        found = [
            (min(abs(fy0 - b[3]), abs(b[1] - fy1)), b, o)
            for b, o in boxes
            if abs(b[0] - fx0) < 1
            and (-0.5 <= fy0 - b[3] < SHEET_TEXT_GAP or -0.5 <= b[1] - fy1 < SHEET_TEXT_GAP)
        ]
        if not found:
            continue
        _, box, outline = min(found, key=lambda f: f[0])
        names = names_above(box, min(box[1], fy0))
        if not names:
            continue
        sheet = Sheet(names[0].text, box)
        pins = [edge_pins[k] for k in _by_edges(edges, box)]
        _take_pins(sheet, [names[0]], scene, pins, bus_texts, paths, not pin_outlines)
        used.add(id(outline))
    # A sheet whose file is not printed is still a box with sheet pins on its edge. Without
    # a name too, which page it stands for is told later, by the names of its pins.
    if pin_outlines:
        for box, outline in boxes:
            if id(outline) in used:
                continue
            names = names_above(box, box[1])[:1]
            sheet = Sheet(names[0].text if names else "", box)
            pins = [edge_pins[k] for k in _by_edges(edges, box)]
            if _take_pins(sheet, names, scene, pins, bus_texts, paths, True):
                used.add(id(outline))
    return used


def _take_pins(
    sheet, taken, scene, pin_boxes, bus_texts, paths, require_pins: bool = False
) -> bool:
    """Give the sheet the pins on its box's edge, each named by the text level with it
    inside the box, and keep it on the page if it has any or was named."""
    box = sheet.bbox
    for pin_box in pin_boxes:
        at = _on_edge(pin_box, box)
        if at is None:
            continue
        # Its name is level with it, inside the box.
        level = [t for t in scene.fields + bus_texts if _level(t.bbox, pin_box, at, box)]
        text = min(level, key=lambda t: geometry.bbox_gap(t.bbox, pin_box), default=None)
        if text and geometry.bbox_gap(text.bbox, pin_box) < SHEET_PIN_GAP + text.shrink:
            sheet.pins.append(SheetPin(_barred(text, paths).text, at))
            taken.append(text)
    if (require_pins and not sheet.pins) or (not sheet.name and not sheet.pins):
        return False
    scene.fields = [t for t in scene.fields if not any(t is u for u in taken)]
    bus_texts[:] = [t for t in bus_texts if not any(t is u for u in taken)]
    scene.sheets.append(sheet)
    return True


def _outlines_from_lines(paths: list[Path]) -> list[list[Point]]:
    """Closed outlines drawn one side at a time, such as Eagle's label flags: lines
    drawn one after another in one style whose ends close a loop."""
    out = []
    run: list[Path] = []
    for path in [*sorted(paths, key=lambda p: p.seq), None]:
        if (
            path is not None
            and _is_line(path)
            and run
            and path.seq == run[-1].seq + 1
            and path.stroke == run[-1].stroke
            and abs(path.width - run[-1].width) < 1e-3  # text inside is drawn thinner
        ):
            run.append(path)
            continue
        if len(run) >= 3:
            sides = {tuple(sorted(map(tuple, p.subpaths[0]))): p for p in run}  # drawn twice
            out += _loops([tuple(p.subpaths[0]) for p in sides.values()])
        run = [path] if path is not None and _is_line(path) else []
    return out


def _loops(lines: list[tuple[Point, Point]]) -> list[list[Point]]:
    """The closed polygons among some lines: groups where every corner joins two."""

    def key(p: Point) -> tuple[float, float]:
        return round(p[0], 2), round(p[1], 2)

    joined = UnionFind()
    ends: dict[tuple[float, float], list[int]] = defaultdict(list)
    for i, (a, b) in enumerate(lines):
        joined.find(i)
        for p in (a, b):
            for j in ends[key(p)]:
                joined.union(i, j)
            ends[key(p)].append(i)
    loops = []
    for group in joined.groups().values():
        corners = Counter(key(p) for i in group for p in lines[i])
        if len(group) < 3 or any(n != 2 for n in corners.values()):
            continue
        # Walk round the loop from one corner.
        left = set(group)
        a, b = lines[group[0]]
        left.discard(group[0])
        points = [a, b]
        while left:
            i = next(i for i in left if key(points[-1]) in (key(lines[i][0]), key(lines[i][1])))
            left.discard(i)
            p, q = lines[i]
            points.append(q if key(p) == key(points[-1]) else p)
        loops.append(points)
    return loops


def _closed(points: list[Point]) -> bool:
    return len(points) > 2 and geometry.distance(points[0], points[-1]) < 1e-3


def _level(text: BBox, pin: BBox, at: Point, box: BBox) -> bool:
    """Whether a text inside a sheet box is level with one of its pins: across the pin's
    row on a side edge, or its column on the top or bottom edge."""
    tx, ty = geometry.center(text)
    if not (box[0] < tx < box[2] and box[1] < ty < box[3]):
        return False
    cx, cy = geometry.center(pin)
    if at[0] in (box[0], box[2]):
        return text[1] <= cy <= text[3]
    return text[0] <= cx <= text[2]


def _by_edges(pins: np.ndarray, box: BBox) -> list[int]:
    """The pins with a side in line with one of the box's: of these alone `_on_edge` can
    be true."""
    x0, y0, x1, y1 = box
    lines = np.asarray([[x0, y0, x0, y0], [x1, y1, x1, y1]])
    return np.flatnonzero((np.abs(pins[:, None] - lines) < EDGE).any(axis=(1, 2))).tolist()


def _on_edge(pin: BBox, box: BBox, tol: float = EDGE) -> Point | None:
    """Where a sheet pin's outline meets the edge of its sheet box, if it does."""
    cx, cy = geometry.center(pin)
    if box[1] <= cy <= box[3]:
        for x in (box[0], box[2]):
            if abs(pin[0] - x) < tol or abs(pin[2] - x) < tol:
                return x, cy
    if box[0] <= cx <= box[2]:
        for y in (box[1], box[3]):
            if abs(pin[1] - y) < tol or abs(pin[3] - y) < tol:
                return cx, y
    return None


def _flagged(texts: list[Text], outlines: list[list[Point]]):
    """Pair each text with the small flag drawn beside it, and find where the flag connects.

    The flag connects at its side away from the text, on its own centre line: a text's
    box sits a little off it, by how far the font's ascent and descent differ.
    """
    boxes = [geometry.bbox_of(o) for o in outlines]
    index = GridIndex(boxes=boxes)
    for text in texts:
        reach = FLAG_GAP + text.shrink
        near = [
            (geometry.bbox_gap(text.bbox, boxes[i]), i)
            for i in index.within(geometry.grown(text.bbox, reach))
        ]
        # Further off, only for text drawn short of its width (see Text.shrink), on its line.
        near = [
            (gap, i)
            for gap, i in near
            if gap < FLAG_GAP or (gap < reach and _on_line(text, geometry.center(boxes[i])))
        ]
        if not near:
            continue
        box = boxes[min(near)[1]]
        tx, ty = geometry.center(text.bbox)
        fx, fy = geometry.center(box)
        if geometry.reading_frame(text.angle)[0][0]:  # reading along x
            yield text, (box[0] if fx < tx else box[2], fy)
        else:
            yield text, (fx, box[1] if fy < ty else box[3])


def _on_line(text: Text, point: Point) -> bool:
    lo, hi = _across(text.bbox, text.angle)
    return lo <= geometry.dot(point, geometry.reading_frame(text.angle)[1]) <= hi


def _barred(text: Text, paths: dict[int, Path]) -> Text:
    """A label as KiCad writes it where one of the `paths`, by drawing order, is a bar over
    all of it, drawn right after it in its colour: ~{RESET} is another net than RESET."""
    if text.text.startswith("~{"):
        return text
    along, across = geometry.reading_frame(text.angle)
    lo, hi = _along(text.bbox, text.angle)
    top = _across(text.bbox, text.angle)[0]
    for seq in range(text.seq + 1, text.seq + 1 + BAR_STEPS):
        path = paths.get(seq)
        if not path or not path.stroke or [len(s) for s in path.subpaths] != [2]:
            continue
        if any(abs(p - q) > BAR_INK for p, q in zip(path.stroke, text.color, strict=True)):
            continue
        (a, b), (rise, end) = (
            [geometry.dot(p, axis) for p in path.subpaths[0]] for axis in (along, across)
        )
        level = abs(rise - end) < 1e-3 and 0 <= top - rise <= text.size
        if level and min(hi, max(a, b)) - max(lo, min(a, b)) >= LABEL_UNDER * (hi - lo):
            return replace(text, text=f"~{{{text.text}}}")
    return text


def _drawn_among(
    texts: list[Text], on_wires: set[int], names: set[int], repeated: set[int]
) -> set[int]:
    """Ids of the texts `on_wires` that are drawn among net names, where a generator draws
    those together: of the texts drawn just before and after, nearly all are on wires too,
    and one is a sure name (`names`) or two other words are `repeated`. A row of NC says
    nothing of itself."""
    words = {id(t): t.text for t in texts}
    order = [id(t) for t in sorted(texts, key=lambda t: t.seq)]
    out = set()
    for k, key in enumerate(order):
        around = order[max(0, k - LABEL_NEIGHBOURS) : k] + order[k + 1 : k + 1 + LABEL_NEIGHBOURS]
        laid = sum(i in on_wires for i in around)
        others = {words[i] for i in around if i in repeated} - {words[key]}
        named = not names.isdisjoint(around) or len(others) > 1
        if key in on_wires and laid >= 1.5 * LABEL_NEIGHBOURS and named:
            out.add(key)
    return out


def values_run(texts: list[Text], reach: int = 6) -> set[int]:
    """Ids of the texts drawn among part values, where a generator draws its values
    together, as Eagle draws layer by layer: no designator is drawn within `reach`
    texts either side, and a third of those texts or more read as values, such as 10k
    or 3.3V. One value written for several parts in turn counts once. Pin numbers,
    drawn in turn with their pins, are plain numbers."""
    groups: list[list[Text]] = []
    for text in sorted(texts, key=lambda t: t.seq):
        if groups and groups[-1][0].text == text.text:
            groups[-1].append(text)
        else:
            groups.append([text])
    words = [g[0].text for g in groups]
    refs = [is_common_ref(w) for w in words]
    values = [w[:1].isdigit() and not w.isdigit() for w in words]
    out = set()
    for k, group in enumerate(groups):
        if k < reach or k + reach >= len(groups):
            continue  # too near the ends of the page's text to tell
        around = slice(k - reach, k + 1 + reach)
        if sum(refs[around]) == refs[k] and 3 * (sum(values[around]) - values[k]) >= 2 * reach:
            out |= {id(t) for t in group}
    return out


def _anchored_labels(scene: Scene, anchors: list[Point], profile: Profile) -> None:
    """Net labels marked by a dot where they meet their wire, at its open end: dots and
    the names beside them are paired one to one, least distance in all, never a name in
    a designator's colour. Rows of labels may sit closer than a name is high, and a dot
    taking the nearest name could leave its neighbour's name to the next row."""
    ends = GridIndex(cell=2.0)
    for k, wire in enumerate(scene.wires):
        for end in wire:
            ends.add(k, (*end, *end))
    on_ends = [
        a
        for a in anchors
        if any(
            geometry.distance(a, end) <= ANCHOR_REACH
            for k in ends.near(a, ANCHOR_REACH)
            for end in scene.wires[k]
        )
    ]
    texts = [t for t in scene.fields if not profile.is_("designator", t.color)]
    candidates = [
        (geometry.bbox_gap((*a, *a), t.bbox), i, j)
        for i, a in enumerate(on_ends)
        for j, t in enumerate(texts)
        if geometry.bbox_gap((*a, *a), t.bbox) <= ANCHOR_REACH
    ]
    pairs = sorted(geometry.best_pairs(candidates, 2 * ANCHOR_REACH))
    _to_labels(scene, [(texts[j], on_ends[i]) for i, j in pairs])


def _marked_texts(paths: list[Path], texts: list[Text]) -> dict[int, Point]:
    """Where the net labels meet their nets whose place EasyEDA's older exports mark by a
    small "+" in hairlines, drawn right after the name: by the name's place in the order."""
    by_seq = {t.seq: t for t in texts}
    marked = {}
    for path in paths:
        text = by_seq.get(path.seq - 1)
        if text is None or path.width > HAIRLINE or [len(s) for s in path.subpaths] != [2, 2]:
            continue
        at, box = geometry.center(path.bbox), path.bbox
        if (
            all(
                geometry.distance(geometry.center(geometry.bbox_of(s)), at) < 0.05
                for s in path.subpaths
            )
            and abs((box[2] - box[0]) - (box[3] - box[1])) < 0.05
            and geometry.bbox_gap(box, text.bbox) <= ANCHOR_REACH
        ):
            marked[text.seq] = at
    return marked


def _sign_names(texts: list[Text], paths: list[Path]) -> set[int]:
    """The names, by id, of EasyEDA's power signs and ports, which may lie on another's
    wire: the sign's own strokes, in its name's colour, are drawn right after its name."""
    by_seq = {path.seq: path for path in paths}
    return {
        id(text)
        for text in texts
        if (path := by_seq.get(text.seq + 1))
        and path.stroke == text.color
        and geometry.bbox_gap(path.bbox, text.bbox) <= ANCHOR_REACH
    }


def _to_labels(scene: Scene, anchored: list[tuple[Text, Point]]) -> None:
    """Make net labels of these texts, each at its point."""
    for text, at in anchored:
        scene.labels.append(Label(text.text, "local", text.bbox, text.angle, [at], text.seq))
    gone = {id(text) for text, _ in anchored}
    scene.fields = [t for t in scene.fields if id(t) not in gone]
    scene.pin_numbers = [t for t in scene.pin_numbers if id(t) not in gone]


def _on_wire(
    text: Text,
    wires: list[Segment],
    index: GridIndex,
    meets: Callable | None = None,
    short: bool = False,
) -> Segment | None:
    """The wire that runs under nearly all of the text, just below its baseline, or
    ends where the text starts or stops, as a label set at a wire's open end: an end
    that `meets` nothing drawn, as a pin's end would. A wire may also run across the text."""
    along, across = geometry.reading_frame(text.angle)
    lo, hi = _along(text.bbox, text.angle)
    top, base = _across(text.bbox, text.angle)  # the baseline is on the far side across
    rise = LABEL_RISE * text.size
    aside = max(LABEL_END, LABEL_ASIDE * text.size)
    # An underscore or a letter's tail reaches below the baseline, past the wire.
    drop = -DESCENT * text.size
    short_matches, ending, under_it, pieces = [], [], [], []
    for k in index.within(geometry.grown(text.bbox, rise)):
        ends = wires[k]
        if abs(geometry.dot(ends[0], across) - geometry.dot(ends[1], across)) >= 1e-3:
            # Not along the text: its open end may be where the text is anchored, at the
            # start of its baseline or, turned half a turn to stay readable, at the far top.
            if meets and any(
                abs(geometry.dot(e, along) - x) <= aside
                and abs(geometry.dot(e, across) - y) <= -drop
                and not meets(e)
                and not _joined(e, k, wires, index)
                for e in ends
                for x, y in ((lo, base), (hi, top))
            ):
                return ends
            continue
        gap = geometry.dot(ends[0], across) - base
        a, b = (geometry.dot(e, along) for e in ends)
        under = min(hi, max(a, b)) - max(lo, min(a, b))
        if drop <= gap <= rise and under >= LABEL_UNDER * (hi - lo):
            under_it.append((abs(gap), k))
            continue
        if short and drop <= gap <= rise and under > 0:
            pieces.append((round(gap, 2), min(a, b), max(a, b), k))
        if short and drop <= gap <= rise and under >= text.size and lo - min(a, b) >= 0:
            short_matches.append(k)
        # Ending at the text from either side, not running on under it.
        near = [e for e in ends if min(abs(geometry.dot(e, along) - v) for v in (lo, hi)) <= aside]
        open_end = meets is None or not any(meets(e) for e in near)
        if top - base - 0.1 <= gap <= rise and near and under <= LABEL_END and open_end:
            ending.append((abs(gap + (base - top) / 2), k))
    if under_it:
        return wires[min(under_it)[1]]
    if ending:  # names set low by a row of pins: each on the wire nearest its middle
        return wires[min(ending)[1]]
    # A wire that others meet is drawn in pieces, which run under the text together.
    for level in sorted({g for g, *_ in pieces}, key=abs):
        row = sorted((a, b, k) for g, a, b, k in pieces if g == level)
        under = {k: min(hi, b) - max(lo, a) for a, b, k in row}
        ends_meet = all(b - a <= 0.01 for (_, a, _), (b, _, _) in itertools.pairwise(row))
        if ends_meet and sum(under.values()) >= LABEL_UNDER * (hi - lo):
            return wires[max(under, key=under.get)]
    return wires[short_matches[0]] if len(short_matches) == 1 else None


def _met(scene: Scene) -> tuple[GridIndex, Callable[[Point], bool]]:
    """The page's shapes by place, and whether an end meets one: a pin's end meets symbol
    graphics; the open end a label is set at, none."""
    drawn = GridIndex(cell=2.0, boxes=(s.bbox for s in scene.shapes))

    def meets(end: Point) -> bool:
        return any(
            geometry.distance_to_segment(end, seg) <= LABEL_END
            for i in drawn.near(end, LABEL_END)
            for seg in geometry.segments(scene.shapes[i].points)
        )

    return drawn, meets


def _hanging_end(
    text: Text, below: Segment | None, wires: list[Segment], index: GridIndex, meets: Callable
) -> Segment | None:
    """Eagle turns a leftward label upright. Its letter tops touch an open wire end,
    even where the baseline is near the next wire down."""
    left, top, right, base = text.bbox
    slack = LABEL_TRUE * text.size
    if below and (not geometry.is_horizontal(below) or abs(below[0][1] - base) <= slack):
        return None
    found = []
    for k in index.within(geometry.grown(text.bbox, slack)):
        wire = wires[k]
        if not geometry.is_horizontal(wire) or abs(wire[0][1] - top) > slack:
            continue
        if any(
            left - slack <= end[0] <= right + slack
            and not meets(end)
            and not _joined(end, k, wires, index)
            for end in wire
        ):
            found.append(wire)
    return found[0] if len(found) == 1 else None


def _set_low(text: Text, wire: Segment) -> bool:
    """Whether the wire ends beside the text above its baseline, not under it."""
    across = geometry.reading_frame(text.angle)[1]
    a, b = (geometry.dot(end, across) for end in wire)
    base = _across(text.bbox, text.angle)[1]
    return abs(a - b) < 1e-3 and a - base < -DESCENT * text.size


def _joined(end: Point, own: int, wires: list[Segment], index: GridIndex) -> bool:
    """Whether another wire meets this end of a wire."""
    return any(
        j != own and geometry.distance_to_segment(end, wires[j]) <= 0.05
        for j in index.near(end, 0.05)
    )


def _ahead(text: Text, wires: list[Segment], index: GridIndex, meets: Callable) -> Segment | None:
    """The one wire whose open end points at the text along its baseline, a grid step
    before it: where a name is set apart from its wire."""
    along, across = geometry.reading_frame(text.angle)
    lo, hi = _along(text.bbox, text.angle)
    base = _across(text.bbox, text.angle)[1]
    found = []
    for k in index.within(geometry.grown(text.bbox, LABEL_AHEAD)):
        for end, start in (wires[k], wires[k][::-1]):
            x, before = geometry.dot(end, along), geometry.dot(start, along)
            gap = lo - x if before < x else x - hi  # it comes from the text's left, or right
            if (
                0 < gap <= LABEL_AHEAD
                and abs(geometry.dot(end, across) - base) <= LABEL_TRUE * text.size
                and abs(geometry.dot(start, across) - geometry.dot(end, across)) < 1e-3
                and not meets(end)
                and not _joined(end, k, wires, index)
            ):
                found.append(wires[k])
    return found[0] if len(found) == 1 else None


def _meets_wire(outline: list[Point], wires: list[Segment], index: GridIndex) -> bool:
    """True if a wire touches the outline, at a corner or partway along an edge."""
    box = geometry.bbox_of(outline)
    if min(box[2] - box[0], box[3] - box[1]) > LABEL_OUTLINE_MAX_HEIGHT:
        return False
    edges = list(geometry.segments(outline))
    for k in index.within(geometry.grown(box, 0.05)):
        wire = wires[k]
        if any(geometry.distance_to_segment(v, wire) <= 0.05 for v in outline) or any(
            geometry.distance_to_segment(end, e) <= 0.05 for end in wire for e in edges
        ):
            return True
    return False


def _is_arrow(outline: list[Point]) -> bool:
    """A box with one of its short sides drawn out to a point, as cross-references have:
    five corners, of which the point is halfway up the box."""
    corners = outline[:-1] if outline[0] == outline[-1] else outline
    x0, y0, x1, y1 = geometry.bbox_of(corners)
    low, along = sorted((x1 - x0, y1 - y0))
    if len(corners) != 5 or low > LABEL_OUTLINE_MAX_HEIGHT or along <= low:
        return False
    lying = along == x1 - x0
    ends, sides = ((x0, x1), (y0, y1)) if lying else ((y0, y1), (x0, x1))
    points = [c if lying else c[::-1] for c in corners]
    tips = [p for p in points if all(abs(p[1] - side) > 0.05 for side in sides)]
    if len(tips) != 1 or abs(tips[0][1] - sum(sides) / 2) > 0.05:
        return False
    end = min(ends, key=lambda e: abs(e - tips[0][0]))
    # The others stand back from the end the point is at.
    return abs(end - tips[0][0]) < 0.05 and all(
        abs(p[0] - end) > 0.05 for p in points if p is not tips[0]
    )


def _wire_end_at(arrow: list[Point], scene: Scene, index: GridIndex) -> list[Point]:
    """The end of the wire a cross-reference stands at, by its point or its flat side.
    Eagle places it for letters of one width and draws it around those of another, so it
    may end short of the wire or lie over its end."""
    box = geometry.bbox_of(arrow)
    along = 0 if box[2] - box[0] > box[3] - box[1] else 1
    middle = geometry.center(box)[1 - along]
    reach = (box[along + 2] - box[along]) * LABEL_REACH
    sides = [(e, middle) if along == 0 else (middle, e) for e in (box[along], box[along + 2])]
    pins = [s.points for s in scene.shapes if len(s.points) == 2]
    if any(geometry.distance(p, side) <= 0.05 for pin in pins for p in pin for side in sides):
        return []  # set straight on a pin: the wire beyond is another's
    near = [scene.wires[k] for k in index.within(geometry.grown(box, reach))]
    touched = [p for p in sides if any(geometry.distance_to_segment(p, w) <= 0.05 for w in near)]
    ends = touched or {
        end
        for wire in near
        for end in wire
        if abs(end[1 - along] - middle) <= 0.1
        and min(abs(end[along] - side[along]) for side in sides) <= reach
    }
    return list(ends) if len(ends) == 1 else []


def _outlined(texts: list[Text], outlines: list[list[Point]]):
    """Pair each text with the small closed outline drawn around it."""
    index = GridIndex()
    boxes = [geometry.bbox_of(o) for o in outlines]
    for i, box in enumerate(boxes):
        if min(box[2] - box[0], box[3] - box[1]) <= LABEL_OUTLINE_MAX_HEIGHT:
            index.add(i, box)
    for text in texts:
        cx, cy = geometry.center(text.bbox)
        for i in index.near((cx, cy), 0):
            if geometry.in_bbox((cx, cy), boxes[i]):
                yield text, outlines[i]
                break


def _space_before(text: Text) -> float:
    """Minimum word gap in text heights. Single glyphs can leave more space after a 1."""
    return 0.32 if len(text.text) == 1 else 0.25


def _join_runs(texts: list[Text]) -> list[Text]:
    """Rejoin text that the PDF splits into pieces at spaces and at subscripts or overbars."""
    out: list[Text] = []
    for text in sorted(texts, key=lambda t: t.seq):
        prev = out[-1] if out else None
        if prev and continues(prev, text):
            gap = _along(text.bbox, text.angle)[0] - _along(prev.bbox, prev.angle)[1]
            joiner = " " if gap > _space_before(text) * prev.size else ""
            size = max(prev.size, text.size)
            out[-1] = Text(
                id=prev.id,
                text=prev.text + joiner + text.text,
                bbox=geometry.union_bbox(prev.bbox, text.bbox),
                size=size,
                angle=prev.angle,
                color=prev.color,
                seq=text.seq,
                shrink=_shrink(prev, size) + _shrink(text, size),
            )
        else:
            out.append(text)
    return out


def _shrink(piece: Text, size: float) -> float:
    """How much longer a piece of text would be at the given size than as drawn."""
    lo, hi = _along(piece.bbox, piece.angle)
    smaller = piece.size and piece.size < size
    return piece.shrink + ((hi - lo) * (size / piece.size - 1) if smaller else 0.0)


def continues(prev: Text, text: Text) -> bool:
    """True if text is drawn right after prev and carries on along the same line."""
    if text.seq != prev.seq + 1 or text.color != prev.color or text.angle != prev.angle:
        return False
    start, _ = _along(text.bbox, text.angle)
    _, end = _along(prev.bbox, prev.angle)
    # Two values each whole with a unit, as 0.1uF beside 2.2nF, are two parts' values.
    if all(_whole_value(t.text) for t in (prev, text)):
        return False
    # A designator is a field of its own, even when the value is drawn next to it.
    # Text written a letter or two at a time still joins up.
    if is_common_ref(prev.text) and prev.text[-1].isdigit():
        # A narrow 1 can leave the same wide letter gap inside a designator as in a word.
        space = _space_before(text) if prev.text.endswith("1") and text.text.isdigit() else 0.25
        spaced = start - end > space * prev.size
        glued = (
            len(text.text) >= 3
            and any(c.isalpha() for c in text.text)
            and not is_common_ref(prev.text + text.text)
        )
        if spaced or glued:
            return False
    lo_a, hi_a = _across(prev.bbox, prev.angle)
    lo_b, hi_b = _across(text.bbox, text.angle)
    # An underscore sits below the other letters, so allow a small vertical gap.
    beside = min(hi_a, hi_b) > max(lo_a, lo_b) - 0.3 * prev.size
    # Words of one size on one line share their tops or their baselines; a pin's
    # number set above the pin, after its name centred on it, shares neither. A dash
    # or a dot alone sits between the two.
    words = all(any(c.isalnum() for c in t.text) for t in (prev, text))
    # A word of low letters only, one with a tail, as "amp", shares neither with "and".
    pair = (prev.text.strip(), text.text.strip())
    if any(LOW_TAILED.match(w) for w in pair) and all(w.isalpha() for w in pair):
        words = False
    if words and abs(prev.size - text.size) <= 0.05 * prev.size:
        beside &= min(abs(lo_a - lo_b), abs(hi_a - hi_b)) <= 0.25 * prev.size
    # Words split at a space sit closer than a pin's name and number on either side of
    # a body edge; text written a letter at a time may leave a wider gap.
    reach = 0.8 if min(len(prev.text.strip()), len(text.text.strip())) <= 1 else 0.5
    return -0.5 <= start - end <= reach * prev.size + prev.shrink and beside


def _whole_value(word: str) -> bool:
    word = word.strip()
    return bool(PART_VALUE.match(word)) and any(c.isalpha() for c in word)


def _along(box: BBox, angle: float) -> tuple[float, float]:
    """Extent of a box in the reading direction of its text."""
    return geometry.extent(box, geometry.reading_frame(angle)[0])


def _across(box: BBox, angle: float) -> tuple[float, float]:
    return geometry.extent(box, geometry.reading_frame(angle)[1])


def _hatching_filled(paths: list[Path]) -> list[Path]:
    """The paths with each area hatched solid, as Eagle prints fills and logos, made one
    filled outline: thousands of level lines side by side would each be tried as a pin,
    and a transistor's arrowhead would be no triangle."""
    lines = sorted(
        (p.subpaths[0][0][1], *sorted((p.subpaths[0][0][0], p.subpaths[0][1][0])), k)
        for k, p in enumerate(paths)
        if p.stroke
        and len(p.subpaths) == 1
        and len(p.subpaths[0]) == 2
        and abs(p.subpaths[0][0][1] - p.subpaths[0][1][1]) < 1e-3
    )
    areas = UnionFind()
    above: dict[tuple, list] = {}  # the lines passed, by ink and left end
    for y, x0, x1, k in lines:
        ink, cell = paths[k].stroke, int(x0 // HATCH_SHIFT)
        for column in (cell - 1, cell, cell + 1):
            for y0, a, b, j in reversed(above.get((ink, column), ())):
                if y - y0 > HATCH_GAP:
                    break
                beside = a < x1 and x0 < b and max(abs(a - x0), abs(b - x1)) <= HATCH_SHIFT
                if y0 < y and beside:
                    areas.union(k, j)
        above.setdefault((ink, cell), []).append((y, x0, x1, k))
    at = {k: (y, x0, x1) for y, x0, x1, k in lines}
    filled, gone = {}, set()
    for members in areas.groups().values():
        rows: dict[float, tuple[float, float]] = {}
        for y, x0, x1 in (at[k] for k in members):
            a, b = rows.get(y, (x0, x1))
            rows[y] = min(a, x0), max(b, x1)
        if len(rows) < HATCHED:
            continue
        ys = sorted(rows)
        # A row shorter than the step to the next is the point of an arrowhead.
        for y in (ys[0], ys[-1]):
            if rows[y][1] - rows[y][0] <= HATCH_GAP:
                rows[y] = (sum(rows[y]) / 2,) * 2
        left = _straightened([(rows[y][0], y) for y in ys])
        right = _straightened([(rows[y][1], y) for y in ys])
        first = min(members)
        ink = paths[first].stroke
        outline = [*left, *reversed(right), left[0]]
        filled[first] = replace(paths[first], subpaths=[outline], stroke=None, fill=ink)
        gone |= set(members)
    return [filled.get(k, p) for k, p in enumerate(paths) if k in filled or k not in gone]


def _straightened(side: list[Point]) -> list[Point]:
    """One side of a hatched area with only its corners: the points where it turns."""
    out = [side[0]]
    for point, after in itertools.pairwise(side[1:]):
        if geometry.distance_to_segment(point, (out[-1], after)) > HATCH_GAP / 2:
            out.append(point)
    return [*out, side[-1]]


def _path_key(path: Path) -> tuple:
    return (
        path.stroke,
        path.fill,
        tuple((round(x, 3), round(y, 3)) for sub in path.subpaths for x, y in sub),
    )


def unique_paths(paths: list[Path]) -> list[Path]:
    seen, out = set(), []
    for path in paths:
        key = _path_key(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _unique_texts(texts: list[Text]) -> list[Text]:
    seen, out = set(), []
    for text in texts:
        key = (text.text, text.color, tuple(round(v, 2) for v in text.bbox))
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def labels_on_tips(scene: Scene, tips: list[Point], bodies: list[BBox], profile: Profile) -> None:
    """Net labels set straight on pins with no wire: each begins at a pin's tip, just above
    it, as on a wire's end. Its name is a net's elsewhere, or on another pin so."""
    wires = GridIndex(boxes=(geometry.bbox_of(wire) for wire in scene.wires))
    free = [
        tip
        for tip in tips
        if not any(
            geometry.distance_to_segment(tip, scene.wires[k]) <= LABEL_END
            for k in wires.near(tip, LABEL_END)
        )
    ]
    index = GridIndex(boxes=((*tip, *tip) for tip in free))
    body_index = GridIndex(boxes=bodies)
    values = values_run(scene.fields) if profile.names_by_layer else set()
    set_on: dict[int, tuple[Text, Point]] = {}
    for text in scene.fields:
        if id(text) in values or profile.is_("designator", text.color):
            continue
        along, across = geometry.reading_frame(text.angle)
        start, base = _along(text.bbox, text.angle)[0], _across(text.bbox, text.angle)[1]
        x, y = geometry.center(text.bbox)
        if any(
            bodies[k][0] < x < bodies[k][2] and bodies[k][1] < y < bodies[k][3]
            for k in body_index.near((x, y), 0)
        ):
            continue
        at = [
            free[k]
            for k in index.within(geometry.grown(text.bbox, text.size))
            if 0 <= start - geometry.dot(free[k], along) <= LABEL_ASIDE * text.size
            and 0 <= geometry.dot(free[k], across) - base <= LABEL_ASIDE * text.size
        ]
        if len(at) == 1:
            set_on[id(text)] = text, at[0]
    names = Counter(name_key(text.text) for text, _ in set_on.values())
    names.update(2 * [name_key(label.text) for label in scene.labels])
    taken = {k for k, (text, _) in set_on.items() if names[name_key(text.text)] > 1}
    scene.labels += [
        Label(text.text, "local", text.bbox, text.angle, [at], text.seq)
        for k, (text, at) in set_on.items()
        if k in taken
    ]
    scene.fields = [t for t in scene.fields if id(t) not in taken]
    scene.pin_numbers = [t for t in scene.pin_numbers if id(t) not in taken]


def recover_labels(
    scene: Scene, bodies: list[BBox], profile: Profile, elsewhere: Collection[str] = ()
) -> None:
    """Recover a repeated net name that overhangs its short wire.

    Ordinary label recognition supplies the name independently: a value such as DNP may
    repeat too. The occurrence must sit outside complete part bounds, along exactly one
    wire near its start. `elsewhere` are the keys of names on the file's other pages.
    """
    known = {name_key(label.text) for label in scene.labels if "?" not in label.text}
    known |= set(elsewhere)
    index = GridIndex(boxes=(geometry.bbox_of(wire) for wire in scene.wires))
    body_index = GridIndex(boxes=bodies)
    values = values_run(scene.fields) if profile.names_by_layer else set()
    _, meets = _met(scene)
    laid = []
    for text in scene.fields:
        word = text.text.strip()
        if not word or word[0].isdigit() or (is_common_ref(word) and name_key(word) not in known):
            continue
        if id(text) in values or profile.is_("designator", text.color):
            continue
        x, y = geometry.center(text.bbox)
        if any(
            bodies[k][0] < x < bodies[k][2] and bodies[k][1] < y < bodies[k][3]
            for k in body_index.near((x, y), 0)
        ):
            continue
        wire = _on_wire(text, scene.wires, index, short=True)
        if not wire and name_key(word) in known:
            wire = _ahead(text, scene.wires, index, meets)
        if wire:
            laid.append((text, wire))
    # A wire has one name: another beside it is a note, or a part's.
    names = {label.wire: name_key(label.text) for label in scene.labels if label.wire}
    laid = [
        (t, w)
        for t, w in laid
        if (name := name_key(t.text)) in known and names.get(w, name) == name
    ]
    scene.labels += [
        Label(t.text, "local", t.bbox, t.angle, seq=t.seq, wire=wire) for t, wire in laid
    ]
    taken = {id(t) for t, _ in laid}
    scene.fields = [t for t in scene.fields if id(t) not in taken]
    scene.pin_numbers = [t for t in scene.pin_numbers if id(t) not in taken]
