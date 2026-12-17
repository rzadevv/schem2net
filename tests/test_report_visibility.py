"""Vector reports should show the visible drawing, not invisible PDF search layers."""

import subprocess
import sys

import pypdfium2.raw as raw
import pytest

from schem2net import pdf
from schem2net.primitives import Text
from schem2net.report import render

from .conftest import KICAD_INK, resistor_page
from .test_report import ParsedReport, drawing


@pytest.mark.parametrize("visible", [False, True])
@pytest.mark.parametrize("background", [False, True])
def test_text_overlay_respects_pdf_visibility(visible, background):
    extraction = drawing()
    extraction.pages[0].page.texts = [
        Text(0, "SEARCH_LAYER", (10, 10, 20, 12), 2, 0, None, visible=visible)
    ]
    parsed = ParsedReport(
        render(extraction, {1: "data:image/png;base64,abc"} if background else None)
    )
    labels = [tag for tag, _ in parsed.elements if tag == "text"]
    assert len(labels) == int(visible and not background)
    assert ("SEARCH_LAYER" in "".join(parsed.text)) == (visible and not background)


@pytest.mark.parametrize("options", [["--no-pdf"], ["--region", "1:0,0,200,200"]])
def test_cli_vector_reports_omit_an_actual_invisible_pdf_text_layer(tmp_path, options):
    builder = resistor_page(KICAD_INK)
    builder.text("HIDDEN_SCAN_TEXT", 100, 100)
    index = raw.FPDFPage_CountObjects(builder.page.raw) - 1
    obj = raw.FPDFPage_GetObject(builder.page.raw, index)
    assert raw.FPDFTextObj_SetTextRenderMode(obj, raw.FPDF_TEXTRENDERMODE_INVISIBLE)
    source = builder.save(tmp_path / "board.pdf", creator="Eeschema (KiCad 8.0)")
    before = source.read_bytes()
    hidden = [t for t in pdf.read(source).pages[0].texts if t.text == "HIDDEN_SCAN_TEXT"]
    assert len(hidden) == 1 and not hidden[0].visible
    output = tmp_path / "board.html"
    result = subprocess.run(
        [sys.executable, "-c", "from schem2net.cli import main; main()", "report",
         str(source), *options, "-o", str(output)],
        text=True, capture_output=True, timeout=30,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    html = output.read_text()
    assert "HIDDEN_SCAN_TEXT" not in html
    assert all(ref in html for ref in ["R1", "R2", "R3"])
    assert source.read_bytes() == before
