"""What a design and another reading of it, such as the netlist of its board, disagree on."""

from collections import Counter, defaultdict
from pathlib import Path

from schem2net import kicad
from schem2net.ir import Design, InputError, PinRef, natural_key, net_label

DIFFERENCE_TEXT = {
    "other_net": "pin on another net",
    "other_number": "pin with another number",
    "only_here": "connected here only",
    "only_there": "connected there only",
    "part_missing": "component not here",
    "part_extra": "component not there",
    "value": "other value",
}


def read(file: Path) -> Design:
    """A KiCad netlist or board, or JSON that schem2net wrote."""
    readers = {".json": Design.load, ".kicad_pcb": kicad.read_board}
    try:
        return readers.get(file.suffix.lower(), kicad.read_netlist)(file)
    except (ValueError, IndexError, TypeError, AttributeError) as e:
        raise InputError(f"{file.name} is no KiCad netlist or board, nor schem2net JSON") from e


def differences(design: Design, other: Design) -> list[dict]:
    """Each as {kind, what, pin, part}, the part being its designator. Components are the
    same where their designators are, and pins where their numbers are too. Nets are told by
    the pins they share, not by name: each pairs with the one it shares most pins with, and
    a pin off that pair is one difference. A pin of a number the other does not know is the
    same as the only such pin of its component on the paired net. A net of one pin connects
    nothing."""
    here, there = ({c.ref: c for c in d.components} for d in (design, other))
    found = [_entry("part_missing", ref, there[ref].value) for ref in there.keys() - here.keys()]
    found += [_entry("part_extra", ref, here[ref].value) for ref in here.keys() - there.keys()]
    both = here.keys() & there.keys()
    for ref in both:
        mine, theirs = here[ref].value, there[ref].value
        plain = {"".join((value or "~").casefold().split()) for value in (mine, theirs)}
        if len(plain) > 1 and "~" not in plain:  # a sheet need not print every value
            found.append(_entry("value", ref, f"{mine} here, {theirs} there"))

    nets_here, nets_there = _nets(design, both), _nets(other, both)
    shared = Counter(
        (nets_here[pin], nets_there[pin]) for pin in nets_here.keys() & nets_there.keys()
    )
    names = [{net.id: net_label(net) for net in d.nets} for d in (design, other)]
    pair: dict[str, str] = {}
    for (mine, theirs), _ in sorted(
        shared.items(), key=lambda s: (-s[1], names[0][s[0][0]] != names[1][s[0][1]], s[0])
    ):
        if mine not in pair and theirs not in pair.values():
            pair[mine] = theirs
    alone = [defaultdict(list), defaultdict(list)]  # by component and net there
    for pin in nets_here.keys() - nets_there.keys():
        alone[0][pin[0], pair.get(nets_here[pin])].append(pin)
    for pin in nets_there.keys() - nets_here.keys():
        alone[1][pin[0], nets_there[pin]].append(pin)
    for place, pins in alone[0].items():
        if len(pins) == len(alone[1][place]) == 1:
            [mine], [theirs] = pins, alone[1][place]
            found.append(_entry("other_number", mine[0], f"{theirs[1]} there", mine))
            del nets_here[mine], nets_there[theirs]
    for pin in nets_here.keys() | nets_there.keys():
        mine, theirs = nets_here.get(pin), nets_there.get(pin)
        on = f"on {names[0].get(mine)} here", f"on {names[1].get(theirs)} there"
        if mine is None:
            found.append(_entry("only_there", pin[0], on[1], pin))
        elif theirs is None:
            found.append(_entry("only_here", pin[0], on[0], pin))
        elif pair.get(mine) != theirs:
            found.append(_entry("other_net", pin[0], ", ".join(on), pin))
    order = list(DIFFERENCE_TEXT)
    return sorted(found, key=lambda d: (order.index(d["kind"]), natural_key(d["what"])))


def _entry(kind: str, ref: str, note: str | None, pin: PinRef | None = None) -> dict:
    name = ".".join(pin) if pin else ref
    return {"kind": kind, "what": f"{name}: {note}" if note else name, "part": ref, "pin": pin}


def _nets(design: Design, refs) -> dict[PinRef, str]:
    """The net of every pin joined to another, of these components."""
    found = {}
    for net in design.nets:
        # KiCad gives a pin left open a net of its own, with every pad of it; but it names a net
        # so too where a pin that was to be left open is wired to another part
        left_open = (net.name or "").startswith("unconnected-(")
        if len({ref for ref, _ in net.pins} if left_open else set(map(tuple, net.pins))) > 1:
            found |= {tuple(pin): net.id for pin in net.pins if pin[0] in refs}
    return found
