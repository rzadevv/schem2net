"""Unit tests for the opt-in tesseract OCR fallback."""

import shutil

import pytest

from schem2net import ocr, pipeline
from schem2net.primitives import Page, Path


def test_parse_tsv_converts_pixels_to_mm_and_filters_confidence():
    tsv = "\n".join(
        [
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
            "5\t1\t1\t1\t1\t1\t10\t20\t30\t15\t91.5\tR12",
            "5\t1\t1\t1\t1\t2\t50\t20\t20\t15\t12.0\tNOISE",
            "4\t1\t1\t1\t1\t0\t10\t20\t60\t15\t-1\t",
        ]
    )
    texts = ocr.parse_tsv(
        tsv,
        origin_mm=(5.0, 10.0),
        px_per_mm=10.0,
        color=(0, 100, 100),
        next_id=7,
        next_seq=100,
        min_conf=40.0,
    )
    assert len(texts) == 1
    t = texts[0]
    assert t.text == "R12"
    assert t.id == 7
    assert t.seq == 100
    assert t.color == (0, 100, 100)
    assert t.bbox == pytest.approx((6.0, 12.0, 9.0, 13.5))


def test_outlined_clusters_groups_horizontal_vertical_and_ignores_dots():
    navy = (0, 0, 128)
    page = Page(
        1,
        100,
        100,
        paths=[
            # Horizontal word glyphs
            Path(1, [[(10, 10), (11, 10), (11, 12), (10, 12), (10, 10)]], 0, None, navy, seq=1),
            Path(
                2,
                [[(11.4, 10), (12.4, 10), (12.4, 12), (11.4, 12), (11.4, 10)]],
                0,
                None,
                navy,
                seq=2,
            ),
            # Vertical word glyphs
            Path(
                3,
                [[(30, 10), (31, 10), (31, 11.2), (30, 11.2), (30, 10)]],
                0,
                None,
                navy,
                seq=3,
            ),
            Path(
                4,
                [[(30, 11.6), (31, 11.6), (31, 12.8), (30, 12.8), (30, 11.6)]],
                0,
                None,
                navy,
                seq=4,
            ),
            Path(
                5,
                [[(30, 13.2), (31, 13.2), (31, 14.4), (30, 14.4), (30, 13.2)]],
                0,
                None,
                navy,
                seq=5,
            ),
            # Tiny junction dot: must be ignored.
            Path(
                6,
                [[(20, 20), (20.2, 20), (20.2, 20.2), (20, 20.2), (20, 20)]],
                0,
                None,
                navy,
                seq=6,
            ),
            # Too large: graphic fill, not a glyph.
            Path(7, [[(50, 50), (70, 50), (70, 70), (50, 70), (50, 50)]], 0, None, navy, seq=7),
        ],
    )
    clusters = ocr.outlined_clusters(page)
    assert len(clusters) == 2
    by_angle = {angle: (box, color) for box, color, angle in clusters}
    assert 0.0 in by_angle and 90.0 in by_angle
    assert by_angle[0.0][1] == navy
    assert by_angle[0.0][0] == pytest.approx((10.0, 10.0, 12.4, 12.0))
    assert by_angle[90.0][0] == pytest.approx((30.0, 10.0, 31.0, 14.4))


def test_missing_tesseract_returns_empty_and_warns(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert not ocr.available()
    pdf_file = tmp_path / "min.pdf"
    pdf_file.write_bytes(
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R>>endobj\n"
        b"4 0 obj<</Length 0>>stream\n\nendstream\nendobj\n"
        b"xref\n0 5\n0000000000 65535 f \n0000000009 00000 n \n0000000052 00000 n \n"
        b"0000000101 00000 n \n0000000178 00000 n \n"
        b"trailer<</Size 5/Root 1 0 R>>\nstartxref\n226\n%%EOF\n"
    )
    page = Page(1, 70, 70)
    assert ocr.read_page_text(pdf_file, page) == []
    assert ocr.read_outlined_texts(pdf_file, page) == []
    # Pipeline emits ocr_unavailable warning when --ocr is requested without tesseract.
    from schem2net import pdf
    from schem2net.ir import Design, Source

    doc = pdf.read(pdf_file)
    ex = pipeline._extract(
        doc, Design(source=Source(file="min.pdf")), "kicad", False, None, None, pdf_file, ocr=True
    )
    assert any(i.kind == "ocr_unavailable" for i in ex.design.issues)


@pytest.mark.skipif(not ocr.available(), reason="tesseract not installed")
def test_read_page_text_runs_end_to_end_on_synthetic_pdf(tmp_path):
    pdf_file = tmp_path / "label.pdf"
    stream = b"BT /F1 36 Tf 30 100 Td (R10) Tj ET\n"
    body = (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 250 180]"
        b"/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>endobj\n"
        + f"4 0 obj<</Length {len(stream)}>>stream\n".encode()
        + stream
        + b"endstream\nendobj\n"
        b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
    )
    # Compute xref offsets dynamically
    objs = [body.find(f"{i} 0 obj".encode()) for i in range(1, 6)]
    xref = b"xref\n0 6\n0000000000 65535 f \n" + b"".join(
        f"{off:010d} 00000 n \n".encode() for off in objs
    )
    trailer = f"trailer<</Size 6/Root 1 0 R>>\nstartxref\n{len(body)}\n%%EOF\n".encode()
    pdf_file.write_bytes(body + xref + trailer)

    texts = ocr.read_page_text(pdf_file, Page(1, 88.2, 63.5))
    assert any("R10" in t.text for t in texts)
