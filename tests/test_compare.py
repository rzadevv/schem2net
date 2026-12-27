import json

import pytest
from typer.testing import CliRunner

from schem2net import cli, compare, export
from schem2net.ir import Component, Design, InputError, Net, Pin, Source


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
    here = _design({**NETS, "OUT": ["R1.2"]}, {"R1": "10K", "R2": "1k", "Q9": "BC547"})
    there = _design({**NETS, "SDA": ["U7.1", "R1.1"]}, {"R1": "10k", "R2": "2k", "C1": "~"})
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
