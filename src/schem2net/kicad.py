"""Read KiCad netlists (``kicad-cli sch export netlist``) and boards into the IR."""

import re
from pathlib import Path

from schem2net import sexpr
from schem2net.ir import Component, Design, Net, Pin, Source


def read_netlist(path: str | Path) -> Design:
    path = Path(path)
    root = sexpr.parse(path.read_text(encoding="utf-8"))
    if root[0] != "export":
        raise ValueError(f"{path} is not a KiCad netlist")

    components = []
    for comp in sexpr.children(sexpr.child(root, "components") or [], "comp"):
        source = sexpr.child(comp, "libsource")
        symbol = None
        if source:
            symbol = f"{sexpr.value(source, 'lib', '')}:{sexpr.value(source, 'part', '')}"
        units = sexpr.child(comp, "units")
        pins = [
            Pin(num=sexpr.value(pin, "num"))
            for unit in sexpr.children(units or [], "unit")
            for pin in sexpr.children(sexpr.child(unit, "pins") or [], "pin")
        ]
        components.append(
            Component(
                ref=sexpr.value(comp, "ref"),
                value=sexpr.value(comp, "value"),
                symbol=symbol,
                pins=pins,
            )
        )

    nets = []
    named: dict[str, dict[str, str | None]] = {}  # component -> pin -> optional name
    for net in sexpr.children(sexpr.child(root, "nets") or [], "net"):
        nodes = sexpr.children(net, "node")
        pins = [(sexpr.value(n, "ref"), sexpr.value(n, "pin")) for n in nodes]
        for n, (ref, num) in zip(nodes, pins, strict=True):
            names = named.setdefault(ref, {})
            names.setdefault(num, None)
            if name := sexpr.value(n, "pinfunction"):
                names[num] = name
        nets.append(
            Net(id=f"n{sexpr.value(net, 'code')}", name=sexpr.value(net, "name"), pins=pins)
        )

    for comp in components:
        names = named.get(comp.ref, {})
        known = {p.num for p in comp.pins}
        comp.pins += [Pin(num=num) for num in names if num not in known]
        for pin in comp.pins:
            pin.name = names.get(pin.num, pin.name)
    return Design(
        source=Source(file=path.name, generator="kicad"), components=components, nets=nets
    )


def read_board(path: str | Path) -> Design:
    """The footprints of a ``.kicad_pcb`` with their pads, and the nets those are on. KiCad 5
    and later; copper is not looked at, so a net need not be routed."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if not re.match(r"\s*\(kicad_pcb\s", text):
        raise ValueError(f"{path} is not a KiCad board")
    components, pads = [], {}  # pads by the name of their net
    for footprint in _footprints(text):
        texts = _texts(footprint)
        ref = texts.get("reference")
        on_board_only = "board_only" in (sexpr.child(footprint, "attr") or [])
        if not ref or "*" in ref or on_board_only:  # a logo, a fiducial
            continue
        pins = {}
        for pad in sexpr.children(footprint, "pad"):
            number, net = pad[1], sexpr.child(pad, "net")
            if not number:  # a hole
                continue
            pins[number] = Pin(num=number, name=sexpr.value(pad, "pinfunction"))
            if net and net[-1]:  # (net 3 "GND"), or since KiCad 10 (net "GND")
                pads.setdefault(net[-1], {})[ref, number] = None
        components.append(Component(ref=ref, value=texts.get("value"), pins=list(pins.values())))
    return Design(
        source=Source(file=path.name, generator="kicad"),
        components=components,
        nets=[Net(id=f"n{k}", name=n, pins=list(on)) for k, (n, on) in enumerate(pads.items(), 1)],
    )


def _texts(footprint: sexpr.Node) -> dict[str, str]:
    """Its reference and value: (fp_text value "10k"), or since KiCad 8 (property "Value" "10k")."""
    kinds = [["fp_text", "reference"], ["fp_text", "value"]]
    kinds += [["property", "Reference"], ["property", "Value"]]
    return {i[1].lower(): i[2] for i in footprint[1:] if i[:2] in kinds}


def _footprints(text: str) -> list[sexpr.Node]:
    """What `read_board` needs of each footprint. A board can take 80 MB, nearly all of it
    copper and shapes, so its text is cut up by the way KiCad indents it and little parsed.
    Where that does not give every footprint and pad there is, and the texts every footprint
    has, all of it is parsed: KiCad has written files whose indents slip. So it is where the
    file seems cut short."""
    try:
        found = [
            ["footprint", *(sexpr.parse(i) for i in _items(item, 2) if i.startswith(_KEPT))]
            for item in _items(text, 1)
            if item.startswith(("(footprint ", "(module "))
        ]
    except ValueError:
        found = []
    pads = sum(len(sexpr.children(footprint, "pad")) for footprint in found)
    there = text.count("(footprint ") + text.count("(module "), text.count("(pad ")
    named = all(len(_texts(footprint)) == 2 for footprint in found)
    if named and (len(found), pads) == there and text.rstrip().endswith("\n)"):
        return found
    root = sexpr.parse(text)
    nodes = sexpr.children(root, "footprint") + sexpr.children(root, "module")
    return [[n[0], *(i for i in n[1:] if isinstance(i, list) and i)] for n in nodes]


_KEPT = ("(property ", "(fp_text ", "(attr ", "(pad ")


def _items(node: str, depth: int) -> list[str]:
    """The nodes in a node, as text, where they are indented this deep: by tabs, or by two
    spaces each before KiCad 9."""
    inside = node.rstrip()[:-1]
    return re.split(rf"\n(?:\t{{{depth}}}|(?:  ){{{depth}}})(?=\()", inside)[1:]
