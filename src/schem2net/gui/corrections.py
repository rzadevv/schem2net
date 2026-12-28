"""A reader's corrections to an extracted design. Each gives a corrected copy and leaves
the reading as it was, for undo; a ValueError says why one cannot be made. It imports no Qt."""

from __future__ import annotations

import pickle
import re
from collections import Counter
from dataclasses import replace

from pydantic import BaseModel

from schem2net.ir import (
    Component,
    Design,
    Evidence,
    Net,
    Pin,
    PinRef,
    natural_key,
    net_label,
    unnumbered,
)
from schem2net.refdes import is_common_ref

CORRECTED = "corrected"  # what a corrected pin, or net, records of how it was found
KEEP = "keep"  # a pin's net, or nets, left as they are
IN_DOUBT = ("pin_number_guessed", "unnumbered_pin")  # settled once the number is corrected
PORT = re.compile(r"P\d+\.\d+")  # a net named for a microcontroller's port, no pin of a part


class Reading(BaseModel):
    """A design with its review queue, and what became of what the drawing shows."""

    design: Design
    review: list[dict] = []  # as `report.review` gives it
    places: list[tuple[PinRef, PinRef | None]] = []  # pins as first read, and as they are now
    joined: dict[str, str | None] = {}  # nets as first read that are now another, or none
    notes: dict[str, str] = {}  # the reader's own, by "net:n3", "part:R1" or "issue:m2"
    # For each component, its place as first read, None for one added; None where not kept
    origin: list[int | None] | None = None

    @classmethod
    def first(cls, design: Design, review: list[dict]) -> Reading:
        pins = [(c.ref, p.num) for c in design.components for p in c.pins]
        places = [(pin, pin) for pin in pins]
        origin = list(range(len(design.components)))
        return cls(design=design, review=review, places=places, origin=origin)


class Saved(BaseModel):
    """What is kept of a review from one session to the next."""

    reading: Reading
    checked: list[str] = []  # ids of the review entries ticked off


def note(reading: Reading, key: str, text: str) -> Reading:
    """The reader's note on a net, part or issue, none if the text is blank."""
    new = _copy(reading)
    new.notes.pop(key, None)
    if text.strip():
        new.notes[key] = text.strip()
    return new


def _merge_notes(notes: dict[str, str], gone: str, into: str):
    """Put the note on what is no more with that on what took its place."""
    if text := notes.pop(gone, None):
        notes[into] = "\n".join(filter(None, [notes.get(into), text]))


def part(reading: Reading, index: int | None, ref: str, value: str, rows: list[tuple]) -> Reading:
    """A component's designator, value and pins, or a new component where index is None.
    Each row is (place in the component's pins, or None for a pin to add; number; net). A
    pin in no row is removed. A net is given as `net_label` shows it, as one of its pins,
    such as R5.1, by a new name, or by "" for none; it goes with the pin as drawn, so that
    numbers may be swapped."""
    ref = ref.strip()
    rows = [(source, number.strip(), net.strip()) for source, number, net in rows]
    new = _copy(reading)
    design = new.design
    component = Component(ref="") if index is None else design.components[index]
    if not ref:
        raise ValueError("The reference is empty.")
    if any(c.ref == ref for c in design.components if c is not component):
        raise ValueError(f"There is another component called {ref}.")
    if not all(number for _, number, _ in rows):
        raise ValueError("A pin has no number.")
    # A pin drawn on two units has one number twice, and nets tell pins apart by number
    pairs = {(component.pins[s].num if s is not None else k, n) for k, (s, n, _) in enumerate(rows)}
    for side, why in (
        (1, "Two pins are numbered {}."),
        (0, "Pin {} is drawn more than once: give it the same number each time."),
    ):
        seen = [pair[side] for pair in pairs]
        twice = sorted({n for n in seen if seen.count(n) > 1}, key=str)
        if twice:
            raise ValueError(why.format(twice[0]))

    old = component.ref
    wanted: dict[str, Net | str | None] = {}
    for source, number, text in rows:
        if source is not None and text == net_text(design, (old, component.pins[source].num)):
            net = KEEP
        else:
            net = _net_called(design, text, own=(old, ref))
        if wanted.setdefault(number, net) is not net:
            raise ValueError(f"Pin {number} is drawn more than once: put it on one net.")

    moved: dict[PinRef, PinRef | None] = {(old, pin.num): None for pin in component.pins}
    renumbered, pins = set(), []
    for source, number, _ in rows:
        pin = Pin(num="") if source is None else component.pins[source]
        if source is not None:
            moved[old, pin.num] = (ref, number)
        if number != pin.num:
            renumbered.add((ref, number))
            pin.how = None if unnumbered(number) else CORRECTED
        pins.append((pin, number))
    for pin, number in pins:
        pin.num = number
    component.ref, component.value, component.pins = (
        ref,
        value.strip() or None,
        [p for p, _ in pins],
    )
    if index is None:
        design.components.append(component)
        if new.origin is not None:
            new.origin.append(None)
    moved = {pin: to for pin, to in moved.items() if to != pin}
    names = {old: ref} | {f"{old}{unit}": f"{ref}{unit}" for unit in component.units}
    names |= {".".join(pin): ".".join(to) for pin, to in moved.items() if to}
    _rename(new, moved, names)
    still = any(c.ref == old for c in design.components)  # the designator, on another part
    if ref != old and not still and f"part:{old}" in new.notes:
        new.notes[f"part:{ref}"] = new.notes.pop(f"part:{old}")
    for issue in design.issues:
        if issue.kind in IN_DOUBT and renumbered & set(issue.pins):
            issue.pins = [p for p in issue.pins if p not in renumbered]
            issue.kind = issue.kind if issue.pins else ""
    design.issues = [issue for issue in design.issues if issue.kind]
    for entry in new.review:
        if entry["kind"] in IN_DOUBT and any(tuple(p) in renumbered for p in entry["pins"]):
            entry["pins"] = [p for p in entry["pins"] if tuple(p) not in renumbered]
            settled = {p.at for p in component.pins if (ref, p.num) in renumbered}
            entry["spots"] = [s for s in entry.get("spots", []) if tuple(s[1]) not in settled]
    new.review = [e for e in new.review if e["pins"] or e["kind"] not in IN_DOUBT]
    for number, net in wanted.items():
        if net is not KEEP:
            _move(design, [(ref, number)], net)
    return _settled(new, reading)


def remove(reading: Reading, index: int) -> Reading:
    """The design without a component, such as one that is no part at all."""
    new = _copy(reading)
    gone = new.design.components.pop(index)
    if new.origin is not None:
        new.origin.pop(index)
    names = {gone.ref, *(f"{gone.ref}{unit}" for unit in gone.units)}

    def others(text):  # what an entry is about, without the part
        return text and ", ".join(word for word in text.split(", ") if word not in names)

    for issue in new.design.issues:
        issue.detail = others(issue.detail)
    new.design.issues = [i for i in new.design.issues if i.detail != ""]
    for entry in new.review:
        entry["what"] = entry["what"] if entry.get("net") else others(entry["what"])
    new.review = [e for e in new.review if e["what"]]
    _rename(new, {(gone.ref, pin.num): None for pin in gone.pins}, {})
    return _settled(new, reading)


def net(
    reading: Reading,
    key: str,
    name: str,
    keep: list[PinRef],
    add: str = "",
    rest: str | None = None,
) -> Reading:
    """The name of the net with this id, none if it is empty, and its pins: those kept and
    those added, written "R3.2, U1.4". The others go to the net `rest` calls, a new one
    without a name if it is "", or none if it is None."""
    name = name.strip()
    new = _copy(reading)
    design = new.design
    chosen = _net(design, key)
    if name and name != chosen.name and nets_named(design, name, key):
        raise ValueError(f"There is another net called {name}.")
    chosen.name = name or None  # first, so that its old name may be given to a new net
    added = [_pin_called(design, word) for word in add.split(",") if word.strip()]
    others = [pin for pin in chosen.pins if pin not in keep and pin not in added]
    if len(others) == len(chosen.pins) and not added:
        raise ValueError("No pin is left on the net.")
    if others:
        to = None if rest is None else _net_called(design, rest) or _new_net(design, None)
        if to is not chosen:
            on = [n for n in design.nets if n is not chosen]  # as a designator used twice is
            elsewhere = [p for p in others if any(p in n.pins for n in on)] if not rest else []
            _move(design, elsewhere, None, chosen)
            _move(design, [pin for pin in others if pin not in elsewhere], to, chosen)
    if set(added) - set(chosen.pins):
        _move(design, [pin for pin in added if pin not in chosen.pins], chosen)
    return _settled(new, reading)


def join(reading: Reading, key: str, into: str) -> Reading:
    """The net with one id made part of another, which keeps its name."""
    new = _copy(reading)
    design = new.design
    gone, net = _net(design, key), _net(design, into)
    net.names_seen = list(dict.fromkeys([*net.names_seen, *gone.names_seen]))
    net.pages = sorted({*net.pages, *gone.pages})
    net.confidence = min(net.confidence, gone.confidence)
    net.evidence += [e for e in gone.evidence if e.type != CORRECTED]
    _move(design, list(gone.pins), net, gone)
    _merge_notes(new.notes, f"net:{key}", f"net:{into}")
    new.joined = {k: into if v == key else v for k, v in new.joined.items()} | {key: into}
    for issue in design.issues:
        issue.net = into if issue.net == key else issue.net
    return _settled(new, reading)


def nets_of(design: Design) -> dict[PinRef, Net]:
    return {pin: net for net in design.nets for pin in net.pins}


def net_text(design: Design, pin: PinRef) -> str:
    """The net a pin is on, or the nets: a designator used twice may have one on two."""
    return " / ".join(net_label(net).strip() for net in design.nets if pin in net.pins)


def nets_named(design: Design, name: str, key: str) -> list[Net]:
    """The nets a reader calls this other than the one with this id: "R1.2, R2.2" too."""
    return [n for n in design.nets if net_label(n).strip() == name and n.id != key]


def changes(base: Reading, reading: Reading) -> list[str]:
    """What the corrections made of the reading as extracted, a line for each change."""
    before, after = base.design, reading.design
    was, now = before.components, after.components
    origin = reading.origin
    if origin is None:  # saved by an earlier version: parts are the same by designator
        index = {c.ref: k for k, c in enumerate(was)}
        origin = [index.get(c.ref) for c in now]
    # Parts of one designator are one here: pins are told apart by designator and number
    double = {ref for ref, n in Counter(c.ref for c in was).items() if n > 1}
    pairs = [(was[k], part) for k, part in zip(origin, now, strict=True) if k is not None]
    pairs = [(old, new) for old, new in pairs if old.ref not in double]
    renamed = {old.ref: new.ref for old, new in pairs if old.ref != new.ref}
    kept = set(origin)
    gone = {c.ref for k, c in enumerate(was) if k not in kept and c.ref not in double}
    found = [f"{old} renamed {new}" for old, new in renamed.items()]
    found += [f"{ref} removed" for ref in gone]
    found += [
        f"{c.ref} added"
        for k, c in zip(origin, now, strict=True)
        if k is None and c.ref not in double
    ]

    def of(design, ref):  # all that is read of the parts of this designator
        parts = [c for c in design.components if c.ref == ref]
        nets = [(net.id, pin) for net in design.nets for pin in net.pins if pin[0] == ref]
        return sorted(c.model_dump_json() for c in parts), sorted(nets)

    found += [
        f"{ref} is on two parts, and was corrected: see the drawing"
        for ref in double
        if of(before, ref) != of(after, ref)
    ]
    for old, new in pairs:
        if old.value != new.value:
            found.append(f"{new.ref}: value {old.value or 'none'} is now {new.value or 'none'}")

    moved = {first: here for first, here in reading.places if here}
    on, on_now = nets_of(before), nets_of(after)
    said = set()  # a pin drawn twice has one number
    for first, here in reading.places:
        if first in said or first[0] in gone | double:
            continue  # said once, above
        said.add(first)
        name = f"{renamed.get(first[0], first[0])}.{first[1]}"
        if here is None:
            found.append(f"{name} removed")
            continue
        if here[1] != first[1]:
            found.append(f"{name} is now pin {here[1]}")
        old, new = on.get(first), on_now.get(here)
        if (old and old.id) != (new and new.id):
            ends = f"{net_label(old) if old else 'no net'} to {net_label(new) if new else 'no net'}"
            if old and new and net_label(old) == net_label(new):
                ends = f"one net called {net_label(old)} to another of that name"
            found.append(f"{'.'.join(here)} moved from {ends}")
    pins = {(c.ref, p.num) for c in after.components for p in c.pins if c.ref not in double}
    for pin in pins - set(moved.values()):
        net = on_now.get(pin)
        found.append(f"{'.'.join(pin)} added" + (f", on {net_label(net)}" if net else ""))
    names = {net.id: net.name for net in before.nets}
    for net in after.nets:
        if net.id in names and net.name != names[net.id]:
            found.append(f"net {names[net.id] or 'without a name'} is now {net_label(net)}")
    return sorted(found, key=natural_key)


def drawn(extraction, reading: Reading):
    """The extraction as corrected, for `report` to draw. Wires stay with the net they were
    read on, since which of them a pin taken off it leaves behind is not known."""
    places = dict(reading.places)
    # Pins without a number have one to stand for it in the design alone
    stand_in = {
        (c.ref, pin.at): pin.num
        for c in extraction.design.components
        for pin in c.pins
        if unnumbered(pin.num)
    }
    pages = []
    for page in extraction.pages:
        symbols = []
        for symbol in page.symbols:
            pins, ref = [], symbol.ref
            for pin in symbol.pins:
                number = pin.number or stand_in.get((symbol.ref, pin.at))
                place = places.get((symbol.ref, number), (symbol.ref, number))
                if place:
                    ref, number = place
                    shown = None if number is None or unnumbered(number) else number
                    pins.append(replace(pin, number=shown))
            symbols.append(replace(symbol, ref=ref, pins=pins))
        pages.append(replace(page, symbols=symbols))
    wires = {wire: reading.joined.get(net, net) for wire, net in extraction.wire_nets.items()}
    return replace(
        extraction,
        design=reading.design,
        pages=pages,
        wire_nets={wire: net for wire, net in wires.items() if net},
    )


def _copy(reading: Reading) -> Reading:
    """One of its own throughout; by way of pickle, several times faster than a deep copy."""
    return pickle.loads(pickle.dumps(reading))


def _net(design: Design, key: str) -> Net:
    net = next((n for n in design.nets if n.id == key), None)
    if net is None:
        raise ValueError("The net is no longer there.")
    return net


def _pin_called(design: Design, text: str) -> PinRef:
    ref, _, number = text.strip().rpartition(".")
    if not any(c.ref == ref and any(p.num == number for p in c.pins) for c in design.components):
        raise ValueError(f"There is no pin {text.strip()}.")
    return ref, number


def _net_called(design: Design, text: str, own: tuple[str, ...] = ()) -> Net | None:
    """The net a reader names, made if there is none; None for no text. A pin on no net
    cannot name one for others of its own part, whose nets are being given with it."""
    text = text.strip()
    if not text:
        return None
    called = [n for n in design.nets if net_label(n).strip() == text]
    if len(called) > 1:
        raise ValueError(f"More than one net is called {text}: give one of its pins, as R5.1.")
    if called:
        return called[0]
    ref = text.rpartition(".")[0]
    if (
        ref
        and ref in own
        and not any((ref, text.rpartition(".")[2]) in n.pins for n in design.nets)
    ):
        raise ValueError(f"{text} is on no net: give both pins the name of one.")
    port = PORT.fullmatch(text)
    if any(c.ref == ref for c in design.components) or is_common_ref(ref) and not port:
        pin = _pin_called(design, text)
        net = nets_of(design).get(pin)
        if net is None:
            net = _new_net(design, None)
            _move(design, [pin], net)
        return net
    return _new_net(design, text)


def _new_net(design: Design, name: str | None) -> Net:
    # Past every number in use, as a net's colour comes from it
    taken = [int(n.id[1:]) for n in design.nets if n.id[1:].isdecimal()]
    net = Net(id=f"c{max(taken, default=0) + 1}", name=name)
    design.nets.append(net)
    return net


def _move(design: Design, pins: list[PinRef], to: Net | None, source: Net | None = None):
    """Pins from the nets they are on, or from one of them, to another, or to none."""
    for net in design.nets:
        if source and net is not source and net is not to:
            continue
        left = [pin for pin in net.pins if pin not in pins]
        if net is to:
            left = sorted(
                {*left, *pins}, key=lambda pin: (natural_key(pin[0]), natural_key(pin[1]))
            )
        if left != net.pins:
            net.pins = left
            net.evidence = [e for e in net.evidence if e.type != CORRECTED]
            net.evidence.append(Evidence(type=CORRECTED))


def _rename(new: Reading, moved: dict[PinRef, PinRef | None], names: dict[str, str]):
    """Take pins to their new keys, or away where that is None, wherever they are named."""

    def there(pins):
        found = [moved.get(tuple(pin), tuple(pin)) for pin in pins]
        return [pin for pin in found if pin]

    def renamed(text):  # what an issue says it is about, such as R3, R3.2 or "R3, R5"
        return text and ", ".join(names.get(word, word) for word in text.split(", "))

    design = new.design
    gone = {".".join(pin) for pin, to in moved.items() if to is None}
    for item in design.nets:
        item.pins = there(item.pins)
    kept = []
    for issue in design.issues:
        pins = there(issue.pins)
        if pins or not issue.pins and issue.detail not in gone:
            issue.pins, issue.detail = pins, renamed(issue.detail)
            kept.append(issue)
    design.issues = kept
    new.review = [
        {**e, "what": renamed(e["what"]), "pins": [list(pin) for pin in there(e["pins"])]}
        for e in new.review
        if there(e["pins"]) or not e["pins"] and e["what"] not in gone
    ]
    new.places = [(first, now and moved.get(now, now)) for first, now in new.places]


def _settled(new: Reading, before: Reading) -> Reading:
    """Without the nets the correction left empty and the issues it settled, and with nets
    named as they are now."""
    design = new.design
    had = {n.id for n in before.design.nets if n.pins}
    gone = {n.id for n in design.nets if not n.pins and (n.id in had or n.id[0] == "c")}
    design.nets = [n for n in design.nets if n.id not in gone]
    new.joined = {k: None if v in gone else v for k, v in new.joined.items()}
    new.joined |= {key: None for key in gone if key not in new.joined}
    for issue in design.issues:
        issue.net = None if issue.net in gone else issue.net

    on = {".".join(pin): net.id for pin, net in nets_of(design).items()}
    was_on = {".".join(pin) for pin in nets_of(before.design)}
    parts = {c.ref: c for c in design.components}
    added = parts.keys() - {c.ref for c in before.design.components}

    def is_open(kind, what):
        if kind == "unconnected_pin":
            return what not in on or what in was_on
        if kind == "connected_no_connect":
            return what in on or what not in was_on
        if kind == "designator_without_part":
            return what not in added
        if kind == "shorted_part":
            pins = [
                [f"{ref}.{p.num}" for p in parts[ref].pins]
                for ref in what.split(", ")
                if ref in parts
            ]
            return any(ends[0] in on and len({on.get(pin) for pin in ends}) == 1 for ends in pins)
        return True

    design.issues = [i for i in design.issues if is_open(i.kind, i.detail)]
    new.review = [e for e in new.review if is_open(e["kind"], e["what"])]
    nets, listed = {n.id: n for n in design.nets}, {}
    for entry in new.review:
        if "net" in entry:  # weakly joined: one entry for each net there still is
            net = nets.get(new.joined.get(entry["net"], entry["net"]))
            if not net:
                continue
            if kept := listed.get(net.id):  # of two nets now joined
                _merge_notes(new.notes, f"issue:{entry['id']}", f"issue:{kept['id']}")
                continue
            entry |= {"net": net.id, "what": net_label(net), "pins": [list(p) for p in net.pins]}
        listed[entry.get("net", entry["id"])] = entry
    new.review = list(listed.values())
    # A note goes with what it is on: a later net or issue could be given the same key
    there = {f"net:{key}" for key in nets} | {f"issue:{e['id']}" for e in new.review}
    there |= {f"part:{c.ref}" for c in design.components}
    new.notes = {key: text for key, text in new.notes.items() if key in there}
    return new
