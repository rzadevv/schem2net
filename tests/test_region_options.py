"""Explicit crop requests must be applied or refused, never silently ignored."""

import subprocess
import sys

import pytest
from rich.text import Text

from schem2net import kicad

from .conftest import KICAD_INK, resistor_page
from .test_outputs import DESIGN


def command(*args):
    return subprocess.run(
        [sys.executable, "-c", "from schem2net.cli import main; main()", *map(str, args)],
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip


@pytest.mark.parametrize("name", ["board.ir.json", "board.IR.JSON", "board.saved"])
def test_json_exports_refuse_crop_requests_without_replacing_output(tmp_path, name):
    source, output = tmp_path / name, tmp_path / "existing.net"
    DESIGN.save(source)
    before = source.read_bytes()
    output.write_text("previous netlist")
    result = command("export", source, "--region", "1:0,0,10,10", "-o", output)
    assert result.returncode == 2, result.stderr
    message = Text.from_ansi(result.stderr).plain
    assert "--region" in message and "PDF" in message
    assert "Traceback" not in result.stderr
    assert output.read_text() == "previous netlist"
    assert source.read_bytes() == before


@pytest.mark.parametrize("operation", ["extract", "export", "report"])
def test_empty_crop_request_is_refused_without_replacing_output(tmp_path, operation):
    source = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    before = source.read_bytes()
    output = tmp_path / "existing.output"
    output.write_text("previous output")
    result = command(operation, source, "--region", "", "-o", output)
    assert result.returncode == 2, result.stderr
    message = Text.from_ansi(result.stderr).plain
    assert "--region" in message and "PAGE:X0" in message
    assert "Traceback" not in result.stderr
    assert output.read_text() == "previous output"
    assert source.read_bytes() == before


@pytest.mark.parametrize("name", ["board.ir.json", "board.IR.JSON", "board.saved"])
def test_json_export_without_crop_keeps_the_complete_design(tmp_path, name):
    source, output = tmp_path / name, tmp_path / "board.net"
    DESIGN.save(source)
    result = command("export", source, "-o", output)
    assert result.returncode == 0, result.stderr
    restored = kicad.read_netlist(output)
    assert [part.ref for part in restored.components] == [part.ref for part in DESIGN.components]
    assert [net.pins for net in restored.nets] == [net.pins for net in DESIGN.nets]


def test_pdf_export_still_applies_a_valid_crop(tmp_path):
    source = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    output = tmp_path / "cropped.net"
    result = command("export", source, "--region", "1:25,20,56,45", "-o", output)
    assert result.returncode == 0, result.stderr
    restored = kicad.read_netlist(output)
    assert [part.ref for part in restored.components] == ["R1", "R2"]
    assert [net.pins for net in restored.nets] == [[("R1", "2"), ("R2", "2")]]


def test_omitting_region_still_reads_the_full_pdf(tmp_path):
    source = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    output = tmp_path / "full.net"
    result = command("export", source, "-o", output)
    assert result.returncode == 0, result.stderr
    assert [part.ref for part in kicad.read_netlist(output).components] == ["R1", "R2", "R3"]
