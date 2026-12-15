"""Text used only for clipping has no painted glyphs to extract as labels."""

import pypdfium2 as pdfium
import pypdfium2.raw as raw
import pytest

from schem2net import pdf, profile, scene


@pytest.mark.parametrize("mode", range(8))
def test_text_visibility_matches_painted_glyphs(tmp_path, pdf_builder, mode):
    builder = pdf_builder()
    builder.text("SEARCH_LAYER", 100, 200, color=(0, 100, 100))
    obj = raw.FPDFPage_GetObject(builder.page.raw, 0)
    assert raw.FPDFTextObj_SetTextRenderMode(obj, mode)
    file = builder.save(tmp_path / "text.pdf")
    page = pdf.read(file).pages[0]
    (text,) = page.texts
    painted = mode not in (raw.FPDF_TEXTRENDERMODE_INVISIBLE, raw.FPDF_TEXTRENDERMODE_CLIP)
    with pdfium.PdfDocument(file) as document:
        rendered = document[0]
        bitmap = rendered.render(scale=1, grayscale=True)
        try:
            assert bool((bitmap.to_numpy() < 255).any()) == painted
        finally:
            bitmap.close()
            rendered.close()
    assert text.visible == painted
    found = scene.build(page, profile.load("kicad"))
    labels = [t.text for t in found.fields]
    assert ("SEARCH_LAYER" in labels) == painted
