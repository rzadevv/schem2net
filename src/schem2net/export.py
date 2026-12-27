"""Write a design as a KiCad netlist, or as lists of its parts and pins."""

import csv
import io
import re
from collections import defaultdict

from schem2net import __version__, sexpr
from schem2net.ir import Design, Net, natural_key, net_label, unnumbered

# A cell a spreadsheet would run as a formula. Not every one that starts with a sign: +12V.
FORMULA = re.compile(r"[=@\t\r]|[+-].*[|!(]", re.DOTALL)


def kicad_netlist(design: Design) -> str:
    """A netlist that KiCad's PCB editor can import (Tools > Update PCB from Netlist).

    Footprints are not known from a PDF, so each part has to be given one in KiCad.
    """
    components = ["components"]
    for comp in design.components:
        components.append(
            [
                "comp",
                ["ref", comp.ref],
                ["value", comp.value or "~"],
                ["libsource", ["lib", "schem2net"], ["part", comp.symbol or comp.ref]],
            ]
        )

    names = {(c.ref, p.num): p.name for c in design.components for p in c.pins if p.name}
    drawn, unique = _on_a_board(design)
    nets = ["nets"]
    for code, net in enumerate(drawn, 1):
        name = unique[net.id]
        nodes = [
            [
                "node",
                ["ref", r],
                ["pin", p],
                *([["pinfunction", names[r, p]]] if (r, p) in names else []),
            ]
            for r, p in net.pins
        ]
        nets.append(["net", ["code", str(code)], ["name", name], *nodes])

    design_node = [
        "design",
        ["source", design.source.file],
        ["tool", f"schem2net {__version__}"],
    ]
    return sexpr.dump(["export", ["version", "E"], design_node, components, nets]) + "\n"


def _on_a_board(design: Design) -> tuple[list[Net], dict[str, str]]:
    """The nets with the pins that have a pad to go to, not those whose number the drawing
    does not show, and their names. KiCad's board editor knows nets by name: two nets of one
    name would be joined."""
    drawn = [
        net.model_copy(update={"pins": pins})
        for net in design.nets
        if (pins := [p for p in net.pins if not unnumbered(p[1])])
    ]
    return drawn, unique_names(
        drawn, lambda net: net.name or f"Net-({net.pins[0][0]}-Pad{net.pins[0][1]})"
    )


def parts_csv(design: Design) -> str:
    """A bill of materials: a row for each value of each kind of part. A PDF shows no
    footprints, so parts of one value may still differ."""
    groups = defaultdict(list)
    for part in design.components:
        kind = re.match(r"[^\d]*", part.ref)[0]
        groups[kind, part.value or "", part.symbol or ""].append(part.ref)
    rows = [
        (len(refs), " ".join(sorted(refs, key=natural_key)), value, symbol)
        for (_, value, symbol), refs in groups.items()
    ]
    rows.sort(key=lambda row: natural_key(row[1]))
    return _csv(("Quantity", "References", "Value", "Symbol"), rows)


def pins_csv(design: Design) -> str:
    """Every pin with its net and how sure that is: whether its number was guessed, and the
    weight of evidence for the net."""
    nets = {tuple(pin): net for net in design.nets for pin in net.pins}
    names = _on_a_board(design)[1]  # as the netlist names them
    guessed = {
        tuple(pin) for i in design.issues if i.kind == "pin_number_guessed" for pin in i.pins
    }
    rows = []
    for part in sorted(design.components, key=lambda c: natural_key(c.ref)):
        for pin in sorted(part.pins, key=lambda p: natural_key(p.num)):
            net = nets.get((part.ref, pin.num))
            number = "" if unnumbered(pin.num) else pin.num
            sure = "not shown" if not number else pin.how or ""
            sure = "guessed" if (part.ref, pin.num) in guessed else sure
            on = (names.get(net.id, net_label(net)), f"{net.confidence:.2f}") if net else ("", "")
            rows.append((part.ref, number, pin.name or "", *on, sure))
    header = ("Reference", "Pin", "Pin name", "Net", "Net confidence", "Pin number from")
    return _csv(header, rows)


def _csv(header, rows) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        cells = map(str, row)
        writer.writerow([f"'{cell}" if FORMULA.match(cell) else cell for cell in cells])
    return out.getvalue()


def unique_names(nets: list[Net], name_of) -> dict[str, str]:
    """A name for every net, by id, none given twice: a name already taken gets _2, _3."""
    names, taken, suffixes = {}, set(), {}
    for net in nets:
        base = name_of(net)
        name, k = base, suffixes.get(base, 2)
        while name in taken:
            name, k = f"{base}_{k}", k + 1
        taken.add(name)
        suffixes[base] = k
        names[net.id] = name
    return names
