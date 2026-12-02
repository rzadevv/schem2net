"""Reject invalid crops before processing a PDF or replacing an output."""

import subprocess
import sys

import pytest
from rich.text import Text

from schem2net import pipeline

from .conftest import KICAD_INK, resistor_page

INVALID = [
    ("1:nan,0,10,10", "finite"),
    ("1:0,nan,10,10", "finite"),
    ("1:0,0,nan,10", "finite"),
    ("1:0,0,10,nan", "finite"),
    ("1:0,0,inf,10", "finite"),
    ("1:0,-inf,10,10", "finite"),
    ("1:2,2,2,10", "nonzero"),
    ("1:0,3,10,3", "nonzero"),
]


@pytest.mark.parametrize("text,reason", INVALID)
def test_invalid_region_coordinates_are_rejected(text, reason):
    with pytest.raises(ValueError, match=reason):
        pipeline.Region.parse(text)


@pytest.mark.parametrize("page", [0, -1, 1.5, "1"])
def test_python_regions_require_a_positive_page_integer(page):
    with pytest.raises(ValueError, match="pages"):
        pipeline.Region(page, (0, 0, 100, 100))


@pytest.mark.parametrize("command", ["extract", "export", "report"])
@pytest.mark.parametrize("text,reason", INVALID)
def test_invalid_cli_region_preserves_existing_output(tmp_path, command, text, reason):
    pdf = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    before = pdf.read_bytes()
    output = tmp_path / "existing.output"
    output.write_text("previous output")
    result = subprocess.run(
        [sys.executable, "-c", "from schem2net.cli import main; main()", command,
         str(pdf), "--region", text, "-o", str(output)],
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert result.returncode == 2, result.stderr
    message = Text.from_ansi(result.stderr).plain
    assert "--region" in message and reason in message
    assert "Traceback" not in result.stderr
    assert output.read_text() == "previous output"
    assert pdf.read_bytes() == before


@pytest.mark.parametrize("box", [(0, 0, 10, 20), (10, 20, 0, 0), (0, 20, 10, 0), (10, 0, 0, 20)])
def test_both_region_interfaces_normalize_opposite_corners(box):
    text = "1:" + ",".join(map(str, box))
    assert pipeline.Region.parse(text).box == (0, 0, 10, 20)
    assert pipeline.Region(1, box).box == (0, 0, 10, 20)


def test_finite_negative_coordinates_remain_valid():
    region = pipeline.Region.parse("1:-5,-4,20,30")
    assert region.box == (-5, -4, 20, 30)
    assert region.holds((-1, -1, 0, 0))


def test_valid_crop_reads_the_same_parts_and_connections_in_both_orders(tmp_path):
    pdf = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    for box in [(25, 20, 56, 45), (56, 45, 25, 20)]:
        text = "1:" + ",".join(map(str, box))
        for region in [pipeline.Region(1, box), pipeline.Region.parse(text)]:
            design = pipeline.extract(pdf, region=region)
            assert [component.ref for component in design.components] == ["R1", "R2"]
            assert [net.pins for net in design.nets] == [[("R1", "2"), ("R2", "2")]]
