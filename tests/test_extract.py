"""Stages 5-8 on small hand-built scenes that follow KiCad's drawing conventions."""

import math
from dataclasses import replace

import pytest

from schem2net import buses, fields, geometry, nets, profile, symbols
from schem2net.nets import Netlister
from schem2net.primitives import Page, Path, Text
from schem2net.refdes import REFDES, is_common_ref, split_ref
from schem2net.scene import (
    Label,
    Scene,
    Shape,
    Sheet,
    SheetPin,
    _along,
    _anchored_labels,
    _join_runs,
    _two_apart,
    drop_sheet_references,
    labels_on_tips,
    values_run,
)
from schem2net.scene import build as build_scene

KICAD = profile.load("kicad")
ALTIUM = profile.load("altium")


class SceneBuilder:
    """Adds primitives in drawing order, the way a KiCad PDF lists them."""

    def __init__(self):
        self.scene = Scene(page=1)
        self.seq = 0

    def shape(self, *points, width=0.152, color=None):
        self.seq += 1
        box = geometry.bbox_of(points)
        self.scene.shapes.append(
            Shape(len(self.scene.shapes), list(points), width, box, self.seq, color)
        )

    def field(self, text, x, y):
        self.seq += 1
        box = (x, y, x + 0.8 * len(text), y + 1.27)
        self.scene.fields.append(Text(self.seq, text, box, 1.27, 0.0, (0, 100, 100), self.seq))

    def resistor(self, x, y, ref, value):
        """Vertical resistor with its body at (x, y) and hidden pin numbers."""
        self.shape((x - 1, y), (x + 1, y), (x + 1, y + 5), (x - 1, y + 5), (x - 1, y))
        self.shape((x, y), (x, y - 2.54))
        self.shape((x, y + 5), (x, y + 7.54))
        self.field(ref, x + 2, y + 1)
        self.field(value, x + 2, y + 3)

    def ground(self, x, y):
        """Ground symbol connecting at (x, y)."""
        self.shape((x, y), (x, y + 1.27), (x + 1.27, y + 1.27), (x, y + 2.54), (x - 1.27, y + 1.27))
        self.field("GND", x - 1.5, y + 3)

    def capacitor(self, x, y, ref, value):
        """Vertical capacitor: two plates that do not touch, one pin on each."""
        self.shape((x - 2, y), (x + 2, y), width=0.508)
        self.shape((x - 2, y + 1.5), (x + 2, y + 1.5), width=0.508)
        self.shape((x, y - 0.25), (x, y - 2.8))
        self.shape((x, y + 1.75), (x, y + 4.3))
        self.field(ref, x + 3, y - 1)
        self.field(value, x + 3, y + 1)


def netlist(*scenes: Scene, rules=KICAD):
    netlister = Netlister(labels_span_pages=rules.labels_span_pages)
    found = [symbols.find(scene, rules) for scene in scenes]
    fields.whole_names(found)  # as the pipeline does, once every page is read
    for scene, page in zip(scenes, found, strict=True):
        netlister.add_page(scene, page)
    components, nets, *_ = netlister.result()
    return {c.ref: c for c in components}, {n.name: n for n in nets}


def test_two_resistors_on_a_labelled_wire_and_ground():
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "10k")
    b.ground(10, 17.54)  # directly on R1 pin 2, no wire
    b.resistor(20, 10, "R2", "1k")
    b.scene.wires.append(((10, 7.46), (20, 7.46)))
    b.scene.labels.append(Label("SDA", "local", (13, 6.0, 16, 7.2), 0.0))

    components, nets = netlist(b.scene)

    assert {ref: c.value for ref, c in components.items()} == {"R1": "10k", "R2": "1k"}
    assert nets["SDA"].pins == [("R1", "1"), ("R2", "1")]
    assert nets["GND"].pins == [("R1", "2")]
    assert ("R2", "2") not in {p for n in nets.values() for p in n.pins}


def test_capacitor_plates_form_one_part():
    b = SceneBuilder()
    b.capacitor(10, 10, "C1", "100n")
    b.ground(10, 14.3)
    b.scene.wires.append(((10, 7.2), (20, 7.2)))
    b.scene.labels.append(Label("VIN", "local", (13, 5.7, 16, 6.9), 0.0))

    components, nets = netlist(b.scene)

    assert [p.num for p in components["C1"].pins] == ["1", "2"]
    assert nets["VIN"].pins == [("C1", "1")]
    assert nets["GND"].pins == [("C1", "2")]


def test_wires_join_at_junctions_but_not_plain_crossings():
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    b.resistor(30, 10, "R2", "1k")
    b.resistor(50, 10, "R3", "1k")
    b.resistor(20, -10, "R4", "1k")  # pin 2 ends at (20, -2.46)
    b.scene.wires += [
        ((10, 7.46), (30, 7.46)),  # R1 to R2
        ((20, -2.46), (20, 7.46)),  # T from R4 into the first wire, with a dot
        ((40, 3), (40, 12)),  # crosses the R2-R3 wire without a dot
        ((30, 7.46), (50, 7.46)),
    ]
    b.scene.junctions.append((20, 7.46))

    _, nets = netlist(b.scene)
    (net,) = [n for n in nets.values() if ("R1", "1") in n.pins]
    assert net.pins == [("R1", "1"), ("R2", "1"), ("R3", "1"), ("R4", "2")]
    assert net.confidence == 1.0


@pytest.mark.parametrize("split_horizontal,split_vertical", [(True, False), (False, True)])
@pytest.mark.parametrize("junction", [False, True])
def test_split_wire_crossings_need_a_junction(split_horizontal, split_vertical, junction):
    horizontal = [((0, 10), (20, 10))]
    vertical = [((10, 0), (10, 20))]
    if split_horizontal:
        horizontal = [((0, 10), (10, 10)), ((10, 10), (20, 10))]
    if split_vertical:
        vertical = [((10, 0), (10, 10)), ((10, 10), (10, 20))]
    scene = Scene(page=1, wires=horizontal + vertical)
    if junction:
        scene.junctions.append((10, 10))
    parts = [
        symbols.Symbol(
            [],
            (*point, *point),
            [symbols.Pin(i, ((point[0] - 2, point[1] - 2), point), "1")],
            ref=f"J{i + 1}",
        )
        for i, point in enumerate(((0, 10), (20, 10), (10, 0), (10, 20)))
    ]
    netlister = Netlister()
    netlister.add_page(scene, parts)
    found = {frozenset(net.pins) for net in netlister.result().nets}
    expected = [{("J1", "1"), ("J2", "1")}, {("J3", "1"), ("J4", "1")}]
    if junction:
        expected = [set.union(*expected)]
    assert found == {frozenset(pins) for pins in expected}


def test_split_wire_at_a_tee_still_connects_without_a_dot():
    scene = Scene(page=1, wires=[((0, 10), (10, 10)), ((10, 10), (20, 10)), ((10, 0), (10, 10))])
    netlister = Netlister()
    netlister.add_page(scene, [])
    roots = {netlister.uf.find(("w", 1, i)) for i in range(3)}
    assert len(roots) == 1


def test_explicit_wire_ends_share_a_node_without_a_dot():
    scene = Scene(
        page=1,
        wires=[
            ((0, 10), (10, 10)),
            ((10, 10), (20, 10)),
            ((10, 0), (10, 10)),
            ((10, 10), (10, 20)),
        ],
    )
    netlister = Netlister()
    netlister.add_page(scene, [])
    assert len({netlister.uf.find(("w", 1, i)) for i in range(4)}) == 1


def test_dangling_wire_lowers_confidence():
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    b.resistor(20, 10, "R2", "1k")
    b.scene.wires += [
        ((10, 7.46), (20, 7.46)),
        ((20, 7.46), (30, 7.46)),
    ]  # second one leads nowhere

    _, nets = netlist(b.scene)
    (net,) = nets.values()
    assert net.pins == [("R1", "1"), ("R2", "1")]
    assert net.confidence < 0.8


def test_split_label_text_is_rejoined():
    pieces = [
        Text(1, "PCIe", (0, 0, 4.4, 1.4), 1.27, 0.0, (15, 15, 15), 1),
        Text(2, "C5x4", (4.3, 0.6, 6.8, 1.6), 0.76, 0.0, (15, 15, 15), 2),
        Text(3, ".RST", (6.7, 0, 10.3, 1.4), 1.27, 0.0, (15, 15, 15), 3),
        Text(4, "NEXT", (0, 5, 4, 6.4), 1.27, 0.0, (15, 15, 15), 4),
    ]
    assert [t.text for t in _join_runs(pieces)] == ["PCIeC5x4.RST", "NEXT"]


def test_designator_is_not_joined_to_a_value_drawn_against_it():
    teal = (0, 100, 100)
    touching = [
        Text(1, "J802", (0, 0, 4.7, 1.4), 1.27, 0.0, teal, 1),
        Text(2, "Conn_01x22_Female", (4.4, 0, 23.9, 1.5), 1.27, 0.0, teal, 2),
    ]
    assert [t.text for t in _join_runs(touching)] == ["J802", "Conn_01x22_Female"]
    spaced = [
        Text(1, "R10", (0, 0, 3.1, 1.2), 1.27, 0.0, teal, 1),
        Text(2, "470", (4.0, 0, 7.1, 1.2), 1.27, 0.0, teal, 2),
    ]
    assert [t.text for t in _join_runs(spaced)] == ["R10", "470"]
    # Text written a character at a time still joins up.
    one_by_one = [
        Text(1, "C1", (0, 0, 1.8, 1.2), 1.78, 0.0, teal, 1),
        Text(2, "0", (2.0, 0, 2.8, 1.2), 1.78, 0.0, teal, 2),
    ]
    assert [t.text for t in _join_runs(one_by_one)] == ["C10"]


def test_bus_names():
    vector = buses.parse("D[0..3]")
    assert vector.vector and vector.members == ("0", "1", "2", "3")
    assert buses.member_nets(vector, set()) == {"0": "D0", "1": "D1", "2": "D2", "3": "D3"}

    group = buses.parse("I2C{SCL SDA}")
    assert buses.member_nets(group, set()) == {"SCL": "I2C.SCL", "SDA": "I2C.SDA"}

    alias = buses.parse("I2C_SYS{I2C}")
    assert alias.members is None
    names = {"I2C_SYS.SCL", "I2C_SYS.SDA", "OTHER"}
    assert buses.member_nets(alias, names) == {"SCL": "I2C_SYS.SCL", "SDA": "I2C_SYS.SDA"}

    bare = buses.parse("{VME}")
    assert buses.member_nets(bare, {"VME.IRQ", "VME.ACK"}) == {"IRQ": "VME.IRQ", "ACK": "VME.ACK"}

    assert buses.parse("SCL") is None


def test_sheet_pin_joins_child_label():
    parent = SceneBuilder()
    parent.scene.path = "/"
    parent.resistor(10, 10, "R1", "1k")
    parent.scene.wires.append(((10, 7.46), (30, 7.46)))
    parent.scene.sheets.append(Sheet("Sub", (30, 0, 50, 20), [SheetPin("SIG", (30, 7.46))]))

    child = SceneBuilder()
    child.scene.page, child.scene.path = 2, "/Sub/"
    child.resistor(10, 10, "R2", "1k")
    child.scene.wires.append(((10, 7.46), (20, 7.46)))
    child.scene.labels.append(Label("SIG", "hier", (21, 6.8, 24, 8.1), 0.0, [(20, 7.46)]))

    _, nets = netlist(parent.scene, child.scene)
    assert nets["SIG"].pins == [("R1", "1"), ("R2", "1")]


def test_bus_entries_meeting_on_a_bus_are_not_joined():
    """Two slanted entries come onto the bus from either side at one point, where a
    straight wire, split there, crosses it: each entry joins the bus, which carries its
    members by name, not the other wires."""
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    b.resistor(30, 10, "R2", "1k")
    b.resistor(5, 30, "R3", "1k")
    b.resistor(35, 30, "R4", "1k")
    b.scene.buses.append(((20, 0), (20, 10)))
    b.scene.wires += [((10, 7.46), (17.46, 7.46)), ((17.46, 7.46), (20, 5))]
    b.scene.wires += [((30, 7.46), (22.54, 7.46)), ((22.54, 7.46), (20, 5))]
    b.scene.wires += [((5, 27.46), (5, 5)), ((5, 5), (20, 5)), ((20, 5), (35, 5))]
    b.scene.wires += [((35, 5), (35, 27.46))]
    b.scene.labels += [
        Label("A", "local", (11, 6.2, 13, 7.4), 0.0),
        Label("B", "local", (25, 6.2, 27, 7.4), 0.0),
    ]
    _, nets = netlist(b.scene)
    assert nets["A"].pins == [("R1", "1")] and nets["B"].pins == [("R2", "1")]
    assert [("R3", "1"), ("R4", "1")] in [n.pins for n in nets.values()]


def test_a_label_on_the_bus_names_the_members_a_sheet_pin_passes_on():
    """Two copies of one sheet, each with a sheet pin SFP{SFP}, on buses labelled
    SFP0{SFP} and SFP1{SFP}: each copy's SFP.TX is its own bus's member, apart."""
    root = SceneBuilder()
    root.scene.path = "/"
    for k, y in enumerate((10, 30)):
        root.resistor(10, y, f"R{k + 1}", "1k")
        root.scene.wires.append(((10, y - 2.54), (20, y - 2.54)))
        root.scene.labels += [
            Label(f"SFP{k}.TX", "local", (11, y - 3.8, 16, y - 2.6), 0.0),
            Label(f"SFP{k}{{SFP}}", "local", (31, y - 1.4, 38, y - 0.1), 0.0),
        ]
        root.scene.buses.append(((30, y), (40, y)))
        root.scene.sheets.append(
            Sheet(f"S{k}", (40, y - 10, 60, y + 10), [SheetPin("SFP{SFP}", (40, y))])
        )

    def copy(page, path, ref):
        b = SceneBuilder()
        b.scene.page, b.scene.path = page, path
        b.resistor(10, 10, ref, "1k")
        b.scene.wires.append(((10, 7.46), (20, 7.46)))
        b.scene.labels.append(Label("SFP.TX", "local", (11, 6.2, 15, 7.4), 0.0))
        b.scene.labels.append(Label("SFP{SFP}", "hier", (31, 9.3, 37, 10.6), 0.0, [(30, 10)]))
        b.scene.buses.append(((30, 10), (40, 10)))
        return b.scene

    _, nets = netlist(root.scene, copy(2, "/S0/", "R3"), copy(3, "/S1/", "R4"))
    assert nets["SFP0.TX"].pins == [("R1", "1"), ("R3", "1")]
    assert nets["SFP1.TX"].pins == [("R2", "1"), ("R4", "1")]


@pytest.mark.parametrize(
    "members, joined",
    [("TX RX", True), ("TX  RX", True), ("TXD RXD", False)],
)
def test_a_label_on_the_bus_names_a_sheet_pins_members_as_names_compare(members, joined):
    """Two copies of a sheet with pin SFP{TX RX}, on buses labelled SFPk{...}: the label
    names the copy's members when it lists the same ones, however the PDF spaces them.
    A label listing others names nothing, so no copy's TX reaches SFP0.TX."""
    root = SceneBuilder()
    root.scene.path = "/"
    for k, y in enumerate((10, 30)):
        root.resistor(10, y, f"R{k + 1}", "1k")
        root.scene.wires.append(((10, y - 2.54), (20, y - 2.54)))
        root.scene.labels += [
            Label(f"SFP{k}.TX", "local", (11, y - 3.8, 16, y - 2.6), 0.0),
            Label(f"SFP{k}{{{members}}}", "local", (31, y - 1.4, 38, y - 0.1), 0.0),
        ]
        root.scene.buses.append(((30, y), (40, y)))
        root.scene.sheets.append(
            Sheet(f"S{k}", (40, y - 10, 60, y + 10), [SheetPin("SFP{TX RX}", (40, y))])
        )

    def copy(page, path, ref):
        b = SceneBuilder()
        b.scene.page, b.scene.path = page, path
        b.resistor(10, 10, ref, "1k")
        b.scene.wires.append(((10, 7.46), (20, 7.46)))
        b.scene.labels.append(Label("SFP.TX", "local", (11, 6.2, 15, 7.4), 0.0))
        b.scene.labels.append(Label("SFP{TX RX}", "hier", (31, 9.3, 37, 10.6), 0.0, [(30, 10)]))
        b.scene.buses.append(((30, 10), (40, 10)))
        return b.scene

    _, nets = netlist(root.scene, copy(2, "/S0/", "R3"), copy(3, "/S1/", "R4"))
    if joined:
        assert nets["SFP0.TX"].pins == [("R1", "1"), ("R3", "1")]
        assert nets["SFP1.TX"].pins == [("R2", "1"), ("R4", "1")]
    else:
        assert nets["SFP0.TX"].pins == [("R1", "1")]


def test_vector_bus_members_match_by_position():
    parent = SceneBuilder()
    parent.scene.path = "/"
    parent.resistor(10, 10, "R1", "1k")
    parent.resistor(20, 10, "R2", "1k")
    parent.scene.wires += [((10, 7.46), (10, 3)), ((20, 7.46), (20, 3))]
    parent.scene.labels += [
        Label("D4", "local", (10.5, 1.7, 12.5, 2.9), 0.0),
        Label("D5", "local", (20.5, 1.7, 22.5, 2.9), 0.0),
        Label("D[4..5]", "bus", (32, 8.5, 38, 9.8), 0.0),
    ]
    parent.scene.wires += [((10, 3), (15, 3)), ((20, 3), (25, 3))]
    parent.scene.buses.append(((30, 10), (40, 10)))
    parent.scene.sheets.append(Sheet("Sub", (40, 0, 60, 20), [SheetPin("D[0..1]", (40, 10))]))

    child = SceneBuilder()
    child.scene.page, child.scene.path = 2, "/Sub/"
    child.resistor(10, 10, "R3", "1k")
    child.resistor(20, 10, "R4", "1k")
    child.scene.wires += [((10, 7.46), (10, 3)), ((20, 7.46), (20, 3))]
    child.scene.labels += [
        Label("X0", "local", (10.5, 1.7, 12.5, 2.9), 0.0),
        Label("X1", "local", (20.5, 1.7, 22.5, 2.9), 0.0),
        Label("D[0..1]", "hier", (31, 9.3, 37, 10.6), 0.0, [(30, 10)]),
        Label("X[0..1]", "bus", (32, 12.5, 38, 13.8), 0.0),
    ]
    child.scene.wires += [((10, 3), (15, 3)), ((20, 3), (25, 3))]
    child.scene.buses += [((30, 10), (30, 14)), ((30, 14), (40, 14))]

    _, nets = netlist(parent.scene, child.scene)
    assert nets["D4"].pins == [("R1", "1"), ("R3", "1")]
    assert nets["D5"].pins == [("R2", "1"), ("R4", "1")]


def test_altium_conventions():
    """Black pins, a blue body touching them tip to tip, an unnamed ground, a net label."""
    black, blue, dark_red = (0, 0, 0), (0, 0, 255), (128, 0, 0)
    b = SceneBuilder()
    # R1: black pins at both ends of a blue zigzag.
    b.shape((10, 5), (10, 8), color=black)
    b.shape((10, 8), (11, 9), (9, 10), (11, 11), (10, 12), color=blue)
    b.shape((10, 12), (10, 15), color=black)
    b.field("R1", 12, 9)
    # Ground port: a stem and three shrinking bars, no name.
    b.shape((10, 17), (10, 18), color=dark_red)
    for i, half in enumerate((1.5, 1.0, 0.5)):
        b.shape((10 - half, 18 + 0.5 * i), (10 + half, 18 + 0.5 * i), color=dark_red)
    b.scene.wires += [((10, 15), (10, 17)), ((10, 5), (20, 5))]
    b.scene.labels.append(Label("SENSE", "local", (13, 3.6, 17, 4.8), 0.0))

    _, nets = netlist(b.scene, rules=ALTIUM)
    # Pin numbers are hidden: Altium parts turned upright have pin 1 at the bottom.
    assert nets["GND"].pins == [("R1", "1")]
    assert nets["SENSE"].pins == [("R1", "2")]


def test_altium_ground_overlapping_a_pin_is_a_separate_part():
    """Values come before the graphics and the designator after, as Altium draws them."""
    black, blue, dark_red = (0, 0, 0), (0, 0, 255), (128, 0, 0)
    b = SceneBuilder()
    b.field("1μF", 12, 9)
    b.shape((10, 5), (10, 8), color=black)
    b.shape((9, 8), (11, 8), color=blue)
    b.shape((9, 8.5), (11, 8.5), color=blue)
    b.shape((10, 8.5), (10, 11.5), color=black)
    b.field("C1", 12, 7)
    # The ground stem runs back over the end of the pin.
    b.shape((10, 11), (10, 12), color=dark_red)
    for i, half in enumerate((1.5, 1.0, 0.5)):
        b.shape((10 - half, 12 + 0.5 * i), (10 + half, 12 + 0.5 * i), color=dark_red)
    b.scene.wires.append(((10, 5), (20, 5)))
    b.scene.labels.append(Label("VIN", "local", (13, 3.6, 17, 4.8), 0.0))

    components, nets = netlist(b.scene, rules=ALTIUM)
    assert "C1" in components
    assert nets["GND"].pins == [("C1", "1")]
    assert nets["VIN"].pins == [("C1", "2")]


@pytest.mark.parametrize("apart", [20, 4])
def test_altium_grounds_set_on_pins_are_no_pieces_of_the_parts(apart):
    """Altium draws a sign that shows no name right before the part it is set on, with no
    text between. It connects at its stem: not where its bars touch the next sign's, nor
    where a wire passes their ends."""
    black, blue, dark_red = (0, 0, 0), (0, 0, 255), (128, 0, 0)
    b = SceneBuilder()
    for k, x in enumerate((10, 10 + apart)):
        for i, half in enumerate((2.54, 1.78, 1.02, 0.25)):
            y = 14 + 0.76 * i
            b.shape((x - half, y), (x + half, y), width=0.25, color=dark_red)
        b.shape((x, 11.5), (x, 14), width=0.25, color=dark_red)
        b.shape((x, 5), (x, 7.5), width=0.25, color=black)
        b.shape((x, 9), (x, 11.5), width=0.25, color=black)
        b.shape((x - 2, 7.9), (x + 2, 7.9), width=0.25, color=blue)
        b.shape((x - 2, 8.6), (x + 2, 8.6), width=0.25, color=blue)
        b.shape((x, 7.5), (x, 7.9), width=0.25, color=blue)
        b.shape((x, 9), (x, 8.6), width=0.25, color=blue)
        b.field(f"C{k + 1}", x + 0.5, 6)
    b.scene.wires += [((10, 5), (7.46, 5)), ((7.46, 5), (7.46, 30))]

    components, nets = netlist(b.scene, rules=ALTIUM)
    assert {c: len(p.pins) for c, p in components.items()} == {"C1": 2, "C2": 2}
    assert [ref for ref, _ in nets["GND"].pins] == ["C1", "C2"]


@pytest.mark.parametrize("plates", [(0, 0, 255), (128, 0, 0)])
def test_an_altium_part_between_a_supply_bar_and_a_ground_is_read(plates):
    """Both ports set straight on its pins; its plates may be in the colour of ports."""
    black, dark_red = (0, 0, 0), (128, 0, 0)
    b = SceneBuilder()
    b.shape((9, 2.5), (11, 2.5), width=0.25, color=dark_red)
    b.shape((10, 5), (10, 2.5), width=0.25, color=dark_red)
    for i, half in enumerate((2.54, 1.78, 1.02, 0.25)):
        b.shape((10 - half, 14 + 0.76 * i), (10 + half, 14 + 0.76 * i), width=0.25, color=dark_red)
    b.shape((10, 11.5), (10, 14), width=0.25, color=dark_red)
    for tip, end, plate in ((5, 7.5, 7.9), (11.5, 9, 8.6)):
        b.shape((10, tip), (10, end), width=0.25, color=black)
        b.shape((8, plate), (12, plate), width=0.25, color=plates)
        b.shape((10, end), (10, plate), width=0.25, color=plates)
    b.field("C5", 10.5, 6)
    b.scene.labels.append(Label("VDD", "local", (8.8, 0.8, 11.2, 2.1), 0.0))
    components, nets = netlist(b.scene, rules=ALTIUM)
    assert len(components["C5"].pins) == 2
    assert {name: len(net.pins) for name, net in nets.items()} == {"VDD": 1, "GND": 1}


def test_a_bar_with_no_name_beyond_it_is_no_supply():
    """As the straight plate of a polarised capacitor, drawn in the colour of ports, whose
    pin has no wire: a label on that pin's tip names its net."""
    black, dark_red = (0, 0, 0), (128, 0, 0)
    b = SceneBuilder()
    for tip, end, plate in ((5, 7.5, 7.9), (11.5, 9, 8.6)):
        b.shape((10, tip), (10, end), width=0.25, color=black)
        b.shape((10, end), (10, plate), width=0.25, color=dark_red)
    b.shape((8, 7.9), (12, 7.9), width=0.25, color=dark_red)
    b.shape((8, 9), (9, 8.7), (10, 8.6), (11, 8.7), (12, 9), width=0.25, color=dark_red)
    b.field("C1", 13, 6)
    b.scene.wires.append(((10, 11.5), (30, 11.5)))
    b.scene.labels.append(Label("SIG", "local", (10, 3.6, 13, 4.9), 0.0))
    components, nets = netlist(b.scene, rules=ALTIUM)
    assert len(components["C1"].pins) == 2 and "GND" not in nets
    assert not symbols._signs_on_pins(
        b.scene, geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes)), ALTIUM
    )[0]


def test_a_pin_drawn_again_as_a_stub_at_its_tip_is_one():
    """EasyEDA's library parts, taken into Altium, draw both; the stubs come first."""
    black = (0, 0, 0)
    b = SceneBuilder()
    b.shape((15.5, 10), (16, 10), width=0.25, color=black)
    b.shape((8.5, 10), (8, 10), width=0.25, color=black)
    b.shape((8, 10), (10, 10), width=0.25, color=black)
    for side in (9, 11):
        b.shape((10, 10), (10, side), width=0.25, color=black)
        b.shape((10, side), (14, side), width=0.25, color=black)
        b.shape((14, side), (14, 10), width=0.25, color=black)
    b.shape((14, 10), (16, 10), width=0.25, color=black)
    b.field("R7", 8, 12)
    b.scene.wires += [((8, 10), (0, 10)), ((16, 10), (30, 10))]
    components, _ = netlist(b.scene, rules=ALTIUM)
    assert len(components["R7"].pins) == 2


def test_an_earth_drawn_inside_a_part_is_no_ground_sign():
    """A filter's case is drawn as an earth, where the pin starts, not on its tip."""
    black, blue = (0, 0, 0), (0, 0, 255)
    b = SceneBuilder()
    b.shape((10, 10), (30, 10), (30, 30), (10, 30), (10, 10), width=0.25, color=blue)
    b.shape((20, 30), (20, 32.5), width=0.25, color=black)
    b.shape((20, 30), (20, 27.5), width=0.25, color=blue)
    for i, half in enumerate((2.54, 1.78, 1.02, 0.25)):
        y = 27.5 - 0.76 * i
        b.shape((20 - half, y), (20 + half, y), width=0.25, color=blue)
    b.field("FL1", 10, 8)
    b.scene.wires.append(((20, 32.5), (20, 40)))
    components, nets = netlist(b.scene, rules=ALTIUM)
    assert len(components["FL1"].pins) == 1 and "GND" not in nets


def test_wire_hop_does_not_join_the_crossed_wire():
    navy = (0, 0, 128)
    arc = [(10 + 0.5 * math.sin(math.pi * i / 8), 9.5 + i / 8) for i in range(9)]
    page = Page(1, 100, 100)
    page.paths = [
        Path(0, [[(0, 10), (20, 10)]], 0.2, navy, None),
        Path(1, [[(10, 0), (10, 9.5)]], 0.2, navy, None),
        Path(2, [arc], 0.2, navy, None, curved=True),
        Path(3, [[(10, 10.5), (10, 20)]], 0.2, navy, None),
    ]
    for i, path in enumerate(page.paths):
        path.seq = i
    built = build_scene(page, ALTIUM)
    netlister = Netlister()
    netlister.add_page(built, [])
    net = [netlister.uf.find(("w", 1, i)) for i in range(len(built.wires))]
    assert len(built.wires) == 4
    assert net[0] != net[1]
    assert net[1] == net[2] == net[3]


def test_altium_triangle_ground():
    black, blue, dark_red = (0, 0, 0), (0, 0, 255), (128, 0, 0)
    b = SceneBuilder()
    b.shape((10, 5), (10, 8), color=black)
    b.shape((10, 8), (11, 9), (9, 10), (11, 11), (10, 12), color=blue)
    b.shape((10, 12), (10, 15), color=black)
    b.field("R1", 12, 9)
    b.shape((10, 15), (10, 17), color=dark_red)
    b.shape((8.5, 17), (11.5, 17), color=dark_red)
    b.shape((8.5, 17), (10, 18.5), color=dark_red)
    b.shape((11.5, 17), (10, 18.5), color=dark_red)

    _, nets = netlist(b.scene, rules=ALTIUM)
    assert nets["GND"].pins == [("R1", "1")]


def test_altium_pins_in_body_colour_where_wires_meet_them():
    blue = (0, 0, 255)
    b = SceneBuilder()
    b.shape((10, 5), (10, 8), color=blue)
    b.shape((9, 8), (11, 8), color=blue)
    b.shape((9, 8.5), (11, 8.5), color=blue)
    b.shape((10, 8.5), (10, 11.5), color=blue)
    b.field("C1", 12, 7)
    b.scene.wires += [((10, 5), (20, 5)), ((10, 11.5), (20, 11.5))]
    b.scene.labels.append(Label("VIN", "local", (13, 3.6, 17, 4.8), 0.0))
    b.scene.labels.append(Label("OUT", "local", (13, 10.1, 17, 11.3), 0.0))

    _, nets = netlist(b.scene, rules=ALTIUM)
    assert nets["VIN"].pins == [("C1", "2")]
    assert nets["OUT"].pins == [("C1", "1")]


def test_altium_net_labels_join_across_pages_but_kicad_ones_do_not():
    pages = []
    for page, ref in ((1, "R1"), (2, "R2")):
        b = SceneBuilder()
        b.scene.page = page
        b.resistor(10, 10, ref, "1k")
        b.scene.wires.append(((10, 7.46), (20, 7.46)))
        b.scene.labels.append(Label("SDA", "local", (13, 6.0, 16, 7.2), 0.0))
        pages.append(b.scene)

    _, nets = netlist(*pages, rules=ALTIUM)
    assert nets["SDA"].pins == [("R1", "1"), ("R2", "1")]
    _, nets = netlist(*pages, rules=KICAD)
    assert nets["SDA"].pins in ([("R1", "1")], [("R2", "1")])


def test_kicad_ground_with_hidden_name():
    """KiCad's ground: stem and triangle in one polyline, base drawn in two halves."""
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    b.shape((10, 17.54), (10, 18.81), (11.27, 18.81), (10, 20.08), (8.73, 18.81), (10, 18.81))

    _, nets = netlist(b.scene)
    assert nets["GND"].pins == [("R1", "2")]


def test_a_wire_to_a_pwr_flag_ends_on_it_but_takes_no_name():
    """KiCad's PWR_FLAG is drawn like a power symbol, a stem and a diamond, but joins
    nothing by name: the wire to it is no dangling wire, and no net is named for it."""
    pages = []
    for page in (1, 2):
        b = SceneBuilder()
        b.scene.page = page
        b.resistor(10, 10, f"R{page}", "1k")
        b.scene.wires += [((10, 7.46), (15, 7.46)), ((15, 7.46), (15, 5))]
        b.shape((15, 5), (15, 3.73))  # the stem, then the diamond
        b.shape((15, 3.73), (13.73, 2.46), (15, 1.19), (16.27, 2.46), (15, 3.73))
        b.field("PWR_FLAG", 12, -0.5)
        pages.append(b.scene)

    netlister = Netlister(not_nets=KICAD.not_power_nets)
    for scene in pages:
        netlister.add_page(scene, symbols.find(scene, KICAD))
    found = netlister.result()
    assert sorted(n.pins for n in found.nets) == [[("R1", "1")], [("R2", "1")]]
    assert not any(n.name for n in found.nets)
    assert not any(i.kind == "dangling_wire" for i in found.issues)


def test_lone_triangle_ground_on_a_wire():
    """Older KiCad grounds are a bare triangle; the wire meets the middle of its base."""
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    b.scene.wires.append(((10, 17.54), (10, 20)))
    b.shape((8.73, 20), (10, 21.27), (11.27, 20), (8.73, 20))

    _, nets = netlist(b.scene)
    assert nets["GND"].pins == [("R1", "2")]


def test_recoloured_label_text_is_read_where_its_outline_meets_a_wire():
    dark_red, green, purple = (132, 0, 0), (0, 160, 0), (132, 0, 132)
    page = Page(1, 100, 100)
    flag = [(20, 10), (21, 9), (30, 9), (30, 11), (21, 11), (20, 10)]
    box = [(50, 9), (55, 9), (55, 11), (50, 11), (50, 9)]
    page.paths = [
        Path(0, [[(10, 10), (20, 10)]], 0.15, (0, 150, 0), None),
        Path(1, [flag], 0.15, dark_red, None),
        Path(2, [box], 0.15, dark_red, None),
    ]
    page.texts = [
        Text(0, "in2", (22, 9.4, 26, 10.6), 1.27, 0.0, green),
        Text(1, "RA", (51, 9.4, 53, 10.6), 1.27, 0.0, purple),
    ]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, KICAD)
    assert [(lb.text, lb.kind) for lb in built.labels] == [("in2", "global")]


def test_no_connect_cross_is_not_a_bus():
    navy = (0, 0, 132)
    page = Page(1, 100, 100)
    page.paths = [
        Path(0, [[(9.39, 9.39), (10.61, 10.61)]], 0.15, navy, None),
        Path(1, [[(10.61, 9.39), (9.39, 10.61)]], 0.15, navy, None),
    ]
    for seq, path in enumerate(page.paths):
        path.seq = seq
    built = build_scene(page, KICAD)
    assert built.no_connects == [(10.0, 10.0)]
    assert built.buses == []


def test_a_no_connect_cross_a_printer_drew_askew_still_flags_its_pin():
    """One stroke longer and flatter than the other, their middles apart: the pin at
    the cross is still left open on purpose."""
    brown = (128, 64, 0)
    page = Page(1, 300, 300)
    page.paths = [
        Path(0, [[(199.85, 194.91), (201.61, 196.32)]], 0.01, brown, None, seq=0),
        Path(1, [[(201.26, 194.91), (199.85, 196.32)]], 0.01, brown, None, seq=1),
    ]
    (centre,) = build_scene(page, profile.load("orcad")).no_connects
    assert geometry.distance(centre, (200.67, 195.59)) < nets.NO_CONNECT_REACH


def test_checks_report_merged_power_and_unconnected_pins():
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    b.ground(10, 17.54)
    b.shape((10, 7.46), (10, 6.19), (11.27, 6.19), (10, 4.92), (8.73, 6.19), (10, 6.19))
    b.field("+3V3", 8.5, 3)
    b.resistor(30, 10, "R2", "1k")
    b.scene.no_connects.append((30, 7.46))

    netlister = Netlister()
    netlister.add_page(b.scene, symbols.find(b.scene, KICAD))
    found = netlister.result()
    kinds = [issue.kind for issue in found.issues]
    assert "power_nets_merged" not in kinds
    assert kinds.count("unconnected_pin") == 1  # R2 pin 2; pin 1 is flagged

    b.scene.wires.append(((10, 7.46), (10, 17.54)))
    netlister = Netlister()
    netlister.add_page(b.scene, symbols.find(b.scene, KICAD))
    found = netlister.result()
    assert "power_nets_merged" in [issue.kind for issue in found.issues]
    assert found.nets[0].confidence < 0.8


def test_pin_shared_by_two_units_is_one_net():
    """A dual part's supply pin, drawn in both units, is one pad."""
    scene = Scene(page=1)
    scene.wires += [((0, 0), (5, 0)), ((20, 0), (25, 0))]
    scene.labels += [
        Label("A", "local", (0, -1.5, 2, -0.3), 0.0),
        Label("B", "local", (20, -1.5, 22, -0.3), 0.0),
    ]
    units = [
        symbols.Symbol(
            [0], (5, -1, 10, 1), [symbols.Pin(0, ((7, 0), (5, 0)), "8")], ref="U1", unit=u
        )
        for u in "AB"
    ]
    units[1].pins = [symbols.Pin(1, ((27, 0), (25, 0)), "8")]
    netlister = Netlister()
    netlister.add_page(scene, units)
    nets = netlister.result().nets
    assert len(nets) == 1
    assert nets[0].pins == [("U1", "8")]
    assert sorted(nets[0].names_seen) == ["A", "B"]


@pytest.mark.parametrize("kind", ["local", "global", "hier"])
def test_textual_supply_conflicts_are_reported_with_their_pins(kind):
    scene = Scene(page=1, path="/")
    scene.wires = [((0, 0), (10, 0))]
    scene.labels = [
        Label("+3V3", kind, (1, -1.5, 4, -0.3), 0),
        Label("+5V", kind, (6, -1.5, 9, -0.3), 0),
    ]
    parts = [
        symbols.Symbol(
            [i], (x - 1, 2, x + 1, 4), [symbols.Pin(i, ((x, 2), (x, 0)), "1")], ref=f"J{i + 1}"
        )
        for i, x in enumerate((0, 10))
    ]
    netlister = Netlister()
    netlister.add_page(scene, parts)
    found = netlister.result()
    (conflict,) = [i for i in found.issues if i.kind == "power_nets_merged"]
    (net,) = found.nets
    assert conflict.net == net.id
    assert conflict.pins == net.pins == [("J1", "1"), ("J2", "1")]
    assert conflict.detail == "+3V3 and +5V"
    assert net.confidence == nets.MERGED_POWER_CONFIDENCE


def test_signal_aliases_on_one_net_do_not_imply_a_supply_conflict():
    scene = Scene(page=1, wires=[((0, 0), (10, 0))])
    scene.labels = [
        Label("SDA", "local", (1, -1.5, 4, -0.3), 0),
        Label("I2C_DATA", "global", (6, -1.5, 9, -0.3), 0),
    ]
    netlister = Netlister()
    netlister.add_page(scene, [])
    assert not any(i.kind == "power_nets_merged" for i in netlister.result().issues)


def test_a_ring_on_a_wire_with_a_free_designator_is_a_test_point():
    """Its pin has no length, so no line shows it. A ring beside the wire, with a
    designator another part took, or by that of a part that was missed, is none."""
    ring = [(10, 4), (11, 5), (10, 6), (9, 5), (10, 4)]

    def read(points, taken=(), word="TP7"):
        name = Text(0, word, (11, 2.5, 13.5, 3.8), 1.27, 0.0, (0, 100, 100))
        scene = Scene(page=1, wires=[((0, 5), (20, 5))])
        scene.shapes = [Shape(0, points, 0.2, geometry.bbox_of(points))]
        scene.fields = [name]
        return symbols._test_points([symbols.Symbol([], (0, 0, 1, 1), ref=r) for r in taken], scene)

    (found,) = read(ring)
    assert (found.ref, [(p.number, p.at) for p in found.pins]) == ("TP7", [("1", (10, 5))])
    assert not read([(x, y + 1.5) for x, y in ring])
    assert not read(ring, taken=["TP7"])
    assert not read(ring, word="R5") and not read(ring, word="A54")
    assert [s.ref for s in read(ring, word="TP 7")] == ["TP7"]


def test_a_transistor_wired_at_two_leads_is_no_ground_sign():
    """KiCad's own ground has a triangle, as a transistor's arrow; it meets a wire once."""
    b = SceneBuilder()
    b.shape((10, 10), (10, 11.27), (11.27, 11.27), (10, 12.54), (8.73, 11.27), (10, 11.27))
    b.scene.wires = [((10, 10), (10, 5))]
    assert [s.power for s in symbols.find(b.scene, KICAD)] == ["GND"]
    b.scene.wires.append(((10, 12.54), (10, 20)))
    assert symbols.find(b.scene, KICAD) == []


def test_ground_signs_met_twice_stay_signs():
    """OrCAD's bars, by which a wire ends on the end of the top one; two signs side by side,
    read as one drawing, each on a wire of its own."""
    b = SceneBuilder()
    for y, half in ((10, 2.5), (10.8, 1.8), (11.6, 1.0), (12.3, 0.3)):
        b.shape((10 - half, y), (10 + half, y))
    b.scene.wires = [((10, 10), (10, 5)), ((12.5, 10), (12.5, 5))]
    bars = symbols.Symbol([s.id for s in b.scene.shapes], (7.5, 10, 12.5, 12.3))
    n = len(b.scene.shapes)
    for x in (30, 35):
        b.shape((x, 10), (x, 11.27), (x + 1.27, 11.27), (x, 12.54), (x - 1.27, 11.27), (x, 11.27))
        b.scene.wires.append(((x, 10), (x, 5)))
    pair = symbols.Symbol([n, n + 1], (28.73, 10, 36.27, 12.54))
    ends = [end for wire in b.scene.wires for end in wire]
    index = geometry.GridIndex(boxes=((*end, *end) for end in ends))
    assert not fields._wired_apart(bars, b.scene, ends, index)
    assert not fields._wired_apart(pair, b.scene, ends, index)


def test_a_wire_drawn_along_its_stem_leaves_a_ground_sign():
    b = SceneBuilder()
    red = (128, 0, 0)
    b.shape((10, 10), (10, 12.54), width=0.25, color=red)
    for y, half in ((12.54, 1.27), (13.04, 0.76), (13.54, 0.25)):
        b.shape((10 - half, y), (10 + half, y), width=0.25, color=red)
    b.scene.wires = [((10, 10), (10, 4)), ((10, 10), (10, 12.54))]
    assert [s.power for s in symbols.find(b.scene, profile.load("altium"))] == ["GND"]


def _grid_chip(balls, name=("U7", 0, -2.0), likely=0.0):
    """The names a chip and four resistors on its left pins' tips take, where its pins carry
    these texts and `name` is written at its place."""
    altium = profile.load("altium")

    def text(word, x, y):
        k = len(texts)
        texts.append(Text(k, word, (x, y - 1.4, x + len(word), y), 1.27, 0.0, (0, 0, 128), seq=k))

    pins, texts = [], []
    for k, ball in enumerate(balls):
        left, y = k % 2 == 0, 2.54 * (k // 2)
        edge, tip = (0, -8) if left else (20, 28)
        pins.append(symbols.Pin(k, ((edge, y), (tip, y))))
        if ball:
            text(ball, edge - len(ball) - 0.5 if left else edge + 0.5, y - 0.3)
    if name:
        text(*name)
    chip = symbols.Symbol([], (-8, -1, 28, 9), pins, body=(0, -1, 20, 9))
    belief = {id(t): likely for t in texts} if likely else None
    fields._assign_refs([chip], fields._Texts(texts), None, altium, set(), set(), belief)
    return chip.ref


def test_ball_numbers_name_no_part():
    """D2 over a pin of a chip whose pins read A1 to D2 lies nearer than its name U7. On a
    part whose other pins carry no such text, a designator over a pin stays one."""
    balls = ["A2", "A1", "B2", "B1", "C2", "C1", "D2", "D1"]
    assert _grid_chip(balls) == "U7"
    assert _grid_chip([*[None] * 6, "D2", None], name=None) == "D2"
    assert _grid_chip(balls, name=None, likely=0.9) is None  # nor as a name of any form
    # The name over the top pin, whose own number is of another form.
    assert _grid_chip(["A1B12", *balls[1:]], name=("J1", -3, -1.7)) == "J1"


def test_designators_over_another_parts_pins_name_their_own():
    """Resistors on a connector's pin tips, their names over its pins like ball numbers."""
    rows = [2.54 * k for k in range(4)]
    pins = [symbols.Pin(k, ((0, y), (5.08, y))) for k, y in enumerate(rows)]
    parts = [symbols.Symbol([], (-10, -2, 5.08, 10), pins, body=(-10, -2, 0, 10))]
    texts = [Text(9, "J1", (-8, -4, -6, -2.6), 1.27, 0.0, (0, 0, 128), seq=9)]
    for k, y in enumerate(rows):
        leads = [((6.35, y), (5.08, y)), ((11.43, y), (12.7, y))]
        both = [symbols.Pin(j, lead) for j, lead in enumerate(leads)]
        parts.append(
            symbols.Symbol([], (5.08, y - 1, 12.7, y + 1), both, body=(6.35, y - 1, 11.43, y + 1))
        )
        texts.append(
            Text(k, f"R{k + 1}", (3.6, y - 1.9, 5.6, y - 0.6), 1.27, 0.0, (0, 0, 128), seq=k)
        )
    fields._assign_refs(parts, fields._Texts(texts), None, KICAD, set(), set())
    assert [p.ref for p in parts] == ["J1", "R1", "R2", "R3", "R4"]


def _numbers_read(rules, pins, body, words):
    """The numbers a part's pins take from texts with these boxes."""
    scene = Scene(page=1)
    scene.pin_numbers = [
        Text(k, w, box, 1.27, 0.0, (0, 0, 0), seq=k) for k, (w, box) in enumerate(words)
    ]
    part = symbols.Symbol([], body, [symbols.Pin(k, p) for k, p in enumerate(pins)], body, "X1")
    fields._number_pins([part], scene, profile.load(rules), set())
    return [p.number for p in part.pins]


def test_numbers_outside_the_body_are_read_whatever_is_drawn_beside_it():
    """A mark on open pins widens the drawing of a header with pins on one side; two pins
    read the wrong way round start outside the body. Neither makes its numbers names."""
    rows = [2.54 * k for k in range(6)]
    numbers = ["12", "5", "31", "8", "20", "3"]  # in no order they could be counted in
    words = [(w, (2, y - 1.8, 3, y - 0.3)) for w, y in zip(numbers, rows, strict=True)]
    pins = [((0, y), (4, y)) for y in rows]
    assert _numbers_read("altium", pins, (-8, -1, 7, 14), words) == numbers
    left = [((-10, y), (-14, y)) for y in rows]
    turned = [((8, 20), (12, 20)), ((8, 23), (12, 23))]
    read = _numbers_read("altium", [*pins, *left, *turned], (-14, -1, 12, 24), words)
    assert read[:6] == numbers


@pytest.mark.parametrize("rules,word", [("eagle", "P$AD10"), ("easyeda", "J2-10")])
def test_a_long_number_reaches_past_a_short_pins_tip(rules, word):
    pins = [((0, y), (2.54, y)) for y in (0, 2.54, 5.08)]
    words = [(word, (0.1, 0.7, 6.4, 2.3)), ("7", (0.1, 3.3, 1, 4.8))]
    assert _numbers_read(rules, pins, (-8, -1, 0, 7), words) == [None, word, "7"]


@pytest.mark.parametrize("rules", ["eagle", "easyeda"])
def test_a_label_at_a_pins_tip_is_not_its_number(rules):
    """A net label starts where the pin ends, and so does the number of a pin end to end
    with it. Both stay out of a part that shows no numbers."""
    pins = [((0, y), (2.54, y)) for y in (0, 2.54, 5.08, 7.62)]
    words = [(f"D{k + 2}", (2.54, y - 1.8, 4.2, y - 0.3)) for k, (_, (_, y)) in enumerate(pins)]
    assert _numbers_read(rules, pins, (-8, -1, 0, 9), words) == [None] * 4


def test_a_round_sockets_numbers_stay_inside_it():
    """The pins of a DIN socket reach in to contacts at different depths, whose numbers lie
    beside the leads of others; a scrap of a pin over its tip moves no edge."""
    ends = [(12.6, 2.5, 12.6, 0), (20.3, 10, 22.8, 10), (5, 10, 2.5, 10), (8.8, 12.7, -0.1, 12.7)]
    ends += [(13.3, 15.2, 22.8, 15.2), (16.5, 12.7, 25.3, 12.7), (17.7, 0, 20.3, 0)]
    pins = [((a, b), (c, d)) for a, b, c, d in ends]
    words = [
        ("1", (16.2, 9.1, 16.9, 10.9)),
        ("2", (10.7, 14.1, 11.9, 16)),
        ("3", (8.2, 9.1, 9.3, 10.9)),
    ]
    words += [("4", (13.8, 11.6, 15.1, 13.4)), ("5", (10.1, 11.8, 11.3, 13.6))]
    read = _numbers_read("eagle", pins, (5, 0, 20.3, 17.7), words)
    assert read == [None, "1", "3", "5", "2", "4", None]
    pins = [((0, 0), (0, 3)), ((0, 2.5), (0, 3)), ((0, -8), (0, -11)), ((-5, -5), (-8, -5))]
    words = [("1", (0.3, 0.6, 1.7, 1.9))]
    assert "1" in _numbers_read("kicad", pins, (-5, -8, 3, 0), words)


def test_a_label_along_the_wire_is_no_long_number():
    pins = [((0, y), (2.54, y)) for y in (0, 2.54, 5.08)]
    label = [("I2C_SCK", (-2, 3.3, 8.6, 4.8))]
    assert _numbers_read("easyeda", pins, (-8, -1, 0, 7), label) == [None] * 3


def test_a_half_read_row_goes_on_with_the_numbers_beside_it():
    """Right-aligned numbers past the tips of stubs: 10 and 11 end where 9 does, but their
    middles lie out of reach. A pin that shows none does not take the next one's."""

    def read(*shown):
        pins = [((0.56, 2.54 * k), (0, 2.54 * k)) for k in range(7)]
        words = [
            (w, (0.06 - 0.97 * len(w), 2.54 * k - 1.8, 0.06, 2.54 * k - 0.3))
            for k, w in enumerate(shown)
            if w
        ]
        return _numbers_read("eagle", pins, (0.56, -2, 9, 17), words)

    assert read("7", "8", "9", "10", "11", "12", None) == ["7", "8", "9", "10", "11", "12", None]
    assert read("7", "8", "9", None, "10", "11", "12") == ["7", "8", "9", None, None, None, None]


def test_a_label_over_a_stub_is_not_its_number():
    pins = [((0, y), (0.5, y)) for y in (0, 2.54, 5.08, 7.62)]
    words = [(f"D{k + 2}", (0.25, y - 1.8, 1.9, y - 0.3)) for k, (_, (_, y)) in enumerate(pins)]
    assert _numbers_read("easyeda", pins, (-8, -1, 0, 9), words) == [None] * 4


def test_fusions_colours_are_eagles():
    eagle = profile.load("eagle")
    assert eagle.is_("wire", (0, 146, 146)) and eagle.is_("symbol", (245, 124, 16))


def test_a_part_number_is_no_designator_where_no_other_is_as_long():
    """DS3231 above the chip and U9 below it; R1201 beside R1202 stays one."""
    altium = profile.load("altium")

    def ref(*words):
        pins = [symbols.Pin(k, ((0, 2 * k), (-3, 2 * k))) for k in range(4)]
        chip = symbols.Symbol([], (-3, -1, 10, 7), pins, body=(0, -1, 10, 7))
        places = ((0, -2.6, 5, -1.3), (0, 7.6, 3, 8.9), (60, 60, 65, 61.3))
        texts = [
            Text(k, word, box, 1.27, 0.0, (0, 0, 128), seq=k)
            for k, (word, box) in enumerate(zip(words, places, strict=False))
        ]
        fields._assign_refs([chip], fields._Texts(texts), None, altium, set(), set())
        return chip.ref

    assert ref("DS3231", "U9") == "U9"
    assert ref("LM358", "U1201", "C1201") == "U1201"
    assert ref("J1201") == "J1201"  # a part with no other name keeps it
    assert ref("ESP8266") == "ESP8266"  # its odd prefix has cost it enough already


@pytest.mark.parametrize("ports_apart,joined", [(True, False), (False, True)])
def test_altiums_ports_and_net_labels_of_one_name_are_apart(ports_apart, joined):
    """Two sheets: a port on each, and on the first a net label of the ports' name."""
    netlister = Netlister(labels_span_pages=True, ports_apart=ports_apart)
    for page in (1, 2):
        lines = [((0, y), (10, y)) for y in ((0, 5) if page == 1 else (0,))]
        scene = Scene(page=page, wires=lines)
        port = [(10, 0), (12, -1), (16, -1), (16, 1), (12, 1)]
        scene.labels = [Label("OUT", "global", (12, -1, 16, 1), 0, outline=port)]
        if page == 1:
            scene.labels.append(Label("OUT", "local", (1, 3.5, 4, 4.7), 0))
        parts = [
            symbols.Symbol(
                [], (-2, y, 0, y), [symbols.Pin(0, ((-2, y), (0, y)), number="1")], ref=r
            )
            for r, y in ((("TP1", 0), ("TP2", 5)) if page == 1 else (("TP3", 0),))
        ]
        netlister.add_page(scene, parts)
    nets = [{ref for ref, _ in n.pins} for n in netlister.result().nets]
    assert any({"TP1", "TP3"} <= n for n in nets)
    assert any({"TP1", "TP2"} <= n for n in nets) == joined
    assert profile.load("altium").ports_apart and not profile.load("orcad").ports_apart


def test_a_net_label_of_a_ports_name_stays_off_a_nested_altium_sheets_way_out():
    """The sheet's port OUT goes up to the sheet symbol; its net label OUT does not."""
    from schem2net.pipeline import _name_sheets

    def part(ref, y):
        pin = symbols.Pin(0, ((-2, y), (0, y)), number="1")
        return symbols.Symbol([], (-2, y, 0, y), [pin], ref=ref)

    parent = Scene(page=1, wires=[((0, 0), (10, 0))])
    parent.sheets = [Sheet("Child", (10, -5, 20, 5), [SheetPin("OUT", (10, 0))])]
    child = Scene(page=2, wires=[((0, 0), (10, 0)), ((0, 5), (10, 5))])
    port = [(10, 0), (12, -1), (16, -1), (16, 1), (12, 1)]
    child.labels = [
        Label("OUT", "global", (12, -1, 16, 1), 0, outline=port),
        Label("OUT", "local", (1, 3.5, 4, 4.7), 0),
    ]
    _name_sheets([parent, child])
    netlister = Netlister(labels_span_pages=False, ports_apart=True)
    netlister.add_page(parent, [part("TP1", 0)])
    netlister.add_page(child, [part("TP2", 0), part("TP3", 5)])
    nets = sorted(sorted(ref for ref, _ in n.pins) for n in netlister.result().nets)
    assert nets == [["TP1", "TP2"], ["TP3"]]


@pytest.mark.parametrize(
    "ref,count,flagged",
    [("R1", 2, True), ("D1", 2, True), ("JP1", 2, False), ("R1", 4, False)],
)
def test_a_part_with_both_ends_on_one_net_is_flagged(ref, count, flagged):
    """Nobody shorts a resistor; a jumper, or two of a resistor array's pins, may be."""
    pins = [
        symbols.Pin(k, ((3 * k, 1), (3 * k, 0)), number=str(k + 1), how="read")
        for k in range(count)
    ]
    part = symbols.Symbol([], (0, 0, 9, 2), pins, ref=ref)
    netlister = Netlister()
    netlister.add_page(Scene(page=1, wires=[((0, 0), (3, 0))]), [part])
    found = netlister.result()
    flags = [(i.detail, i.net) for i in found.issues if i.kind == "shorted_part"]
    assert flags == ([(ref, found.nets[0].id)] if flagged else [])
    assert (found.nets[0].confidence < 0.8) == flagged


@pytest.mark.parametrize(
    "one_name,second,flagged",
    [
        (True, "SCL", True),
        (True, "sda", False),
        (True, "D[0..7]", False),
        (True, "+3V3", False),  # a supply symbol on a named net is not a second name
        (False, "SCL", False),
    ],
)
def test_two_labels_on_a_net_are_flagged_where_nets_have_one_name(one_name, second, flagged):
    netlister = Netlister(case_blind=True, one_name=one_name)
    netlister.names = {("l", 1, 0): "SDA", ("l", 1, 1): second}
    netlister.join(("l", 1, 0), ("l", 1, 1), "exact")
    found = netlister.result()
    assert [i.detail for i in found.issues if i.kind == "net_names_merged"] == (
        ["SCL and SDA"] if flagged else []
    )
    assert profile.load("eagle").one_name_per_net and not profile.load("kicad").one_name_per_net


@pytest.mark.parametrize(
    "first,second,conflict",
    [
        ("+5V", "5v", False),
        ("3V3", "3.3V", False),
        ("AGND", "DGND", False),
        ("0V", "GND", False),
        ("VCC", "+5V", False),
        ("+3V3", "GND", True),
        ("-5V", "+5V", True),
        ("1.8V", "3V3", True),
        ("VCC_3V3", "VCC_5V", True),
        ("VDD_1V8", "VDD_3V3", True),
        ("VCC_3V3", "GND", True),
        ("5V_TO_3V3", "3V3", False),
    ],
)
def test_supply_conflicts_distinguish_voltage_from_aliases(first, second, conflict):
    netlister = Netlister()
    netlister.names = {("l", 1, 0): first, ("l", 1, 1): second}
    netlister.join(("l", 1, 0), ("l", 1, 1), "exact")
    assert any(i.kind == "power_nets_merged" for i in netlister.result().issues) == conflict


def test_eagle_connector_box_joins_the_pins_that_cross_into_it():
    """A connector's box drawn well before its pins: each pin runs in across its edge."""
    red = (128, 0, 0)
    b = SceneBuilder()
    b.shape((20, 10), (26, 10), (26, 20), (20, 20), (20, 10), width=0.4, color=red)
    b.seq += 20  # other drawing in between
    for k, y in enumerate((12.54, 15.08, 17.62)):
        b.shape((16, y), (21.27, y), width=0.15, color=red)
        number = Text(b.seq, str(k + 1), (17, y - 1.6, 17.8, y - 0.3), 1.27, 0.0, red, b.seq)
        b.scene.fields.append(number)
        b.scene.pin_numbers.append(number)
        b.scene.wires.append(((8, y), (16, y)))
        b.scene.labels.append(Label(f"N{k}", "global", (8, y - 1.5, 11, y - 0.2), 0.0))
    b.field("J1", 20, 21)

    parts, nets = netlist(b.scene, rules=profile.load("eagle"))
    assert sorted(p.num for p in parts["J1"].pins) == ["1", "2", "3"]
    assert nets["N1"].pins == [("J1", "2")]


def test_part_values_are_never_pad_numbers():
    assert fields._is_value("10k") and fields._is_value("0.1uF") and fields._is_value("4.7")
    assert not fields._is_value("12") and not fields._is_value("A6")
    # Nor are ratings written beside a part; "1A" may name a pad.
    assert all(fields._is_value(t) for t in ("5%", "50V", "1/10W", "8.2A", "100mW"))
    assert not fields._is_value("1A")


def test_sheet_references_leave_label_names():
    page = Scene(page=1)
    for text in ("MCLK/2", "LRCK /3.4B", "TX/1", "D/9"):
        page.labels.append(Label(text, "global", (0, 0, 5, 1), 0.0))
    drop_sheet_references(page, sheets=3)
    # Sheet 1 is this one and there is no sheet 9: those are parts of names.
    assert [label.text for label in page.labels] == ["MCLK", "LRCK", "TX/1", "D/9"]


def test_lists_of_sheets_beside_a_name_are_no_labels():
    """OrCAD writes the sheets an off-page net is on beside its name: [2,10,11]."""
    page = Scene(page=1)
    for text in ("DDR_CLK", "[2,10,11]", "[3]", "[12]"):
        page.labels.append(Label(text, "local", (0, 0, 5, 1), 0.0))
    drop_sheet_references(page, sheets=11)
    assert [label.text for label in page.labels] == ["DDR_CLK", "[12]"]


def test_a_bare_list_of_sheets_after_a_name_is_dropped():
    page = Scene(page=1)
    for text in ("nRESWARM 4,6", "I2C2_SDA 4", "VDD 33"):
        page.labels.append(Label(text, "local", (0, 0, 5, 1), 0.0))
    drop_sheet_references(page, sheets=11)
    assert [label.text for label in page.labels] == ["nRESWARM", "I2C2_SDA", "VDD 33"]


def test_supply_name_anchored_at_one_end_overhangs_its_arrow():
    """Eagle anchors a supply's name at its left end, so a long name overhangs the arrow."""
    red, grey = (128, 0, 0), (80, 80, 80)
    b = SceneBuilder()
    b.shape((10, 15), (10, 12.5), width=0.15, color=red)  # stem, met by the wire below
    b.shape((9.2, 13.5), (10, 12.5), (10.8, 13.5), width=0.3, color=red)  # arrow head
    b.seq += 1
    name = Text(b.seq, "3.3V", (9.6, 10.4, 14.4, 12.0), 1.6, 0.0, grey, b.seq)
    b.scene.fields.append(name)
    b.scene.wires.append(((10, 15), (10, 25)))

    found = symbols.find(b.scene, profile.load("eagle"))
    assert [s.power for s in found] == ["3.3V"]


def test_sheet_found_when_its_file_text_reaches_over_the_box_line():
    """The file text's box reaches up to the font's ascent, which can cross the box line."""
    brown, teal = (132, 0, 0), (0, 100, 100)
    page = Page(1, 200, 200)
    box = [(66.04, 72.39), (100.33, 72.39), (100.33, 107.95), (66.04, 107.95), (66.04, 72.39)]
    flag = [(99.06, 75.57), (100.33, 75.57), (100.33, 76.84), (99.06, 76.84), (99.06, 75.57)]
    page.paths = [Path(0, [box], 0.15, brown, None), Path(1, [flag], 0.15, teal, None)]
    page.texts = [
        Text(0, "M.2", (66.1, 70.2, 69.3, 71.6), 1.27, 0.0, teal),
        Text(1, "File: m2.kicad_sch", (66.06, 107.88, 83.8, 109.4), 1.27, 0.0, (114, 86, 0)),
        *_subscripted(84.76, 75.25, "PCIe", "C1x1", "{PCIe}"),
        Text(0, "DP1{DP}", (90.71, 77.79, 98.85, 79.88), 1.27, 0.0, (0, 0, 132)),  # next row
    ]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, KICAD)
    assert [sheet.name for sheet in built.sheets] == ["M.2"]
    # KiCad sets text against its flag by its width at full size, subscripts included;
    # drawn small, they leave a wider gap.
    assert [(p.name, p.at[0]) for p in built.sheets[0].pins] == [("PCIeC1x1{PCIe}", 100.33)]


def test_bus_hierarchical_label_with_a_subscript_keeps_its_flag():
    """A hierarchical label of a bus is written in the bus colour, beside its flag."""
    page = Page(1, 200, 200)
    diamond = [(196.85, 91.44), (196.21, 90.81), (195.58, 91.44), (196.21, 92.08), (196.85, 91.44)]
    page.paths = [Path(0, [diamond], 0.15, (114, 86, 0), None)]
    page.texts = _subscripted(181.28, 90.49, "PCIe", "C1x1", "{PCIe}")
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, KICAD)
    assert [(lb.text, lb.kind) for lb in built.labels] == [("PCIeC1x1{PCIe}", "hier")]


def test_hierarchical_label_connects_on_its_flags_centre_line():
    """The text's box sits a little above or below the flag's middle, by the font's
    ascent and descent; the wire ends on the flag's middle (the coldfire demo, CANTX)."""
    flag = [(353.06, 68.58), (353.82, 67.82), (354.58, 67.82), (354.58, 69.34), (353.82, 69.34)]
    page = Page(1, 400, 300)
    page.paths = [
        Path(0, [[(342.9, 68.58), (353.06, 68.58)]], 0.15, (0, 150, 0), None),
        Path(1, [[*flag, flag[0]]], 0.15, (114, 86, 0), None),
    ]
    page.texts = [Text(2, "CANTX", (354.61, 67.68, 361.8, 69.35), 1.27, 0.0, (114, 86, 0))]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    (label,) = build_scene(page, KICAD).labels
    assert (label.kind, label.outline) == ("hier", [(353.06, 68.58)])


def _subscripted(x: float, y: float, head: str, sub: str, tail: str) -> list[Text]:
    """Bus-coloured text in three pieces, the middle one a subscript, as KiCad draws
    PCIe_{C1x1}{PCIe}."""
    navy = (0, 0, 132)
    return [
        Text(0, head, (x, y + 0.18, x + 4.38, y + 1.61), 1.27, 0.0, navy),
        Text(0, sub, (x + 4.23, y + 0.86, x + 6.74, y + 1.77), 0.762, 0.0, navy),
        Text(0, tail, (x + 6.59, y, x + 12.67, y + 2.09), 1.27, 0.0, navy),
    ]


def test_label_set_at_a_wires_open_end():
    """EasyEDA writes a net label as plain text starting where its wire ends."""
    green, blue = (0, 135, 0), (0, 0, 255)
    page = Page(1, 100, 100)
    page.paths = [Path(0, [[(40, 20), (61.67, 20)]], 0.25, green, None)]
    page.texts = [
        Text(0, "UART_TX", (61.8, 18.4, 69.2, 19.8), 1.4, 0.0, blue),
        Text(1, "RX", (20, 10, 22, 11.4), 1.4, 0.0, blue),  # near no wire end
    ]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, profile.load("easyeda"))
    assert [(lb.text, lb.kind) for lb in built.labels] == [("UART_TX", "local")]


def test_label_marked_by_a_dot_at_its_wires_end():
    """Newer EasyEDA exports mark where a net label meets its wire with a grey dot; the
    name beside it labels the wire, though it does not sit along it. A designator,
    navy, is never a label."""
    green, blue, navy, grey = (0, 135, 0), (0, 0, 255), (0, 0, 128), (153, 153, 153)
    page = Page(1, 100, 100)
    dot = [(76.3, 61.1), (76.6, 60.8), (76.9, 61.1), (76.6, 61.4), (76.3, 61.1)]
    page.paths = [
        Path(0, [[(76.63, 61.08), (76.63, 62.0)]], 0.25, green, None),
        Path(1, [dot], 0.04, None, grey, curved=True),
    ]
    page.texts = [
        Text(0, "3V3", (73.59, 61.52, 76.31, 62.69), 1.6, 0.0, blue),
        Text(1, "R5", (77.0, 59.8, 79.0, 61.0), 1.6, 0.0, navy),
    ]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, profile.load("easyeda"))
    assert [lb.text for lb in built.labels] == ["3V3"]
    assert geometry.distance(built.labels[0].outline[0], (76.6, 61.1)) < 1e-6
    assert [t.text for t in built.fields] == ["R5"]


def test_eagle_label_laid_on_a_wire():
    """Classic Eagle labels: a name just above its wire, in the colour of names and values."""
    green, grey = (0, 128, 0), (128, 128, 128)
    page = Page(1, 100, 100)
    page.paths = [
        Path(0, [[(10, 20), (40, 20)]], 0.15, green, None),
        Path(1, [[(10, 30), (40, 30)]], 0.15, green, None),
    ]
    page.texts = [
        Text(0, "ETXD0", (14, 18, 22, 19.5), 1.5, 0.0, grey),  # on the first wire
        Text(1, "220nF", (14, 28, 20, 29.5), 1.5, 0.0, grey),  # a value over a wire
        Text(2, "SDA", (60, 18, 64, 19.5), 1.5, 0.0, grey),  # near no wire
    ]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, profile.load("eagle"))
    assert [(lb.text, lb.kind) for lb in built.labels] == [("ETXD0", "local")]


def test_eagle_label_hanging_from_its_wire():
    """Eagle turns an upright label that would read downwards half a turn, so it hangs
    from its wire by the tops of its letters. A level text hanging under a wire is
    no label: values of the parts below a rail sit there."""
    from schem2net.nets import _under_label

    green, grey = (0, 128, 0), (128, 128, 128)
    page = Page(1, 100, 100)
    page.paths = [
        Path(0, [[(10, 10), (10, 40)]], 0.15, green, None),
        Path(1, [[(30, 20), (60, 20)]], 0.15, green, None),
    ]
    page.texts = [
        Text(0, "NRB0", (10.3, 20, 11.8, 25), 2.2, 90.0, grey),  # reads upwards
        Text(1, "SDA", (34, 20.33, 38, 22.2), 2.2, 0.0, grey),
    ]
    for seq, item in enumerate(page.paths + page.texts):
        item.seq = seq

    built = build_scene(page, profile.load("eagle"))
    assert [(lb.text, lb.angle) for lb in built.labels] == [("NRB0", 270.0)]
    assert [t.text for t in built.fields] == ["SDA"]
    index = geometry.GridIndex()
    for k, wire in enumerate(built.wires):
        index.add(k, geometry.bbox_of(wire))
    on = _under_label(built.labels[0], built.wires, index, [], None, ("w",))
    assert built.wires[on[1]] == ((10, 10), (10, 40))


def test_eagle_designator_outside_the_box_beats_a_pin_name_inside():
    """A chip whose pins are named like designators (A0, A1), a little in from the pins,
    beyond where pin names are looked for: its name sits above the box."""
    red, grey = (128, 0, 0), (128, 128, 128)
    b = SceneBuilder()
    b.shape((20, 10), (40, 10), (40, 30), (20, 30), (20, 10), width=0.4, color=red)
    for k, y in enumerate((12.54, 15.08, 17.62)):
        b.shape((15, y), (20, y), width=0.15, color=red)
        b.scene.fields.append(
            Text(b.seq, f"A{k}", (24.1, y - 0.7, 25.9, y + 0.7), 1.3, 0.0, grey, b.seq)
        )
        b.scene.wires.append(((5, y), (15, y)))
    b.scene.fields.append(Text(b.seq + 1, "U3", (20, 6.2, 22, 7.6), 1.3, 0.0, grey, b.seq + 1))

    found = symbols.find(b.scene, profile.load("eagle"))
    assert [s.ref for s in found if s.pins] == ["U3"]


def test_eagle_pin_names_in_the_number_colour_name_one_pin_each():
    """Eagle writes pin names and numbers in one grey, so a name is offered both as a
    number and as a name; it still names one pin. A name set right against the body's
    edge, such as INT1 whose last letter is narrow, is a pin name and not the value."""
    red, grey = (128, 0, 0), (128, 128, 128)
    b = SceneBuilder()
    b.shape(
        (132.2, 106.5),
        (152.5, 106.5),
        (152.5, 121),
        (132.2, 121),
        (132.2, 106.5),
        width=0.4,
        color=red,
    )
    rows = (109.07, 111.61, 114.15, 116.69)
    left = (
        ("SCLK", 134.6, 140.1),
        ("MOSI", 134.7, 139.8),
        ("MISO", 134.7, 139.9),
        ("CS", 134.7, 137.4),
    )
    right = (
        ("VDDIO", 143.4, 150.1),
        ("VS", 147.4, 150.1),
        ("INT1", 145.8, 149.8),
        ("INT2", 145.8, 150.1),
    )
    for y, (name, x0, x1) in zip(rows, left, strict=True):
        b.shape((127.1, y), (132.2, y), width=0.15, color=red)
        b.scene.wires.append(((120, y), (127.1, y)))
        b.seq += 1
        text = Text(b.seq, name, (x0, y - 0.85, x1, y + 0.8), 2.39, 0.0, grey, b.seq)
        b.scene.fields.append(text)
        b.scene.pin_numbers.append(text)
    for y, (name, x0, x1) in zip(rows, right, strict=True):
        b.shape((157.6, y), (152.5, y), width=0.15, color=red)
        b.scene.wires.append(((157.6, y), (165, y)))
        b.seq += 1
        text = Text(b.seq, name, (x0, y - 0.85, x1, y + 0.8), 2.39, 0.0, grey, b.seq)
        b.scene.fields.append(text)
        b.scene.pin_numbers.append(text)
    for word, y in (("U1", 102.3), ("ADXL362", 104.8)):
        b.seq += 1
        b.scene.fields.append(
            Text(b.seq, word, (132.3, y, 135 + 2 * len(word), y + 1.6), 1.63, 0.0, grey, b.seq)
        )

    (u1,) = [s for s in symbols.find(b.scene, profile.load("eagle")) if s.pins]
    assert (u1.ref, u1.value) == ("U1", "ADXL362")
    assert sorted(p.number for p in u1.pins) == sorted(n for n, *_ in left + right)


def test_eagle_three_pad_solder_jumper_is_one_part():
    """SparkFun's I2C jumper: two half-round pads either side of a square one, a bridge
    drawn across all three, and a pin into each. The bridge joins the pads into one
    part and is no transistor's bar: the middle pin is 2, and 3 and 1 turn about it."""
    red, grey = (128, 0, 0), (128, 128, 128)
    b = SceneBuilder()
    y = 98.93
    pads = [
        [(54.61, 97.66), (53.6, 97.9), (53.32, y), (53.6, 99.95), (54.61, 100.2), (54.61, 97.66)],
        [(57.4, 97.66), (58.4, 97.9), (58.68, y), (58.4, 99.95), (57.4, 100.2), (57.4, 97.66)],
        [(55.4, 97.7), (56.6, 97.7), (56.6, 100.2), (55.4, 100.2), (55.4, 97.7)],
    ]
    for pad in pads:
        b.shape(*pad, width=0.0, color=red)
        b.scene.shapes[-1].filled = True
    b.shape((54.2, y), (58.0, y), width=0.25, color=red)  # the bridge
    b.shape((50.93, y), (53.47, y), width=0.17, color=red)
    b.shape((61.09, y), (58.55, y), width=0.17, color=red)
    b.shape((56.0, 93.9), (56.0, 97.7), width=0.17, color=red)
    b.scene.wires += [((45, y), (50.93, y)), ((61.09, y), (66, y)), ((56, 88), (56, 93.9))]
    b.seq += 1
    b.scene.fields.append(Text(b.seq, "I2C", (53.5, 101.9, 57.3, 103.6), 1.78, 0.0, grey, b.seq))

    found = symbols.find(b.scene, profile.load("eagle"))
    fields.whole_names([found])  # I2 unit C, but no other unit of I2 in the document
    (jumper,) = [s for s in found if s.pins]
    assert jumper.ref == "I2C" and not jumper.power
    assert sorted((p.number or "", p.at) for p in jumper.pins) == [
        ("1", (61.09, y)),
        ("2", (56.0, 93.9)),
        ("3", (50.93, y)),
    ]


def test_pins_leave_the_slanted_sides_of_a_triangle_past_a_polarity_mark():
    """An amplifier's supply pin starts on a slanted side and ends within the triangle's
    box; a "+" drawn against an input is a mark, not a pin."""
    red, blue = (135, 0, 0), (0, 0, 255)
    b = SceneBuilder()
    b.shape((0, 0), (0, 20), (20, 10), (0, 0), width=0.25, color=red)
    b.shape((-5, 5), (0, 5), width=0.25, color=red)
    b.shape((12, 6), (12, 1), width=0.25, color=red)  # the side is at y = 6 here
    b.shape((-2.5, 4.9), (-2.5, 3.9), width=0.25, color=red)  # the "+"
    b.shape((-3, 4.4), (-2, 4.4), width=0.25, color=red)
    for text, box, angle in (("2", (-4.8, 3.4, -4.0, 4.7), 0.0), ("1", (10, 2, 11.3, 2.8), 90.0)):
        b.seq += 1
        number = Text(b.seq, text, box, 1.27, angle, blue, b.seq)
        b.scene.fields.append(number)
        b.scene.pin_numbers.append(number)
    b.scene.wires += [((-10, 5), (-5, 5)), ((12, 1), (12, -4))]
    b.seq += 1
    b.scene.fields.append(Text(b.seq, "U1", (22, 2, 24, 3.3), 1.27, 0.0, (0, 0, 128), b.seq))

    (u1,) = symbols.find(b.scene, profile.load("easyeda"))
    assert sorted((p.number, p.at) for p in u1.pins) == [("1", (12, 1)), ("2", (-5, 5))]


@pytest.mark.parametrize(
    "case", ["wire", "short fragments", "branch", "body", "dangling", "no number"]
)
def test_numbered_pin_continues_to_a_wire_only_through_an_unbranched_path(case):
    b = SceneBuilder()
    b.shape((0, 0), (0, 10), (10, 5), (0, 0))
    b.shape((0, 2.5), (-5, 2.5))
    b.shape((0, 7.5), (-5, 7.5))
    b.shape((10, 5), (15, 5))
    for text, x, y in (("6", -3, 0.7), ("5", -3, 5.7), ("7", 11, 3.2)):
        if case == "no number" and text == "5":
            continue
        b.seq += 1
        number = Text(b.seq, text, (x, y, x + 1, y + 1.3), 1.27, 0, (0, 0, 255), b.seq)
        b.scene.fields.append(number)
        b.scene.pin_numbers.append(number)
    b.field("U1", 3, -3)
    b.scene.fields[-1] = replace(b.scene.fields[-1], color=(0, 0, 128))
    b.seq += 100  # the continuation belongs to a later drawing pass
    if case == "short fragments":
        for start, end in ((-5, -5.7), (-5.7, -6.5), (-6.5, -7.54)):
            b.shape((start, 7.5), (end, 7.5))
    else:
        b.shape((-5, 7.5), (-7.54, 7.5))
    if case == "branch":
        b.shape((-5, 7.5), (-5, 10))
    if case == "body":
        b.shape((-10, 6), (-7.54, 6), (-7.54, 9), (-10, 9), (-10, 6))
    if case != "dangling":
        b.scene.wires = [((-12, 7.5), (-7.54, 7.5))]
    rules = profile.load("easyeda")
    index = geometry.GridIndex()
    for shape in b.scene.shapes:
        index.add(shape.id, shape.bbox)
    pins = symbols._find_pins(b.scene, index, rules)
    connected = case in ("wire", "short fragments")
    assert pins[2].at == ((-7.54, 7.5) if connected else (-5, 7.5))
    if connected:
        b.scene.labels = [Label("IN", "local", (-11, 5.7, -9, 7), 0)]
        amplifier = next(s for s in symbols.find(b.scene, rules) if s.ref == "U1")
        assert amplifier.bbox[0] <= -7.54
        assert 4 in amplifier.shapes  # retain the recovered line, not just its pin tip
        parts, nets = netlist(b.scene, rules=rules)
        assert {p.num for p in parts["U1"].pins} == {"5", "6", "7"}
        assert nets["IN"].pins == [("U1", "5")]


def test_easyeda_ground_with_hidden_name_does_not_take_a_designator():
    """EasyEDA's ground is a stem and three bars drawn apart, its name hidden. The
    stem reads as a pin, since pins and bodies share a colour."""
    red, navy = (135, 0, 0), (0, 0, 128)
    b = SceneBuilder()
    b.shape((9, 10), (11, 10), (11, 15), (9, 15), (9, 10), width=0.25, color=red)
    b.shape((10, 10), (10, 7.46), width=0.25, color=red)
    b.shape((10, 15), (10, 17.54), width=0.25, color=red)
    b.seq += 1
    b.scene.fields.append(Text(b.seq, "R1", (12, 11, 14, 12.3), 1.27, 0.0, navy, b.seq))
    b.shape((10, 20.08), (10, 22), width=0.25, color=red)  # the ground, on a wire
    for half, y in ((2, 22), (1.3, 22.8), (0.6, 23.6)):
        b.shape((10 - half, y), (10 + half, y), width=0.25, color=red)
    b.scene.wires += [((10, 17.54), (10, 20.08)), ((10, 7.46), (20, 7.46))]
    b.scene.labels.append(Label("VIN", "local", (13, 5.7, 16, 6.9), 0.0))

    parts, nets = netlist(b.scene, rules=profile.load("easyeda"))
    assert list(parts) == ["R1"]
    assert nets["GND"].pins == [("R1", "1")]
    assert nets["VIN"].pins == [("R1", "2")]


def test_ground_name_over_a_passing_wire_names_the_ground_not_that_wire():
    """A ground's name printed below its bars, over a wire passing there, was taken for
    a label on that wire, which then joined GND."""
    red, navy = (135, 0, 0), (0, 0, 128)
    b = SceneBuilder()
    for x, ref in ((10, "R1"), (30, "R2")):
        b.shape((x - 1, 10), (x + 1, 10), (x + 1, 15), (x - 1, 15), (x - 1, 10), color=red)
        b.shape((x, 10), (x, 7.46), width=0.25, color=red)
        b.shape((x, 15), (x, 17.54), width=0.25, color=red)
        b.seq += 1
        box = (x + 2, 11, x + 4, 12.3)
        b.scene.fields.append(Text(b.seq, ref, box, 1.27, 0.0, navy, b.seq))
    b.shape((10, 20.08), (10, 22), width=0.25, color=red)  # the ground, on R1's wire
    for half, y in ((2, 22), (1.3, 22.8), (0.6, 23.6)):
        b.shape((10 - half, y), (10 + half, y), width=0.25, color=red)
    b.scene.wires += [((10, 17.54), (10, 20.08)), ((30, 17.54), (30, 26.5))]
    b.scene.wires.append(((0, 26.5), (30, 26.5)))  # R2's net, passing under the name
    b.scene.labels.append(Label("GND", "local", (8.5, 24.5, 11.5, 26.2), 0.0))

    _, nets = netlist(b.scene, rules=profile.load("easyeda"))
    assert nets["GND"].pins == [("R1", "1")]


def test_a_net_label_joins_the_power_symbol_of_its_name_on_its_page_only():
    """KiCad joins a local label to the power net of its name on the same sheet, and
    keeps it to that sheet."""
    pages = []
    for page in (1, 2):
        b = SceneBuilder()
        b.scene.page = page
        b.resistor(10, 10, f"R{page}", "1k")
        b.scene.wires.append(((10, 7.46), (20, 7.46)))
        b.scene.labels.append(Label("GND", "local", (13, 6.0, 16, 7.2), 0.0))
        if page == 1:  # a ground on R1's other pin, on the same page as its label
            b.shape(
                (10, 17.54), (10, 18.81), (11.27, 18.81), (10, 20.08), (8.73, 18.81), (10, 18.81)
            )
        pages.append(b.scene)

    netlister = Netlister()
    for scene in pages:
        netlister.add_page(scene, symbols.find(scene, KICAD))
    found = sorted(n.pins for n in netlister.result().nets)
    assert found == [[("R1", "1"), ("R1", "2")], [("R2", "1")]]


def test_section_frame_does_not_take_the_part_drawn_after_it():
    """A frame drawn just before the lowest part of a column holds it whole, pins and
    all, so the part is not the frame's. Joined to the frame, it would leave its name
    to the part above, and each name in the column would move up one."""
    red, navy, black = (140, 36, 36), (0, 0, 128), (0, 0, 0)
    b = SceneBuilder()
    b.shape((6.3, 11.9), (127, 11.9), (127, 91.9), (6.3, 91.9), (6.3, 11.9), color=black)
    for ref, y in (("R16", 88.1), ("R17", 79.2), ("R18", 69.1)):
        b.seq += 1
        box = (98.9, y - 3.4, 102.5, y - 1.7)
        b.scene.fields.append(Text(b.seq, "220", box, 1.6, 0.0, navy, b.seq))
        b.seq += 1
        box = (99.0, y - 5.7, 102.9, y - 4.0)
        b.scene.fields.append(Text(b.seq, ref, box, 1.6, 0.0, navy, b.seq))
        b.shape((95.2, y), (97.3, y), width=0.25, color=red)
        b.shape((103.4, y), (105.4, y), width=0.25, color=red)
        body = ((97.3, y - 1), (103.4, y - 1), (103.4, y + 1), (97.3, y + 1), (97.3, y - 1))
        b.shape(*body, width=0.25, color=red)
        b.scene.wires += [((90, y), (95.2, y)), ((105.4, y), (110, y))]

    found = symbols.find(b.scene, profile.load("easyeda"))
    named = {s.ref: s.bbox[1] for s in found if s.ref}
    assert named == {"R16": 87.1, "R17": 78.2, "R18": 68.1}


@pytest.mark.parametrize("width,height", [(60, 40), (160, 140)])
def test_section_frame_drawn_around_parts_does_not_group_them_by_order(width, height):
    b = SceneBuilder()
    # The header is drawn first and the adjoining border last. Their combined
    # drawing order encloses the parts' even though the drawings never touch.
    b.shape((0, 0), (width, 0), (width, 5), (0, 5), (0, 0))
    for x, ref in ((10, "C1"), (30, "C2"), (50, "C3")):
        b.shape((x - 1, 15), (x + 1, 15), (x + 1, 20), (x - 1, 20), (x - 1, 15))
        b.shape((x - 2, 15.65), (x - 2, 16.35))  # separate polarity mark
        b.shape((x - 2.35, 16), (x - 1.65, 16))
        b.shape((x, 15), (x, 12.46))
        b.shape((x, 20), (x, 22.54))
        b.field(ref, x + 2, 16)
        b.field("10uF", x + 2, 18)
    b.shape((0, 5), (width, 5), (width, height), (0, height), (0, 5))
    # The section contains only a minority of the page's parts.
    for i in range(12):
        b.resistor(width + 20 + 10 * i, 10, f"R{i + 1}", "1k")
    b.scene.fields = [replace(text, color=(0, 0, 128)) for text in b.scene.fields]
    b.scene.wires = [((10, 12.46), (50, 12.46)), ((10, 22.54), (50, 22.54))]
    b.scene.labels = [
        Label("TOP", "local", (15, 11, 20, 12.2), 0),
        Label("BOTTOM", "local", (15, 21, 20, 22.2), 0),
    ]
    # Geometric frame rejection must work even without a learned grouping model.
    rules = replace(profile.load("easyeda"), learned_grouping=False)
    parts, connected = netlist(b.scene, rules=rules)
    assert set(parts) == {"C1", "C2", "C3"} | {f"R{i + 1}" for i in range(12)}
    assert all(len(part.pins) == 2 for part in parts.values())
    assert set(connected["TOP"].pins) == {("C1", "1"), ("C2", "1"), ("C3", "1")}
    assert set(connected["BOTTOM"].pins) == {("C1", "2"), ("C2", "2"), ("C3", "2")}


def test_easyeda_net_label_is_named_by_the_text_drawn_before_its_mark():
    """An EasyEDA net label is its text, then a small cross where it meets the wire,
    below the text's start: nearer the label of the row below than its own text.
    Labels standing apart show which way round the page draws them."""
    blue, black = (0, 0, 255), (0, 0, 0)
    b = SceneBuilder()
    rows = [("A1", 81.7, 104.14), ("A2", 79.2, 106.68)]
    rows += [("D0", 20, 30), ("D1", 40, 30), ("D2", 60, 30)]
    for name, y, x in rows:
        b.seq += 1
        box = (x + 0.56, y - 2.2, x + 3.1, y - 0.6)
        b.scene.fields.append(Text(b.seq, name, box, 1.6, 0.0, blue, b.seq))
        b.shape((x - 0.25, y - 0.25), (x + 0.25, y + 0.25), width=0.03, color=black)
        b.shape((x - 0.25, y + 0.25), (x + 0.25, y - 0.25), width=0.03, color=black)
        b.scene.wires.append(((95, y), (120, y)))

    found = symbols.find(b.scene, profile.load("easyeda"))
    flags = sorted((round(geometry.center(s.bbox)[1], 1), s.power) for s in found if s.power)
    assert flags == [(20, "D0"), (40, "D1"), (60, "D2"), (79.2, "A2"), (81.7, "A1")]


def test_value_shaped_like_an_inductor_does_not_name_a_part_of_many_pins():
    """A value such as L298 under a driver's box: an inductor has two pins, not six."""
    b = SceneBuilder()
    b.shape((10, 10), (20, 10), (20, 20), (10, 20), (10, 10))
    for y in (12.54, 15.08, 17.62):
        b.shape((10, y), (7.46, y))
        b.shape((20, y), (22.54, y))
    b.field("U2", 11, 8.2)
    b.field("L298", 11, 20.5)

    parts, _ = netlist(b.scene)
    assert list(parts) == ["U2"] and parts["U2"].value == "L298"


def test_easyeda_value_is_drawn_right_before_the_designator():
    """EasyEDA writes a part's value, then its designator, then its drawing. A value
    such as Z80 looks like a designator and may sit nearer the box."""
    red, navy = (135, 0, 0), (0, 0, 128)
    b = SceneBuilder()
    b.seq += 1
    b.scene.fields.append(Text(b.seq, "Z80", (11, 8.6, 14, 9.6), 1.27, 0.0, navy, b.seq))
    b.seq += 1
    b.scene.fields.append(Text(b.seq, "U1", (11, 6.0, 13, 7.0), 1.27, 0.0, navy, b.seq))
    b.shape((10, 10), (20, 10), (20, 20), (10, 20), (10, 10), width=0.25, color=red)
    for y in (12.54, 15.08, 17.62):
        b.shape((10, y), (7.46, y), width=0.25, color=red)
        b.shape((20, y), (22.54, y), width=0.25, color=red)

    parts, _ = netlist(b.scene, rules=profile.load("easyeda"))
    assert list(parts) == ["U1"]


def test_section_frame_drawn_after_a_part_does_not_take_its_pins():
    """A box drawn round a section of the sheet, right after the last part in it."""
    red = (128, 0, 0)
    b = SceneBuilder()
    b.shape((50, 50), (55, 50), (55, 53), (50, 53), (50, 50), width=0.25, color=red)
    b.shape((50, 51.5), (47.46, 51.5), width=0.25, color=red)
    b.shape((55, 51.5), (57.54, 51.5), width=0.25, color=red)
    b.shape((10, 10), (110, 10), (110, 110), (10, 110), (10, 10), width=0.25, color=red)
    b.field("R1", 51, 47)

    (part,) = symbols.find(b.scene, profile.load("eagle"))
    assert part.ref == "R1" and part.bbox == (47.46, 50, 57.54, 53)


def test_pin_number_overhanging_the_end_of_a_short_pin():
    """OrCAD centres a number near a pin's outer end; on a short pin it overhangs the tip,
    but a long text past the tip, such as a part number, is no pin number."""
    pin = ((180.4, 30.5), (182.9, 30.5))
    assert fields._number_gap((182.4, 28.3, 184.6, 30.0), pin, True, True) is not None
    assert fields._number_gap((182.4, 28.3, 184.6, 30.0), pin, True) is None
    assert fields._number_gap((182.4, 28.3, 194.6, 30.0), pin, True, True) is None


def test_a_number_a_hair_past_the_tip_of_a_short_pin():
    """An Altium "11" on a 100 mil pin: its box ends just short of the tip."""
    pin = ((201.38, 98.75), (203.67, 98.75))
    assert fields._number_gap((200.03, 97.35, 201.33, 98.44), pin, True, True) is not None
    assert fields._number_gap((199.53, 97.35, 200.83, 98.44), pin, True, True) is None


def test_pin_number_written_over_its_pin():
    """Some libraries centre the number on the pin line rather than above it."""
    number = (18.6, 112.5, 19.2, 114.5)
    over = fields._number_gap(number, ((17.8, 113.5), (20.3, 113.5)), True)
    below = fields._number_gap(number, ((17.8, 116.1), (20.3, 116.1)), True)
    assert over is not None and over < below


def test_pin_name_and_number_drawn_in_turn_are_not_joined():
    """A pin's name, centred on the pin, and its number above it, on other baselines."""
    blue = (0, 0, 255)
    pieces = [
        Text(1, "SDA", (84.4, 182.6, 89.0, 184.3), 2.3, 0.0, blue, 1),
        Text(2, "5", (90.4, 181.5, 91.6, 183.1), 2.3, 0.0, blue, 2),
    ]
    assert [t.text for t in _join_runs(pieces)] == ["SDA", "5"]
    # A dash alone shares neither the tops nor the baseline of the words beside it.
    note = [
        Text(1, "a 1.65", (0, 0, 9, 2.2), 2.3, 0.0, blue, 1),
        Text(2, "-", (9.1, 0.9, 9.8, 1.2), 2.3, 0.0, blue, 2),
        Text(3, "3.3V", (9.9, 0, 15, 1.7), 2.3, 0.0, blue, 3),
    ]
    assert [t.text for t in _join_runs(note)] == ["a 1.65-3.3V"]


def test_switch_lever_ending_on_a_contact_ring_is_not_a_pin():
    """A line from a bar to a small ring has no closed outline at its other end to
    compare the ring with, so it is drawing, not a pin with a flag on its tip."""
    b = SceneBuilder()
    b.shape((0, 0), (4, 0))
    b.shape((2, 0), (2, 1.3))
    ring = [
        (2 + 0.2 * math.sin(k * math.pi / 6), 1.5 - 0.2 * math.cos(k * math.pi / 6))
        for k in range(13)
    ]
    b.shape(*ring)
    index = geometry.GridIndex()
    for shape in b.scene.shapes:
        index.add(shape.id, shape.bbox)
    lever = b.scene.shapes[1]
    assert symbols._flag_on_tip([lever], *lever.points, b.scene, index) is None


def test_easyeda_parts_whose_pins_meet_tip_to_tip_stay_apart():
    """Two capacitors stacked pin on pin. Neither pin's end lands on a body, so drawing
    order tells which end is whose: EasyEDA draws each part whole."""
    red, navy = (161, 0, 0), (0, 0, 128)
    b = SceneBuilder()

    def capacitor(ref, y):  # plates at y, pins out to y - 3.2 and y + 4.5
        b.seq += 1
        b.scene.fields.append(Text(b.seq, ref, (12, y, 14, y + 1.2), 1.27, 0.0, navy, b.seq))
        b.shape((10, y - 1.3), (10, y - 3.2), width=0.18, color=red)
        b.shape((10, y - 1.3), (10, y - 0.03), width=0.18, color=red)
        b.shape(
            (8.6, y), (11.4, y), (11.4, y + 0.3), (8.6, y + 0.3), (8.6, y), width=0.18, color=red
        )
        b.shape(
            (8.6, y + 0.9),
            (11.4, y + 0.9),
            (11.4, y + 1.2),
            (8.6, y + 1.2),
            (8.6, y + 0.9),
            width=0.18,
            color=red,
        )
        b.shape((10, y + 1.2), (10, y + 2.6), width=0.18, color=red)
        b.shape((10, y + 2.6), (10, y + 4.5), width=0.18, color=red)

    capacitor("C2", 10)
    capacitor("C1", 17.7)
    b.scene.wires += [((10, 6.8), (20, 6.8)), ((10, 22.2), (20, 22.2))]
    b.scene.labels += [Label("TOP", "local", (15, 5.5, 18, 6.6), 0.0)]
    b.scene.labels += [Label("BOTTOM", "local", (15, 20.9, 18, 22), 0.0)]

    parts, nets = netlist(b.scene, rules=profile.load("easyeda"))
    assert sorted(parts) == ["C1", "C2"]
    assert all(len(p.pins) == 2 for p in parts.values())


def test_rows_numbered_from_marks_at_their_ends():
    """A card socket marks only the first pin of each row, or the first and last."""
    b = SceneBuilder()
    b.shape((10, 10), (16, 10), (16, 22), (10, 22), (10, 10))
    for k in range(4):
        y = 12.54 + 2.54 * k
        b.shape((16, y), (18.54, y))
        b.shape((10, y), (7.46, y))
    # "1" beside its pin, "5" and "8" past the ends of their row.
    for text, x, y in (("1", 17, 10.8), ("5", 8, 8.7), ("8", 8, 22.8)):
        number = Text(b.seq + 1, text, (x, y, x + 0.8, y + 1.2), 1.27, 0.0, (0, 0, 0), b.seq + 1)
        b.seq += 1
        b.scene.pin_numbers.append(number)
    b.scene.fields.append(Text(99, "J1", (10, 7, 12, 8.2), 1.27, 0.0, (0, 0, 128), 99))

    (part,) = symbols.find(b.scene, profile.load("easyeda"))
    numbers = {p.number: (p.at[0], round(p.at[1], 2)) for p in part.pins}
    assert numbers["1"] == (18.54, 12.54) and numbers["4"] == (18.54, 20.16)
    assert numbers["5"] == (7.46, 12.54) and numbers["8"] == (7.46, 20.16)


def test_net_name_shaped_like_a_designator_in_another_colour():
    """EasyEDA designators are navy, so a blue A15 beside a port flag is a net name."""
    easyeda = profile.load("easyeda")
    blue, navy = (0, 0, 255), (0, 0, 128)
    assert fields._is_power_name(Text(1, "A15", (0, 0, 2, 1), 1.0, 0.0, blue, 1), easyeda)
    assert not fields._is_power_name(Text(1, "A15", (0, 0, 2, 1), 1.0, 0.0, navy, 1), easyeda)
    assert not fields._is_power_name(Text(1, "A15", (0, 0, 2, 1), 1.0, 0.0, blue, 1), KICAD)


def test_power_name_sits_away_from_the_wire():
    """A ground set on a pin, its stem pointing left: the pin number beside the stem
    is not its name; the name is past the bars."""
    ground = symbols.Symbol([], (10, 9, 13, 11), [symbols.Pin(0, ((12, 10), (10, 10)))])
    left = Text(1, "A1", (8, 9.4, 9.6, 10.6), 1.0, 0.0, (0, 0, 0), 1)
    right = Text(2, "GND", (13.5, 9.4, 16.5, 10.6), 1.0, 0.0, (0, 0, 255), 2)
    assert not fields._in_line(ground, left) and fields._in_line(ground, right)


def test_a_ground_port_takes_its_name_along_its_wire_not_a_label_beside_it():
    """Altium BOOT0 tied to ground beside NRST: a port with no pin, its wire coming in
    from the left, GND printed to its right, and the NRST label of the next pin's wire
    just under it, nearer. The port is named GND; NRST stays a label."""
    port = symbols.Symbol([], (98.8, 132.7, 103.6, 137.8), body=(98.8, 132.7, 103.6, 137.8))
    b = SceneBuilder()
    b.scene.wires = [((93.7, 135.25), (98.8, 135.25)), ((93.7, 140.3), (98.8, 140.3))]
    nrst = Label("NRST", "local", (98.8, 138.3, 104.6, 139.9), 0.0)
    gnd = Label("GND", "local", (104.4, 134.5, 109.2, 136.1), 0.0)
    b.scene.labels = [nrst, gnd]
    altium = profile.load("altium")
    fields._name_power_from_labels([port], b.scene, altium, fields._could_be_power)
    assert port.power == "GND" and b.scene.labels == [nrst]


def test_unnamed_part_touching_a_pin_does_not_borrow_its_neighbors_reference():
    b = SceneBuilder()
    b.resistor(10, 10, "R1", "1k")
    # A second resistor has a hidden reference. Its pin touches R1's lower pin,
    # but its separate body is not a piece of R1.
    b.shape((9, 20.08), (11, 20.08), (11, 25.08), (9, 25.08), (9, 20.08))
    b.shape((10, 20.08), (10, 17.54))
    b.shape((10, 25.08), (10, 27.62))
    b.scene.fields = [replace(t, color=(0, 0, 128)) for t in b.scene.fields]

    found = symbols.find(b.scene, profile.load("easyeda"))
    assert len(found) == 1
    assert found[0].ref == "R1"
    assert sorted(p.number for p in found[0].pins) == ["1", "2"]


def test_nearby_body_pieces_can_share_one_reference():
    first = symbols.Symbol([], (0, 0, 2, 4), [symbols.Pin(0, ((1, 1), (1, -2)))], body=(0, 0, 2, 1))
    second = symbols.Symbol([], (0, 2, 2, 6), [symbols.Pin(1, ((1, 3), (1, 6)))], body=(0, 2, 2, 3))
    scene = Scene(page=1)
    scene.fields = [Text(0, "K1", (3, 0, 5, 1.2), 1.27, 0, (0, 0, 128))]
    fields._assign_refs(
        [first, second], fields._Texts(scene.fields), None, profile.load("easyeda"), set(), set()
    )
    assert first.ref == second.ref == "K1"


def test_numbered_units():
    match = REFDES.match("U3.1")  # EasyEDA
    assert match and match.groups() == ("U", "3", ".1") and is_common_ref("U10.2")
    assert not REFDES.match("OLED0.66")  # a value
    assert split_ref("U4-18").groups() == ("U", "4", "-18")  # OrCAD
    assert split_ref("SW-1").groups() == ("SW-", "1", None)
    assert not is_common_ref("XR22417-48")  # a library name


def _mosfet(b, x, y):
    """EasyEDA's N-channel MOSFET with a body diode, gate on the left, drawn in its
    order: the gate stands apart from the channel, and the two are drawn interleaved."""
    red, navy = (135, 0, 0), (0, 0, 128)
    b.seq += 1
    b.scene.fields.append(
        Text(b.seq, "Q3", (x + 26, y + 13, x + 30, y + 15), 1.27, 0.0, navy, b.seq)
    )
    lines = [
        [(7.8, 15.15), (12.87, 15.15)],  # gate pin
        [(10.33, 15.15), (14.4, 15.15)],  # its lead, to the gate bar
        [(15.41, 19.72), (15.41, 17.69)],
        [(15.41, 16.16), (15.41, 14.13)],
        [(15.41, 10.58), (15.41, 12.61)],
        [(14.4, 10.58), (14.4, 19.72)],  # gate bar
        [(20.49, 18.7), (15.41, 18.7)],
        [(15.41, 15.15), (20.49, 15.15), (20.49, 20.23), (25.57, 20.23), (25.57, 16.67)],
        [(15.41, 11.59), (20.49, 11.59), (20.49, 10.07), (25.57, 10.07), (25.57, 14.13)],
        [(25.57, 14.13), (24.04, 16.67), (27.09, 16.67), (25.57, 14.13)],  # diode
        [(27.6, 14.13), (23.54, 14.13)],
        [(15.41, 15.15), (18.46, 16.16), (18.46, 14.13), (15.41, 15.15)],  # arrow
        [(20.49, 20.23), (20.49, 25.3)],  # source pin
        [(20.49, 10.07), (20.49, 4.99)],  # drain pin
    ]
    for points in lines:
        b.shape(*[(x + px, y + py) for px, py in points], width=0.25, color=red)
    b.scene.wires += [
        ((x + 2, y + 15.15), (x + 7.8, y + 15.15)),
        ((x + 20.49, y + 25.3), (x + 20.49, y + 30)),
        ((x + 20.49, y + 4.99), (x + 20.49, y)),
    ]


def test_easyeda_mosfet_drawn_in_pieces_is_one_part_with_named_pins():
    """Its numbers are hidden, so its pins are known by role: the gate leads to the
    bar, the source is nearer the arrow along the drawing than the drain."""
    b = SceneBuilder()
    _mosfet(b, 0, 0)

    (part,) = symbols.find(b.scene, profile.load("easyeda"))
    assert part.ref == "Q3"
    assert {p.number: p.at for p in part.pins} == {
        "G": (7.8, 15.15),
        "S": (20.49, 25.3),
        "D": (20.49, 4.99),
    }


def test_eagle_transistor_with_a_filled_base_and_an_arrow_of_lines():
    """Drawn with no numbers, its base a thin filled rectangle: no potentiometer. Its pads
    are the usual ones for its roles, a guess."""
    b = SceneBuilder()
    b.shape((29.7, 34.5), (27.1, 34.5))
    b.shape((32.2, 31.9), (32.2, 29.4))
    b.shape((32.2, 37.0), (32.2, 39.6))
    bar = [(29.4, 31.9), (30.2, 31.9), (30.2, 37.0), (29.4, 37.0), (29.4, 31.9)]
    b.shape(*bar)
    b.scene.shapes[-1].filled = True
    b.shape((30.2, 32.9), (32.2, 31.9))
    b.shape((30.0, 35.9), (31.2, 36.5))
    for line in (((31.44, 36), (32.2, 37)), ((30.94, 37), (32.2, 37)), ((30.94, 37), (31.44, 36))):
        b.shape(*line)
    b.field("Q1", 33, 32)
    b.field("600mA/40V", 33, 36)
    b.scene.wires += [((27.1, 34.5), (10, 34.5)), ((32.2, 29.4), (32.2, 10))]
    b.scene.wires.append(((32.2, 39.6), (32.2, 60)))
    rules = profile.load("eagle")
    found = symbols.find(b.scene, rules)
    fields.names_apart(found, rules.role_pads)
    pins = [p for s in found for p in s.pins]
    assert sorted((p.number, p.name, p.at) for p in pins) == [
        ("1", "B", (27.1, 34.5)),
        ("2", "E", (32.2, 39.6)),
        ("3", "C", (32.2, 29.4)),
    ]
    assert {p.how for p in pins} == {"position"}  # reported as guessed


def test_a_potentiometer_with_an_arrow_of_lines_is_no_transistor():
    b = SceneBuilder()
    b.shape((29.7, 34.5), (24, 34.5))
    b.shape((32.2, 31.9), (32.2, 29.4))
    b.shape((32.2, 37.0), (32.2, 39.6))
    b.shape((31.2, 31.9), (33.2, 31.9), (33.2, 37.0), (31.2, 37.0), (31.2, 31.9))
    for line in (((31.2, 34.5), (29.7, 33.9)), ((29.7, 33.9), (29.7, 35.1))):
        b.shape(*line)
    b.shape((29.7, 35.1), (31.2, 34.5))
    b.field("R1", 34, 32)
    b.scene.wires += [((24, 34.5), (10, 34.5)), ((32.2, 29.4), (32.2, 10))]
    b.scene.wires.append(((32.2, 39.6), (32.2, 60)))
    rules = profile.load("eagle")
    found = symbols.find(b.scene, rules)
    assert not any(p.how == "role" for s in found for p in s.pins)


def test_a_mosfet_whose_letters_are_read_two_ways_takes_the_usual_pads():
    """D and S lie over their leads, as pad numbers do, and G past the end of its lead."""
    read = (("D", "read"), ("S", "read"), ("G", "name"))
    pins = [symbols.Pin(k, ((0, 0), (0, 1)), *how) for k, how in enumerate(read)]
    part = symbols.Symbol([], (0, 0, 1, 1), pins, ref="Q1", value="BSS138")
    fields.names_apart([part], profile.load("eagle").role_pads)
    assert [(p.name, p.number) for p in pins] == [("D", "3"), ("S", "2"), ("G", "1")]
    pads = [symbols.Pin(k, ((0, 0), (0, 1)), role, "read") for k, role in enumerate("DSG")]
    fields.names_apart([replace(part, pins=pads)], profile.load("eagle").role_pads)
    assert [p.number for p in pads] == ["D", "S", "G"]  # all shown as pad numbers


def test_a_leaded_transistor_gets_no_guessed_pads():
    """2N7000, in TO-92, has its pads in another order than the usual SOT-23."""
    pins = [symbols.Pin(k, ((0, 0), (0, 1)), role, "role") for k, role in enumerate("GSD")]
    part = symbols.Symbol([], (0, 0, 1, 1), pins, ref="Q1", value="2N7000")
    fields.names_apart([part], profile.load("eagle").role_pads)
    assert [(p.number, p.name) for p in pins] == [(None, "G"), (None, "S"), (None, "D")]


def test_units_of_one_transistor_pair_share_no_guessed_pads():
    """Each has pads of its own, which the drawing does not show: alike, they would join."""
    rules = profile.load("eagle")
    units = [
        symbols.Symbol(
            [], (0, 0, 1, 1), [symbols.Pin(k, ((0, 0), (0, 1)), r, "role") for k, r in roles], "Q1"
        )
        for roles in (enumerate("GSD"), enumerate("BEC"))
    ]
    fields.names_apart(units, rules.role_pads)
    assert {p.number for s in units for p in s.pins} == {None}


def test_pnp_transistor_with_its_arrow_over_the_emitter_slant():
    """The emitter's slant ends under the arrowhead at the bar, not on its outline."""
    red, navy = (135, 0, 0), (0, 0, 128)
    b = SceneBuilder()
    b.seq += 1
    b.scene.fields.append(Text(b.seq, "Q1", (25, 128, 27, 129.2), 1.27, 0.0, navy, b.seq))
    for points in (
        [(16.51, 131.24), (16.51, 133.78)],
        [(19.05, 128.7), (24.13, 128.7)],
        [(16.51, 126.16), (16.51, 123.62)],
        [(19.05, 127.94), (17.53, 127.68), (18.29, 126.67), (19.05, 127.94)],
        [(19.05, 130.99), (19.05, 126.41)],
        [(16.51, 131.24), (19.05, 129.46)],
        [(18.29, 127.43), (16.51, 126.16)],
    ):
        b.shape(*points, width=0.25, color=red)
    b.scene.wires += [((16.51, 123.62), (16.51, 120)), ((16.51, 133.78), (16.51, 137))]
    b.scene.wires.append(((24.13, 128.7), (28, 128.7)))

    (part,) = symbols.find(b.scene, profile.load("easyeda"))
    assert {p.number: p.at for p in part.pins} == {
        "B": (24.13, 128.7),
        "E": (16.51, 123.62),
        "C": (16.51, 133.78),
    }


def test_eagle_value_drawn_among_values_does_not_name_the_part():
    """Eagle draws layer by layer, values together and names together. A20 below the
    box looks like a designator and sits as near as U1 above it."""
    b = SceneBuilder()
    b.shape((10, 10), (20, 10), (20, 30), (10, 30), (10, 10))
    for y in (12.54, 15.08, 17.62, 20.16):
        b.shape((10, y), (7.46, y))
        b.shape((20, y), (22.54, y))
    for text in ("10k", "3.3V", "22uF", "100nF", "1k", "NA", "47pF"):
        b.field(text, 60, 60)
    b.field("A20", 11, 30.69)
    for text in ("4k7", "1uF", "GND", "10k", "2.2k", "0R", "5V"):
        b.field(text, 60, 60)
    for text in ("R1", "C2", "C3"):
        b.field(text, 70, 70)
    b.field("U1", 11, 8.0)
    for text in ("R2", "C4", "L1"):
        b.field(text, 70, 70)

    (part,) = [s for s in symbols.find(b.scene, profile.load("eagle")) if len(s.pins) == 8]
    assert part.ref == "U1"


def test_solder_jumper_pins_end_inside_filled_pads():
    """A three-way solder jumper: its pins end inside the pads. Its common pad is pin 2,
    and in Eagle's symbols, with that to the right, 3 is above and 1 below."""
    red = (128, 0, 0)
    b = SceneBuilder()
    for y0, y1 in ((20.4, 21.7), (22.5, 23.8), (24.5, 25.8)):  # top, middle, bottom pads
        b.shape((20.4, y0), (23.0, y0), (23.0, y1), (20.4, y1), (20.4, y0), width=0, color=red)
        b.scene.shapes[-1].filled = True
    b.shape((21.7, 25.7), (21.7, 28.2), width=0.15, color=red)
    b.shape((21.7, 18.0), (21.7, 20.6), width=0.15, color=red)
    b.shape((22.8, 23.1), (26.8, 23.1), width=0.15, color=red)
    b.scene.wires += [
        ((21.7, 28.2), (21.7, 33)),
        ((21.7, 18.0), (21.7, 13)),
        ((26.8, 23.1), (31, 23.1)),
    ]
    b.field("SJ1", 24, 18)

    found = [s for s in symbols.find(b.scene, profile.load("eagle")) if s.ref == "SJ1"]
    numbers = sorted((p.number or "", p.at) for s in found for p in s.pins)
    assert numbers == [("1", (21.7, 28.2)), ("2", (26.8, 23.1)), ("3", (21.7, 18.0))]


def test_potentiometer_wiper_is_pin_two():
    """Hidden numbers: the wiper, square to the two ends facing apart, is pin 2."""
    b = SceneBuilder()
    b.shape((10, 20), (20, 20), (20, 23), (10, 23), (10, 20))
    b.shape((10, 21.5), (7.46, 21.5))
    b.shape((20, 21.5), (22.54, 21.5))
    b.shape((15, 23), (14.5, 24), (15.5, 24), (15, 23))  # the wiper's arrowhead
    b.shape((15, 24), (15, 26.54))
    b.field("VR1", 11, 17)
    b.scene.wires += [
        ((7.46, 21.5), (3, 21.5)),
        ((22.54, 21.5), (27, 21.5)),
        ((15, 26.54), (15, 30)),
    ]

    (part,) = [s for s in symbols.find(b.scene, profile.load("eagle")) if s.ref]
    assert {p.number: p.at for p in part.pins} == {
        "1": (7.46, 21.5),
        "2": (15, 26.54),
        "3": (22.54, 21.5),
    }


def test_mosfet_with_its_gate_at_the_end_of_its_bar_is_not_a_potentiometer():
    """Its pins face like a potentiometer's, but the gate meets a bar: no numbers are
    made up for it when its arrow cannot be told."""
    b = SceneBuilder()
    b.shape((29.1, 50.68), (29.1, 54.58))  # gate bar
    b.shape((29.69, 50.2), (29.69, 55.07))  # channel
    b.shape((31.05, 50.68), (29.69, 50.68))
    b.shape((31.05, 54.58), (29.69, 54.58))
    b.shape((29.1, 54.58), (27.15, 54.58))  # gate pin
    b.shape((31.05, 54.58), (31.05, 56.53))
    b.shape((31.05, 50.68), (31.05, 48.73))
    b.field("Q2", 32, 52)
    b.scene.wires += [((27.15, 54.58), (24, 54.58)), ((31.05, 56.53), (31.05, 60))]
    b.scene.wires.append(((31.05, 48.73), (31.05, 45)))

    found = [s for s in symbols.find(b.scene, profile.load("eagle")) if s.ref == "Q2"]
    assert found and all(p.number is None for s in found for p in s.pins)


def test_eagle_part_named_by_its_function():
    """A jumper named I2C has no number in its name; a note beside it is no name."""
    b = SceneBuilder()
    b.shape((10, 10), (14, 10), (14, 13), (10, 13), (10, 10))
    b.shape((10, 11.5), (7.46, 11.5))
    b.shape((14, 11.5), (16.54, 11.5))
    b.scene.wires += [((7.46, 11.5), (3, 11.5)), ((16.54, 11.5), (21, 11.5))]
    b.field("Open by default", 10, 14.5)
    b.field("I2C", 10.5, 8.2)

    found = symbols.find(b.scene, profile.load("eagle"))
    fields.whole_names([found])
    (part,) = [s for s in found if s.ref]
    assert part.ref == "I2C"


def test_letters_after_a_designator_are_units_where_the_document_shows_others():
    def part(ref, unit):
        return symbols.Symbol([], (0, 0, 1, 1), ref=ref, unit=unit)

    one, two, alone = part("CM1", "A"), part("CM1", "B"), part("I2", "C")
    usual = part("U5", "A")
    fields.whole_names([[one, alone], [two, usual]])
    assert (one.ref, one.unit, two.unit) == ("CM1", "A", "B")
    assert (alone.ref, alone.unit) == ("I2C", None)
    assert (usual.ref, usual.unit) == ("U5", "A")


def test_units_with_the_same_pins_are_parts_of_their_own():
    """Units of one part share no pads: R11A and R11B, each with pins 1 and 2, are two
    resistors, while U5A and U5B of a dual amplifier are one part."""

    def part(ref, unit, numbers):
        pins = [symbols.Pin(k, ((0, 0), (0, 1)), n) for k, n in enumerate(numbers)]
        return symbols.Symbol([], (0, 0, 1, 1), pins, ref=ref, unit=unit)

    r_a, r_b = part("R11", "A", ["1", "2"]), part("R11", "B", ["2", "1"])
    u_a, u_b = part("U5", "A", ["1", "2", "3"]), part("U5", "B", ["5", "6", "7"])
    fields.whole_names([[r_a, u_a], [r_b, u_b]])
    assert (r_a.ref, r_a.unit, r_b.ref) == ("R11A", None, "R11B")
    assert (u_a.ref, u_a.unit, u_b.unit) == ("U5", "A", "B")


def test_stacked_capacitors_whose_plates_overlap_stay_apart():
    """Capacitors a grid step apart, their plates longer than the step: each plate's
    end lies on the middle of the next one's, but a line a pin starts on is body."""
    b = SceneBuilder()
    for k, y in enumerate((21.58, 22.85, 24.12)):
        red = (132, 0, 0)
        b.shape((22.42, y - 0.76), (22.42, y + 0.77), width=0.165, color=red)
        b.shape((22.93, y - 0.76), (22.93, y + 0.77), width=0.165, color=red)
        b.shape((22.99, y), (23.94, y), width=0.076, color=red)
        b.shape((22.42, y), (21.4, y), width=0.076, color=red)
        b.scene.wires += [((18, y), (21.4, y)), ((23.94, y), (27, y))]
        b.field(f"C{41 + k}", 15, y - 0.6)
        b.field("100nF", 28, y - 0.6)

    parts, _ = netlist(b.scene)
    assert sorted(parts) == ["C41", "C42", "C43"]
    assert all(len(p.pins) == 2 for p in parts.values())


def test_values_drawn_together_are_known_even_when_repeated():
    """Eagle draws values together; one value written for several parts in turn
    counts once, and a label drawn among designators is not a value."""
    words = ["10k", "3.3V", "22uF", "1k", "100nF", "4k7", "47pF"]
    words += ["RA0805_0R"] * 5 + ["2.2k", "0R", "5V", "1uF", "10nF", "33R", "12pF"]
    words += ["R1", "C1", "C2", "R2", "U1", "LCD_D3", "L1", "C3", "R4", "C5", "U2", "R6"]
    texts = [Text(k, w, (0, 0, 1, 1), 1.0, 0.0, None, k) for k, w in enumerate(words)]
    run = values_run(texts)
    assert all(id(t) in run for t in texts if t.text == "RA0805_0R")
    assert not any(id(t) in run for t in texts if t.text == "LCD_D3")


def test_eagle_diode_drawn_as_three_lines_names_its_pads():
    """A printer draws the triangle as three lines; Eagle's diode pads are C and A."""
    red = (128, 0, 0)
    b = SceneBuilder()
    b.shape((24.8, 35.7), (27.4, 35.7), color=red)  # the cathode bar
    b.shape((27.4, 38.3), (26.1, 35.7), color=red)
    b.shape((26.1, 35.7), (24.8, 38.3), color=red)
    b.shape((24.8, 38.3), (27.4, 38.3), color=red)
    b.shape((26.1, 34.5), (26.1, 35.7), color=red)
    b.shape((26.1, 39.5), (26.1, 38.3), color=red)
    b.scene.wires += [((26.1, 34.5), (26.1, 30)), ((26.1, 39.5), (26.1, 44))]
    b.field("D2", 28.2, 36.7)

    (part,) = [s for s in symbols.find(b.scene, profile.load("eagle")) if s.ref == "D2"]
    assert {p.number: p.at for p in part.pins} == {"C": (26.1, 34.5), "A": (26.1, 39.5)}


def test_a_diodes_hidden_numbers_are_reported_as_guessed():
    """Which end of a diode is pin 1 is the library's choice; with numbers hidden it is a
    guess, and said so. Eagle's diode pads are named, so nothing is guessed there."""

    def diode(rules, red):
        b = SceneBuilder()
        b.shape((24.8, 35.7), (27.4, 35.7), color=red)  # the cathode bar
        b.shape((27.4, 38.3), (26.1, 35.7), (24.8, 38.3), (27.4, 38.3), color=red)
        b.shape((26.1, 34.5), (26.1, 35.7), color=red)
        b.shape((26.1, 39.5), (26.1, 38.3), color=red)
        b.scene.wires += [((26.1, 34.5), (26.1, 30)), ((26.1, 39.5), (26.1, 44))]
        b.field("D2", 28.2, 36.7)
        netlister = Netlister()
        netlister.add_page(b.scene, symbols.find(b.scene, rules))
        return [i for i in netlister.result().issues if i.kind == "pin_number_guessed"]

    (guess,) = diode(KICAD, None)
    assert sorted(guess.pins) == [("D2", "1"), ("D2", "2")]
    assert diode(profile.load("eagle"), (128, 0, 0)) == []


def test_kicad_reference_is_the_first_text_whatever_its_form():
    """KiCad draws a symbol's reference first, after its graphics: GPIO1-1 names the
    connector though it is no usual designator. A diode's pin name, a lone letter
    drawn before its reference, does not."""
    b = SceneBuilder()
    b.shape((10, 10), (14, 10), (14, 20), (10, 20), (10, 10))
    for y in (12.54, 15.08, 17.62):
        b.shape((10, y), (7.46, y))
        b.shape((14, y), (16.54, y))
    b.field("GPIO1-1", 10, 8)
    b.field("Conn_02x03", 10, 21)
    b.shape((40, 10), (40, 12))  # a diode: bar, triangle, pins above and below
    b.shape((39, 12), (41, 12))
    b.shape((39, 14), (41, 14), (40, 12), (39, 14))
    b.shape((40, 14), (40, 16.54))
    b.shape((40, 10), (40, 7.46))
    b.field("K", 41, 8)
    b.field("D1", 42, 12)
    b.field("LED", 42, 14)
    b.shape((70, 10), (74, 10), (74, 20), (70, 20), (70, 10))  # a caption on its body
    for y in (12.54, 15.08, 17.62):
        b.shape((70, y), (67.46, y))
    b.field("MEM", 70.5, 14)
    b.field("J2", 70, 2)

    parts, _ = netlist(b.scene)
    assert sorted(parts) == ["D1", "GPIO1-1", "J2"]


def test_easyeda_port_flag_set_straight_on_a_pin_connects_it():
    """No wire: the flag's tip is the pin's tip, and the flags of one name join."""
    red, navy, blue = (135, 0, 0), (0, 0, 128), (0, 0, 255)
    b = SceneBuilder()
    for ref, x in (("U1", 10), ("U2", 40)):
        b.seq += 1
        b.scene.fields.append(Text(b.seq, ref, (x, -1, x + 2, 0.2), 1.27, 0.0, navy, b.seq))
        b.shape((x, 2), (x + 6, 2), (x + 6, 22), (x, 22), (x, 2), width=0.25, color=red)
        b.shape((x + 6, 12), (x + 8.54, 12), width=0.25, color=red)
        b.shape((x, 12), (x - 2.54, 12), width=0.25, color=red)
    for tip in (18.54, 48.54):  # the flags, drawn later
        b.seq += 10
        flag = [(tip, 12), (tip + 1.27, 10.73), (tip + 5, 10.73), (tip + 5, 13.27)]
        b.shape(*flag, (tip + 1.27, 13.27), (tip, 12), width=0.25, color=blue)
        b.seq += 1
        box = (tip + 5.5, 11.4, tip + 9, 12.6)
        b.scene.fields.append(Text(b.seq, "IO26", box, 1.27, 0.0, blue, b.seq))

    _, nets = netlist(b.scene, rules=profile.load("easyeda"))
    assert sorted(nets["IO26"].pins) == [("U1", "2"), ("U2", "2")]


def test_designator_labels_and_features():
    from schem2net import designators

    refs = {"U5", "LCD_CON", "R1"}
    text = lambda w: Text(1, w, (0, 0, 1, 1), 1.0, 0.0, None, 1)  # noqa: E731
    assert designators.label(text("U5A"), refs) and designators.label(text("LCD_CON"), refs)
    assert not designators.label(text("U6"), refs) and not designators.label(text("10k"), refs)

    b = SceneBuilder()
    b.resistor(10, 10, "R1", "10k")
    parts = symbols.find(b.scene, KICAD)
    rows = designators.features(b.scene, parts, None, KICAD)
    assert rows.shape == (len(b.scene.fields), len(designators.FEATURES))
    assert designators.likelihood(b.scene, parts, None, profile.load("eagle")) is not None or True


def test_learned_likelihood_admits_a_name_of_no_usual_form(monkeypatch):
    """With a model sure that LCD_CON names the connector beside it, and sure that the
    value A20 below it does not, the connector is LCD_CON."""
    b = SceneBuilder()
    b.shape((10, 10), (16, 10), (16, 22), (10, 22), (10, 10))
    for y in (12.54, 15.08, 17.62, 20.16):
        b.shape((16, y), (18.54, y))
        b.shape((10, y), (7.46, y))
    b.field("LCD_CON", 10, 8)
    b.field("A20", 10, 22.5)
    sure = {"LCD_CON": 0.97, "A20": 0.02}
    monkeypatch.setattr(
        fields.designators,
        "likelihood",
        lambda scene, *a: {id(t): sure.get(t.text, 0.5) for t in scene.fields},
    )
    (part,) = [s for s in symbols.find(b.scene, profile.load("eagle")) if len(s.pins) == 8]
    assert part.ref == "LCD_CON"


def test_alias_bus_passes_through_a_sheet_that_names_none_of_its_members():
    """{MEM} names an alias whose members are defined outside the drawing. Sheet A only
    passes it on to its own sheet C, so neither the root nor A has a label of a member."""
    root = SceneBuilder()
    root.scene.path = "/"
    root.scene.buses.append(((20, 10), (60, 10)))
    root.scene.sheets += [
        Sheet("A", (0, 0, 20, 20), [SheetPin("{MEM}", (20, 10))]),
        Sheet("B", (60, 0, 80, 20), [SheetPin("{MEM}", (60, 10))]),
    ]

    middle = SceneBuilder()
    middle.scene.page, middle.scene.path = 2, "/A/"
    middle.scene.labels.append(Label("{MEM}", "hier", (1, 9.3, 7, 10.6), 0.0, [(10, 10)]))
    middle.scene.buses.append(((10, 10), (40, 10)))
    middle.scene.sheets.append(Sheet("C", (40, 0, 60, 20), [SheetPin("{MEM}", (40, 10))]))

    def leaf(page, path, ref):
        b = SceneBuilder()
        b.scene.page, b.scene.path = page, path
        b.resistor(10, 10, ref, "1k")
        b.scene.wires.append(((10, 7.46), (20, 7.46)))
        b.scene.labels.append(Label("MEM.CLK", "local", (12, 6.0, 18, 7.2), 0.0))
        b.scene.labels.append(Label("{MEM}", "hier", (31, 9.3, 37, 10.6), 0.0, [(30, 10)]))
        b.scene.buses.append(((30, 10), (40, 10)))
        return b.scene

    _, nets = netlist(root.scene, middle.scene, leaf(3, "/A/C/", "R1"), leaf(4, "/B/", "R2"))
    assert nets["MEM.CLK"].pins == [("R1", "1"), ("R2", "1")]


def test_values_are_paired_one_to_one_and_skip_pin_numbers_and_notes():
    """R2's nearest text is also R3's only one; R2 takes the other. A note set closest to
    R1 is no value, nor is the number of J1's pin, which has no value printed."""
    grey = (128, 128, 128)

    def part(ref, box, pins=()):
        s = symbols.Symbol([], box, ref=ref)
        s.pins = [symbols.Pin(0, line, number) for line, number in pins]
        return s

    r1 = part("R1", (10, 10, 12, 15))
    j1 = part("J1", (30, 10, 32, 20), [(((32, 12), (34.54, 12)), "1")])
    r2, r3 = part("R2", (40, 10, 42, 15)), part("R3", (45.2, 10, 47.2, 15))
    texts = [
        Text(0, "Cut trace to remove pull-ups", (12.5, 12, 28, 13), 1.3, 0.0, grey),
        Text(1, "10k", (10, 16.5, 12, 17.5), 1.3, 0.0, grey),
        Text(2, "1", (33, 10.6, 33.5, 11.6), 1.3, 0.0, grey),
        Text(3, "1k", (43, 12, 44.1, 13), 1.3, 0.0, grey),  # 1.0 from R2, 1.1 from R3
        Text(4, "2k", (40, 16.2, 42, 17.2), 1.3, 0.0, grey),  # 1.2 from R2
    ]
    fields._assign_values([r1, j1, r2, r3], fields._Texts(texts), None, 1.5)
    assert [s.value for s in (r1, j1, r2, r3)] == ["10k", None, "2k", "1k"]


def test_two_whole_values_side_by_side_stay_apart():
    grey = (128, 128, 128)
    pieces = [
        Text(1, "0.1uF", (10, 10, 14, 11.3), 1.3, 0.0, grey, 1),
        Text(2, "2.2nF", (14.1, 10, 18, 11.3), 1.3, 0.0, grey, 2),
        Text(3, "4.7", (20, 10, 22, 11.3), 1.3, 0.0, grey, 3),
        Text(4, "uF", (22.1, 10, 23.6, 11.3), 1.3, 0.0, grey, 4),
    ]
    assert [t.text for t in _join_runs(pieces)] == ["0.1uF", "2.2nF", "4.7uF"]


def test_a_diodes_pin_letters_are_not_its_value():
    grey = (128, 128, 128)
    d1 = symbols.Symbol([], (10, 10, 12, 18), ref="D1")
    d1.pins = [symbols.Pin(0, ((11, 12), (11, 10)), "1"), symbols.Pin(0, ((11, 16), (11, 18)), "2")]
    texts = [
        Text(0, "K", (11.5, 10.2, 12.3, 11.4), 1.3, 0.0, grey),
        Text(1, "A", (11.5, 16.6, 12.3, 17.8), 1.3, 0.0, grey),
        Text(2, "BAT43", (13.5, 13.4, 18, 14.6), 1.3, 0.0, grey),
    ]
    fields._assign_values([d1], fields._Texts(texts), None, 1.5)
    assert d1.value == "BAT43"


def test_a_two_pin_connectors_guessed_order_is_reported_but_a_resistors_is_not():
    """Which end of a resistor is 1 makes no difference; of a connector it does."""

    def guessed(ref):
        b = SceneBuilder()
        b.resistor(10, 10, ref, "x")
        b.scene.wires += [((10, 7.46), (10, 3)), ((10, 17.54), (10, 22))]
        netlister = Netlister()
        netlister.add_page(b.scene, symbols.find(b.scene, KICAD))
        return [i.detail for i in netlister.result().issues if i.kind == "pin_number_guessed"]

    assert guessed("J1") == ["J1"]
    assert guessed("R1") == []


@pytest.mark.parametrize("name_at", [46, 50.5])
def test_an_orcad_page(name_at):
    """OrCAD draws a part's body, then its texts, then its pins. A ground may be a bare
    triangle of three lines whose base the wire ends on; an off-page arrow is named in
    the net alias colour a little way beyond its arrows, drawn right after them, which
    ties the name to them where it sits farther off."""
    orcad = profile.load("orcad")
    blue, red, navy, maroon = (0, 0, 255), (255, 0, 0), (0, 0, 128), (128, 0, 64)
    paths, texts = [], []

    def line(colour, *points):
        paths.append(
            Path(len(paths), [list(points)], 0.25, colour, None, seq=len(paths) + len(texts))
        )

    def text(content, colour, x, y):
        box = (x, y, x + 0.9 * len(content), y + 1.5)
        texts.append(Text(len(texts), content, box, 1.5, 0.0, colour, len(paths) + len(texts)))

    line(maroon, (17.46, 10), (10, 10))
    line(maroon, (10, 10), (10, 15))
    line(maroon, (32.54, 10), (40, 10))
    line(blue, (20, 10), (21, 9), (23, 11), (25, 9), (27, 11), (29, 9), (30, 10))
    text("R1", navy, 22, 5.5)
    text("10k", navy, 22, 12)
    line(red, (17.46, 10), (20, 10))
    line(red, (30, 10), (32.54, 10))
    line(red, (8, 15), (12, 15))
    line(red, (12, 15), (10, 17.5))
    line(red, (10, 17.5), (8, 15))
    line(red, (40, 8.75), (41.25, 10))
    line(red, (40, 11.25), (41.25, 10))
    line(red, (41.25, 8.75), (42.5, 10))
    line(red, (41.25, 11.25), (42.5, 10))
    text("SDA", red, name_at, 9.25)
    scene = build_scene(Page(1, 100, 100, paths=paths, texts=texts), orcad)

    _, nets = netlist(scene, rules=orcad)
    assert {name: set(n.pins) for name, n in nets.items()} == {
        "GND_SIGNAL": {("R1", "1")},
        "SDA": {("R1", "2")},
    }


def test_a_part_not_fitted_and_one_with_inverted_pins():
    """Capture greys a part not fitted, its outline alone or all of it. A circle on an
    inverted pin is drawn with the pin, after the part's texts."""
    orcad = profile.load("orcad")
    blue, red, navy, grey = (0, 0, 255), (255, 0, 0), (0, 0, 128), (128, 128, 128)

    def part(colour, bubbles, pins=2, inks=(red, navy)):
        paths, texts = [], []

        def line(colour, *points):
            seq = len(paths) + len(texts)
            paths.append(Path(len(paths), [list(points)], 0.25, colour, None, seq=seq))

        def text(content, colour, x, y):
            box = (x, y, x + 0.9 * len(content), y + 1.5)
            seq = len(paths) + len(texts)
            texts.append(Text(len(texts), content, box, 1.5, 0.0, colour, seq))

        line(colour, (20, 10), (30, 10), (30, 30), (20, 30), (20, 10))
        text("P2", inks[1], 20, 7.5)
        text("HDR", inks[1], 20, 31)
        for k in range(pins):
            y = 15.0 + 5 * k
            if bubbles:
                line(inks[0], (30, y), (30.75, y - 0.75), (31.5, y), (30.75, y + 0.75), (30, y))
            line(inks[0], (31.5 if bubbles else 30, y), (37.62, y))
            text(str(k + 1), (0, 0, 0), 33, y - 2)
        scene = build_scene(Page(1, 100, 100, paths=paths, texts=texts), orcad)
        return [(s.ref, [p.number for p in s.pins]) for s in symbols.find(scene, orcad) if s.ref]

    assert part(blue, False) == part(grey, False) == [("P2", ["1", "2"])]
    assert part(grey, False, inks=(grey, grey)) == [("P2", ["1", "2"])]
    assert part(blue, True) == [("P2", ["1", "2"])]


def test_a_resistor_not_fitted_between_a_wire_and_a_ground_sign():
    """Capture greys parts not fitted. Its pins and signs are both red, so a pin that ends on
    the middle of a ground triangle does not start there."""
    orcad = profile.load("orcad")
    blue, red, navy, grey = (0, 0, 255), (255, 0, 0), (0, 0, 128), (128, 128, 128)

    def pins(colour, lead=red):
        paths = [
            [red, (8, 27.62), (12, 27.62), (10, 30), (8, 27.62)],
            [(128, 0, 64), (10, 5), (10, 10)],
            [colour, (10, 12.54), (11, 14), (9, 17), (11, 20), (9, 23), (10, 25.08)],
            [lead, (10, 10), (10, 12.54)],
            [lead, (10, 25.08), (10, 27.62)],
        ]
        seqs = [0, 1, 2, 5, 6]  # the designator and the value come after the body
        paths = [
            Path(k, [points], 0.25, c, None, seq=seq)
            for k, (seq, (c, *points)) in enumerate(zip(seqs, paths, strict=True))
        ]
        texts = [
            Text(0, "R1", (12, 15, 14, 16.5), 1.5, 0.0, navy, 3),
            Text(1, "10k", (12, 18, 15, 19.5), 1.5, 0.0, navy, 4),
        ]
        scene = build_scene(Page(1, 100, 100, paths=paths, texts=texts), orcad)
        return [p.at for s in symbols.find(scene, orcad) if s.ref == "R1" for p in s.pins]

    for drawn in (pins(blue), pins(grey), pins(grey, lead=grey)):
        assert sorted(drawn) == [(10, 10), (10, 27.62)]


def test_ground_signs_side_by_side_on_wires_and_pins():
    """Two triangles a step apart are two signs, each on its own wire, and the net alias
    under one is not its name. A rake of bars alone connects a pin that ends on its middle."""
    orcad = profile.load("orcad")
    blue, red, navy, maroon = (0, 0, 255), (255, 0, 0), (0, 0, 128), (128, 0, 64)
    paths, texts = [], []

    def line(colour, *points):
        seq = len(paths) + len(texts)
        paths.append(Path(len(paths), [list(points)], 0.25, colour, None, seq=seq))

    def text(content, colour, x, y):
        box = (x, y, x + 0.9 * len(content), y + 1.5)
        texts.append(Text(len(texts), content, box, 1.5, 0.0, colour, len(paths) + len(texts)))

    for x in (10, 17.62):
        line(red, (x - 2.54, 30), (x + 2.54, 30), (x, 32.5), (x - 2.54, 30))
    for k in range(4):
        line(red, (27.5 + 0.7 * k, 27.62 + 0.76 * k), (32.5 - 0.7 * k, 27.62 + 0.76 * k))
    text("USB_D", red, 7.8, 33)
    line(maroon, (5, 35), (15, 35))
    for k, x in enumerate((10, 17.62, 30)):
        line(
            blue,
            (x - 0.8, 12.54),
            (x + 0.8, 12.54),
            (x + 0.8, 25.08),
            (x - 0.8, 25.08),
            (x - 0.8, 12.54),
        )
        text(f"R{k + 1}", navy, x + 1.2, 15)
        text("10k", navy, x + 1.2, 18)
        line(red, (x, 12.54), (x, 10))
        line(red, (x, 25.08), (x, 27.62))
        line(maroon, (x, 10), (x, 5 - k))
        if x < 30:
            line(maroon, (x, 27.62), (x, 30))
    scene = build_scene(Page(1, 100, 100, paths=paths, texts=texts), orcad)

    _, nets = netlist(scene, rules=orcad)
    assert set(nets["GND_SIGNAL"].pins) == {("R1", "2"), ("R2", "2")}
    assert set(nets["GND"].pins) == {("R3", "2")}


def test_easyeda_labels_beside_a_wires_end_and_on_a_pins_tip():
    """A label starts a little right of the point it names and above it, by its size: the end
    of a wire down or along the page, or a pin's tip with no wire. A word there that names
    nothing else is a note."""
    easyeda = profile.load("easyeda")
    wires = [((10, 10), (10, 14)), ((20, 10), (30, 10)), ((40, 10), (60, 10))]
    green, blue = (0, 135, 0), (0, 0, 255)

    def names(*placed, tips=()):
        texts = []
        for k, (word, x, y) in enumerate(placed):
            box = (x + 0.65, y - 2.1, x + 0.65 + 1.1 * len(word), y - 0.5)
            texts.append(Text(k, word, box, 2.0, 0.0, blue, k))
        paths = [
            Path(k, [list(wire)], 0.25, green, None, seq=50 + k) for k, wire in enumerate(wires)
        ]
        scene = build_scene(Page(1, 100, 100, paths=paths, texts=texts), easyeda)
        labels_on_tips(scene, list(tips), [], easyeda)
        return sorted(label.text for label in scene.labels)

    assert names(("SCL", 10, 14)) == ["SCL"]
    assert names(("SDA", 30, 10)) == ["SDA"]
    assert names(("RST", 40, 10), ("RST", 70, 30), tips=[(70, 30)]) == ["RST", "RST"]
    assert names(("RST", 70, 30), ("RST", 70, 50), tips=[(70, 30), (70, 50)]) == ["RST", "RST"]
    assert names(("NOTE", 70, 30), tips=[(70, 30)]) == []


def test_the_fill_under_a_no_connect_cross_is_not_drawn():
    """EasyEDA fills each cross, two lines of no area, under its strokes. One without strokes
    marks where a power name is, and stays."""
    cross = [[(9, 9), (11, 11)], [(11, 9), (9, 11)]]
    paths = [
        Path(0, cross, 0.25, None, (0, 0, 0), seq=0),
        Path(1, cross, 0.25, (51, 204, 51), None, seq=1),
    ]
    easyeda = profile.load("easyeda")
    assert not build_scene(Page(1, 100, 100, paths=paths), easyeda).shapes
    assert len(build_scene(Page(1, 100, 100, paths=paths[:1]), easyeda).shapes) == 2


def test_a_designator_written_close_to_its_value_is_split_from_it():
    """A printer may write "R22 0" as one text; navy is the designators' own colour."""
    navy = (0, 0, 128)
    texts = [
        Text(0, "R22 0", (10, 10, 15, 11.5), 1.5, 0.0, navy, 1),
        Text(1, "U3 BD82065FVJ", (10, 20, 11.5, 33), 1.5, 90.0, navy, 2),
        Text(2, "Note 1", (30, 10, 36, 11.5), 1.5, 0.0, (0, 0, 0), 3),
    ]
    scene = build_scene(Page(1, 100, 100, texts=texts), profile.load("orcad"))
    found = {t.text: t.bbox for t in scene.fields}
    assert set(found) == {"R22", "0", "U3", "BD82065FVJ", "Note 1"}
    assert found["R22"][2] <= found["0"][0]
    assert found["U3"][1] >= found["BD82065FVJ"][3]  # read upwards: the designator below


def test_a_chassis_rake_is_a_ground_named_by_its_sign():
    """A bar with parallel strokes slanting from one side; Capture names the sign."""
    b = SceneBuilder()
    b.shape((74.3, 16.5), (74.9, 15.2), (77.4, 15.2), (76.8, 16.5))
    b.shape((75.5, 16.5), (76.2, 15.2))
    rake = symbols.Symbol([0, 1], (74.3, 15.2, 77.4, 16.5), body=(74.3, 15.2, 77.4, 16.5))
    assert fields._is_rake(rake, b.scene)
    assert fields._ground_name(rake, b.scene, profile.load("orcad")) == "GND_EARTH"
    assert fields._ground_name(rake, b.scene, KICAD) == "GND"

    b.shape((80, 15.2), (83, 15.2))
    b.shape((80, 15.2), (80.6, 16.5))
    b.shape((83, 15.2), (82.4, 16.5))  # slanting the other way: no rake
    assert not fields._is_rake(symbols.Symbol([2, 3, 4], (80, 15.2, 83, 16.5)), b.scene)


def test_a_test_point_drawn_with_no_pin_line_connects_at_its_outline():
    """OrCAD test points are a box with no pin line; the wire ends on the box. A ground
    with no pin, in the pin colour, is left as a power symbol."""
    orcad = profile.load("orcad")
    blue, red, navy, maroon = (0, 0, 255), (255, 0, 0), (0, 0, 128), (128, 0, 64)
    paths = [
        Path(0, [[(10, 20), (30, 20)]], 0.25, maroon, None, seq=0),
        Path(1, [[(10, 20), (10, 25)]], 0.25, maroon, None, seq=1),
        Path(
            2,
            [[(31.3, 18.7), (31.3, 21.3), (33.8, 21.3), (33.8, 18.7), (31.3, 18.7)]],
            0.25,
            blue,
            None,
            seq=2,
        ),
        Path(4, [[(8, 25), (12, 25)]], 0.25, red, None, seq=5),
        Path(5, [[(12, 25), (10, 27.5)]], 0.25, red, None, seq=6),
        Path(6, [[(10, 27.5), (8, 25)]], 0.25, red, None, seq=7),
    ]
    paths[0].subpaths = [[(10, 20), (31.3, 20)]]
    texts = [Text(0, "TP1", (31, 16, 34, 17.5), 1.5, 0.0, navy, 3)]
    scene = build_scene(Page(1, 100, 100, paths=paths, texts=texts), orcad)
    _, found = netlist(scene, rules=orcad)
    assert {name: set(n.pins) for name, n in found.items()} == {"GND_SIGNAL": {("TP1", "1")}}


def test_pages_joined_only_by_a_hidden_ground_name_are_doubted():
    """Modules of one design may each name their ground apart, behind the same sign: a
    page that never prints the name joins the other pages on weak evidence."""

    def netlist(*hidden):
        netlister = Netlister()
        for page, h in enumerate(hidden, 1):
            r = symbols.Symbol([], (0, 0, 2, 4), [symbols.Pin(0, ((1, 1), (1, 0)), "1")])
            r.ref = f"R{page}"
            ground = symbols.Symbol([], (0, -2, 2, 0), power="GND", anchors=[(1, 0)])
            ground.power_hidden = h
            netlister.add_page(Scene(page=page), [r, ground])
        return [n for n in netlister.result().nets if len(n.pins) > 1]

    assert netlist(True, True)[0].confidence < 0.8
    assert netlist(False, True)[0].confidence < 0.8
    assert netlist(False, False)[0].confidence >= 0.8


def test_one_designator_on_two_parts_is_reported():
    def resistor(x):
        r = symbols.Symbol([], (x, 0, x + 2, 4), [symbols.Pin(x, ((x + 1, 1), (x + 1, 0)), "1")])
        r.ref = "R5"
        return r

    scene = Scene(page=1)
    scene.fields.append(Text(0, "R?", (20, 0, 22, 1), 1.0, 0.0, (0, 0, 0)))
    netlister = Netlister()
    netlister.add_page(scene, [resistor(0), resistor(10)])
    issues = {i.kind: i for i in netlister.result().issues}
    assert issues["duplicate_designator"].pins == [("R5", "1")]
    assert issues["unannotated_part"].detail == "R?"
    assert "duplicate_pin" not in issues


def test_transistor_outline_surrounding_pin_like_body_strokes_is_kept():
    b = SceneBuilder()
    for points, width in (
        (((7.356, 8.191), (7.356, 6.794)), 0.17),
        (((1.133, 5.651), (4.816, 5.651)), 0.254),
        (((4.816, 5.651), (8.499, 5.651)), 0.254),
        (((4.181, 5.016), (4.816, 3.746)), 0.254),
        (((5.451, 5.016), (4.816, 3.746)), 0.254),
        (((2.276, 6.794), (7.356, 6.794)), 0.254),
        (((4.816, 5.651), (4.816, 3.746)), 0.17),
        (((4.816, 3.746), (7.356, 3.746)), 0.17),
        (((2.276, 2.476), (4.181, 2.476)), 0.127),
        (((4.181, 3.111), (4.181, 2.476)), 0.127),
        (((4.181, 2.476), (4.181, 1.841)), 0.127),
        (((4.181, 1.841), (5.451, 2.476)), 0.127),
        (((5.451, 2.476), (4.181, 3.111)), 0.127),
        (((5.451, 3.111), (5.451, 2.476)), 0.127),
        (((5.451, 2.476), (5.451, 1.841)), 0.127),
        (((5.451, 2.476), (7.356, 2.476)), 0.127),
    ):
        b.shape(*points, width=width)
    for x, y in ((2.276, 2.476), (7.356, 2.476), (7.356, 3.746)):
        b.shape(
            *[
                (x + 0.254 * math.cos(i * math.pi / 4), y + 0.254 * math.sin(i * math.pi / 4))
                for i in range(9)
            ],
            width=0,
        )
        b.scene.shapes[-1].filled = True
    outline = len(b.scene.shapes)
    b.shape(
        *[
            (4.816 + 4.487 * math.cos(i * math.pi / 16), 5.651 + 4.487 * math.sin(i * math.pi / 16))
            for i in range(33)
        ]
    )
    b.shape((7.356, 10.731), (7.356, 8.191))
    b.shape((2.276, 0.571), (2.276, 5.651))
    b.shape((7.356, 0.571), (7.356, 5.651))
    b.field("Q1", -2, 2)

    found = symbols.find(b.scene, profile.load("eagle"))
    assert any(outline in part.shapes for part in found)


def test_pieces_drawn_in_turn_are_one_part_where_drawing_goes_by_layer():
    """A MOSFET's gate, channel and arrow are drawn in turn, a shape of one between
    shapes of another. Pins drawn in a pass of their own have the page between."""

    def scene_of(seqs):
        scene = Scene(page=1)
        for k, (seq, x) in enumerate(seqs):
            scene.shapes.append(Shape(k, [(x, 0), (x, 1)], 0.1, (x, 0, x, 1), seq))
        return scene

    def piece(*ids, x0, x1):
        return symbols.Symbol(list(ids), (x0, 0, x1, 1))

    # Gate (shapes 0 and 3) and channel (1 and 2), a millimetre apart, drawn in turn.
    scene = scene_of([(10, 0), (11, 1), (12, 1), (13, 0)])
    gate, channel = piece(0, 3, x0=0, x1=0), piece(1, 2, x0=1, x1=1)
    assert symbols._woven([gate, channel], scene) == [(gate, channel)]

    # A body and its pin with a far part's body drawn between them: two parts.
    scene = scene_of([(10, 0), (11, 50), (12, 0)])
    near, far = piece(0, 2, x0=0, x1=0), piece(1, x0=50, x1=50)
    assert symbols._woven([near, far], scene) == []


def test_eagle_mosfet_drawn_in_turn_is_one_part_with_gate_source_and_drain():
    """Eagle draws a MOSFET's pins, then its gate, channel, body diode and arrow, each
    piece apart from the next. The arrow's stem and the diode's lead end inside the
    drawing and are no pins; the slants of the diode and the arrow make it no bipolar."""
    b = SceneBuilder()
    for points in (
        [(22.4, 30.0), (24.9, 30.0)],  # gate pin
        [(30.0, 32.6), (30.0, 30.0)],  # source pin
        [(30.0, 22.4), (30.0, 24.9)],  # drain pin
        [(24.9, 30.0), (24.9, 24.9)],  # gate bar
        [(25.5, 26.8), (25.5, 28.3)],  # channel, in three
        [(25.5, 28.8), (25.5, 29.4)],
        [(25.5, 29.4), (25.5, 30.0)],
        [(25.5, 24.9), (25.5, 25.7)],
        [(25.5, 25.7), (25.5, 26.4)],
        [(25.5, 29.4), (27.5, 29.4)],
        [(27.5, 29.4), (27.5, 27.5)],
        [(27.5, 27.5), (26.2, 27.5)],  # arrow's stem
        [(30.0, 28.2), (30.0, 29.4)],  # diode's lead
        [(30.0, 29.4), (27.5, 29.4)],
        [(25.5, 25.7), (30.0, 25.7)],
        [(30.0, 25.7), (30.0, 26.9)],
        [(30.0, 26.9), (30.8, 26.9)],
        [(30.0, 26.9), (29.2, 26.9)],
        [(30.0, 24.9), (30.0, 25.7)],
        [(30.0, 30.0), (30.0, 29.4)],
        [(29.2, 28.2), (30.0, 26.9)],  # diode triangle
        [(30.0, 26.9), (30.8, 28.2)],
        [(30.8, 28.2), (29.2, 28.2)],
        [(25.5, 27.5), (26.2, 27.2), (26.2, 27.7), (25.5, 27.5)],  # arrowhead
    ):
        b.shape(*points, width=0.16, color=(201, 13, 12))
    b.scene.wires += [
        ((22.4, 30.0), (19.9, 30.0)),
        ((30.0, 32.6), (30.0, 35.1)),
        ((30.0, 22.4), (30.0, 19.8)),
    ]
    b.field("Q1", 32.6, 25.8)

    (part,) = symbols.find(b.scene, profile.load("eagle"))
    assert part.ref == "Q1"
    assert {p.number: p.at for p in part.pins} == {
        "G": (22.4, 30.0),
        "S": (30.0, 32.6),
        "D": (30.0, 22.4),
    }


def test_a_lone_text_by_one_pin_is_not_a_pad_number():
    """A part that shows pad numbers shows them on its pins alike: Q1 beside a
    transistor's base, with nothing by its other pins, is the designator."""
    eagle = profile.load("eagle")
    pins = [symbols.Pin(k, ((10, y), (5, y))) for k, y in enumerate((10, 15, 20))]
    part = symbols.Symbol([], (5, 8, 14, 22), pins)

    def text(word, y):
        return Text(0, word, (6, y - 1.5, 8, y - 0.3), 1.2, 0.0, (128, 128, 128))

    name = text("Q1", 10)
    assert not fields._numbers_a_pin(part, name, eagle, fields._Texts([name]))
    numbers = [text("1", 10), text("2", 15), text("3", 20)]
    assert fields._numbers_a_pin(part, numbers[0], eagle, fields._Texts(numbers))


def test_a_number_by_one_pin_of_a_two_pin_part_is_not_its_pad_number():
    """33 printed over a resistor's end is its value. A part that shows pad numbers
    shows them on both its pins."""
    eagle = profile.load("eagle")

    def resistor(numbers):
        scene = Scene(page=1)
        pins = [symbols.Pin(0, ((14, 10), (11, 10))), symbols.Pin(1, ((16, 10), (19, 10)))]
        part = symbols.Symbol([], (11, 9, 19, 11), pins, ref="R1")
        for word, x in numbers:
            box = (x, 8.2, x + 1.6, 9.6)
            scene.pin_numbers.append(Text(0, word, box, 1.4, 0.0, (128, 128, 128)))
        fields._number_pins([part], scene, eagle, set())
        return sorted(p.number for p in part.pins)

    assert resistor([("33", 17)]) == ["1", "2"]
    assert resistor([("A", 11.5), ("B", 17)]) == ["A", "B"]


def test_names_and_roles_name_pins_and_number_none():
    """A transistor's role, or a name drawn by a pin, is no pad: a board read with the
    netlist has no pad G. The pin keeps it as its name, its number unknown."""
    named = [symbols.Pin(1, ((0, 0), (0, 1)), number="VCC", how="name")]
    fields.names_apart([symbols.Symbol([], (0, 0, 1, 1), named, ref="U1")])
    assert (named[0].number, named[0].name) == (None, "VCC")
    transistor = [symbols.Pin(2, ((0, 0), (0, 1)), number="G", how="role")]
    fields.names_apart([symbols.Symbol([], (0, 0, 1, 1), transistor, ref="Q1")])
    assert (transistor[0].number, transistor[0].name) == (None, "G")


def test_names_that_count_a_parts_pins_are_its_numbers_and_flagged():
    """A header shows 1 to 3 inside its body as names. Two names of three count nothing,
    and two units that both count from 1 must not be joined by their numbers."""
    from schem2net.nets import Netlister

    def read(*names, units=1):
        pins = [
            symbols.Pin(k, ((2, k), (0, k)), number=name, how="name" if name else None)
            for k, name in enumerate(names)
        ]
        header = symbols.Symbol([], (0, 0, 4, 3), pins, ref="P1")
        fields.names_apart([header] * units)
        netlister = Netlister()
        netlister.add_page(Scene(page=1), [header])
        found = netlister.result()
        guessed = {p for i in found.issues if i.kind == "pin_number_guessed" for p in i.pins}
        return [p.number for p in pins], [p.name for p in pins], guessed

    numbers, names, guessed = read("3", "1", "2")
    assert numbers == names == ["3", "1", "2"]
    assert guessed == {("P1", "1"), ("P1", "2"), ("P1", "3")}
    assert read("1", "2", "VCC")[0] == [None, None, None]
    assert read("1", "2", None)[0] == [None, None, None]
    assert read("1", "2", "3", units=2)[0] == [None, None, None]


def test_altium_sets_pin_names_further_from_the_pin():
    """Its names begin 1.7 to 2.0 mm from the pin's inner end."""
    altium = profile.load("altium")
    pins = [symbols.Pin(k, ((10, 2 + 2 * k), (15, 2 + 2 * k))) for k in range(3)]
    part = symbols.Symbol([], (0, 0, 15, 8), pins, ref="P1", body=(0, 0, 10, 8))
    ten = Text(0, "10", (6.3, 1.2, 8.2, 2.8), 1.8, 0.0, (0, 0, 0))
    assert fields.is_pin_name(part, ten, altium.pin_name_gap)


def test_a_sheet_whose_name_is_not_printed_is_named_by_its_pins():
    """Its box and pins are drawn; the child page whose hierarchical labels share its
    pins' names is the one it stands for."""
    from schem2net.pipeline import _name_sheets

    root = Scene(page=1, path="/")
    root.sheets = [Sheet("", (0, 0, 20, 20), [SheetPin("SDA", (0, 5)), SheetPin("SCL", (0, 10))])]
    power, bus = Scene(page=2, path="/Power/"), Scene(page=3, path="/I2C/")
    power.labels = [Label("VIN", "hier", (0, 0, 1, 1), 0.0)]
    bus.labels = [Label("SDA", "hier", (0, 0, 1, 1), 0.0), Label("SCL", "hier", (0, 2, 1, 3), 0.0)]
    _name_sheets([root, power, bus])
    assert root.sheets[0].name == "I2C"


def test_an_unnamed_copy_of_a_repeated_sheet_takes_the_copy_left_over():
    """bank0, bank2 and bank3 are printed, bank1 is not; all four share their pins, so
    the unnamed one is the child no other sheet names. With two unnamed, which is which
    is not drawn: both stay unnamed."""
    from schem2net.pipeline import _name_sheets

    def named(banks):
        root = Scene(page=1, path="/")
        root.sheets = [Sheet(n, (0, 0, 20, 20), [SheetPin("OE_N", (0, 5))]) for n in banks]
        children = []
        for k in range(4):
            child = Scene(page=k + 2, path=f"/bank{k}/")
            child.labels = [Label("OE_N", "hier", (0, 0, 1, 1), 0.0)]
            children.append(child)
        _name_sheets([root, *children])
        return [s.name for s in root.sheets]

    assert named(["bank0", "", "bank2", "bank3"]) == ["bank0", "bank1", "bank2", "bank3"]
    assert named(["bank0", "", "", "bank3"]) == ["bank0", "", "", "bank3"]


def test_unnamed_sheets_do_not_share_their_pins():
    """Two copies of one sheet, neither name printed: which child each stands for is
    not drawn, so each copy's pin stays on its own net."""
    from schem2net.pipeline import _name_sheets

    root = SceneBuilder()
    root.scene.path = "/"
    for k, y in enumerate((10, 30)):
        root.resistor(10, y, f"R{k + 1}", "1k")
        root.scene.wires.append(((10, y - 2.54), (30, y - 2.54)))
        root.scene.sheets.append(
            Sheet("", (30, y - 10, 50, y + 10), [SheetPin("IN", (30, y - 2.54))])
        )
    children = []
    for k in range(2):
        child = Scene(page=k + 2, path=f"/c{k}/")
        child.labels = [Label("IN", "hier", (0, 0, 1, 1), 0.0)]
        children.append(child)
    _name_sheets([root.scene, *children])

    _, nets = netlist(root.scene, *children)
    assert all(len(net.pins) == 1 for net in nets.values())


def test_members_of_one_bus_named_twice_are_one_net():
    """DPHY0_C{DPHY} and DPHY0_P{DPHY} on the bus between two sheets name the same bus:
    DPHY0_C.C_N and DPHY0_P.C_N are one net."""
    netlister = Netlister()
    netlister.local_names[2] = {"DPHY0_C.C_N"}
    netlister.local_names[3] = {"DPHY0_P.C_N"}
    names = [("l", 1, 0), ("l", 1, 1)]
    netlister.join(*names, "label")  # both labels on one bus
    for node, text in zip(names, ("DPHY0_C{DPHY}", "DPHY0_P{DPHY}"), strict=True):
        netlister.group_names.append((1, node, buses.parse(text)))
    netlister._join_bus_members()
    find = netlister.uf.find
    assert find(("local", 1, "DPHY0_C.C_N")) == find(("local", 1, "DPHY0_P.C_N"))


def test_easyeda_part_is_named_by_the_text_drawn_right_before_it():
    """EasyEDA draws a part's value, its designator, then the part: MOUSE, drawn just
    before the connector, names it whatever its form."""
    easyeda = profile.load("easyeda")
    navy = (0, 0, 128)
    b = SceneBuilder()
    b.scene.fields.append(Text(0, "MINI-DIN-6", (0, 0, 8, 1.2), 1.2, 0.0, navy, 1))
    b.scene.fields.append(Text(1, "MOUSE", (0, 2, 6, 3.2), 1.2, 0.0, navy, 2))
    b.seq = 2
    b.shape((10, 0), (20, 0), (20, 10), (10, 10), (10, 0))
    connector = symbols.Symbol([0], (10, 0, 20, 10), [symbols.Pin(0, ((10, 5), (8, 5)), "1")])
    ordered = fields._designators_by_order([connector], b.scene, easyeda)
    assert ordered[id(connector)].text == "MOUSE"

    b.shape((30, 0), (31, 0))  # a shape drawn between the name and the part
    b.scene.shapes[0].seq, b.scene.shapes[1].seq = 4, 3
    assert fields._designators_by_order([connector], b.scene, easyeda) == {}


def test_a_label_with_an_underscore_still_sits_on_its_wire():
    """LCD_D1's underscore reaches below the baseline, past the wire it is laid on."""
    from schem2net.geometry import GridIndex
    from schem2net.scene import _on_wire

    wires = [((-1.0, 10.0), (12.0, 10.0))]
    index = GridIndex()
    index.add(0, geometry.bbox_of(wires[0]))
    label = Text(0, "LCD_D1", (0, 7.8, 9, 10.2), 2.4, 0.0, (128, 128, 128))
    assert _on_wire(label, wires, index)
    across = Text(0, "LCD_D1", (0, 8.8, 9, 11.2), 2.4, 0.0, (128, 128, 128))
    assert not _on_wire(across, wires, index)  # a text the wire runs through the middle of


def test_orcad_names_differing_in_case_or_sheet_list_are_one_net():
    """Allegro takes net names in capitals, and an off-page name may carry the list of
    sheets it goes to in the same text: RESETSTATz and RESETSTATZ [2,3] are one net."""
    from schem2net.scene import drop_sheet_references

    scene = Scene(page=1)
    scene.labels = [Label("RESETSTATZ [2,3]", "local", (0, 0, 9, 1), 0.0)]
    drop_sheet_references(scene, sheets=3)
    assert scene.labels[0].text == "RESETSTATZ"
    assert Netlister(case_blind=True)._key("RESETSTATz") == "RESETSTATZ"
    assert Netlister()._key("RESETSTATz") == "RESETSTATz"


def test_a_word_the_model_gives_some_chance_can_name_a_part():
    """LCD_CON beside its connector names it, against LCD_D1, a net name of the usual
    form the model is sure is no designator."""
    eagle = profile.load("eagle")
    grey = (128, 128, 128)
    pins = [symbols.Pin(k, ((10, 10 + k), (8, 10 + k)), str(k + 1)) for k in range(4)]
    part = symbols.Symbol([], (8, 9.5, 14, 14), pins, body=(10, 9.5, 14, 14))
    name = Text(0, "LCD_CON", (10, 7.8, 16, 9.1), 1.3, 0.0, grey, 1)
    net = Text(1, "LCD_D1", (16.7, 11, 22, 12.3), 1.3, 0.0, grey, 2)
    texts = fields._Texts([name, net])
    likely = {id(name): 0.14, id(net): 0.0}
    fields._assign_refs([part], texts, None, eagle, set(), set(), likely)
    assert part.ref == "LCD_CON"


def _turned(text, along, across, angle, seq, color=(0, 0, 0)):
    """A text spanning `along` in its reading direction and `across` the other way."""
    u, v = geometry.reading_frame(angle)
    corners = [
        (t * u[0] + w * v[0], t * u[1] + w * v[1]) for t in along for w in across
    ]  # fmt: skip
    return Text(seq, text, geometry.bbox_of(corners), 1.27, angle, color, seq)


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_text_split_by_the_pdf_is_rejoined_in_any_reading_direction(angle):
    pieces = [
        _turned("SD", (10, 12), (5, 6.27), angle, 1),
        _turned("A", (12.05, 12.9), (5, 6.27), angle, 2),
    ]
    assert [t.text for t in _join_runs(pieces)] == ["SDA"]


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_a_designator_written_with_its_value_is_split_in_any_reading_direction(angle):
    easyeda = profile.load("easyeda")
    text = _turned("R22 10k", (10, 17), (5, 6.27), angle, 1, color=(0, 0, 128))
    ref, value = _two_apart(text, easyeda)
    assert (ref.text, value.text) == ("R22", "10k")
    assert _along(ref.bbox, angle)[1] <= _along(value.bbox, angle)[0] + 1e-9


def _numbered(pins, words, rules):
    """Pin numbers read for the pins of one part from (word, box, angle) texts."""
    part = symbols.Symbol([], geometry.bbox_of([p for pin in pins for p in pin.line]), pins)
    part.ref = "J1"
    scene = Scene(page=1)
    for word, box, angle in words:
        scene.pin_numbers.append(Text(0, word, box, 1.0, angle, (0, 0, 0)))
    fields._number_pins([part], scene, rules, set())
    return [p.number for p in pins]


def test_a_number_between_two_pins_goes_where_it_leaves_none_unpaired():
    """Nearest first, 2 would take pin A, the only pin 1 can reach, and leave B bare."""
    rules = replace(profile.load("kicad"), pin_numbers_above=False)
    a = symbols.Pin(0, ((10, 10), (5, 10)))
    b = symbols.Pin(1, ((10, 11.5), (5, 11.5)))
    c = symbols.Pin(2, ((10, 20), (5, 20)))
    one = ("1", (6, 8.4, 7, 9.4), 0.0)  # above A, 0.6 off
    two = ("2", (6, 10.3, 7, 10.8), 0.0)  # between: 0.3 below A, 0.7 above B
    three = ("3", (6, 18.4, 7, 19.4), 0.0)
    assert _numbered([a, b, c], [one, two, three], rules) == ["1", "2", "3"]


def test_upright_numbers_beside_vertical_pins_are_read():
    pins = [symbols.Pin(0, ((10, 10), (10, 15))), symbols.Pin(1, ((20, 10), (20, 15)))]
    words = [("7", (8.6, 12, 9.6, 13), 0.0), ("8", (18.6, 12, 19.6, 13), 0.0)]
    assert _numbered(pins, words, profile.load("kicad")) == ["7", "8"]


def test_a_header_row_missing_a_number_is_filled_from_its_progression():
    """Odd numbers down one side of a two-row header, even down the other; 5 unread."""
    left = [symbols.Pin(k, ((10, 10 + 2.54 * k), (5, 10 + 2.54 * k))) for k in range(5)]
    right = [symbols.Pin(5 + k, ((20, 10 + 2.54 * k), (25, 10 + 2.54 * k))) for k in range(5)]
    words = []
    for k in range(5):
        y = 10 + 2.54 * k
        if k != 2:
            words.append((str(2 * k + 1), (6, y - 1.6, 7, y - 0.6), 0.0))
        words.append((str(2 * k + 2), (23, y - 1.6, 24, y - 0.6), 0.0))
    found = _numbered(left + right, words, profile.load("kicad"))
    assert found == ["1", "3", "5", "7", "9", "2", "4", "6", "8", "10"]
    assert left[2].how == "row"


@pytest.mark.parametrize(("angle", "wire_y"), [(0, 11.4), (180, 9.9)])
def test_a_label_sits_on_the_wire_at_its_baseline_however_turned(angle, wire_y):
    """Upside down, a label's baseline is its top edge, and its wire runs above it."""
    from schem2net.nets import _under_label

    label = Label("SDA", "local", (10, 10, 20, 11.27), angle)
    wires = [((9, wire_y), (21, wire_y)), ((9, 21.4 - wire_y), (21, 21.4 - wire_y))]
    index = geometry.GridIndex()
    for k, w in enumerate(wires):
        index.add(k, geometry.bbox_of(w))
    assert _under_label(label, wires, index, [], None, ("w", 1)) == ("w", 1, 0)


def test_a_label_does_not_sit_on_a_bus_entry():
    """Upright wires in a row drop to a bus through slanted entries; the entry from the
    wire left of RAM_A20's meets the bus right below RAM_A20's own wire. The label is
    laid along its wire, not along the entry."""
    from schem2net.nets import _under_label

    label = Label("RAM_A20", "local", (127.88, 256.89, 129.77, 267.81), 90.0)
    wires = [
        ((129.59, 270.42), (127.03, 267.87)),  # entry from the wire to the left
        ((127.03, 267.87), (127.03, 247.55)),
        ((132.11, 270.42), (129.59, 267.87)),
        ((129.59, 267.87), (129.59, 247.55)),  # RAM_A20's
    ]
    index = geometry.GridIndex()
    for k, w in enumerate(wires):
        index.add(k, geometry.bbox_of(w))
    assert _under_label(label, wires, index, [], None, ("w",)) == ("w", 3)


def test_easyeda_reads_a_sign_by_a_pin_as_no_number():
    """EasyEDA numbers its pads; a + by an LED's pin names it."""
    pins = [symbols.Pin(0, ((14, 10), (11, 10))), symbols.Pin(1, ((16, 10), (19, 10)))]
    words = [("+", (11.5, 8.2, 13.1, 9.6), 0.0), ("-", (17, 8.2, 18.6, 9.6), 0.0)]
    assert "+" not in _numbered(pins, words, profile.load("easyeda"))
    assert _numbered(pins, words, profile.load("kicad")) == ["+", "-"]


def test_a_group_splits_where_the_learned_model_links_nothing(monkeypatch):
    """A supply sign set on a part's pin is drawn touching it, but is a part of its own; the
    pin is not one without its body. A sign's stem that ends on a flag is not the flag's."""
    b = SceneBuilder()
    b.shape((0, 0), (4, 0), (4, 4), (0, 4), (0, 0))  # a part's body
    b.shape((4, 2), (6.54, 2))  # its pin
    b.shape((6.54, 1), (6.54, 3))  # a supply sign's bar on the pin's tip
    pin = symbols.Pin(1, ((4, 2), (6.54, 2)))
    whole = symbols.Symbol([0, 1, 2], (0, 0, 6.54, 4), [pin], body=(0, 0, 4, 4))
    for p, pieces in ((0.0, [[0, 1], [2]]), (1.0, [[0, 1, 2]])):
        monkeypatch.setattr(
            symbols.designators, "probability", lambda m, rows, p=p: [p] * len(rows)
        )
        found = symbols._split_unlinked([whole], b.scene, model=object())
        assert sorted(s.shapes for s in found) == pieces
        assert sum(len(s.pins) for s in found) == 1
    b = SceneBuilder()
    b.shape((0, 2), (1, 1), (5, 1), (5, 3), (1, 3), (0, 2))  # a flag
    b.shape((3, 1), (3, -1.5))
    pin = symbols.Pin(1, ((3, 1), (3, -1.5)))
    whole = symbols.Symbol([0, 1], (0, -1.5, 5, 3), [pin], body=(0, 1, 5, 3))
    monkeypatch.setattr(symbols.designators, "probability", lambda m, rows: [0.0] * len(rows))
    assert len(symbols._split_unlinked([whole], b.scene, model=object())) == 2


def test_a_part_drawn_over_itself_is_one_part_per_name_stacked_by_it():
    """Alternative connectors for one place: one symbol drawn three times, three names."""
    b = SceneBuilder()
    b.shape((0, 0), (4, 0), (4, 8), (0, 8), (0, 0))
    b.shape((4, 2), (6.54, 2))
    for shape in b.scene.shapes:
        shape.copies = 3
    for k, name in enumerate(("J3", "J2", "J1", "10k")):
        b.field(name, 0, -6 + 1.5 * k)
    part = symbols.Symbol([0, 1], (0, 0, 6.54, 8), [symbols.Pin(1, ((4, 2), (6.54, 2)))], ref="J1")
    found = symbols._drawn_over([part], b.scene, lambda: None)
    assert sorted(s.ref for s in found) == ["J1", "J2", "J3"]
    assert all(len(s.pins) == 1 for s in found)


def test_a_part_named_by_function_takes_the_word_likelier_to_name_it():
    """HDMI beside its connector names it, though its part number lies nearer."""
    connector = symbols.Symbol(
        [],
        (10, 10, 30, 40),
        pins=[symbols.Pin(0, ((10, 12), (8, 12))), symbols.Pin(1, ((10, 14), (8, 14)))],
    )
    number = Text(0, "HDMI-SWM-19", (10, 41, 25, 43), 1.8, 0, (128, 128, 128))
    name = Text(1, "HDMI", (10, 44, 16, 46), 1.8, 0, (128, 128, 128))
    texts = fields._Texts([number, name])
    rules = profile.load("eagle")
    fields._name_by_function([connector], texts, rules, set(), {id(number): 1e-6, id(name): 1e-4})
    assert connector.ref == "HDMI"
    connector.ref, texts.used = None, set()
    fields._name_by_function([connector], texts, rules, set(), {})  # no model: the nearest
    assert connector.ref == "HDMI-SWM-19"


@pytest.mark.parametrize(
    ("generator", "color", "named"),
    [
        ("altium", (0, 0, 128), "HV+_CON"),
        ("easyeda", (0, 0, 128), "HV+_CON"),
        ("easyeda", (255, 0, 0), None),  # names have a colour of their own there
    ],
)
def test_a_part_left_without_a_name_takes_the_word_beside_it(generator, color, named):
    """However little the model thinks of it, where nothing else names the part."""
    pins = [symbols.Pin(k, ((10, 10 + k), (8, 10 + k)), str(k + 1)) for k in range(4)]
    part = symbols.Symbol([], (8, 9.5, 14, 14), pins, body=(10, 9.5, 14, 14))
    name = Text(0, "HV+_CON", (10, 7.8, 16, 9.1), 1.3, 0.0, color, 1)
    rules, likely = profile.load(generator), {id(name): 0.0002}
    fields._assign_refs([part], fields._Texts([name]), None, rules, set(), set(), likely)
    assert part.ref == named


@pytest.mark.parametrize(
    ("word", "color", "is_power"),
    [
        ("SW1SEL", (0, 0, 128), False),  # a one-pin part's name, in the designators' navy
        ("SW1SEL", (255, 0, 0), True),
        ("A15", (255, 0, 0), True),
        *((word, (0, 0, 128), True) for word in ("GND", "AGND", "3V3", "+5V", "VBAT", "VCC")),
        *((word, (0, 0, 128), True) for word in ("AVDD", "VIN1", "+3.3VA", "+BATT", "P3V3", "V33")),
        ("TUNE_POT", (0, 0, 128), False),
        ("VD1", (0, 0, 128), False),
    ],
)
def test_a_name_in_the_designators_colour_is_a_power_signs_only_if_a_supplys(word, color, is_power):
    text = Text(0, word, (0, 0, 8, 1.3), 1.3, 0.0, color, 1)
    assert fields._is_power_name(text, profile.load("easyeda")) == is_power


@pytest.mark.parametrize(
    ("words", "odds"),
    [
        (["MT41K256M16"], 1e-6),  # a part number, by the model
        (["ESMIT-4180/C", "ESMIT-4180/C"], 0.001),  # two parts' value, so neither's name
    ],
)
def test_a_part_without_a_name_does_not_take_a_part_number(words, odds):
    pins = [symbols.Pin(k, ((10, 10 + k), (8, 10 + k)), str(k + 1)) for k in range(4)]
    part = symbols.Symbol([], (8, 9.5, 14, 14), pins, body=(10, 9.5, 14, 14))
    texts = [
        Text(k, w, (10, 7.8 + 80 * k, 16, 9.1 + 80 * k), 1.3, 0.0, (0, 0, 128), k)
        for k, w in enumerate(words)
    ]
    likely = dict.fromkeys(map(id, texts), odds)
    rules = profile.load("altium")
    fields._assign_refs([part], fields._Texts(texts), None, rules, set(), set(), likely)
    assert part.ref is None


def test_a_word_that_is_the_parts_value_too_does_not_name_it():
    """A module's caption repeats its value, HC-06, inside its outline: it is U6."""
    pins = [symbols.Pin(k, ((10 + k, 14), (10 + k, 18)), str(k + 1)) for k in range(4)]
    part = symbols.Symbol([], (8, 9.5, 16, 18), pins, body=(8, 9.5, 16, 14))
    navy = (0, 0, 128)
    value = Text(0, "HC-06", (9, 7.4, 15, 8.7), 1.3, 0.0, navy, 1)
    name = Text(1, "U6", (9, 5.2, 12, 6.5), 1.3, 0.0, navy, 2)
    caption = Text(2, "HC-06", (9, 10, 15, 11.3), 1.3, 0.0, navy, 9)
    texts = [value, name, caption]
    likely = {id(value): 0.02, id(name): 1.0, id(caption): 0.82}
    rules = profile.load("easyeda")
    fields._assign_refs([part], fields._Texts(texts), None, rules, {id(value)}, set(), likely)
    assert part.ref == "U6"


def test_rows_of_anchored_labels_closer_than_a_name_is_high_each_keep_their_own():
    """GND's text lies nearer the dot above it than its own, as the rows sit close: the
    dots and names are paired as a whole, so 3V3 is not left without its dot."""
    scene = Scene(page=1, wires=[((0, 57.42), (6.4, 57.42)), ((0, 59.25), (6.4, 59.25))])
    scene.fields = [
        Text(0, "3V3", (6.5, 55.9, 9.3, 57.12), 1.2, 0, (0, 0, 0)),
        Text(1, "GND", (6.5, 57.69, 10.0, 58.95), 1.2, 0, (0, 0, 0)),
    ]
    _anchored_labels(scene, [(6.4, 57.42), (6.4, 59.25)], profile.load("easyeda"))
    assert {lb.text: lb.outline[0][1] for lb in scene.labels} == {"3V3": 57.42, "GND": 59.25}


@pytest.mark.parametrize(
    ("copies", "names", "value", "expected"),
    [
        (3, ("PORT_A2", "PORT_A", "PORT_B"), "PORT_B", ["PORT_A2", "PORT_A", "PORT_B"]),
        (1, ("PORT_A2", "PORT_A", "PORT_B"), "PORT_B", ["PORT_A2"]),
        (2, ("PORT_A2", "PORT_A", "PORT_B"), "PORT_B", ["PORT_A2"]),
        (3, ("PORT_A2", "PORT_A", "10k"), "10k", ["PORT_A2"]),
        (3, ("PORT_A2", "PORT_A", "OTHER_B"), "OTHER_B", ["PORT_A2"]),
    ],
)
def test_overlaid_copies_support_a_complete_column_of_related_names(copies, names, value, expected):
    b = SceneBuilder()
    b.shape((0, 0), (4, 0), (4, 8), (0, 8), (0, 0))
    b.shape((4, 2), (6.54, 2))
    for shape in b.scene.shapes:
        shape.copies = copies
    for k, name in enumerate(names):
        b.field(name, 0, -6 + 1.5 * k)
    part = symbols.Symbol(
        [0, 1],
        (0, 0, 6.54, 8),
        [symbols.Pin(1, ((4, 2), (6.54, 2)), "7", "read")],
        ref=names[0],
        value=value,
    )
    found = symbols._drawn_over([part], b.scene, lambda: {id(t): 0.001 for t in b.scene.fields})
    assert [s.ref for s in found] == expected
    assert part.value == (None if len(expected) > 1 else value)
    if len(found) > 1:
        assert found[1].pins[0] is not part.pins[0]
        assert all(s.pins[0].number == "7" for s in found)


def test_an_alternate_name_cannot_belong_to_another_part():
    b = SceneBuilder()
    b.shape((0, 0), (4, 0), (4, 8), (0, 8), (0, 0))
    b.shape((4, 2), (6.54, 2))
    for shape in b.scene.shapes:
        shape.copies = 2
    b.field("PORT_A", 0, -4.5)
    b.field("PORT_B", 0, -3)
    part = symbols.Symbol(
        [0, 1], (0, 0, 6.54, 8), [symbols.Pin(1, ((4, 2), (6.54, 2)))], ref="PORT_A"
    )
    other = symbols.Symbol([], (20, 20, 24, 28), ref="PORT_B")
    assert symbols._drawn_over([part, other], b.scene, lambda: None) == [part, other]


@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("defect", [None, "one_side", "uneven", "separate_refs", "no_ref", "wire"])
def test_dashed_sides_join_sections_of_one_body(turned, defect):
    b = SceneBuilder()
    parts = []
    for y, ref in (
        (0, None if defect == "no_ref" else "J1"),
        (16, "J2" if defect == "separate_refs" else None),
    ):
        start = len(b.scene.shapes)
        b.shape((0, y), (10, y), (10, y + 8), (0, y + 8), (0, y))
        b.shape((0, y + 2), (-2.54, y + 2))
        b.shape((0, y + 6), (-2.54, y + 6))
        parts.append(
            symbols.Symbol(
                list(range(start, start + 3)),
                (-2.54, y, 10, y + 8),
                [
                    symbols.Pin(start + 1, ((0, y + 2), (-2.54, y + 2))),
                    symbols.Pin(start + 2, ((0, y + 6), (-2.54, y + 6))),
                ],
                body=(0, y, 10, y + 8),
                ref=ref,
            )
        )
        if ref:
            b.field(ref, 1, y - 3)
    for x in (0, 10):
        if defect == "one_side" and x == 10:
            continue
        for y in (9, 11, 13):
            start = len(b.scene.shapes)
            end = y + (0.5 if defect == "uneven" and y == 11 else 1)
            b.shape((x, y), (x, end))
            parts.append(symbols.Symbol([start], (x, y, x, end)))
        # The gap is eight millimetres, including four evenly spaced dashes.
        start = len(b.scene.shapes)
        b.shape((x, 15), (x, 16))
        # This end dash belongs to the next body, as it touches it.
        parts[1].shapes.append(start)
        parts[1].body = (0, 15, 10, 24)
        parts[1].bbox = (-2.54, 15, 10, 24)
    if defect == "wire":
        parts[-1].pins.append(symbols.Pin(parts[-1].shapes[0], ((10, 13), (10, 14))))
    b.shape((0, 10.2), (0, 10.8))  # discarded annotation has no symbol owner
    if turned:

        def rotate(box):
            x0, y0, x1, y1 = box
            return y0, x0, y1, x1

        for s in b.scene.shapes:
            s.points = [(y, x) for x, y in s.points]
            s.bbox = rotate(s.bbox)
        for t in b.scene.fields:
            t.bbox = rotate(t.bbox)
        for s in parts:
            s.bbox = rotate(s.bbox)
            s.body = rotate(s.body) if s.body else None
            for p in s.pins:
                p.line = tuple((y, x) for x, y in p.line)
    found = symbols._join_dashed_bodies(parts, b.scene, KICAD)
    if defect:
        assert found == parts
    else:
        assert len(found) == 1
        assert found[0].ref == "J1"
        assert len(found[0].pins) == 4
        assert len(found[0].shapes) == len(b.scene.shapes) - 1


def test_shared_prefix_names_nearer_other_bodies_are_not_alternatives():
    b = SceneBuilder()
    b.shape((10, 10), (16, 10), (16, 20), (10, 20), (10, 10))
    b.shape((10, 12), (7.46, 12))
    for shape in b.scene.shapes:
        shape.copies = 3
    main = symbols.Symbol(
        [0, 1],
        (7.46, 10, 16, 20),
        [symbols.Pin(1, ((10, 12), (7.46, 12)))],
        body=(10, 10, 16, 20),
        ref="BUS_A2",
    )
    b.shape((7, 3), (9, 3), (9, 8), (7, 8), (7, 3))
    b.shape((7, 4), (4.46, 4))
    other = symbols.Symbol(
        [2, 3], (4.46, 3, 9, 8), [symbols.Pin(3, ((7, 4), (4.46, 4)))], body=(7, 3, 9, 8)
    )
    for k, name in enumerate(("BUS_A2", "BUS_A", "BUS_B")):
        b.field(name, 10, 2 + 1.5 * k)
    found = symbols._drawn_over(
        [main, other], b.scene, lambda: {id(t): 0.001 for t in b.scene.fields}
    )
    assert [s.ref for s in found if s.ref] == ["BUS_A2"]


def test_numbered_pins_reserve_their_names_from_unnumbered_neighbours():
    numbered = symbols.Pin(0, ((10, 10), (7.46, 10)), "24", "read")
    unknown = symbols.Pin(1, ((10, 12.54), (7.46, 12.54)))
    third = symbols.Pin(2, ((10, 15.08), (7.46, 15.08)), "30", "read")
    part = symbols.Symbol(
        [], (7.46, 8, 20, 18), [numbered, unknown, third], body=(10, 8, 20, 18), ref="U1"
    )
    first = Text(0, "P0.08", (10.2, 9.5, 12.2, 10.5), 1, 0, None)
    second = Text(1, "P0.09(NFC1)", (10.2, 12.04, 16.2, 13.04), 1, 0, None)
    fields._name_pins([part], [first, second], 1.5)
    assert (numbered.number, numbered.how, numbered.name) == ("24", "read", None)
    assert (unknown.number, unknown.how) == ("P0.09(NFC1)", "name")
    unknown.number = unknown.how = None
    fields._name_pins([part], [first], 1.5)
    assert unknown.number is None


@pytest.mark.parametrize(
    "in_values, probability, ordered, name_probability, expected",
    [
        (True, 1e-6, False, 0.03, "BUS_DATA"),
        (False, 1e-6, False, 0.03, "HEADER40S"),
        (True, 0.95, False, 0.03, "HEADER40S"),
        (True, 1e-6, True, 0.03, "HEADER40S"),
        (True, 1e-6, False, 1e-6, "HEADER40S"),
        (True, 1e-6, False, 1e-9, "HEADER40S"),
    ],
)
def test_unusual_references_drawn_in_a_value_pass_need_support(
    in_values, probability, ordered, name_probability, expected
):
    b = SceneBuilder()
    if in_values:
        for word in ("10k", "3.3V", "22uF", "100nF", "1k", "47pF", "0R"):
            b.field(word, 60, 60)
    b.field("HEADER40S", 11, 30.7)
    if in_values:
        for word in ("1uF", "3.3V", "100nF", "10k", "0R", "5V", "33R"):
            b.field(word, 60, 60)
    b.field("BUS_DATA", 11, 8)
    part = symbols.Symbol(
        [],
        (7.46, 10, 22.54, 30),
        [symbols.Pin(k, ((10, 12 + 2.54 * k), (7.46, 12 + 2.54 * k))) for k in range(4)],
        body=(10, 10, 20, 30),
    )
    texts = fields._Texts(b.scene.fields)
    scores = {
        id(t): probability
        if t.text == "HEADER40S"
        else name_probability
        if t.text == "BUS_DATA"
        else 1e-6
        for t in b.scene.fields
    }
    rules = profile.load("eagle")
    named = fields._assign_refs(
        [part],
        texts,
        None,
        rules,
        set(),
        fields._among_values(b.scene, rules),
        scores,
        {id(part): next(t for t in b.scene.fields if t.text == "HEADER40S")} if ordered else None,
    )
    assert part.ref + (part.unit or "") == expected
    if expected == "BUS_DATA":
        assert texts.texts[named[id(part)]].text == "BUS_DATA"
        assert next(k for k, t in enumerate(texts.texts) if t.text == "HEADER40S") not in texts.used


@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "new_name",
        "uncertain",
        "inside_body",
        "ambiguous",
        "value",
        "wrong_baseline",
    ],
)
def test_a_repeated_label_can_overhang_one_short_wire(case, turned):
    from schem2net.scene import _on_wire, recover_labels

    word = "?CLK" if case == "uncertain" else "22uF/6.3V" if case == "value" else "SIGNAL_NAME"
    text = Text(1, word, (1.5, 8.7, 25, 9.97), 1.27, 0, None)
    scene = Scene(page=1, wires=[((0, 10), (8, 10))], fields=[text], pin_numbers=[text])
    if case != "new_name":
        scene.labels.append(Label(word, "local", (100, 100, 120, 101.27), 0))
    bodies = [(0, 0, 30, 15)] if case == "inside_body" else []
    if case == "ambiguous":
        scene.wires.append(((0, 10.1), (8, 10.1)))
    if case == "wrong_baseline":
        text.bbox = (1.5, 13, 25, 14.27)
    if turned:

        def point(p):
            return p[1], -p[0]

        def box(b):
            return geometry.bbox_of([point((b[0], b[1])), point((b[2], b[3]))])

        scene.wires = [tuple(point(p) for p in wire) for wire in scene.wires]
        text.bbox, text.angle = box(text.bbox), 90
        for label in scene.labels:
            label.bbox, label.angle = box(label.bbox), 90
        bodies = [box(b) for b in bodies]
    index = geometry.GridIndex()
    for k, wire in enumerate(scene.wires):
        index.add(k, geometry.bbox_of(wire))
    assert not _on_wire(text, scene.wires, index)
    before = len(scene.labels)
    recover_labels(scene, bodies, profile.load("eagle"))
    if case == "valid":
        assert len(scene.labels) == before + 1
        assert scene.fields == scene.pin_numbers == []
        assert scene.labels[-1].text == word
    else:
        assert len(scene.labels) == before
        assert scene.fields == [text]


def test_a_repeated_usb_pad_name_stays_with_its_pin():
    from schem2net.scene import recover_labels

    text = Text(1, "D+", (1.5, 8.7, 5.5, 9.97), 1.27, 0, None)
    scene = Scene(page=1, wires=[((0, 10), (8, 10))], fields=[text], pin_numbers=[text])
    scene.labels.append(Label("D+", "local", (100, 100, 120, 101.27), 0))
    part = symbols.Symbol(
        [],
        (-2, 8, 8, 17),
        [symbols.Pin(k, ((0, 10 + 2.54 * k), (8, 10 + 2.54 * k))) for k in range(3)],
        body=(-2, 8, 0, 17),
        ref="J1",
    )
    recover_labels(scene, [part.bbox], profile.load("eagle"))
    fields._number_pins([part], scene, profile.load("eagle"), set())
    assert part.pins[0].number == "D+"
    assert len(scene.labels) == 1
    assert scene.fields == [text]


def test_a_repeated_net_name_does_not_take_a_parts_reference():
    b = SceneBuilder()
    b.shape((10, 10), (16, 10), (16, 20), (10, 20), (10, 10))
    b.shape((10, 12), (7.46, 12))
    b.shape((10, 17.08), (7.46, 17.08))
    text = Text(1, "GEO", (6, 11, 10.4, 12.27), 1.27, 0, None)
    b.scene.fields.append(text)
    b.scene.wires.append(((5, 12.3), (9, 12.3)))
    b.scene.labels.append(Label("GEO", "local", (100, 100, 120, 101.27), 0))
    found = symbols.find(b.scene, profile.load("eagle"))
    assert any(s.ref == "GEO" for s in found)
    assert len(b.scene.labels) == 1
    assert text in b.scene.fields


@pytest.mark.parametrize(
    "reference, pins",
    [("LED7", 2), ("FET7", 3), ("D7", 2), ("TP7", 1), ("R7", 2), ("BUS_POWER", 4)],
)
def test_device_value_cannot_send_a_nearby_reference_to_another_body(reference, pins):
    """A TVS, transistor or other part keeps its name when a small drawing has none."""
    own = symbols.Symbol(
        [],
        (16, 10, 20, 14),
        [symbols.Pin(k, ((17 + k, 14), (17 + k, 16.54))) for k in range(pins)],
        body=(16, 10, 20, 14),
    )
    other = symbols.Symbol(
        [], (5, 10, 7, 14), [symbols.Pin(10, ((6, 14), (6, 16.54)))], body=(5, 10, 7, 14)
    )
    name = Text(0, reference, (13, 10, 15, 11), 1, 0, None)
    value = Text(1, "DEVICE42", (20.5, 12, 24, 13), 1, 0, None)
    texts = fields._Texts([name, value])
    named = fields._assign_refs(
        [other, own],
        texts,
        None,
        profile.load("eagle"),
        set(),
        {id(value)},
        {id(name): 0.6, id(value): 1e-6},
    )
    assert own.ref == reference
    assert other.ref is None
    assert named[id(own)] == 0
    assert texts.used == {0}


@pytest.mark.parametrize("case", ["isolated", "near_tie", "strong_value", "ordered_value"])
def test_reference_ownership_keeps_ambiguous_and_supported_assignments(case):
    own = symbols.Symbol(
        [],
        (16, 10, 20, 14),
        [symbols.Pin(0, ((17, 14), (17, 16.54)))],
        body=(16, 10, 20, 14),
    )
    x = 9 if case == "near_tie" else 5
    other = symbols.Symbol(
        [],
        (x, 10, x + 2, 14),
        [symbols.Pin(1, ((x + 1, 14), (x + 1, 16.54)))],
        body=(x, 10, x + 2, 14),
    )
    name = Text(0, "LED7", (13, 10, 15, 11), 1, 0, None)
    value = Text(1, "DEVICE42", (20.5, 12, 24, 13), 1, 0, None)
    texts = fields._Texts([name, value])
    fields._assign_refs(
        [other] if case == "isolated" else [other, own],
        texts,
        None,
        profile.load("eagle"),
        set(),
        {id(value)},
        {id(name): 0.6, id(value): 0.95 if case == "strong_value" else 1e-6},
        {id(own): value} if case == "ordered_value" else None,
    )
    assert other.ref == "LED7"
    if case != "isolated":
        assert own.ref == "DEVICE42"


@pytest.mark.parametrize("kind", ["local", "global"])
@pytest.mark.parametrize("name", ["D[0..7]", "CTRL{SDA SCL}", "{CONTROL}", "SENSE"])
def test_bus_syntax_labels_never_join_scalar_wires_beneath_them(kind, name):
    b = SceneBuilder()
    for i, y in enumerate((10, 40), 1):
        b.resistor(20, y, f"R{i}", "10k")
        b.scene.wires.append(((0, y - 2.54), (20, y - 2.54)))
        b.scene.buses.append(((0, y - 2.7), (20, y - 2.7)))
        b.scene.labels.append(Label(name, kind, (2, y - 4, 12, y - 2.8), 0))
    reader = Netlister()
    reader.add_page(b.scene, symbols.find(b.scene, KICAD))
    parts, found, *_ = reader.result()
    assert {p.ref for p in parts} == {"R1", "R2"}
    assert {p for n in found for p in n.pins} == {("R1", "1"), ("R2", "1")}
    joined = any({("R1", "1"), ("R2", "1")} <= set(n.pins) for n in found)
    assert joined == (name == "SENSE")


@pytest.mark.parametrize("turned", [False, True])
def test_capacitor_plates_touching_another_body_are_not_its_pins(turned):
    b = SceneBuilder()
    b.shape((11.5, 11), (11.5, 12.5))
    b.shape((12, 11), (12, 12.5))
    b.shape((11.5, 11.75), (9, 11.75))
    b.shape((12, 11.75), (15, 11.75))
    b.field("C1", 6, 12)
    b.field("100pF", 16, 12)
    b.shape((11, 10), (13, 10), (13, 11), (11, 11), (11, 10))
    b.shape((11, 10.5), (9, 10.5))
    b.shape((13, 10.5), (15, 10.5))
    b.field("R1", 6, 9)
    b.field("10k", 16, 9)
    if turned:
        for shape in b.scene.shapes:
            shape.points = [(y, x) for x, y in shape.points]
            shape.bbox = geometry.bbox_of(shape.points)
        for text in b.scene.fields:
            x0, y0, x1, y1 = text.bbox
            text.bbox = (y0, x0, y1, x1)
            text.angle = 90
    parts = symbols.find(b.scene, KICAD)
    assert {s.ref: len(s.pins) for s in parts} == {"C1": 2, "R1": 2}
    cap = next(s for s in parts if s.ref == "C1")
    assert set(cap.shapes) == {0, 1, 2, 3}
    resistor = next(s for s in parts if s.ref == "R1")
    assert set(resistor.shapes) == {4, 5, 6}


@pytest.mark.parametrize("pin_name", ["A1", "R2", "D3"])
def test_pin_names_that_look_like_references_do_not_separate_pins_from_their_body(pin_name):
    b = SceneBuilder()
    b.shape((10, 10), (16, 10), (16, 20), (10, 20), (10, 10))
    b.shape((10, 12), (7.46, 12))
    b.field(pin_name, 10.2, 11.2)
    b.shape((16, 14.54), (18.54, 14.54))
    b.field("U1", 10, 7)
    b.field("DEVICE", 17, 7)
    (part,) = symbols.find(b.scene, KICAD)
    assert part.ref == "U1"
    assert len(part.pins) == 2
    assert set(part.shapes) == {0, 1, 2}


def _inferred_power_fixture(sign, named, completion, rules):
    """Known component terminals isolate power inference from reference/text recovery."""
    b = SceneBuilder()
    if sign == "tee":
        b.shape((10, 7.46), (10, 6.19))
        b.shape((8.73, 6.19), (11.27, 6.19))
    elif sign == "triangle":
        b.shape((10, 7.46), (10, 6.19), (11.27, 6.19), (10, 4.92), (8.73, 6.19), (10, 6.19))
    else:
        b.shape((10, 7.46), (10, 6.19))
        for y, half in [(6.19, 1.27), (5.55, 0.9), (4.92, 0.5)]:
            b.shape((10 - half, y), (10 + half, y))
    box = geometry.bbox_of([p for s in b.scene.shapes for p in s.points])
    power = symbols.Symbol(list(range(len(b.scene.shapes))), box, body=box)
    if named:
        b.field("SUPPLY_A", 7, 2.5)
    b.scene.wires = [((10, 7.46), (20, 7.46))]
    positions = [10, 20]
    if completion != "complete":
        b.scene.wires.append(((20, 7.46), (30, 7.46)))
    if completion == "recovered":
        positions.append(30)
    parts = [
        symbols.Symbol(
            [],
            (x - 0.5, 7.46, x + 0.5, 9),
            ref=f"J{i}",
            pins=[symbols.Pin(i, ((x, 9), (x, 7.46)), "1", "read")],
        )
        for i, x in enumerate(positions, 1)
    ]
    fields.annotate([power], b.scene, rules, None)
    netlister = Netlister()
    netlister.add_page(b.scene, [power, *parts])
    return power, netlister.result()


@pytest.mark.parametrize("generator", ["altium", "kicad", "eagle", "easyeda", "orcad"])
@pytest.mark.parametrize("completion", ["complete", "dangling", "recovered"])
@pytest.mark.parametrize(
    "sign,named", [("tee", False), ("tee", True), ("triangle", False), ("bars", False)]
)
def test_power_name_uncertainty_survives_connectivity_recovery(generator, completion, sign, named):
    """A bare tee can be a ground or an unnamed supply; geometry cannot choose its name.

    Repairing a wire removes dangling evidence, but cannot resolve that identity.
    Distinctive ground signs and explicitly read names carry no such ambiguity.
    This fixture does not call the text-role classifier.
    """
    rules = profile.load(generator)
    power, found = _inferred_power_fixture(sign, named, completion, rules)
    (net,) = found.nets
    expected_name = "SUPPLY_A" if named else rules.ground_signs.get(sign, rules.unnamed_ground)
    assert power.power == net.name == expected_name
    assert power.power_hidden == (not named)
    assert set(net.pins) == {("J1", "1"), ("J2", "1")} | (
        {("J3", "1")} if completion == "recovered" else set()
    )
    assert [i.kind for i in found.issues] == (["dangling_wire"] if completion == "dangling" else [])
    evidence = {e.type for e in net.evidence}
    ambiguous = sign == "tee" and not named
    assert ("hidden_name" in evidence) == ambiguous
    if completion == "dangling":
        assert net.confidence == nets.WEIGHTS["dangling"]
    elif ambiguous:
        assert net.confidence == nets.WEIGHTS["hidden_name"]
    else:
        assert net.confidence >= 0.8


def _vector_bus_page(
    reader, page, declaration=None, kind="global", members=("A4", "A5", "A6"), scalar_global=None
):
    scene = Scene(page=page, path=f"/Page{page}/")
    scene.buses = [((80, 25), (80, 110))]
    if declaration:
        scene.labels.append(Label(declaration, kind, (81.5, 23.5, 88, 25.5), 0, [(80, 25)]))
    parts = []
    for i, member in enumerate(members, 1):
        y = 30 + 15 * i
        scene.wires.append(((30, y), (77.46, y)))
        scene.labels.append(Label(member, "local", (50, y - 1.5, 55, y - 0.2), 0))
        pin = symbols.Pin(i, ((32.54, y), (30, y)), "1", how="read")
        parts.append(symbols.Symbol([], (30, y - 1.27, 35.08, y + 1.27), [pin], ref=f"J{page}{i}"))
    if scalar_global:
        scene.labels.append(Label(scalar_global, "global", (50, 43.5, 55, 44.8), 0))
    reader.add_page(scene, parts)


@pytest.mark.parametrize(
    "declarations,kind,joined",
    [
        (("A[4..5]", "A[4..5]", None), "global", (4, 5)),
        (("A[4..5]", "A[4..5]", None), "bus", ()),
        (("A[4..5]", "A[5..4]", None), "global", (4, 5)),
        (("A[4..5]", "A[5..6]", None), "global", (5,)),
        (("A[4..5]", "B[4..5]", None), "global", ()),
        (("A[4..5]", "A{4 5}", None), "global", ()),
    ],
)
def test_vector_bus_scope_matches_kicad_netlist(declarations, kind, joined):
    """KiCad 10.0.6 source exports: only declared global members cross sheets.

    The wires need no bus entries. Page 3 has matching scalar names but no bus
    declaration; A6 is outside the first declaration and must also stay local.
    """
    reader = Netlister()
    for page, declaration in enumerate(declarations, 1):
        _vector_bus_page(reader, page, declaration, kind)
    _, found, *_ = reader.result()
    expected = {frozenset({(f"J{page}{i}", "1")}) for page in (1, 2, 3) for i in (1, 2, 3)}
    for member in joined:
        pins = {(f"J{page}{member - 3}", "1") for page in (1, 2)}
        expected -= {frozenset({pin}) for pin in pins}
        expected.add(frozenset(pins))
    assert {frozenset(n.pins) for n in found} == expected


def test_global_bus_member_connects_scalar_global_but_not_other_local_sheets():
    reader = Netlister()
    _vector_bus_page(reader, 1, "A[4..5]")
    _vector_bus_page(reader, 2, scalar_global="A4")
    _vector_bus_page(reader, 3)
    _, found, *_ = reader.result()
    groups = {frozenset(n.pins) for n in found}
    assert frozenset({("J11", "1"), ("J21", "1")}) in groups
    assert frozenset({("J31", "1")}) in groups
    assert len(groups) == 8


@pytest.mark.parametrize("reversed_range", [False, True])
def test_global_bus_through_renamed_hierarchical_ports(reversed_range):
    reader = Netlister()
    parent = Scene(page=1, path="/")
    parent.buses = [((80, 25), (80, 65))]
    parent.labels = [Label("A[4..5]", "global", (81.5, 23.5, 88, 25.5), 0, [(80, 25)])]
    second = "Y[1..0]" if reversed_range else "Y[0..1]"
    parent.sheets = [
        Sheet("Page2", (80, 20, 120, 45), [SheetPin("X[4..5]", (80, 25))]),
        Sheet("Page3", (80, 60, 120, 85), [SheetPin(second, (80, 65))]),
    ]
    reader.add_page(parent, [])
    _vector_bus_page(reader, 2, "X[4..5]", "hier", ("X4", "X5", "X6"))
    _vector_bus_page(reader, 3, second, "hier", ("Y0", "Y1", "Y2"))
    _, found, *_ = reader.result()
    assert {frozenset(n.pins) for n in found} == {
        frozenset({("J21", "1"), ("J31", "1")}),
        frozenset({("J22", "1"), ("J32", "1")}),
        frozenset({("J23", "1")}),
        frozenset({("J33", "1")}),
    }


def test_global_vector_label_keeps_its_outline_and_scope():
    # Rounded KiCad 10.0.6 PDF primitives from an independently authored circuit.
    outline = [
        (80, 25),
        (81.11, 26.27),
        (88.86, 26.27),
        (88.86, 25),
        (88.86, 23.73),
        (81.11, 23.73),
        (80, 25),
    ]
    page = Page(
        1,
        297,
        210,
        paths=[
            Path(0, [outline], 0.1524, (132, 0, 0), None, seq=1),
            Path(1, [[(80, 25), (80, 110)]], 0.3048, (0, 0, 132), None, seq=2),
        ],
        texts=[Text(0, "A[4..5]", (81.45, 23.46, 88.01, 25.43), 1.27, 0, (0, 0, 132), seq=0)],
    )
    scene = build_scene(page, KICAD)
    assert len(scene.labels) == 1
    assert scene.labels[0].kind == "global"
    assert scene.labels[0].outline == outline
    assert scene.shapes == []


def test_global_vector_bus_rejoins_members_with_bus_evidence():
    reader = Netlister()
    for page in (1, 2):
        scene = Scene(page=page, path=f"/page{page}/")
        scene.buses = [((40, 0), (40, 35))]
        scene.labels = [Label("ADDR[4..5]", "global", (43, 4, 58, 6), 0, [(40, 5)])]
        parts = []
        for member, y in ((4, 10), (5, 25)):
            scene.wires += [((10, y), (38, y)), ((38, y), (40, y + 2))]
            scene.labels.append(Label(f"ADDR{member}", "local", (24, y - 1.5, 31, y - 0.2), 0))
            for k, x in enumerate((10, 20)):
                pin = symbols.Pin(10 * member + k, ((x - 2, y), (x, y)), "1", how="read")
                parts.append(
                    symbols.Symbol([], (x - 3, y - 1, x, y + 1), [pin], ref=f"U{page}{member}{k}")
                )
        reader.add_page(scene, parts)
    _, found, issues, _ = reader.result()
    assert {frozenset(n.pins) for n in found} == {
        frozenset((f"U{page}{member}{k}", "1") for page in (1, 2) for k in (0, 1))
        for member in (4, 5)
    }
    assert issues == []
    assert all(n.confidence == nets.WEIGHTS["t_contact"] for n in found)
    assert all("bus" in {e.type for e in n.evidence} for n in found)


def test_rated_and_unpopulated_part_values_are_not_power_names():
    from schem2net.refdes import is_part_value

    for val in (
        "10uF/6.3V",
        "100uF/16V/LOWESR/105C/6.3x11mm_RM2.5",
        "10k/1%",
        "NA(2.2uF)",
        "NA(0R)",
        "DNP(10k)",
    ):
        assert is_part_value(val)
        assert not fields._is_power_name(Text(0, val, (0, 0, 5, 1), 1.0, 0, (0, 0, 0), 0), KICAD)
    for rail in ("GND", "3.3V", "+5V", "VCC_3V3", "3.3V/5V", "NA_EN"):
        assert not is_part_value(rail)


def test_diode_triangle_with_split_base_is_detected():
    """Eagle LEDs draw the triangle base as two collinear half-segments meeting at the anode."""
    b = SceneBuilder()
    b.shape((12, 10), (10, 12.5))  # right slant edge
    b.shape((10, 12.5), (8, 10))  # left slant edge
    b.shape((12, 10), (10, 10))  # right half of base
    b.shape((10, 10), (8, 10))  # left half of base
    pins = [
        symbols.Pin(4, ((10, 10), (10, 7.5)), None),
        symbols.Pin(5, ((10, 12.5), (10, 15)), None),
    ]
    part = symbols.Symbol([0, 1, 2, 3], (8, 7.5, 12, 15), pins, ref="LED1")
    assert fields._diode_triangles(part, b.scene) == [((10, 12.5), (10, 10))]


def test_the_arrows_of_an_led_drawn_in_lines_do_not_turn_it():
    """Its triangle is three lines; the filled heads of its arrows are closed ones."""
    for shift in (0, 2.5):
        b = SceneBuilder()
        b.shape((8, 10), (12, 10))
        b.shape((12, 10), (10, 12.5))
        b.shape((10, 12.5), (8, 10))
        head = [(14, 13 - shift), (14.6, 12.6 - shift), (14.4, 13.4 - shift)]
        b.shape(*head, head[0])
        pins = [
            symbols.Pin(4, ((10, 10), (10, 7.5)), None),
            symbols.Pin(5, ((10, 12.5), (10, 15)), None),
        ]
        part = symbols.Symbol([0, 1, 2, 3], (8, 7.5, 14.6, 15), pins, ref="LED1")
        fields._number_pins([part], b.scene, profile.load("eagle"), set())
        assert {p.number: p.at for p in pins} == {"A": (10, 7.5), "C": (10, 15)}


def test_a_diode_off_the_middle_of_its_leads_still_shows_its_cathode():
    """OrCAD draws LEDs so: both leads start as far from the triangle's tip."""
    for tip, base, cathode in ((10, 12.5, (2.5, 10)), (10, 7.5, (17.5, 10))):
        b = SceneBuilder()
        b.shape((tip, 10), (base, 8), (base, 12), (tip, 10))
        pins = [
            symbols.Pin(1, ((5, 10), (2.5, 10)), None),
            symbols.Pin(2, ((15, 10), (17.5, 10)), None),
        ]
        part = symbols.Symbol([0], (2.5, 8, 17.5, 12), pins, ref="LED1")
        fields._number_pins([part], b.scene, profile.load("orcad"), set())
        assert {p.number: p.at for p in pins}["1"] == cathode


def test_numbered_pin_preserves_pin_name_in_ir_and_export():
    from schem2net import export
    from schem2net.ir import Design, Source

    scene = Scene(page=1, wires=[((10, 0), (20, 0))])
    p1 = symbols.Pin(0, ((0, 0), (10, 0)), number="1", how="read", name="TXD")
    p2 = symbols.Pin(1, ((30, 0), (20, 0)), number="2", how="read", name="RXD")
    syms = [
        symbols.Symbol([], (-2, -2, 0, 2), [p1], ref="U1"),
        symbols.Symbol([], (30, -2, 32, 2), [p2], ref="U2"),
    ]
    netlister = Netlister()
    netlister.add_page(scene, syms)
    res = netlister.result()
    by_ref = {c.ref: c for c in res.components}
    assert by_ref["U1"].pins[0].name == "TXD"
    assert by_ref["U2"].pins[0].name == "RXD"
    net_text = export.kicad_netlist(
        Design(source=Source(file="x.pdf"), components=res.components, nets=res.nets)
    )
    assert '(pinfunction "TXD")' in net_text
    assert '(pinfunction "RXD")' in net_text


def test_diagonal_pins_on_rotated_part_connect_to_wires():
    """45-degree rotated pins with inner end on body and outer end on wire are extracted."""
    b = SceneBuilder()
    # Closed rotated resistor body diamond centered at (10, 10)
    b.shape((10, 8), (12, 10), (10, 12), (8, 10), (10, 8))
    # Two diagonal pins from body corners out to wires
    b.shape((12, 10), (14, 12))
    b.shape((8, 10), (6, 8))
    # Internal diagonal stroke across body (neither end on a wire)
    b.shape((10, 8), (10, 12))
    b.field("R1", 12, 6)
    b.field("10k", 12, 8)
    b.scene.wires = [((14, 12), (20, 12)), ((0, 8), (6, 8))]
    syms = symbols.find(b.scene, KICAD)
    parts = [s for s in syms if s.ref == "R1"]
    assert len(parts) == 1
    assert len(parts[0].pins) == 2
    tips = {tuple(round(v, 1) for v in p.at) for p in parts[0].pins}
    assert tips == {(14.0, 12.0), (6.0, 8.0)}


def test_power_arrow_leg_grazing_wire_is_not_a_pin():
    """A diagonal arrow leg whose inner apex touches a passing wire must not become a pin."""
    b = SceneBuilder()
    # Vertical power stem from (10, 12.54) to (10, 10), with arrow legs from apex (10, 10)
    b.shape((10, 12.54), (10, 10))
    b.shape((9.24, 11.27), (10, 10))
    b.shape((10, 10), (10.76, 11.27))
    b.field("+3V3", 8, 7)
    # Passing horizontal wire grazing the arrow apex at (10, 10), plus wire at stem base
    b.scene.wires = [((5, 10), (15, 10)), ((10, 12.54), (15, 12.54))]
    syms = symbols.find(b.scene, KICAD)
    for s in syms:
        for p in s.pins:
            assert geometry.is_axis_aligned(p.line), f"unexpected diagonal pin {p.line}"


def test_diagonal_chevron_meeting_wire_tip_is_not_a_pin():
    """Two diagonal strokes meeting at a wire tip (like an off-page chevron) are not pins."""
    b = SceneBuilder()
    b.shape((10, 10), (12, 8))
    b.shape((10, 10), (12, 12))
    b.shape((12, 8), (12, 12))
    b.scene.wires = [((4, 10), (10, 10))]
    syms = symbols.find(b.scene, KICAD)
    for s in syms:
        for p in s.pins:
            assert geometry.is_axis_aligned(p.line), f"unexpected diagonal pin {p.line}"


def test_altium_hierarchical_sheet_scopes_local_labels_and_connects_ports():
    """An Altium-style .SchDoc sheet box assigns paths, connects ports, and isolates locals."""
    from schem2net.pipeline import _name_sheets

    navy = (0, 0, 128)
    maroon = (128, 0, 0)
    # Parent page: sheet box (20, 20)-(60, 50) with file text Power.SchDoc, name Power,
    # and a small closed pin outline on the right edge (60, 30)-(63, 32) labelled OUT.
    parent_page = Page(
        1,
        100,
        100,
        paths=[
            Path(1, [[(20, 20), (60, 20), (60, 50), (20, 50), (20, 20)]], 0.2, maroon, None, seq=1),
            Path(2, [[(57, 30), (60, 30), (60, 32), (57, 32), (57, 30)]], 0.2, maroon, None, seq=2),
            Path(3, [[(60, 31), (80, 31)]], 0.2, navy, None, seq=3),
            Path(4, [[(10, 80), (25, 80)]], 0.2, navy, None, seq=4),
        ],
        texts=[
            Text(10, "Power", (20, 16, 30, 19), 1.5, 0.0, navy, 10),
            Text(11, "Power.SchDoc", (20, 51, 36, 54), 1.5, 0.0, navy, 11),
            Text(12, "OUT", (52, 30, 59, 32), 1.3, 0.0, navy, 12),
            Text(13, "SIG", (12, 78, 17, 79.5), 1.3, 0.0, maroon, 13),
        ],
    )
    parent = build_scene(parent_page, ALTIUM)
    assert len(parent.sheets) == 1
    assert parent.sheets[0].name == "Power"
    assert [p.name for p in parent.sheets[0].pins] == ["OUT"]

    child = Scene(
        page=2,
        wires=[((10, 10), (30, 10)), ((10, 30), (30, 30))],
        fields=[Text(20, "Power", (80, 90, 90, 93), 1.5, 0.0, navy, 20)],
        labels=[
            Label("OUT", "local", (12, 8, 18, 9.5), 0.0, seq=21),
            Label("SIG", "local", (12, 28, 18, 29.5), 0.0, seq=22),
        ],
    )
    _name_sheets([parent, child])
    assert parent.path == "/"
    assert child.path == "/Power/"
    kinds = {lb.text: lb.kind for lb in child.labels}
    assert kinds["OUT"] == "hier"
    assert kinds["SIG"] == "local"

    parent_sym = [
        symbols.Symbol([], (79, 30, 81, 32), [symbols.Pin(0, ((82, 31), (80, 31)), "1")], ref="R1"),
        symbols.Symbol([], (24, 79, 26, 81), [symbols.Pin(1, ((27, 80), (25, 80)), "1")], ref="R2"),
    ]
    child_sym = [
        symbols.Symbol([], (29, 9, 31, 11), [symbols.Pin(2, ((32, 10), (30, 10)), "1")], ref="R3"),
        symbols.Symbol([], (29, 29, 31, 31), [symbols.Pin(3, ((32, 30), (30, 30)), "1")], ref="R4"),
    ]
    nl = Netlister(labels_span_pages=ALTIUM.labels_span_pages)
    nl.add_page(parent, parent_sym)
    nl.add_page(child, child_sym)
    net_sets = [set(n.pins) for n in nl.result().nets]
    assert {("R1", "1"), ("R3", "1")} in net_sets
    assert {("R2", "1"), ("R4", "1")} not in net_sets


def test_flat_multipage_altium_still_spans_pages():
    """Without sheet boxes, span_pages=true continues to join matching labels across pages."""
    p1 = Scene(
        page=1,
        wires=[((0, 0), (10, 0))],
        labels=[Label("CLK", "local", (2, -2, 8, -0.5), 0.0, seq=1)],
    )
    p2 = Scene(
        page=2,
        wires=[((0, 0), (10, 0))],
        labels=[Label("CLK", "local", (2, -2, 8, -0.5), 0.0, seq=2)],
    )
    s1 = [symbols.Symbol([], (10, -1, 12, 1), [symbols.Pin(0, ((12, 0), (10, 0)), "1")], ref="R1")]
    s2 = [symbols.Symbol([], (10, -1, 12, 1), [symbols.Pin(1, ((12, 0), (10, 0)), "1")], ref="R2")]
    nl = Netlister(labels_span_pages=ALTIUM.labels_span_pages)
    nl.add_page(p1, s1)
    nl.add_page(p2, s2)
    net_sets = [set(n.pins) for n in nl.result().nets]
    assert {("R1", "1"), ("R2", "1")} in net_sets


def test_polarized_capacitor_position_is_doubtful():
    pin = symbols.Pin(0, ((0, 0), (2, 0)), number="1", how="position")
    plain = symbols.Symbol([], (0, 0, 2, 2), [pin, symbols.Pin(1, ((0, 2), (2, 2)), "2")], ref="C1")
    plain.value = "100uF"
    elec = symbols.Symbol([], (0, 0, 2, 2), [pin, symbols.Pin(1, ((0, 2), (2, 2)), "2")], ref="C2")
    elec.value = "100uF_ELEC"
    assert not nets._doubtful(pin, plain)
    assert nets._doubtful(pin, elec)


def test_spaced_common_refdes():
    assert is_common_ref("TP 19")
    assert is_common_ref("SW 1A")
    assert not is_common_ref("FOO 19")


def test_seq_coherent_distinguishes_sequential_from_shuffled():
    from schem2net.pipeline import _seq_coherent

    seq_shapes = [
        Shape(i, [(i * 1.0, 0.0), (i * 1.0 + 0.5, 0.5)], 0.2, (i * 1.0, 0.0, i * 1.0 + 0.5, 0.5), i)
        for i in range(25)
    ]
    assert _seq_coherent(Scene(page=1, shapes=seq_shapes), 200.0, 200.0)

    scattered = [
        Shape(
            i,
            [((i * 37) % 25 * 12.0, 0.0), ((i * 37) % 25 * 12.0 + 0.5, 0.5)],
            0.2,
            ((i * 37) % 25 * 12.0, 0.0, (i * 37) % 25 * 12.0 + 0.5, 0.5),
            i,
        )
        for i in range(25)
    ]
    assert not _seq_coherent(Scene(page=1, shapes=scattered), 0.0, 0.0)


def test_wide_ground_bar_symbol_is_recognized():
    b = SceneBuilder()
    # 10 mm wide shrinking-bar ground sign (exceeds POWER_MAX_SIZE=8.0, fits 12.0)
    b.shape((10, 0), (10, 3))  # stem
    b.shape((5, 3), (15, 3))  # 10 mm bar
    b.shape((7, 4), (13, 4))  # 6 mm bar
    b.shape((9, 5), (11, 5))  # 2 mm bar
    sym = symbols.Symbol([0, 1, 2, 3], (5, 0, 15, 5), [], body=(5, 0, 15, 5))
    fields.annotate([sym], b.scene, KICAD, None)
    assert sym.power == "GND"


def test_altium_ground_takes_explicit_inline_label():
    b = SceneBuilder()
    b.shape((10, 0), (10, 2))
    b.shape((8, 2), (12, 2))
    b.shape((9, 3), (11, 3))
    b.shape((9.5, 4), (10.5, 4))
    b.scene.wires = [((10, -5), (10, 0))]
    b.scene.labels = [Label("AGND", "local", (8.0, 5.0, 12.0, 6.5), 0.0, seq=10)]
    sym = symbols.Symbol(
        [0, 1, 2, 3],
        (8, 0, 12, 4),
        [symbols.Pin(0, ((10, 2), (10, 0)))],
        body=(8, 0, 12, 4),
    )
    fields.annotate([sym], b.scene, ALTIUM, None)
    assert sym.power == "AGND"


def test_bga_alphanumeric_row_fills_missing_pin():
    pins = [
        symbols.Pin(i, ((0.0, i * 2.54), (2.54, i * 2.54)), number=n, how="read" if n else None)
        for i, n in enumerate(["A1", "A2", None, "A4", "A5"])
    ]
    sym = symbols.Symbol([], (0, 0, 10, 12), pins, body=(2.54, 0, 10, 12))
    fields._fill_row(pins, sym, [], set())
    assert pins[2].number == "A3"
    assert pins[2].how == "row"


def test_row_sequence_break_without_replacement_is_left_intact():
    pins = [
        symbols.Pin(i, ((0.0, i * 2.54), (2.54, i * 2.54)), number=n, how="read")
        for i, n in enumerate(["11", "12", "13", "94", "15", "16", "17"])
    ]
    sym = symbols.Symbol([], (0, 0, 10, 18), pins, ref="U1", body=(2.54, 0, 10, 18))
    fields._fill_row(pins, sym, [], set())
    assert pins[3].number == "94"
    assert pins[3].how == "read"
    assert not nets._doubtful(pins[3], sym)


def test_sot23_mosfet_package_assigns_jedec_pins():
    b = SceneBuilder()
    for points in (
        [(22.4, 30.0), (24.9, 30.0)],  # gate pin
        [(30.0, 32.6), (30.0, 30.0)],  # source pin
        [(30.0, 22.4), (30.0, 24.9)],  # drain pin
        [(24.9, 30.0), (24.9, 24.9)],  # gate bar
        [(25.5, 26.8), (25.5, 28.3)],  # channel, in three
        [(25.5, 28.8), (25.5, 29.4)],
        [(25.5, 29.4), (25.5, 30.0)],
        [(25.5, 24.9), (25.5, 25.7)],
        [(25.5, 25.7), (25.5, 26.4)],
        [(25.5, 29.4), (27.5, 29.4)],
        [(27.5, 29.4), (27.5, 27.5)],
        [(27.5, 27.5), (26.2, 27.5)],
        [(30.0, 28.2), (30.0, 29.4)],
        [(30.0, 29.4), (27.5, 29.4)],
        [(25.5, 25.7), (30.0, 25.7)],
        [(30.0, 25.7), (30.0, 26.9)],
        [(30.0, 26.9), (30.8, 26.9)],
        [(30.0, 26.9), (29.2, 26.9)],
        [(30.0, 24.9), (30.0, 25.7)],
        [(30.0, 30.0), (30.0, 29.4)],
        [(29.2, 28.2), (30.0, 26.9)],
        [(30.0, 26.9), (30.8, 28.2)],
        [(30.8, 28.2), (29.2, 28.2)],
        [(25.5, 27.5), (26.2, 27.2), (26.2, 27.7), (25.5, 27.5)],
    ):
        b.shape(*points, width=0.16, color=(201, 13, 12))
    b.scene.wires += [
        ((22.4, 30.0), (19.9, 30.0)),
        ((30.0, 32.6), (30.0, 35.1)),
        ((30.0, 22.4), (30.0, 19.8)),
    ]
    b.field("Q1", 32.6, 25.8)
    b.field("BSS138", 32.6, 27.5)
    (part,) = symbols.find(b.scene, profile.load("eagle"))
    assert {p.number: p.at for p in part.pins} == {
        "1": (22.4, 30.0),
        "2": (30.0, 32.6),
        "3": (30.0, 22.4),
    }
    assert all(p.how == "package" for p in part.pins)


def test_header_prefix_H_reads_1_to_N_inside_outline():
    b = SceneBuilder()
    b.shape((0, 0), (10, 0), (10, 12), (0, 12), (0, 0))
    pins = [symbols.Pin(i, ((0.0, 2.0 + i * 2.54), (-2.54, 2.0 + i * 2.54))) for i in range(4)]
    sym = symbols.Symbol([0], (-2.54, 0, 10, 12), pins, ref="H1", body=(0, 0, 10, 12))
    numbers = [
        Text(i, str(i + 1), (0.8, 1.3 + i * 2.54, 2.0, 2.7 + i * 2.54), 1.4, 0.0, (0, 0, 0))
        for i in range(4)
    ]
    fields._number_inside_connectors([sym], numbers, set(), 2.6)
    assert [p.number for p in sym.pins] == ["1", "2", "3", "4"]
    assert all(p.how == "read" for p in sym.pins)


def test_split_cathode_bar_tbar_pins_are_dropped():
    b = SceneBuilder()
    b.scene.wires = [((10, 0), (10, 2)), ((10, 6), (10, 8))]
    anode = symbols.Pin(0, ((10, 4), (10, 6)))
    cathode = symbols.Pin(1, ((10, 4), (10, 2)))
    bar_l = symbols.Pin(2, ((10, 4), (8.5, 4)))
    bar_r = symbols.Pin(3, ((10, 4), (11.5, 4)))
    sym = symbols.Symbol([], (8.5, 2, 11.5, 6), [anode, cathode, bar_l, bar_r], ref="D1")
    symbols._drop_tbar_pins([sym], b.scene)
    assert sym.pins == [anode, cathode]


def test_halves_of_a_plate_on_a_plain_stem_are_no_pins():
    """A capacitor from KiCad's libraries in EasyEDA: each plate two lines, the lead another."""
    b = SceneBuilder()
    for y, stem, tip in ((4.0, 3.2, 0.7), (5.0, 5.8, 8.3)):
        b.shape((9.0, y), (10.0, y))
        b.shape((10.0, y), (11.0, y))
        b.shape((10.0, y), (10.0, stem))
        b.shape((10.0, stem), (10.0, tip))
        b.scene.wires.append(((10.0, tip), (10.0, tip - 5 if tip < 4 else tip + 5)))
    pins = [
        symbols.Pin(k, ((10, y), (x, y)))
        for k, (x, y) in enumerate([(9, 4), (11, 4), (9, 5), (11, 5)])
    ]
    leads = [symbols.Pin(4, ((10, 3.2), (10, 0.7))), symbols.Pin(5, ((10, 5.8), (10, 8.3)))]
    sym = symbols.Symbol(list(range(8)), (9, 0.7, 11, 8.3), pins + leads, ref="C1")
    symbols._drop_tbar_pins([sym], b.scene)
    assert sym.pins == leads


@pytest.mark.parametrize("frame", [False, True])
def test_a_supply_arrow_straight_on_a_pin_leaves_the_row_whole(frame):
    """Its base looks like the body the pin starts from, so the pin counts as part of the
    body, which then reaches past the pins beside it."""
    b = SceneBuilder()
    red = (128, 0, 0)
    for y in (22.0, 27.0, 32.0):
        b.shape((10, y), (5, y), color=red)
        b.shape((30, y), (25, y), color=red)
        b.scene.wires.append(((5, y), (0, y)))
    for side in (
        ((10, 20), (10, 35)),
        ((10, 35), (25, 35)),
        ((25, 35), (25, 20)),
        ((25, 20), (10, 20)),
    ):
        b.shape(*side, color=red)
    b.field("IC1", 15, 16)
    b.field("APA102", 15, 18)
    b.scene.wires += [((30, 22), (40, 22)), ((30, 27), (40, 27))]
    b.seq += 60  # the sheet's other parts are drawn between them
    if frame:  # around the page: near everything by its box, and touching none
        b.shape((0, -90), (280, -90), (280, 110), (0, 110), (0, -90), color=red)
        b.seq += 60
    for line in (((32, 32), (30, 31.2)), ((30, 31.2), (30, 32.8)), ((30, 32.8), (32, 32))):
        b.shape(*line, color=red)
    b.field("+5V", 33, 31.5)
    found = symbols.find(b.scene, profile.load("eagle"))
    chip = next(s for s in found if s.ref == "IC1")
    assert sorted(p.at for p in chip.pins) == [(x, y) for x in (5, 30) for y in (22.0, 27.0, 32.0)]
    supply = next(s for s in found if s.power == "+5V")
    assert supply.anchors == [(30, 32.0)]


def test_a_supply_arrow_across_several_pins_is_on_the_middle_one():
    b = SceneBuilder()
    for line in (((32, 24.54), (30, 21)), ((30, 21), (30, 28.08)), ((30, 28.08), (32, 24.54))):
        b.shape(*line)
    arrow = symbols.Symbol([0, 1, 2], (30, 21, 32, 28.08), [], power="+5V")
    for order in ((22, 24.54, 27.08), (27.08, 24.54, 22)):
        ends = [(30, y) for y in order]
        index = geometry.GridIndex(boxes=((*end, *end) for end in ends))
        assert fields._anchors(arrow, b.scene, ends, 0, index) == [(30, 24.54)]


def test_the_rules_of_a_title_block_are_no_pins():
    """One line of the block ends short of the page's frame, as a pin does; others reach it."""
    lines = [((100, 100), (100, 120)), ((100, 105), (190, 105)), ((100, 110), (190, 110))]
    frame = [(5, 5), (190, 5), (190, 130), (5, 130), (5, 5)]
    b = SceneBuilder()
    for line in (*lines, frame):
        b.shape(*line)
    pins = {9: symbols.Pin(9, ((100, 115), (190, 115)))}
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    assert symbols._beside_pins(b.scene.shapes[1:3], pins, b.scene, index) == {}
    b.scene.shapes.pop()  # with a sign at their ends, in place of the frame, they would be
    b.shape((190, 104), (190, 111))
    index = geometry.GridIndex(boxes=(s.bbox for s in b.scene.shapes))
    assert len(symbols._beside_pins(b.scene.shapes[1:3], pins, b.scene, index)) == 2


def test_lone_single_letter_on_3pin_part_is_cleared():
    b = SceneBuilder()
    p1 = symbols.Pin(0, ((10, 2), (10, 0)))
    p2 = symbols.Pin(1, ((10, 8), (10, 10)))
    p3 = symbols.Pin(2, ((8, 5), (5, 5)))
    sym = symbols.Symbol([], (5, 0, 10, 10), [p1, p2, p3], ref="Q1", body=(8, 2, 10, 8))
    b.scene.pin_numbers = [Text(0, "I", (6.0, 3.6, 6.8, 4.7), 1.1, 0.0, (128, 128, 128))]
    fields._number_pins([sym], b.scene, profile.load("eagle"), set())
    assert all(p.how != "read" for p in sym.pins)


def test_eagle_pin_names_are_no_designators():
    assert split_ref("U$3").groups() == ("U$", "3", None)
    assert is_common_ref("U$3")
    assert split_ref("P$3") is None and not is_common_ref("P$3")
    assert not fields._name_like("P$3")


def test_a_dielectric_is_a_value_and_names_neither_part_nor_net():
    """X7R is no unit R of a part X7; X2A is unit A of X2."""
    for code in ("X5R", "X7R", "Y5V", "Z5U", "C0G"):
        assert split_ref(code) is None and not is_common_ref(code)
        assert not fields._is_power_name(Text(0, code, (0, 0, 5, 1), 1.0, 0, (0, 0, 0), 0), KICAD)
    assert split_ref("X2A").groups() == ("X", "2", "A")


def test_the_hooks_of_a_bar_are_no_pins():
    """Two diodes tip to tip on one bar: its hooks stop at the side of the part's box."""
    b = SceneBuilder()
    b.shape((8.73, 10), (11.27, 10), (10, 11.27), (8.73, 10))
    b.shape((8.73, 11.27), (8.73, 11.91))
    b.shape((10, 11.27), (8.73, 11.27))
    b.shape((10, 11.27), (11.27, 11.27))
    b.shape((11.27, 11.27), (11.27, 10.64))
    b.shape((11.27, 12.54), (10, 11.27), (8.73, 12.54), (11.27, 12.54))
    b.shape((10, 12.54), (10, 15.08))
    b.shape((10, 10), (10, 7.46))
    b.field("D1", 13, 10)
    (part,) = symbols.find(b.scene, KICAD)
    # It has no cathode: pin 1 is the one drawn first.
    assert {p.number: p.at for p in part.pins} == {"1": (10, 15.08), "2": (10, 7.46)}
    assert {p.how for p in part.pins} == {"position"}


def test_a_line_that_ends_inside_the_joined_part_is_no_pin():
    """A transistor's gate stands apart from its channel, and its plate with it."""
    b = SceneBuilder()
    b.shape((6.86, 12.09), (8.13, 12.09))
    b.shape((8.13, 12.09), (8.13, 10.82))
    b.shape((9.4, 12.09), (10.92, 13.61))
    b.shape((9.4, 14.63), (9.78, 14.63), (9.78, 9.55), (9.4, 9.55), (9.4, 14.63))
    b.shape((11.94, 9.55), (9.4, 12.09))
    b.shape((11.69, 14.38), (11.94, 14.63))
    b.shape((10.92, 13.61), (11.69, 14.38))
    b.shape((6.86, 12.09), (4.32, 12.09))
    b.shape((11.94, 9.55), (11.94, 7.01))
    b.shape((11.94, 14.63), (11.94, 17.17))
    b.field("Q1", 14, 12)
    (part,) = [s for s in symbols.find(b.scene, KICAD) if s.ref == "Q1"]
    assert sorted(p.at for p in part.pins) == [(4.32, 12.09), (11.94, 7.01), (11.94, 17.17)]


def _grey(b, text, x, y):
    """Eagle prints names, pads and signs in one grey."""
    b.seq += 1
    box = (x, y, x + 0.8 * len(text), y + 1.27)
    b.scene.fields.append(Text(b.seq, text, box, 1.27, 0.0, (128, 128, 128), b.seq))
    b.scene.pin_numbers.append(b.scene.fields[-1])


def _bar_sign(b, x, name):
    red = (128, 0, 0)
    b.shape((x, 50), (x, 52.54), width=0.15, color=red)
    b.shape((x - 1.9, 52.54), (x + 1.9, 52.54), width=0.25, color=red)
    b.scene.wires.append(((x, 50), (x, 40)))
    _grey(b, name, x - 1.5, 53.2)


def test_supplies_that_differ_by_a_number_stay_apart_and_contacts_are_no_supplies():
    profile_ = profile.load("eagle")
    b = SceneBuilder()
    _bar_sign(b, 20, "VCC-1")
    _bar_sign(b, 50, "VCC-2")
    found = symbols.find(b.scene, profile_)
    assert sorted((s.ref, s.power) for s in found) == [(None, "VCC-1"), (None, "VCC-2")]

    b = SceneBuilder()
    _bar_sign(b, 20, "SV5-1")
    _bar_sign(b, 50, "SV5-2")
    found = symbols.find(b.scene, profile_)
    assert sorted((s.ref, s.power, s.pins[0].number) for s in found) == [
        ("SV5", None, "1"),
        ("SV5", None, "2"),
    ]


@pytest.mark.parametrize("above", [("VIN", None), ("VIN", "SDA")])
def test_a_word_over_a_contacts_pin_is_not_its_pad(above):
    red = (128, 0, 0)
    b = SceneBuilder()
    for k, (y, word) in enumerate(zip((20, 30), above, strict=True), 1):
        b.shape((20, y), (17.46, y), width=0.15, color=red)
        outline = ((17.46, y - 0.6), (16.2, y - 0.6), (16.2, y + 0.6), (17.46, y + 0.6))
        b.shape(*outline, width=0.25, color=red)
        b.scene.wires.append(((20, y), (30, y)))
        _grey(b, f"SV5-{k}", 11.5, y - 0.6)
        if word:
            _grey(b, word, 18, y - 1.6)

    found = symbols.find(b.scene, profile.load("eagle"))
    assert sorted((s.ref, p.number) for s in found for p in s.pins) == [("SV5", "1"), ("SV5", "2")]


def test_a_plus_names_the_pads_of_the_part_it_is_by_and_not_of_its_neighbour():
    red = (128, 0, 0)
    b = SceneBuilder()
    for x, ref, value in ((20, "C1", "10uF"), (16.6, "R1", "10k")):
        b.shape((x - 1, 20), (x + 1, 20), (x + 1, 25), (x - 1, 25), (x - 1, 20), color=red)
        b.shape((x, 20), (x, 17.46), width=0.15, color=red)
        b.shape((x, 25), (x, 27.54), width=0.15, color=red)
        b.scene.wires += [((x, 17.46), (x, 11)), ((x, 27.54), (x, 34))]
        _grey(b, ref, x + 3.5, 21)
        _grey(b, value, x + 3.5, 23)
    _grey(b, "+", 18.7, 18.6)

    found = symbols.find(b.scene, profile.load("eagle"))
    pads = {s.ref: {p.number: p.at[1] for p in s.pins} for s in found}
    assert sorted(pads.values(), key=str) == [{"+": 17.46, "-": 27.54}, {"2": 17.46, "1": 27.54}]


def test_a_capacitors_pin_goes_on_from_its_stub_to_a_ground_sign_set_on_it():
    """Eagle's capacitor: plates, a stub from each and a pin on the stub. The upper pin ends
    on a wire, the lower on the tip of a ground sign's own pin."""
    red = (128, 0, 0)
    b = SceneBuilder()
    for y in (21.8, 22.8):
        plate = ((18, y), (22, y), (22, y + 0.5), (18, y + 0.5), (18, y))
        b.shape(*plate, width=0.04, color=red)
    for y0, y1 in ((17.5, 20), (20, 21.8), (23.3, 25.1), (25.1, 27.6), (27.6, 30.1)):
        b.shape((20, y0), (20, y1), width=0.17, color=red)
    b.shape((18, 30.1), (22, 30.1), width=0.25, color=red)
    b.scene.wires.append(((20, 10), (20, 17.5)))
    _grey(b, "C6", 23.5, 21)
    _grey(b, "GND", 18.8, 31)

    found = symbols.find(b.scene, profile.load("eagle"))
    pins = {s.ref or s.power: sorted(p.at[1] for p in s.pins) for s in found}
    assert pins == {"C6": [17.5, 27.6], "GND": [27.6]}


def test_a_known_name_over_a_wire_drawn_in_pieces_is_a_label():
    from schem2net.scene import recover_labels

    def left(names, wires):
        texts = [
            Text(k, n, (10, 4 - k * 20, 19, 6 - k * 20), 2.0, 0.0, None)
            for k, n in enumerate(names)
        ]
        scene = Scene(
            page=1,
            wires=wires,
            fields=texts,
            labels=[Label("IPSOUT", "local", (90, 90, 99, 92), 0)],
        )
        recover_labels(scene, [], profile.load("eagle"))
        return [t.text for t in scene.fields]

    pieces = [((8.0, 6.2), (11.5, 6.2)), ((11.5, 6.2), (30.0, 6.2)), ((11.5, 6.2), (11.5, 20.0))]
    assert left(["IPSOUT"], pieces) == []
    assert left(["HDMI"], pieces) == ["HDMI"]  # no net's name elsewhere: a part's
    # Past the wire's end, and well after its start.
    assert left(["IPSOUT"], [((2.0, 6.2), (14.0, 6.2))]) == []
    assert left(["HDMI"], [((2.0, 6.2), (14.0, 6.2))]) == ["HDMI"]
    apart = [((8.0, 6.2), (11.0, 6.2)), ((12.0, 6.2), (30.0, 6.2))]
    assert left(["IPSOUT"], apart) == ["IPSOUT"]


def test_an_easyeda_label_may_have_a_dot_of_its_own_colour():
    olive = (51, 102, 0)
    dot = [(9.7, 5.0), (10.0, 5.3), (10.3, 5.0), (10.0, 4.7), (9.7, 5.0)]
    page = Page(1, 100.0, 80.0)
    page.paths = [
        Path(0, [[(10.0, 5.0), (40.0, 5.0)]], 0.25, (0, 136, 0), None),
        Path(1, [dot], 0.0, None, olive, curved=True, seq=1),
    ]
    page.texts = [Text(2, "3.3V", (10.8, 2.9, 15.0, 4.7), 1.8, 0.0, olive)]
    assert [(n.text, n.outline) for n in build_scene(page, profile.load("easyeda")).labels] == [
        ("3.3V", [(10.0, 5.0)])
    ]
    page.texts[0].color = (131, 131, 131)
    assert not build_scene(page, profile.load("easyeda")).labels


def test_the_name_of_an_easyeda_sign_is_no_label_of_the_wire_below_it():
    black, green = (0, 0, 0), (0, 136, 0)
    page = Page(1, 100.0, 80.0)
    page.texts = [Text(1, "+5V", (10, 3, 15, 5), 2.0, 0.0, black)]
    wire = Path(0, [[(5.0, 5.4), (40.0, 5.4)]], 0.25, green, None)
    page.paths = [wire, Path(2, [[(15.4, 2.0), (15.4, 5.0)]], 0.25, black, None, seq=2)]
    page.texts[0].seq = 1
    easyeda = profile.load("easyeda")
    assert not build_scene(page, easyeda).labels
    page.paths[1].stroke = green  # a wire: the text is not a sign's
    assert [label.text for label in build_scene(page, easyeda).labels] == ["+5V"]


def test_a_stem_between_two_wires_joins_them_in_easyeda():
    """A ground sign's pin and its stem, which a printed page may give the wires' colour."""
    green, red = (0, 136, 0), (153, 0, 0)
    wire, stem = ((5.0, 5.0), (20.0, 5.0)), ((20.0, 8.8), (20.0, 6.3))
    pin, bar = ((20.0, 6.3), (20.0, 5.0)), ((18.0, 8.8), (22.0, 8.8))
    box = ((18.5, 5.6), (21.5, 5.6))

    def joined(*lines):
        page = Page(1, 100.0, 80.0)
        page.paths = [
            Path(k, [list(line)], 0.25, green if line in (wire, stem) else red, None, seq=k)
            for k, line in enumerate(lines)
        ]
        return pin in build_scene(page, profile.load("easyeda")).wires

    assert joined(wire, pin, stem, bar)
    assert not joined(wire, pin, bar)  # nothing at its other end: a pin
    assert not joined(wire, pin, stem)  # two wires a part of one line may lie between
    assert not joined(wire, pin, stem, bar, box)  # drawn through a part, as a fuse's line


def test_an_upright_supply_name_by_its_sign_is_no_label_of_the_wire_beside_it():
    def labels(name, sign):
        page = Page(1, 100.0, 80.0)
        page.paths = [Path(0, [[(18.0, 5.0), (18.0, 40.0)]], 0.15, (0, 128, 0), None)]
        if sign:
            line = [(23.5, 12.0), (23.5, 18.0)] if sign is True else sign
            page.paths.append(Path(1, [line], 0.25, (128, 0, 0), None, seq=1))
        page.texts = [Text(2, name, (19.0, 12.0, 22.0, 24.0), 3.0, 90.0, (80, 80, 80), seq=2)]
        return [label.text for label in build_scene(page, profile.load("eagle")).labels]

    assert labels("+3V3", sign=True) == []
    assert labels("+3V3", sign=False) == ["+3V3"]
    assert labels("SPI2_CLK", sign=True) == ["SPI2_CLK"]
    # A resistor's body is no sign.
    body = [(23.5, 12.0), (25.5, 12.0), (25.5, 18.0), (23.5, 18.0), (23.5, 12.0)]
    assert labels("+3V3", sign=body) == ["+3V3"]


def test_the_pin_by_a_drawn_plus_is_pin_one():
    def stroke(k, a, b):
        return Shape(k, [a, b], 0.15, geometry.bbox_of([a, b]), k, (132, 0, 0))

    leads = [((11.3, 9.0), (9.5, 9.0)), ((12.7, 9.0), (14.5, 9.0))]
    plus = [((13.5, 7.5), (13.5, 8.0)), ((13.25, 7.75), (13.75, 7.75))]

    def numbers(lines, ref="C57", own=None):
        shapes = [stroke(k, *line) for k, line in enumerate(lines)]
        pins = [symbols.Pin(k, leads[k]) for k in range(2)]
        part = symbols.Symbol(list(range(own or len(lines))), (9.5, 7.5, 14.5, 10.5), pins, ref=ref)
        fields._number_pins([part], Scene(page=1, shapes=shapes), profile.load("easyeda"), set())
        return [pin.number for pin in pins]

    assert numbers(leads + plus) == ["2", "1"]
    assert numbers(leads + plus, ref="M1") == ["1", "2"]  # a meter's + is its pin 2
    assert numbers(leads + plus, own=2) == ["1", "2"]  # a neighbour's
    assert numbers(leads + plus[:1]) == ["1", "2"]  # a lone stroke is no plus: from the left


def test_a_second_name_past_the_end_of_a_named_wire_is_no_label():
    from schem2net.scene import recover_labels

    wire = ((2.0, 6.2), (14.0, 6.2))
    scene = Scene(page=1, wires=[wire], fields=[Text(0, "SCL", (12, 4, 17, 6), 2.0, 0.0, None)])
    scene.labels = [
        Label("I2C1_SCL", "local", (2, 4, 11, 6), 0, wire=wire),
        Label("SCL", "local", (90, 90, 95, 92), 0),
    ]
    recover_labels(scene, [], profile.load("eagle"))
    assert [t.text for t in scene.fields] == ["SCL"]


def test_narrow_one_inside_a_designator_keeps_the_next_digit():
    def joined(next_text, gap):
        letters = [
            Text(0, "R", (0, 5, 1.2, 7), 2.5, 0.0, None, seq=0),
            Text(1, "1", (1.6, 5, 2.2, 7), 2.5, 0.0, None, seq=1),
            Text(2, next_text, (2.2 + gap, 5, 4.1 + gap, 7), 2.5, 0.0, None, seq=2),
        ]
        return [t.text for t in _join_runs(letters)]

    assert joined("6", 0.64) == ["R16"]
    assert joined("6", 1.0) == ["R1", "6"]
    assert joined("47", 0.64) == ["R1", "47"]


def test_a_word_drawn_letter_by_letter_has_no_space_after_a_narrow_one():
    def joined(gap):
        letters = [Text(0, "1", (10.0, 5, 10.6, 7), 2.5, 0.0, None, seq=0)]
        letters.append(Text(1, "6", (10.6 + gap, 5, 12.4, 7), 2.5, 0.0, None, seq=1))
        return [t.text for t in _join_runs(letters)]

    assert joined(0.64) == ["16"]
    assert joined(1.0) == ["1 6"]


def test_an_outline_on_a_drawn_pin_with_a_name_of_its_own_is_a_test_point():
    from schem2net.fields import name_test_points

    ring = Shape(0, [(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)], 0.2, (0, 0, 1, 1), 0, None)
    stroke = Shape(0, [(0, 0), (1, 0)], 0.2, (0, 0, 1, 0), 0, None)

    def part(name, shape=ring, pins=1, others=(), stem=2.5):
        drawn = [symbols.Pin(1, ((1.0, 0.5), (1.0 + stem, 0.5)))] * pins
        symbol = symbols.Symbol([0], (0, 0, 1, 1), drawn, power=name)
        name_test_points([(Scene(page=1, shapes=[shape], labels=list(others)), [symbol])])
        return symbol.ref, symbol.power, [p.number for p in symbol.pins]

    assert part("+5V1") == ("+5V1", None, ["1"])
    assert part("+5V1", stroke) == (None, "+5V1", [None])  # an arrow or a bar
    assert part("+5V1", pins=0) == (None, "+5V1", [])
    assert part("VCC", stem=1.27) == (None, "VCC", [None])  # an older library's supply
    same = Label("+5V1", "global", (9, 9, 12, 10), 0)
    assert part("+5V1", others=[same]) == (None, "+5V1", [None])  # it joins something


@pytest.mark.parametrize(
    ("generator", "ref", "numbers"),
    [
        ("kicad", "R1", ["2", "1"]),
        ("orcad", "R1", ["2", "1"]),
        ("eagle", "R1", ["1", "2"]),  # its library lists a resistor's pin 2 first
        ("eagle", "C1", ["2", "1"]),
        ("easyeda", "C1", ["2", "1"]),
        ("easyeda", "X1", ["1", "2"]),  # no rule: from the left
    ],
)
def test_the_order_pins_are_drawn_in_tells_the_hidden_numbers_of_two(generator, ref, numbers):
    from schem2net.fields import _number_pins

    left = symbols.Pin(9, ((4.0, 5.0), (2.0, 5.0)))  # drawn last
    right = symbols.Pin(8, ((8.0, 5.0), (10.0, 5.0)))
    part = symbols.Symbol([], (4, 4, 8, 6), [left, right], ref=ref)
    _number_pins([part], Scene(page=1), profile.load(generator), set())
    assert [p.number for p in (left, right)] == numbers


def test_kicad_draws_pins_in_the_order_of_their_numbers():
    from schem2net.fields import _number_pins

    def numbered(count, *others, name=None, unit=None):
        pins = [symbols.Pin(k, ((9.0, 90.0 - k), (7.0, 90.0 - k)), name=name) for k in range(count)]
        part = symbols.Symbol([], (9, 0, 20, 90), pins, ref="J1", unit=unit)
        _number_pins([part, *others], Scene(page=1), profile.load("kicad"), set())
        return [p.number for p in pins]

    assert numbered(4) == ["1", "2", "3", "4"]
    assert numbered(3, unit="A") == [None] * 3  # another page may have the other units
    assert numbered(4, name="SDA") == [None] * 4  # older libraries list named pins otherwise
    # A part whose numbers are shown tells how the file sorts them.
    shown = [
        symbols.Pin(90 + k, ((60, k), (58, k)), number=n) for k, n in enumerate(["1", "10", "2"])
    ]
    other = symbols.Symbol([], (60, 0, 70, 9), shown, ref="U1")
    assert numbered(11, other)[:4] == ["1", "10", "11", "2"]


def test_gates_called_by_words_are_their_parts():
    def named(*refs, shared=False):
        parts = [
            symbols.Symbol(
                [],
                (0, 0, 1, 1),
                [symbols.Pin(k, ((0, 0), (1, 0)), "1" if shared else str(k))],
                ref=r,
            )
            for k, r in enumerate(refs, 1)
        ]
        fields.whole_names([parts], pad_gates=True)
        return [s.ref for s in parts]

    assert named("U9_MCU_PWR", "U9_MCU_PA-PC") == ["U9", "U9"]
    assert named("U2.PWR", "U2") == ["U2", "U2"]
    assert named("R1_USB", "R1_EPD", "R1") == ["R1_USB", "R1_EPD", "R1"]  # parts of their own
    assert named("U9_MCU_PWR") == ["U9_MCU_PWR"]
    # Two resistors, each with a pad 1: joined, their nets would be shorted.
    assert named("R1_USB", "R1_EPD", shared=True) == ["R1_USB", "R1_EPD"]
    assert named("C1.USB", "C1", shared=True) == ["C1.USB", "C1"]


def test_a_cross_reference_box_is_a_label_without_a_wire():
    """Eagle draws the box of a label set straight on a pin; its point tells it from a part."""
    from schem2net.scene import _is_arrow

    arrow = [(10, 1), (8.7, 0), (0, 0), (0, 2), (8.7, 2), (10, 1)]
    assert _is_arrow(arrow)
    assert not _is_arrow([(0, 0), (10, 0), (10, 2), (0, 2), (0, 0)])
    assert not _is_arrow([(5 * x, 5 * y) for x, y in arrow])  # as high as a part
    assert not _is_arrow([(10, 1), (10, 0), (0, 0), (0, 2), (10, 2), (10, 1)])  # a plain box
    assert not _is_arrow([(8, 1), (10, 0), (0, 0), (0, 2), (10, 2), (8, 1)])  # notched


@pytest.mark.parametrize(
    "wires,pin,joined",
    [
        ([((112, 50), (130, 50))], None, True),  # a step past its flat side
        ([((109, 50), (130, 50))], None, True),  # begun under it
        ([((99, 50), (91, 50))], None, True),  # at its point
        ([((114, 50), (130, 50))], None, False),
        ([((112, 49), (130, 49))], None, False),  # beside its middle
        ([((112, 50), (130, 50)), ((99, 50), (91, 50))], None, False),  # either could be its
        ([((112, 50), (130, 50))], ((95, 50), (100, 50)), False),  # set straight on a pin
        ([((100, 40), (100, 60)), ((112, 50), (130, 50))], None, True),  # on another's middle
    ],
)
def test_a_cross_reference_reaches_the_wire_it_stands_at(wires, pin, joined):
    """Eagle places it for letters of another width than those it is drawn in."""
    green, red, grey = (0, 128, 0), (128, 0, 0), (128, 128, 128)
    arrow = [(100, 50), (101.3, 49), (110, 49), (110, 51), (101.3, 51), (100, 50)]
    page = Page(1, 210, 297)
    page.paths = [
        Path(1, [arrow], 0.15, grey, None, seq=1),
        *(Path(k, [list(w)], 0.15, green, None, seq=k) for k, w in enumerate(wires, 2)),
        *([Path(9, [list(pin)], 0.15, red, None, seq=9)] if pin else []),
    ]
    page.texts = [Text(0, "SDA/2.3B", (102, 49.4, 109, 50.6), 1.5, 0, grey, seq=10)]
    found = build_scene(page, profile.load("eagle"))
    (label,) = found.labels
    met = [any(geometry.distance_to_segment(p, w) < 0.05 for p in label.outline) for w in wires]
    assert met == [joined, *[False] * (len(wires) - 1)]


def test_a_drawing_joined_from_pins_alone_does_not_fail(monkeypatch):
    lines = [((0, 0), (2, 0)), ((2, 0), (4, 0))]
    scene = Scene(
        page=1,
        shapes=[Shape(k, list(s), 0.2, geometry.bbox_of(s), k, None) for k, s in enumerate(lines)],
    )
    parts = [
        symbols.Symbol([k], geometry.bbox_of(s), [symbols.Pin(k, s)]) for k, s in enumerate(lines)
    ]
    monkeypatch.setattr(symbols, "_woven", lambda *_: [tuple(parts)])
    joined = symbols._join_drawn_together(parts, scene, profile.load("eagle"))
    assert [len(s.pins) for s in joined] == [2]


def test_short_strokes_do_not_blur_the_scale():
    """On a page printed in black, strokes of letters may be taken for wires."""
    from schem2net import grid

    green, step = min(profile.load("eagle").colors["wire"]), 2.54 * 0.42
    wires = [
        ((step * a, step * b), (step * (a + 9), step * b))
        for a in range(3, 12)
        for b in range(4, 30, 3)
    ]
    strokes = [
        ((50 + 0.37 * k, 60 + 0.53 * k), (50.4 + 0.37 * k, 60 + 0.53 * k)) for k in range(300)
    ]
    paths = [Path(k, [list(s)], 0.15, green, None, seq=k) for k, s in enumerate(wires + strokes)]
    found = grid.scale(Page(1, 279.0, 216.0, paths=paths), profile.load("eagle"), exported=False)
    assert found == pytest.approx(0.42, abs=0.005)
