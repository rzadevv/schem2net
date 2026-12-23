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


def test_stroked_glyph_clusters_ignore_wire_touching_and_rects():
    teal = (0, 100, 100)
    page = Page(
        1,
        100,
        100,
        paths=[
            # Long wire ending at (50, 50)
            Path(1, [[(30, 50), (50, 50)]], 0.15, (0, 150, 0), None, seq=1),
            # Small stroked segment touching wire endpoint (50, 50) -> ignored
            Path(2, [[(50, 50), (51, 51), (52, 50)]], 0.15, teal, None, seq=2),
            # Small closed axis-aligned rectangle -> ignored
            Path(3, [[(70, 70), (72, 70), (72, 72), (70, 72), (70, 70)]], 0.15, teal, None, seq=3),
            # Stroked multi-segment glyph ("R" + "1") far from wires -> kept & clustered
            Path(4, [[(10, 10), (10, 12), (11, 12), (11, 11), (10, 11)]], 0.15, teal, None, seq=4),
            Path(5, [[(10.5, 11), (11.1, 12)]], 0.15, teal, None, seq=5),
            Path(6, [[(11.6, 10), (11.6, 12)]], 0.15, teal, None, seq=6),
        ],
    )
    clusters = ocr._glyph_clusters(page, skip_colors=frozenset({(0, 150, 0)}))
    assert len(clusters) == 1
    assert clusters[0].stroked
    assert clusters[0].color == teal
    assert {p.id for p in clusters[0].paths} == {4, 5, 6}


def test_rasterize_cluster_draws_filled_hole_and_strokes():
    navy = (0, 0, 128)
    hollow = Path(
        1,
        [
            [(10.0, 10.0), (12.0, 10.0), (12.0, 12.0), (10.0, 12.0), (10.0, 10.0)],
            [(10.6, 10.6), (11.4, 10.6), (11.4, 11.4), (10.6, 11.4), (10.6, 10.6)],
        ],
        0.0,
        None,
        navy,
        seq=1,
    )
    cluster = ocr._Cluster(bbox=hollow.bbox, color=navy, angle=0.0, paths=[hollow], stroked=False)
    img, _, _ = ocr._rasterize_cluster(cluster)
    h, w = img.shape
    # Center of hollow square stays white (even-odd hole), border is dark.
    assert img[h // 2, w // 2] == 255
    assert img[h // 2, ocr.TILE_PAD_PX + 2] == 0

    stroke = Path(2, [[(10.0, 10.0), (12.0, 12.0)]], 0.2, navy, None, seq=2)
    s_cluster = ocr._Cluster(bbox=stroke.bbox, color=navy, angle=0.0, paths=[stroke], stroked=True)
    s_img, _, _ = ocr._rasterize_cluster(s_cluster)
    assert (s_img == 0).sum() > 20


@pytest.mark.skipif(not ocr.available(), reason="tesseract not installed")
def test_read_outlined_recovers_stroked_text_and_consumes_paths():
    teal = (0, 100, 100)
    # Vector stroke paths spelling "R12" in mm (2.0 mm tall).
    strokes = [
        # R
        [
            (10.0, 12.0),
            (10.0, 10.0),
            (10.9, 10.0),
            (11.2, 10.3),
            (11.2, 10.7),
            (10.9, 11.0),
            (10.0, 11.0),
        ],
        [(10.6, 11.0), (11.2, 12.0)],
        # 1
        [(11.9, 10.4), (12.3, 10.0), (12.3, 12.0)],
        [(11.9, 12.0), (12.7, 12.0)],
        # 2
        [
            (13.3, 10.4),
            (13.6, 10.0),
            (14.2, 10.0),
            (14.5, 10.4),
            (14.5, 10.8),
            (13.3, 12.0),
            (14.5, 12.0),
        ],
    ]
    paths = [Path(i + 1, [pts], 0.18, teal, None, seq=10 + i) for i, pts in enumerate(strokes)]
    page = Page(1, 50, 50, paths=paths)
    texts, consumed = ocr.read_outlined(page)
    assert any("R12" in t.text for t in texts)
    assert all(t.color == teal and t.seq == 10 for t in texts)
    assert consumed == {1, 2, 3, 4, 5}


def test_single_tall_filled_glyph_is_not_rotated():
    navy = (0, 0, 128)
    one = Path(
        1,
        [[(10.0, 10.0), (10.7, 10.0), (10.7, 12.3), (10.0, 12.3), (10.0, 10.0)]],
        0.0,
        None,
        navy,
        seq=1,
    )
    clusters = ocr.outlined_clusters(Page(1, 50, 50, paths=[one]))
    assert len(clusters) == 1
    assert clusters[0][2] == 0.0


def test_stacked_horizontal_pin_numbers_stay_separate_clusters():
    black = (0, 0, 0)
    paths = [
        Path(
            i + 1,
            [
                [
                    (10.0, 10.0 + i * 2.54),
                    (10.8, 10.0 + i * 2.54),
                    (10.8, 11.4 + i * 2.54),
                    (10.0, 11.4 + i * 2.54),
                    (10.0, 10.0 + i * 2.54),
                ]
            ],
            0.0,
            None,
            black,
            seq=i + 1,
        )
        for i in range(4)
    ]
    clusters = ocr.outlined_clusters(Page(1, 50, 50, paths=paths))
    assert len(clusters) == 4
    assert all(angle == 0.0 for _, _, angle in clusters)


def test_pack_strips_places_one_tile_per_row():
    import numpy as np

    navy = (0, 0, 128)
    p = Path(1, [[(0.0, 0.0), (1.0, 1.0)]], 0.0, None, navy, seq=1)
    c = ocr._Cluster(bbox=p.bbox, color=navy, angle=0.0, paths=[p], stroked=False)
    tall = np.full((1200, 60), 255, dtype=np.uint8)
    tiles = [(tall, c, 20.0, 14) for _ in range(3)]
    strips = ocr._pack_strips(tiles)
    # 2 tiles fit in SHEET_MAX_H (2800); the 3rd spills into a second strip.
    assert len(strips) == 2
    _, placed0 = strips[0]
    assert len(placed0) == 2
    assert placed0[0][3] < placed0[1][1]  # non-overlapping vertical rows
    assert len(strips[1][1]) == 1
