"""Opt-in OCR fallback for raster pages and outlined-font vector text.

Uses the system ``tesseract`` binary over stdin/stdout (zero mandatory Python
dependencies) and caps rendered bitmap size at ``MAX_RENDER_PX`` so large
schematic sheets cannot exhaust memory. For outlined-font PDFs, only tight
clusters of small filled glyph paths are cropped and OCR'd, keeping each
cluster's original ink colour for downstream profile classification.
"""

import shutil
import subprocess
from contextlib import closing
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium

from schem2net import geometry, pdf
from schem2net.primitives import BBox, Color, Page, Text

MAX_RENDER_PX = 3200  # hard cap on longest rendered side in pixels
TARGET_DPI = 250.0  # nominal render density before capping at MAX_RENDER_PX
OUTLINE_MAX_SIDE = 6.0  # mm; filled glyph outlines taller/wider than this are graphics
CLUSTER_GAP_X = 2.0  # mm; horizontal gap joining glyphs into one word/line crop
CLUSTER_GAP_Y = 0.8  # mm; vertical tolerance joining glyphs on one baseline
CROP_PAD_MM = 0.8  # mm padding around each OCR crop
MAX_CLUSTERS = 250  # safeguard against pathological pages with thousands of dots
BLACK: Color = (0, 0, 0)


def available() -> bool:
    """Return True when the ``tesseract`` executable is available on PATH."""
    return shutil.which("tesseract") is not None


def outlined_clusters(page: Page) -> list[tuple[BBox, Color]]:
    """Group small filled non-wire paths into line/word bounding-box clusters."""
    glyphs: list[tuple[BBox, Color]] = []
    for path in page.paths:
        if not path.fill:
            continue
        x0, y0, x1, y1 = path.bbox
        w, h = x1 - x0, y1 - y0
        if w <= 0.05 or h <= 0.05 or w > OUTLINE_MAX_SIDE or h > OUTLINE_MAX_SIDE:
            continue
        glyphs.append((path.bbox, path.fill))
    if not glyphs:
        return []

    by_color: dict[Color, list[BBox]] = {}
    for box, color in glyphs:
        by_color.setdefault(color, []).append(box)

    clusters: list[tuple[BBox, Color]] = []
    for color, boxes in by_color.items():
        boxes.sort(key=lambda b: (round(b[1], 1), b[0]))
        merged: list[BBox] = []
        for box in boxes:
            x0, y0, x1, y1 = box
            for i in range(len(merged) - 1, -1, -1):
                mx0, my0, mx1, my1 = merged[i]
                y_overlap = min(y1, my1) - max(y0, my0)
                if y_overlap < -CLUSTER_GAP_Y:
                    continue
                x_gap = max(x0 - mx1, mx0 - x1, 0.0)
                if x_gap <= CLUSTER_GAP_X:
                    merged[i] = geometry.union_bbox(merged[i], box)
                    break
            else:
                merged.append(box)
        clusters.extend((box, color) for box in merged)
    return clusters[:MAX_CLUSTERS]


def parse_tsv(
    tsv: str,
    *,
    origin_mm: tuple[float, float],
    px_per_mm: float,
    color: Color,
    next_id: int,
    next_seq: int,
    min_conf: float = 40.0,
) -> list[Text]:
    """Parse ``tesseract`` TSV output into ``Text`` primitives in page mm coordinates."""
    if px_per_mm <= 0:
        return []
    ox, oy = origin_mm
    lines = tsv.splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    try:
        i_left = header.index("left")
        i_top = header.index("top")
        i_width = header.index("width")
        i_height = header.index("height")
        i_conf = header.index("conf")
        i_text = header.index("text")
    except ValueError:
        return []

    out: list[Text] = []
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) <= i_text:
            continue
        word = cols[i_text].strip()
        if not word:
            continue
        try:
            conf = float(cols[i_conf])
            left = float(cols[i_left])
            top = float(cols[i_top])
            width = float(cols[i_width])
            height = float(cols[i_height])
        except ValueError:
            continue
        if conf < min_conf or width <= 0 or height <= 0:
            continue
        x0 = ox + left / px_per_mm
        y0 = oy + top / px_per_mm
        x1 = ox + (left + width) / px_per_mm
        y1 = oy + (top + height) / px_per_mm
        size = max(height / px_per_mm, 0.5)
        out.append(
            Text(
                id=next_id + len(out),
                text=word,
                bbox=(x0, y0, x1, y1),
                size=size,
                angle=0.0,
                color=color,
                seq=next_seq + len(out),
                visible=True,
            )
        )
    return out


def _run_tesseract(grey: np.ndarray, psm: int) -> str:
    """Invoke ``tesseract`` on an 8-bit greyscale image and return TSV output."""
    png_bytes = pdf._png(grey)
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", str(psm), "tsv"],
        input=png_bytes,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", errors="replace")


def _render_capped(pdf_file: Path, page_number: int) -> tuple[np.ndarray, float] | None:
    """Render one PDF page to 8-bit greyscale capped at ``MAX_RENDER_PX``."""
    with closing(pdfium.PdfDocument(pdf_file)) as doc:
        if page_number < 1 or page_number > len(doc):
            return None
        with closing(doc[page_number - 1]) as page:
            w_pt, h_pt = page.get_size()
            longest_pt = max(w_pt, h_pt)
            if longest_pt <= 0:
                return None
            scale = min(TARGET_DPI / 72.0, MAX_RENDER_PX / longest_pt)
            arr = page.render(scale=scale, grayscale=True).to_numpy()
            grey = arr[:, :, 0] if arr.ndim == 3 else arr
            px_per_mm = scale / pdf.MM_PER_PT
            return grey, px_per_mm


def _next_ids(page: Page) -> tuple[int, int]:
    next_id = max((t.id for t in page.texts), default=0) + 1
    next_seq = (
        max(
            max((p.seq for p in page.paths), default=0),
            max((t.seq for t in page.texts), default=0),
        )
        + 1
    )
    return next_id, next_seq


def read_page_text(pdf_file: Path, page: Page, *, min_conf: float = 40.0) -> list[Text]:
    """OCR a raster schematic page using capped greyscale rendering and ``--psm 11``."""
    if not available():
        return []
    rendered = _render_capped(pdf_file, page.number)
    if rendered is None:
        return []
    grey, px_per_mm = rendered
    tsv = _run_tesseract(grey, psm=11)
    next_id, next_seq = _next_ids(page)
    return parse_tsv(
        tsv,
        origin_mm=(0.0, 0.0),
        px_per_mm=px_per_mm,
        color=BLACK,
        next_id=next_id,
        next_seq=next_seq,
        min_conf=min_conf,
    )


def read_outlined_texts(pdf_file: Path, page: Page, *, min_conf: float = 40.0) -> list[Text]:
    """OCR tight crops around small filled glyph clusters, preserving each cluster's colour."""
    if not available():
        return []
    clusters = outlined_clusters(page)
    if not clusters:
        return []
    rendered = _render_capped(pdf_file, page.number)
    if rendered is None:
        return []
    grey, px_per_mm = rendered
    img_h, img_w = grey.shape
    next_id, next_seq = _next_ids(page)
    out: list[Text] = []
    for box, color in clusters:
        px0 = max(0, int((box[0] - CROP_PAD_MM) * px_per_mm))
        py0 = max(0, int((box[1] - CROP_PAD_MM) * px_per_mm))
        px1 = min(img_w, int(np.ceil((box[2] + CROP_PAD_MM) * px_per_mm)))
        py1 = min(img_h, int(np.ceil((box[3] + CROP_PAD_MM) * px_per_mm)))
        if px1 - px0 < 4 or py1 - py0 < 4:
            continue
        crop = grey[py0:py1, px0:px1]
        tsv = _run_tesseract(crop, psm=7)
        found = parse_tsv(
            tsv,
            origin_mm=(px0 / px_per_mm, py0 / px_per_mm),
            px_per_mm=px_per_mm,
            color=color,
            next_id=next_id + len(out),
            next_seq=next_seq + len(out),
            min_conf=min_conf,
        )
        out.extend(found)
    return out
