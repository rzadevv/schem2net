"""EasyEDA (Std) schematics as ground truth."""

import json

from schem2net import easyeda, pipeline


def _resistor(ref: str, x: float, y: float) -> str:
    """A horizontal resistor with pins 1 and 2 ending at x and x + 40."""
    # A pin: its head, its connection point, its line, then its name and number texts.
    pins = [
        "^^".join(
            [
                f"P~show~0~{n}~{px}~{y}~0~p{ref}{n}~0",
                f"{px}~{y}",
                "M 0 0 h 10~#800",
                f"0~0~0~0~{n}~start",
                f"0~0~0~0~{n}~start",
            ]
        )
        for n, px in ((1, x), (2, x + 40))
    ]
    texts = [
        f"T~P~{x}~{y - 10}~0~#000080~Arial~~~~~comment~{ref}~1~start~t1~0~pinpart",
        f"T~N~{x}~{y - 20}~0~#000080~Arial~~~~~comment~10k~1~start~t2~0~pinpart",
        f"T~PK~{x}~{y + 10}~0~#0000FF~Arial~~~~~comment~R0805~1~start~t3~0~pinpart",
    ]
    return "#@$".join([f"LIB~{x}~{y}~package`R0805`~~0~{ref}~", *pins, *texts])


def test_easyeda_netlist_from_drawing(tmp_path):
    shapes = [
        _resistor("R1", 0, 0),
        _resistor("R2", 0, 50),
        "W~40 0 80 0 80 50 40 50~#008800~1~0~none~w1~0",  # R1.2 to R2.2
        "W~60 0 60 -30~#008800~1~0~none~w2~0",  # a branch from the middle of the first leg
        "F~part_netLabel_gnD~60~-30~0~f1~~0^^60~-30^^GND~#000000~0~0~0~start~1",
        "W~0 50 -20 50~#008800~1~0~none~w3~0",
        "N~-20~50~0~#000080~SENSE~n1~start~0~0~Arial~",
    ]
    sheet = {"head": {"docType": "1"}, "shape": shapes}
    path = tmp_path / "board.json"
    # An older file: each sheet stored as a JSON string.
    path.write_text(json.dumps({"schematics": [{"dataStr": json.dumps(sheet)}]}))

    design = easyeda.read(path)
    assert [(c.ref, c.value) for c in design.components] == [("R1", "10k"), ("R2", "10k")]
    nets = {n.name: n.pins for n in design.nets}
    assert nets["GND"] == [("R1", "2"), ("R2", "2")]  # the flag sits on the branch
    assert nets["SENSE"] == [("R2", "1")]
    assert [n.pins for n in design.nets if n.name is None] == [[("R1", "1")]]


def test_easyeda_pro_project_netlist(tmp_path):
    import json
    import zipfile

    def lines(*records):
        return "\n".join(json.dumps(r) for r in records)

    symbol = lines(
        ["PIN", "p1", 0, 0, 0, 0],
        ["ATTR", "a1", "p1", "NUMBER", "1"],
        ["ATTR", "a2", "p1", "NAME", "A"],
        ["PIN", "p2", 0, 0, 20, 0],
        ["ATTR", "a3", "p2", "NUMBER", "2"],
    )
    sheet = lines(
        ["COMPONENT", "c1", "R", 100, 100, 0, 0],
        ["ATTR", "x1", "c1", "Symbol", "res"],
        ["ATTR", "x2", "c1", "Designator", "R1"],
        ["ATTR", "x3", "c1", "Value", "10k"],
        ["COMPONENT", "c2", "R", 200, 100, 0, 0],
        ["ATTR", "y1", "c2", "Symbol", "res"],
        ["ATTR", "y2", "c2", "Designator", "R2"],
        ["WIRE", "w1", [120, 100, 200, 100]],
        ["ATTR", "w1n", "w1", "NET", "SIG"],
    )
    path = tmp_path / "board.epro"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("res.esym", symbol)
        z.writestr("sheet1.esch", sheet)

    design = easyeda.read(path)

    assert [c.ref for c in design.components] == ["R1", "R2"]
    assert design.components[0].value == "10k"
    joined = [n for n in design.nets if len(n.pins) == 2]
    assert [(n.name, n.pins) for n in joined] == [("SIG", [("R1", "2"), ("R2", "1")])]


def test_easyeda_ignores_empty_wires_bad_labels_and_keeps_later_unit_value(tmp_path):
    import zipfile

    unit1 = "#@$".join(
        [
            "LIB~0~0~package`DIP8`~~0~U1.1~",
            "^^".join(["P~show~0~1~0~0~0~p1~0", "0~0", "M 0 0 h 10~#800", "", ""]),
            "T~P~0~-10~0~#000080~Arial~~~~~comment~U1.1~1~start~t1~0~pinpart",
        ]
    )
    unit2 = "#@$".join(
        [
            "LIB~100~0~package`DIP8`~~0~U1.2~",
            "^^".join(["P~show~0~2~100~0~0~p2~0", "100~0", "M 0 0 h 10~#800", "", ""]),
            "T~P~100~-10~0~#000080~Arial~~~~~comment~U1.2~1~start~t2~0~pinpart",
            "T~N~100~-20~0~#000080~Arial~~~~~comment~LM358~1~start~t3~0~pinpart",
        ]
    )
    sheet = {
        "shape": [
            unit1,
            unit2,
            "W~~#008800~1~0~none~w_empty",
            "W~0 0 100 0~#008800~1~0~none~w1",
            "N~10~20",
            "N~bad~0~0~0~GND",
            "N~0~0~0~0~VCC~#0000FF~0~0~start~1",
        ]
    }
    std_path = tmp_path / "std.json"
    std_path.write_text(json.dumps({"schematics": [{"dataStr": json.dumps(sheet)}]}))

    std_design = easyeda.read(std_path)
    assert [(c.ref, c.value) for c in std_design.components] == [("U1", "LM358")]
    assert [p.num for p in std_design.components[0].pins] == ["1", "2"]
    assert [(n.name, n.pins) for n in std_design.nets] == [("VCC", [("U1", "1"), ("U1", "2")])]

    def lines(*records):
        return "\n".join(json.dumps(r) for r in records)

    symbol1 = lines(
        ["PIN", "p1", 0, 0, 0, 0],
        ["ATTR", "a1", "p1", "NUMBER", "1"],
    )
    symbol2 = lines(
        ["PIN", "p2", 0, 0, 0, 0],
        ["ATTR", "b1", "p2", "NUMBER", "2"],
    )
    pro_sheet = lines(
        ["COMPONENT", "c1", "U", 0, 0, 0, 0],
        ["ATTR", "a1", "c1", "Symbol", "unit1"],
        ["ATTR", "a2", "c1", "Designator", "U1"],
        ["COMPONENT", "c2", "U", 50, 0, 0, 0],
        ["ATTR", "b1", "c2", "Symbol", "unit2"],
        ["ATTR", "b2", "c2", "Designator", "U1"],
        ["ATTR", "b3", "c2", "Value", "MCP6002"],
        ["WIRE", "w_empty", []],
        ["WIRE", "w1", [0, 0, 50, 0]],
        ["ATTR", "w1n", "w1", "NET", "OUT"],
    )
    pro_path = tmp_path / "multi.epro"
    with zipfile.ZipFile(pro_path, "w") as z:
        z.writestr("unit1.esym", symbol1)
        z.writestr("unit2.esym", symbol2)
        z.writestr("sheet1.esch", pro_sheet)

    pro_design = easyeda.read(pro_path)
    assert [(c.ref, c.value) for c in pro_design.components] == [("U1", "MCP6002")]
    assert [p.num for p in pro_design.components[0].pins] == ["1", "2"]
    assert [(n.name, n.pins) for n in pro_design.nets] == [("OUT", [("U1", "1"), ("U1", "2")])]


def test_a_chips_red_supply_pin_is_part_of_it(tmp_path, pdf_builder):
    b = pdf_builder(400, 300)
    for ink, y in (((135, 0, 0), 190), ((255, 0, 0), 170)):  # a signal pin, a supply pin
        b.line((140, y), (150, y), color=ink)
        b.line((100, y), (140, y), color=(0, 136, 0))
    file = b.save(tmp_path / "e.pdf", creator="jsPDF 1.5")

    scene = pipeline.run(file).pages[0].scene

    assert len(scene.wires) == 2
    assert len(scene.shapes) == 2


def test_a_flag_as_large_as_the_resistor_it_is_set_on_leaves_its_pin():
    from schem2net import profile, symbols

    from .test_extract import SceneBuilder

    brown, blue = (135, 0, 0), (0, 0, 255)
    b = SceneBuilder()
    b.shape((20, 19), (25, 19), (25, 21), (20, 21), (20, 19), width=0.25, color=brown)
    b.shape((20, 20), (17.5, 20), width=0.25, color=brown)
    b.shape((25, 20), (27.5, 20), width=0.25, color=brown)
    # A net flag on each tip, no wire between, and the next part's flag touching each.
    for x, way, y in ((17.5, -1, 20), (27.5, 1, 20), (17.5, -1, 22.6), (27.5, 1, 22.6)):
        outline = [(0, 0), (1.3, -1.3), (5.1, -1.3), (5.1, 1.3), (1.3, 1.3), (0, 0)]
        b.shape(*[(x + way * dx, y + dy) for dx, dy in outline], width=0.25, color=blue)
    scene = b.scene
    profile_ = profile.load("easyeda")
    index = symbols.GridIndex(boxes=(s.bbox for s in scene.shapes))

    pins = symbols._find_pins(scene, index, profile_)

    assert sorted(p.at for p in pins.values()) == [(17.5, 20), (27.5, 20)]
