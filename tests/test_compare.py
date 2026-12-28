import json

import pytest
from typer.testing import CliRunner

from schem2net import cli, compare, export, kicad
from schem2net.ir import Component, Design, InputError, Net, Pin, Source

from .conftest import KICAD_INK, PdfBuilder, resistor_page


def _design(nets, values=None):
    refs = sorted({pin.split(".")[0] for pins in nets.values() for pin in pins} | set(values or {}))
    pins = {ref: set() for ref in refs}
    for on in nets.values():
        for pin in on:
            pins[pin.split(".")[0]].add(pin.split(".")[1])
    return Design(
        source=Source(file="x.pdf"),
        components=[
            Component(
                ref=ref, value=(values or {}).get(ref), pins=[Pin(num=n) for n in sorted(pins[ref])]
            )
            for ref in refs
        ],
        nets=[
            Net(id=f"n{k}", name=name if name[0] != "_" else None, pins=[p.split(".") for p in on])
            for k, (name, on) in enumerate(nets.items())
        ],
    )


def _found(here, there):
    return [(d["kind"], d["what"]) for d in compare.differences(here, there)]


NETS = {"VIN": ["J1.1", "R1.1", "C1.1"], "GND": ["J1.2", "C1.2", "R2.2"], "OUT": ["R1.2", "R2.1"]}


def test_nets_are_the_same_by_their_pins_whatever_their_names():
    renamed = dict(zip(["_a", "VIN", "Net-(R1-Pad2)"], NETS.values(), strict=True))
    assert _found(_design(NETS), _design(renamed)) == []


def test_a_pin_on_another_net_is_one_difference():
    moved = {**NETS, "VIN": ["J1.1", "R1.1"], "GND": [*NETS["GND"], "C1.1"]}
    assert _found(_design(NETS), _design(moved)) == [
        ("other_net", "C1.1: on VIN here, on GND there")
    ]


def test_two_nets_joined_differ_by_the_pins_of_the_smaller():
    joined = {"VIN": [*NETS["VIN"], *NETS["OUT"]], "GND": NETS["GND"]}
    expected = ["R1.2: on VIN here, on OUT there", "R2.1: on VIN here, on OUT there"]
    assert _found(_design(joined), _design(NETS)) == [("other_net", what) for what in expected]


def test_a_pin_of_another_number_on_the_same_net_is_one_difference():
    here = {**NETS, "VIN": ["J1.1", "R1.1", "C1.A"], "GND": ["J1.2", "C1.?1", "R2.2"]}
    assert _found(_design(here), _design(NETS)) == [
        ("other_number", "C1.?1: 2 there"),
        ("other_number", "C1.A: 1 there"),
    ]
    two = {**NETS, "VIN": ["J1.1", "R1.1", "C1.A", "C1.B"]}  # which of them it is, is not known
    assert [kind for kind, _ in _found(_design(two), _design(NETS))] == [
        "only_here",
        "only_here",
        "only_there",
    ]


def test_open_pins_missing_parts_and_values():
    here = _design({**NETS, "OUT": ["R1.2"]}, {"R1": "10K 1%", "R2": "1k", "Q9": "BC547"})
    there = _design(
        {**NETS, "SDA": ["U7.1", "R1.1"]}, {"R1": "10k1%", "R2": "2k", "C1": "~", "J1": "USB"}
    )
    there.nets[0].pins = [p for p in there.nets[0].pins if p[0] != "R1"]
    assert _found(here, there) == [
        ("other_net", "R1.1: on VIN here, on SDA there"),
        ("only_there", "R1.2: on OUT there"),
        ("only_there", "R2.1: on OUT there"),
        ("part_missing", "U7"),
        ("part_extra", "Q9: BC547"),
        ("value", "R2: 1k here, 2k there"),
    ]


def test_a_design_is_the_same_as_the_netlist_written_from_it(tmp_path):
    design = _design(NETS, {"R1": "10k"})
    (tmp_path / "x.net").write_text(export.kicad_netlist(design))
    design.save(tmp_path / "x.ir.json")
    for name in ("x.net", "x.ir.json"):
        assert compare.differences(design, compare.read(tmp_path / name)) == []


@pytest.mark.parametrize("text", ["", "(", "()", "(kicad_pcb)", "x"])
def test_a_file_that_is_no_netlist_is_refused(tmp_path, text):
    for name in ("x.net", "x.json"):
        (tmp_path / name).write_text(text if name == "x.net" else json.dumps(text))
        with pytest.raises(InputError, match=f"{name} is no KiCad netlist"):
            compare.read(tmp_path / name)


def test_the_command_lists_the_differences(tmp_path):
    here, there = _design(NETS), _design({**NETS, "VIN": NETS["VIN"][:2]})
    here.save(tmp_path / "here.json")
    (tmp_path / "there.net").write_text(export.kicad_netlist(there))
    command = ["compare", str(tmp_path / "here.json"), str(tmp_path / "there.net")]
    done = CliRunner().invoke(cli.app, command)
    assert done.exit_code == 4
    assert done.stdout == "connected here only: C1.1: on VIN here\n"
    done = CliRunner().invoke(cli.app, [*command[:2], command[1]])
    assert (done.exit_code, done.stdout) == (0, "")


def test_the_command_compares_two_pdfs(tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    other = resistor_page(KICAD_INK, label="X").save(
        tmp_path / "s.pdf", creator="Eeschema (KiCad 8.0)"
    )
    done = CliRunner().invoke(cli.app, ["compare", str(file), str(file)])
    assert (done.exit_code, done.stdout) == (0, "")
    assert CliRunner().invoke(cli.app, ["compare", str(file), str(other)]).exit_code == 0  # a name
    empty = PdfBuilder().save(tmp_path / "e.pdf", creator="Eeschema (KiCad 8.0)")
    done = CliRunner().invoke(cli.app, ["compare", str(file), str(empty)])
    assert done.exit_code == 3 and "Nothing was written" in done.stderr


BOARD = """(kicad_pcb
\t(version 20260206)
\t(footprint "R_0402"
\t\t(property "Reference" "R1"
\t\t\t(at 0 0)
\t\t)
\t\t(property "Value" "10k")
\t\t(attr smd)
\t\t(fp_line (start 0 0) (end 1 1))
\t\t(pad "1" smd rect
\t\t\t(at 0 0)
\t\t\t(net "VIN")
\t\t\t(pinfunction "A")
\t\t)
\t\t(pad "2" smd rect
\t\t\t(net "/OUT")
\t\t)
\t)
\t(footprint "J"
\t\t(layer "F.Cu")
\t\t(property "Reference" "J1")
\t\t(property "Value" "USB")
\t\t(property "VALUE" "a field of the designer's own")
\t\t(pad "1" thru_hole circle
\t\t\t(net "VIN")
\t\t)
\t\t(pad "" np_thru_hole circle)
\t\t(pad "2" thru_hole circle
\t\t\t(net "/OUT")
\t\t)
\t\t(pad "2" smd rect
\t\t\t(net "/OUT")
\t\t)
\t\t(pad "3" smd rect
\t\t\t(net "unconnected-(J1-Pad3)")
\t\t)
\t\t(pad "4" smd rect
\t\t\t(net "unconnected-(J1-Pad3)")
\t\t)
\t)
\t(footprint "Logo"
\t\t(property "Reference" "G***")
\t\t(property "Value" "LOGO")
\t)
\t(footprint "Fiducial"
\t\t(property "Reference" "FID1")
\t\t(property "Value" "Fiducial")
\t\t(attr smd board_only)
\t)
\t(segment (start 0 0) (end 1 1) (net "VIN"))
)
"""
OLDER = """(kicad_pcb (version 20171130) (host pcbnew 5.1)
  (net 0 "")
  (net 1 VIN)
  (net 2 /OUT)
  (module R_0402 (layer F.Cu)
    (fp_text reference R1 (at 0 0) (layer F.SilkS))
    (fp_text value 10k (at 0 1) (layer F.Fab))
    (fp_text user %R (at 0 0) (layer F.Fab))
    (pad 1 smd rect (at 0 0) (size 1 1)
      (net 1 VIN))
    (pad 2 smd rect (at 1 0) (net 2 /OUT))
  )
  (module J (layer F.Cu)
    (fp_text reference J1 (at 0 0))
    (fp_text value USB (at 0 0))
    (pad 1 thru_hole circle (net 1 VIN))
    (pad 2 thru_hole circle (net 2 /OUT))
    (pad 3 thru_hole circle (net 0 ""))
    (pad 4 thru_hole circle)
  )
)"""


@pytest.mark.parametrize(
    "text",
    [
        BOARD,
        OLDER,
        BOARD.replace("\t", "").replace("\n", " "),
        BOARD.replace('\t(footprint "J"', '(footprint "J"'),  # as files with slipping indents
        BOARD.replace('\t\t(pad "2" thru', '\t(pad "2" thru'),
        BOARD.replace('\t\t(property "Reference" "J1"', '\t\t\t(property "Reference" "J1"'),
        OLDER.replace("\n    (fp_text reference J1", " (fp_text reference J1"),
        # a pad whose closing bracket comes late, as after teardrops in KiCad 9
        BOARD.replace('(pinfunction "A")\n\t\t)', '(pinfunction "A")\n\t\t(uuid "u")\n\t\t)'),
    ],
)
def test_a_board_is_read_however_it_is_laid_out(tmp_path, text):
    (tmp_path / "x.kicad_pcb").write_text(text)
    board = compare.read(tmp_path / "x.kicad_pcb")
    assert [(c.ref, c.value, [p.num for p in c.pins]) for c in board.components] == [
        ("R1", "10k", ["1", "2"]),
        ("J1", "USB", ["1", "2", "3", "4"]),
    ]
    here = _design({"A": ["J1.1", "R1.1"], "B": ["J1.2", "R1.2"]}, {"R1": "10K"})
    assert compare.differences(here, board) == []
    swapped = _design({"A": ["J1.1", "R1.2"], "B": ["J1.2", "R1.1"], "C": ["J1.3", "J1.4"]})
    assert [k for k, _ in _found(swapped, board)] == ["other_net"] * 2 + ["only_here"] * 2


def test_a_board_laid_out_as_usual_is_not_parsed_whole(tmp_path, monkeypatch):
    """Which would take ten seconds for one of 80 MB."""
    parsed, parse = [], kicad.sexpr.parse
    monkeypatch.setattr(kicad.sexpr, "parse", lambda text: parsed.append(text) or parse(text))
    for text in (BOARD, OLDER):
        (tmp_path / "x.kicad_pcb").write_text(text)
        assert compare.read(tmp_path / "x.kicad_pcb").components
    assert not [text for text in parsed if text.startswith("(kicad_pcb")]


def test_a_pin_to_be_left_open_may_be_wired_all_the_same():
    wired = _design({"unconnected-(J1-NC-Pad1)": ["J1.1", "R1.1"], "B": ["J1.2", "R1.2"]})
    named = _design({"_a": ["J1.1", "R1.1"], "B": ["J1.2", "R1.2"]})
    assert _found(named, wired) == []


def test_a_board_that_is_cut_short_is_refused(tmp_path):
    for text in (BOARD[:-20], BOARD[: BOARD.index('\t(footprint "J"')], "(kicad_sch)", ""):
        (tmp_path / "x.kicad_pcb").write_text(text)
        with pytest.raises(InputError, match="is no KiCad netlist or board"):
            compare.read(tmp_path / "x.kicad_pcb")
