import pytest

from schem2net import export, kicad, sexpr
from schem2net.ir import Component, Design, Net, Pin, Source

NETLIST = """(export (version "E")
  (components
    (comp (ref "R1") (value "10k")
      (libsource (lib "Device") (part "R") (description ""))
      (units (unit (name "A") (pins (pin (num "1")) (pin (num "2")))))))
  (nets
    (net (code "1") (name "/SDA \\"bus\\"") (class "Default")
      (node (ref "R1") (pin "1") (pintype "passive"))
      (node (ref "U1") (pin "5") (pinfunction "SDA") (pintype "bidirectional")))
    (net (code "2") (name "GND")
      (node (ref "R1") (pin "2")))))
"""


def test_parse():
    tree = sexpr.parse('(a "b c" (d 1) (d 2))')
    assert tree == ["a", "b c", ["d", "1"], ["d", "2"]]
    assert sexpr.children(tree, "d") == [["d", "1"], ["d", "2"]]
    assert sexpr.value(tree, "d") == "1"
    assert sexpr.value(tree, "missing", "x") == "x"


@pytest.mark.parametrize("text", ["(a", "(a))", "(a) (b)", ""])
def test_parse_rejects_malformed(text):
    with pytest.raises(ValueError):
        sexpr.parse(text)


def test_read_netlist(tmp_path):
    path = tmp_path / "x.net"
    path.write_text(NETLIST)
    design = kicad.read_netlist(path)

    (r1,) = design.components
    assert (r1.ref, r1.value, r1.symbol) == ("R1", "10k", "Device:R")
    assert [p.num for p in r1.pins] == ["1", "2"]
    sda, gnd = design.nets
    assert sda.name == '/SDA "bus"'
    assert sda.pins == [("R1", "1"), ("U1", "5")]
    assert gnd.pins == [("R1", "2")]


def test_connected_pins_without_function_names_survive_a_round_trip(tmp_path):
    original = Design(
        source=Source(file="board.pdf"),
        components=[
            Component(ref="J1", pins=[Pin(num="001"), Pin(num="A1", name="TX")]),
            Component(ref="R1", pins=[Pin(num="1"), Pin(num="2")]),
        ],
        nets=[
            Net(id="n1", pins=[("J1", "001"), ("R1", "1")]),
            Net(id="n2", pins=[("J1", "A1"), ("R1", "2")]),
        ],
    )
    path = tmp_path / "board.net"
    path.write_text(export.kicad_netlist(original))
    restored = kicad.read_netlist(path)
    assert [[(p.num, p.name) for p in c.pins] for c in restored.components] == [
        [("001", None), ("A1", "TX")],
        [("1", None), ("2", None)],
    ]
    assert [n.pins for n in restored.nets] == [n.pins for n in original.nets]
    saved = tmp_path / "board.ir.json"
    restored.save(saved)
    assert Design.load(saved) == restored


def test_net_nodes_extend_unit_pins_without_duplicates(tmp_path):
    path = tmp_path / "units.net"
    path.write_text("""(export
      (components (comp (ref "U1")
        (units
          (unit (name "A") (pins (pin (num "1")) (pin (num "9"))))
          (unit (name "B") (pins (pin (num "1")))))))
      (nets
        (net (code "1") (name "GND")
          (node (ref "U1") (pin "1") (pinfunction "GND"))
          (node (ref "U1") (pin "1"))
          (node (ref "U1") (pin "2")))
        (net (code "2") (name "VCC")
          (node (ref "U1") (pin "3"))
          (node (ref "U1") (pin "3") (pinfunction "VCC")))))""")
    restored = kicad.read_netlist(path)
    (component,) = restored.components
    assert [(p.num, p.name) for p in component.pins] == [
        ("1", "GND"),
        ("9", None),
        ("1", "GND"),
        ("2", None),
        ("3", "VCC"),
    ]
    assert restored.nets[0].pins == [("U1", "1"), ("U1", "1"), ("U1", "2")]
    saved = tmp_path / "units.ir.json"
    restored.save(saved)
    assert Design.load(saved) == restored
