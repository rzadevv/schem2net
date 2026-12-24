"""Pin labels that Altium's Smart PDF export hides on the page.

Over every pin lies an invisible text: PI, the part's designator, 0 and the pin's number, as
PIC902 for pin 2 of C9. Over every designator lies one with CO before it. What is no letter,
digit or space is written as 0 too, so JP1-1 is COJP101. The labels are exact, and are used
where a file has lost the bookmarks that list its whole nets.
"""

import re
from collections import Counter
from dataclasses import dataclass, replace

from schem2net import geometry, scene
from schem2net.geometry import GridIndex, Segment
from schem2net.primitives import BBox, Page, Point, Text
from schem2net.symbols import Pin, Symbol

ON_PIN = 0.3  # mm at most between a label and its pin
ON_NAME = 1.0  # mm at most between a designator's label and its drawn text
WIRE_END = 2.0  # mm at most between a label and the wire that ends on its pin
UNIT = re.compile(r"([A-Za-z]+\d+)[A-Z]")


@dataclass
class PinLabel:
    bbox: BBox
    upright: bool
    # The designators and numbers it may stand for, and how far off each designator is:
    # PIC10101 is C101's pin 1, or C1's pin 101.
    options: list[tuple[str, str, float]]


def read(page: Page) -> tuple[list[PinLabel], set[str]]:
    """The page's pin labels and the names of all its parts, labelled at their pins or not."""
    hidden = [(t.text.strip(), t) for t in page.texts if not t.visible]
    if not any(word.startswith("PI") for word, _ in hidden):
        return [], set()
    drawn: dict[str, list[Text]] = {}
    for t in scene._join_runs([t for t in page.texts if t.visible]):
        drawn.setdefault(re.sub(r"[^A-Za-z0-9 ]", "0", t.text.strip()), []).append(t)
    names: dict[str, tuple[str, list[BBox]]] = {}
    away = 0
    for word, label in hidden:
        if word.startswith("CO"):
            same = drawn.get(word[2:], [])
            near = [t for t in same if geometry.bbox_gap(t.bbox, label.bbox) <= ON_NAME]
            away += bool(same and not near)
            ref = near[0].text.strip() if near else word[2:]
            names.setdefault(word[2:], (ref, []))[1].append(label.bbox)
            if unit := UNIT.fullmatch(word[2:]):  # U1B's pins are U1's
                names.setdefault(unit[1], (unit[1], []))[1].append(label.bbox)
    if 2 * away > len(names):  # a print fitted to its page leaves the labels at their old scale
        return [], set()
    out, seen = [], {}
    for word, label in hidden:
        # Some exports write every label twice over.
        copies = seen.setdefault(word, [])
        if not word.startswith("PI") or any(geometry.bbox_gap(label.bbox, b) == 0 for b in copies):
            continue
        copies.append(label.bbox)
        pins = [
            (ref, word[len(name) + 3 :], min(geometry.bbox_gap(label.bbox, b) for b in boxes))
            for name, (ref, boxes) in names.items()
            if word.startswith(f"PI{name}0") and len(word) > len(name) + 3
        ]
        # C10's pin 1, PIC1001, is not C1's pin 01.
        pins = [pin for pin in pins if pin[1][0] != "0"] or pins
        if pins:
            out.append(PinLabel(label.bbox, round(label.angle) % 180 == 90, pins))
    return out, {ref for ref, _ in names.values()}


def apply(
    symbols: list[Symbol], labels: list[PinLabel], names: set[str], wires: list[Segment]
) -> list[Symbol]:
    """The symbols with the names and pin numbers of the labels on their pins. One whose pins
    belong to several parts is split, and a pin labelled but not found is added. A part with
    no label stays only if it is one of the `names` and no labelled part has that name."""
    # A power sign set straight on a pin that was not found stays a sign.
    pins = [(pin, symbol) for symbol in symbols if not symbol.power for pin in symbol.pins]
    index = GridIndex(boxes=(geometry.bbox_of(pin.line) for pin, _ in pins))
    near = []
    for i, label in enumerate(labels):
        middle = geometry.center(label.bbox)
        for k in index.within(geometry.grown(label.bbox, ON_PIN)):
            box = geometry.bbox_of(pins[k][0].line)
            if geometry.bbox_gap(box, label.bbox) <= ON_PIN:
                near.append((geometry.distance(geometry.center(box), middle), i, k))
    label_of, taken = {}, set()
    for _, i, k in sorted(near):
        if i not in taken and id(pins[k][0]) not in label_of:
            label_of[id(pins[k][0])] = labels[i]
            taken.add(i)

    out, parts = [], {}
    for symbol in symbols:
        own = [pin for pin in symbol.pins if id(pin) in label_of]
        if not own:
            out.append(symbol)
            continue
        options = [option for pin in own for option in label_of[id(pin)].options]
        votes = Counter(ref for ref, _, _ in options)
        gaps = {ref: min(gap for r, _, gap in options if r == ref) for ref in votes}
        by_ref: dict[str, list[Pin]] = {}
        for pin in own:  # every pin of a labelled part has a label: the others are no pins
            ref, pin.number, _ = max(
                label_of[id(pin)].options, key=lambda o: (votes[o[0]], -gaps[o[0]])
            )
            pin.how = "label"
            by_ref.setdefault(ref, []).append(pin)
        for ref, group in by_ref.items():
            unit = symbol.unit if symbol.ref == ref else None
            part = replace(symbol, pins=group, ref=ref, unit=unit, power=None)
            parts.setdefault(ref, []).append(part)
            out.append(part)

    ends = GridIndex(boxes=((*end, *end) for wire in wires for end in wire))
    points = [end for wire in wires for end in wire]
    for i, label in enumerate(labels):
        if i in taken:
            continue
        ref, number, _ = min(label.options, key=lambda o: o[2])
        pin = Pin(-1 - i, _line(label, [points[k] for k in ends.near(*_reach(label))]), number)
        pin.how = "label"
        if ref in parts:
            nearest = min(parts[ref], key=lambda s: geometry.bbox_gap(s.bbox, label.bbox))
            nearest.pins.append(pin)
        else:
            parts[ref] = [Symbol([], label.bbox, [pin], body=label.bbox, ref=ref)]
            out += parts[ref]
    named = {id(part) for group in parts.values() for part in group}
    return [
        s
        for s in out
        if not s.pins or not s.ref or id(s) in named or (s.ref in names and s.ref not in parts)
    ]


def _reach(label: PinLabel) -> tuple[Point, float]:
    x0, y0, x1, y1 = label.bbox
    return geometry.center(label.bbox), max(x1 - x0, y1 - y0) / 2 + WIRE_END


def _line(label: PinLabel, ends: list[Point]) -> Segment:
    """The labelled pin's line, to the wire that ends on it."""
    x0, y0, x1, y1 = label.bbox
    x, y = geometry.center(label.bbox)
    a, b = ((x, y0), (x, y1)) if label.upright else ((x0, y), (x1, y))
    across = 0 if label.upright else 1
    ends = [
        end
        for end in ends
        if abs(end[across] - (x, y)[across]) <= ON_PIN * 2
        and min(geometry.distance(end, a), geometry.distance(end, b)) <= WIRE_END
    ]
    if not ends:
        return a, b
    tip = min(ends, key=lambda end: min(geometry.distance(end, a), geometry.distance(end, b)))
    return (a if geometry.distance(tip, b) < geometry.distance(tip, a) else b), tip
