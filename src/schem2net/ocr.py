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
DOT_MAX_SIDE = 0.35  # mm; filled dots smaller than this are junction/pin marks, not glyphs
CLUSTER_GAP_X = 1.8  # mm; horizontal gap joining glyphs into one word/line crop
CLUSTER_GAP_Y = 0.6  # mm; vertical tolerance joining glyphs on one baseline
CROP_PAD_MM = 0.8  # mm padding around each OCR crop
MAX_CLUSTERS = 800  # safeguard against pathological pages with thousands of dots
BLACK: Color = (0, 0, 0)


def available() -> bool:
    """Return True when the ``tesseract`` executable is available on PATH."""
    return shutil.which("tesseract") is not None


def outlined_clusters(page: Page) -> list[tuple[BBox, Color, float]]:
    """Group small filled non-wire paths into horizontal or vertical word/line clusters.

    Returns ``(bbox, color, angle)`` tuples where ``angle`` is ``90.0`` for tall
    vertical text runs and ``0.0`` otherwise.
    """
    glyphs: list[tuple[BBox, Color]] = []
    for path in page.paths:
        if not path.fill:
            continue
        x0, y0, x1, y1 = path.bbox
        w, h = x1 - x0, y1 - y0
        if (w < DOT_MAX_SIDE and h < DOT_MAX_SIDE) or w > OUTLINE_MAX_SIDE or h > OUTLINE_MAX_SIDE:
            continue
        if w <= 0.05 or h <= 0.05:
            continue
        glyphs.append((path.bbox, path.fill))
    if not glyphs:
        return []

    by_color: dict[Color, list[BBox]] = {}
    for box, color in glyphs:
        by_color.setdefault(color, []).append(box)

    clusters: list[tuple[BBox, Color, float]] = []
    for color, boxes in by_color.items():
        uf = geometry.UnionFind()
        for i in range(len(boxes)):
            uf.find(i)
        index = geometry.GridIndex(cell=4.0, boxes=boxes)
        pad = max(CLUSTER_GAP_X, CLUSTER_GAP_Y)
        for i, box in enumerate(boxes):
            x0, y0, x1, y1 = box
            for j in index.within(geometry.grown(box, pad)):
                if j <= i:
                    continue
                ox0, oy0, ox1, oy1 = boxes[j]
                y_overlap = min(y1, oy1) - max(y0, oy0)
                x_gap = max(x0 - ox1, ox0 - x1, 0.0)
                x_overlap = min(x1, ox1) - max(x0, ox0)
                y_gap = max(y0 - oy1, oy0 - y1, 0.0)
                horiz = y_overlap >= -CLUSTER_GAP_Y and x_gap <= CLUSTER_GAP_X
                vert = x_overlap >= -CLUSTER_GAP_Y and y_gap <= CLUSTER_GAP_X
                if horiz or vert:
                    uf.union(i, j)
        for group in uf.groups().values():
            merged = boxes[group[0]]
            for idx in group[1:]:
                merged = geometry.union_bbox(merged, boxes[idx])
            w = merged[2] - merged[0]
            h = merged[3] - merged[1]
            angle = 90.0 if h > 1.8 * w else 0.0
            clusters.append((merged, color, angle))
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
    angle: float = 0.0,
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
                angle=angle,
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
    for box, color, angle in clusters:
        px0 = max(0, int((box[0] - CROP_PAD_MM) * px_per_mm))
        py0 = max(0, int((box[1] - CROP_PAD_MM) * px_per_mm))
        px1 = min(img_w, int(np.ceil((box[2] + CROP_PAD_MM) * px_per_mm)))
        py1 = min(img_h, int(np.ceil((box[3] + CROP_PAD_MM) * px_per_mm)))
        if px1 - px0 < 4 or py1 - py0 < 4:
            continue
        crop = grey[py0:py1, px0:px1]
        if angle == 90.0:
            crop = np.ascontiguousarray(np.rot90(crop, k=-1))
        tsv = _run_tesseract(crop, psm=7)
        found = parse_tsv(
            tsv,
            origin_mm=(px0 / px_per_mm, py0 / px_per_mm),
            px_per_mm=px_per_mm,
            color=color,
            next_id=next_id + len(out),
            next_seq=next_seq + len(out),
            min_conf=min_conf,
            angle=angle,
        )
        if angle == 90.0 and found:
            ox, oy = px0 / px_per_mm, py0 / px_per_mm
            crop_h_mm = (py1 - py0) / px_per_mm
            mapped = []
            for t in found:
                # Undo 90-degree clockwise rotation inside the crop box.
                rx0, ry0, rx1, ry1 = t.bbox[0] - ox, t.bbox[1] - oy, t.bbox[2] - ox, t.bbox[3] - oy
                bx0, bx1 = ox + ry0, ox + ry1
                by0, by1 = oy + (crop_h_mm - rx1), oy + (crop_h_mm - rx0)
                mapped.append(
                    Text(
                        id=t.id,
                        text=t.text,
                        bbox=(bx0, by0, bx1, by1),
                        size=t.size,
                        angle=90.0,
                        color=t.color,
                        seq=t.seq,
                        visible=True,
                    )
                )
            found = mapped
        out.extend(found)
    return out
