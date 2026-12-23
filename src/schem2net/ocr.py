"""Opt-in OCR fallback for raster pages and outlined-font vector text.

Uses the system ``tesseract`` binary over stdin/stdout (zero mandatory Python
dependencies) and caps rendered bitmap size at ``MAX_RENDER_PX`` so large
schematic sheets cannot exhaust memory. For outlined-font PDFs, clusters of
small filled or stroked glyph paths are rasterized directly from vector
coordinates in pure NumPy, packed onto contact sheets for a single batched
``tesseract`` call per sheet, and mapped back to page mm coordinates with each
cluster's original ink colour and drawing sequence number.
"""

import itertools
import shutil
import subprocess
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium

from schem2net import geometry, pdf
from schem2net.primitives import BBox, Color, Page, Text
from schem2net.primitives import Path as DrawPath

MAX_RENDER_PX = 3200  # hard cap on longest rendered side in pixels
TARGET_DPI = 250.0  # nominal render density before capping at MAX_RENDER_PX
OUTLINE_MAX_SIDE = 6.0  # mm; filled glyph outlines taller/wider than this are graphics
DOT_MAX_SIDE = 0.35  # mm; filled dots smaller than this are junction/pin marks, not glyphs
CLUSTER_GAP_X = 1.8  # mm; horizontal gap joining filled glyphs into one word/line
CLUSTER_GAP_Y = 0.6  # mm; vertical tolerance joining filled glyphs on one baseline
STROKED_MAX_SIDE = 4.0  # mm; stroked glyph segments larger than this are wires/bodies
STROKED_MIN_SIDE = 0.20  # mm; tiny stroked specks are ignored
STROKED_GAP_X = 1.2  # mm; horizontal gap joining stroked glyphs into one word/line
STROKED_GAP_Y = 0.5  # mm; vertical tolerance joining stroked glyphs on one baseline
WIRE_TOUCH_TOL = 0.05  # mm; stroked segments touching long-path endpoints are likely symbol parts
TILE_PAD_PX = 14  # px white margin around each rasterized glyph cluster
SHEET_MAX_W = 2040  # px max contact-sheet width
SHEET_MAX_H = 2800  # px max contact-sheet height
SHEET_GAP_PX = 40  # px spacing between tiles on a contact sheet
STRIP_GAP_PX = 20  # px vertical spacing between tiles on a second-pass strip
MAX_RETRY_CLUSTERS = 200  # cap on unmatched clusters retried with --psm 6
MAX_TILE_DIM = 1600  # px hard cap on a single rasterized cluster tile
CROP_PAD_MM = 0.8  # mm padding around each OCR crop
MAX_CLUSTERS = 3000  # safeguard against pathological pages with thousands of dots
BLACK: Color = (0, 0, 0)


@dataclass(frozen=True)
class _Cluster:
    bbox: BBox
    color: Color
    angle: float
    paths: list[DrawPath]
    stroked: bool


def available() -> bool:
    """Return True when the ``tesseract`` executable is available on PATH."""
    return shutil.which("tesseract") is not None


def _is_axis_rect(path: DrawPath) -> bool:
    """Return True for a single closed axis-aligned rectangle."""
    if len(path.subpaths) != 1:
        return False
    sp = path.subpaths[0]
    if len(sp) != 5:
        return False
    if abs(sp[0][0] - sp[-1][0]) > 1e-3 or abs(sp[0][1] - sp[-1][1]) > 1e-3:
        return False
    return all(
        abs(ax - bx) <= 1e-3 or abs(ay - by) <= 1e-3
        for (ax, ay), (bx, by) in itertools.pairwise(sp)
    )


def _has_glyph_complexity(path: DrawPath) -> bool:
    """Return True when a stroked path looks like a character rather than a plain bar."""
    if path.curved or sum(len(sp) for sp in path.subpaths) >= 3:
        return True
    return any(
        abs(bx - ax) > 0.05 and abs(by - ay) > 0.05
        for sp in path.subpaths
        for (ax, ay), (bx, by) in itertools.pairwise(sp)
    )


def _cluster_group(
    items: list[DrawPath],
    color: Color,
    gap_x: float,
    gap_y: float,
    stroked: bool,
) -> list[_Cluster]:
    boxes = [p.bbox for p in items]
    uf = geometry.UnionFind()
    for i in range(len(boxes)):
        uf.find(i)
    index = geometry.GridIndex(cell=4.0, boxes=boxes)
    pad = max(gap_x, gap_y)
    for i, box in enumerate(boxes):
        x0, y0, x1, y1 = box
        for j in index.within(geometry.grown(box, pad)):
            if j <= i:
                continue
            ox0, oy0, ox1, oy1 = boxes[j]
            w1, h1 = x1 - x0, y1 - y0
            w2, h2 = ox1 - ox0, oy1 - oy0
            y_overlap = min(y1, oy1) - max(y0, oy0)
            x_gap = max(x0 - ox1, ox0 - x1, 0.0)
            x_overlap = min(x1, ox1) - max(x0, ox0)
            y_gap = max(y0 - oy1, oy0 - y1, 0.0)
            if stroked:
                horiz = y_overlap >= -gap_y and x_gap <= gap_x
                vert = x_overlap >= -gap_y and y_gap <= 0.65
            else:
                horiz = y_overlap >= -min(gap_y, 0.35 * min(h1, h2)) and x_gap <= min(
                    gap_x, 0.85 * max(h1, h2)
                )
                vert = x_overlap >= -min(gap_y, 0.35 * min(w1, w2)) and y_gap <= min(
                    gap_x, 0.55 * max(w1, w2)
                )
            if horiz or vert:
                uf.union(i, j)
    out: list[_Cluster] = []
    for group in uf.groups().values():
        group_paths = [items[idx] for idx in group]
        if stroked and not any(_has_glyph_complexity(p) for p in group_paths):
            continue
        merged = group_paths[0].bbox
        for p in group_paths[1:]:
            merged = geometry.union_bbox(merged, p.bbox)
        w = merged[2] - merged[0]
        h = merged[3] - merged[1]
        is_vert = h > 1.8 * w and (stroked or len(group_paths) >= 2)
        if is_vert and len(group_paths) >= 2:
            cxs = [0.5 * (p.bbox[0] + p.bbox[2]) for p in group_paths]
            cys = [0.5 * (p.bbox[1] + p.bbox[3]) for p in group_paths]
            is_vert = (max(cys) - min(cys)) > (max(cxs) - min(cxs))
        angle = 90.0 if is_vert else 0.0
        out.append(
            _Cluster(bbox=merged, color=color, angle=angle, paths=group_paths, stroked=stroked)
        )
    return out


def _touches_any(
    path: DrawPath, index: geometry.GridIndex, points: list[tuple[float, float]]
) -> bool:
    for sp in path.subpaths:
        if not sp:
            continue
        for px, py in (sp[0], sp[-1]):
            box = (
                px - WIRE_TOUCH_TOL,
                py - WIRE_TOUCH_TOL,
                px + WIRE_TOUCH_TOL,
                py + WIRE_TOUCH_TOL,
            )
            for j in index.within(box):
                qx, qy = points[j]
                if abs(px - qx) <= WIRE_TOUCH_TOL and abs(py - qy) <= WIRE_TOUCH_TOL:
                    return True
    return False


def _glyph_clusters(page: Page, *, skip_colors: frozenset[Color] = frozenset()) -> list[_Cluster]:
    """Group small filled and stroked non-wire paths into horizontal or vertical clusters."""
    long_points: list[tuple[float, float]] = []
    filled_by_color: dict[Color, list[DrawPath]] = {}
    stroked_candidates: list[DrawPath] = []

    for path in page.paths:
        x0, y0, x1, y1 = path.bbox
        w, h = x1 - x0, y1 - y0
        if max(w, h) > STROKED_MAX_SIDE:
            for sp in path.subpaths:
                if sp:
                    long_points.append(sp[0])
                    if len(sp) > 1:
                        long_points.append(sp[-1])
        if path.fill:
            if (
                (w < DOT_MAX_SIDE and h < DOT_MAX_SIDE)
                or w > OUTLINE_MAX_SIDE
                or h > OUTLINE_MAX_SIDE
            ):
                continue
            if w <= 0.05 or h <= 0.05:
                continue
            filled_by_color.setdefault(path.fill, []).append(path)
        elif (
            path.stroke
            and path.stroke not in skip_colors
            and w <= STROKED_MAX_SIDE
            and h <= STROKED_MAX_SIDE
            and max(w, h) >= STROKED_MIN_SIDE
            and not _is_axis_rect(path)
        ):
            stroked_candidates.append(path)

    stroked_by_color: dict[Color, list[DrawPath]] = {}
    if stroked_candidates:
        long_index = (
            geometry.GridIndex(cell=4.0, boxes=((x, y, x, y) for x, y in long_points))
            if long_points
            else None
        )
        for path in stroked_candidates:
            if long_index is not None and _touches_any(path, long_index, long_points):
                continue
            stroked_by_color.setdefault(path.stroke, []).append(path)  # type: ignore[arg-type]

    clusters: list[_Cluster] = []
    for color, items in filled_by_color.items():
        clusters.extend(_cluster_group(items, color, CLUSTER_GAP_X, CLUSTER_GAP_Y, stroked=False))
        if len(clusters) >= MAX_CLUSTERS:
            return clusters[:MAX_CLUSTERS]
    for color, items in stroked_by_color.items():
        clusters.extend(_cluster_group(items, color, STROKED_GAP_X, STROKED_GAP_Y, stroked=True))
        if len(clusters) >= MAX_CLUSTERS:
            return clusters[:MAX_CLUSTERS]
    return clusters[:MAX_CLUSTERS]


def outlined_clusters(page: Page) -> list[tuple[BBox, Color, float]]:
    """Group small filled or stroked non-wire paths into horizontal or vertical word/line clusters.

    Returns ``(bbox, color, angle)`` tuples where ``angle`` is ``90.0`` for tall
    vertical text runs and ``0.0`` otherwise.
    """
    return [(c.bbox, c.color, c.angle) for c in _glyph_clusters(page)]


def _rasterize_cluster(cluster: _Cluster) -> tuple[np.ndarray, float, int]:
    """Rasterize one glyph cluster directly from vector paths in pure NumPy."""
    x0, y0, x1, y1 = cluster.bbox
    w_mm = max(x1 - x0, 0.1)
    h_mm = max(y1 - y0, 0.1)
    glyph_h = min(w_mm, h_mm) if cluster.angle == 90.0 else h_mm
    scale = min(45.0, max(18.0, 42.0 / max(glyph_h, 0.5)))
    max_side_mm = max(w_mm, h_mm)
    if max_side_mm * scale + 2 * TILE_PAD_PX > MAX_TILE_DIM:
        scale = max(1.0, (MAX_TILE_DIM - 2 * TILE_PAD_PX) / max_side_mm)

    pad = TILE_PAD_PX
    w_px = max(1, int(np.ceil(w_mm * scale))) + 2 * pad
    h_px = max(1, int(np.ceil(h_mm * scale))) + 2 * pad
    img = np.full((h_px, w_px), 255, dtype=np.uint8)

    for p in cluster.paths:
        if p.fill:
            edges: list[tuple[float, float, float, float]] = []
            for sp in p.subpaths:
                pts = [((pt[0] - x0) * scale + pad, (pt[1] - y0) * scale + pad) for pt in sp]
                if len(pts) < 3:
                    continue
                if pts[0] != pts[-1]:
                    pts.append(pts[0])
                for (ax, ay), (bx, by) in itertools.pairwise(pts):
                    if ay == by:
                        continue
                    if ay > by:
                        ax, ay, bx, by = bx, by, ax, ay
                    edges.append((ay, by, ax, (bx - ax) / (by - ay)))
            if edges:
                y_min = max(0, int(np.floor(min(e[0] for e in edges))))
                y_max = min(h_px - 1, int(np.ceil(max(e[1] for e in edges))))
                for yy in range(y_min, y_max + 1):
                    sy = yy + 0.5
                    xs = sorted(ax + (sy - ay) * inv for ay, by, ax, inv in edges if ay <= sy < by)
                    for k in range(0, len(xs) - 1, 2):
                        c0 = max(0, int(np.floor(xs[k])))
                        c1 = min(w_px, int(np.ceil(xs[k + 1])))
                        img[yy, c0:c1] = 0
        if p.stroke:
            r = max(1, int(round(max(p.width, 0.12) * scale * 0.55)))
            offsets = [
                (dx, dy)
                for dy in range(-r, r + 1)
                for dx in range(-r, r + 1)
                if dx * dx + dy * dy <= r * r + 1
            ]
            for sp in p.subpaths:
                pts = [((pt[0] - x0) * scale + pad, (pt[1] - y0) * scale + pad) for pt in sp]
                for (ax, ay), (bx, by) in itertools.pairwise(pts):
                    n = max(1, int(np.ceil(np.hypot(bx - ax, by - ay) * 2)))
                    xs = np.round(np.linspace(ax, bx, n + 1)).astype(int)
                    ys = np.round(np.linspace(ay, by, n + 1)).astype(int)
                    for dx, dy in offsets:
                        yy = np.clip(ys + dy, 0, h_px - 1)
                        xx = np.clip(xs + dx, 0, w_px - 1)
                        img[yy, xx] = 0

    if cluster.angle == 90.0:
        img = np.ascontiguousarray(np.rot90(img, k=-1))
    return img, scale, pad


def _parse_tsv_words(tsv: str, min_conf: float) -> list[tuple[str, float, float, float, float]]:
    """Return ``(word, left, top, width, height)`` tuples in pixels from tesseract TSV."""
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
    out: list[tuple[str, float, float, float, float]] = []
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
        out.append((word, left, top, width, height))
    return out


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
    out: list[Text] = []
    for word, left, top, width, height in _parse_tsv_words(tsv, min_conf):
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


def _pack_sheets(
    tiles: list[tuple[np.ndarray, _Cluster, float, int]],
) -> list[tuple[np.ndarray, list[tuple[int, int, int, int, _Cluster, float, int, float]]]]:
    """Pack rasterized tiles onto white contact sheets bounded by ``SHEET_MAX_W x SHEET_MAX_H``."""
    sheets: list[
        tuple[np.ndarray, list[tuple[int, int, int, int, _Cluster, float, int, float]]]
    ] = []
    rows: list[tuple[list[tuple[np.ndarray, _Cluster, float, int, int]], int]] = []
    cur_row: list[tuple[np.ndarray, _Cluster, float, int, int]] = []
    cur_w = SHEET_GAP_PX
    cur_h = 0
    total_h = SHEET_GAP_PX

    def flush() -> None:
        if not rows:
            return
        sheet_h = sum(rh + SHEET_GAP_PX for _, rh in rows) + SHEET_GAP_PX
        sheet_w = max(
            SHEET_MAX_W,
            max(
                (x + t.shape[1] + SHEET_GAP_PX for row, _ in rows for t, _, _, _, x in row),
                default=0,
            ),
        )
        sheet = np.full((sheet_h, sheet_w), 255, dtype=np.uint8)
        placed = []
        y = SHEET_GAP_PX
        for row, rh in rows:
            for tile, cluster, scale, pad, x in row:
                th, tw = tile.shape
                sheet[y : y + th, x : x + tw] = tile
                # Original unrotated height in mm is tile width when rotated 90 degrees CW.
                orig_h_mm = (tw / scale) if cluster.angle == 90.0 else (th / scale)
                placed.append((x, y, x + tw, y + th, cluster, scale, pad, orig_h_mm))
            y += rh + SHEET_GAP_PX
        sheets.append((sheet, placed))
        rows.clear()

    for tile, cluster, scale, pad in tiles:
        th, tw = tile.shape
        if cur_row and cur_w + tw + SHEET_GAP_PX > SHEET_MAX_W:
            rows.append((cur_row, cur_h))
            total_h += cur_h + SHEET_GAP_PX
            cur_row = []
            cur_w = SHEET_GAP_PX
            cur_h = 0
            if rows and total_h + th + SHEET_GAP_PX > SHEET_MAX_H:
                flush()
                total_h = SHEET_GAP_PX
        cur_row.append((tile, cluster, scale, pad, cur_w))
        cur_w += tw + SHEET_GAP_PX
        cur_h = max(cur_h, th)

    if cur_row:
        rows.append((cur_row, cur_h))
    flush()
    return sheets


def _pack_strips(
    tiles: list[tuple[np.ndarray, _Cluster, float, int]],
) -> list[tuple[np.ndarray, list[tuple[int, int, int, int, _Cluster, float, int, float]]]]:
    """Pack one tile per vertical row into strips bounded by ``SHEET_MAX_H``."""
    strips: list[
        tuple[np.ndarray, list[tuple[int, int, int, int, _Cluster, float, int, float]]]
    ] = []
    cur: list[tuple[np.ndarray, _Cluster, float, int]] = []
    cur_h = STRIP_GAP_PX
    cur_w = STRIP_GAP_PX * 2

    def flush() -> None:
        if not cur:
            return
        strip = np.full((cur_h, cur_w), 255, dtype=np.uint8)
        placed = []
        y = STRIP_GAP_PX
        for tile, cluster, scale, pad in cur:
            th, tw = tile.shape
            x = STRIP_GAP_PX
            strip[y : y + th, x : x + tw] = tile
            orig_h_mm = (tw / scale) if cluster.angle == 90.0 else (th / scale)
            placed.append((x, y, x + tw, y + th, cluster, scale, pad, orig_h_mm))
            y += th + STRIP_GAP_PX
        strips.append((strip, placed))
        cur.clear()

    for tile, cluster, scale, pad in tiles:
        th, tw = tile.shape
        if cur and cur_h + th + STRIP_GAP_PX > SHEET_MAX_H:
            flush()
            cur_h = STRIP_GAP_PX
            cur_w = STRIP_GAP_PX * 2
        cur.append((tile, cluster, scale, pad))
        cur_h += th + STRIP_GAP_PX
        cur_w = max(cur_w, tw + STRIP_GAP_PX * 2)

    flush()
    return strips


def _decode_sheet(
    sheet: np.ndarray,
    placed: list[tuple[int, int, int, int, _Cluster, float, int, float]],
    *,
    psm: int,
    min_conf: float,
    symbol_colors: frozenset[Color],
    next_id: int,
) -> tuple[list[Text], set[int]]:
    """Run ``tesseract`` on one sheet/strip and map recovered words back to page mm."""
    tsv = _run_tesseract(sheet, psm=psm)
    words = _parse_tsv_words(tsv, min_conf)
    if not words:
        return [], set()
    matched: dict[int, list[tuple[str, BBox, float]]] = {}
    for word, left, top, width, height in words:
        cx = left + width * 0.5
        cy = top + height * 0.5
        for idx, (tx0, ty0, tx1, ty1, cluster, scale, pad, orig_h_mm) in enumerate(placed):
            if tx0 <= cx <= tx1 and ty0 <= cy <= ty1:
                rx0 = (left - tx0) / scale
                ry0 = (top - ty0) / scale
                rx1 = rx0 + width / scale
                ry1 = ry0 + height / scale
                pad_mm = pad / scale
                ox, oy = cluster.bbox[0], cluster.bbox[1]
                if cluster.angle == 90.0:
                    bx0 = ox + ry0 - pad_mm
                    bx1 = ox + ry1 - pad_mm
                    by0 = oy + (orig_h_mm - rx1) - pad_mm
                    by1 = oy + (orig_h_mm - rx0) - pad_mm
                else:
                    bx0 = ox + rx0 - pad_mm
                    by0 = oy + ry0 - pad_mm
                    bx1 = ox + rx1 - pad_mm
                    by1 = oy + ry1 - pad_mm
                size = max(height / scale, 0.5)
                matched.setdefault(idx, []).append((word, (bx0, by0, bx1, by1), size))
                break

    out: list[Text] = []
    consumed: set[int] = set()
    for idx, entries in matched.items():
        cluster = placed[idx][4]
        if not any(any(ch.isalnum() for ch in w) for w, _, _ in entries):
            continue
        if (
            cluster.stroked
            and cluster.color in symbol_colors
            and not any(len(w) >= 2 or w.isdigit() for w, _, _ in entries)
        ):
            continue
        seq = min(p.seq for p in cluster.paths)
        for word, bbox, size in entries:
            out.append(
                Text(
                    id=next_id + len(out),
                    text=word,
                    bbox=bbox,
                    size=size,
                    angle=cluster.angle,
                    color=cluster.color,
                    seq=seq,
                    visible=True,
                )
            )
        consumed.update(p.id for p in cluster.paths)
    return out, consumed


def read_outlined(
    page: Page,
    *,
    min_conf: float = 40.0,
    skip_colors: frozenset[Color] = frozenset(),
    symbol_colors: frozenset[Color] = frozenset(),
) -> tuple[list[Text], set[int]]:
    """OCR filled and stroked vector-glyph clusters via two-pass contact-sheet batching.

    Pass 1 packs tiles onto 2D contact sheets (``--psm 11``). Pass 2 retries unmatched
    clusters one tile per row on single-column strips (``--psm 6``) to recover short
    or single-glyph labels without cross-tile merges. Returns ``(texts, consumed_path_ids)``.
    """
    if not available():
        return [], set()
    clusters = _glyph_clusters(page, skip_colors=skip_colors)
    if not clusters:
        return [], set()

    tiles = [(*_rasterize_cluster(c), c) for c in clusters]
    # Reorder tuple to (img, cluster, scale, pad).
    packed_tiles = [(img, c, scale, pad) for img, scale, pad, c in tiles]

    next_id, _ = _next_ids(page)
    out: list[Text] = []
    consumed: set[int] = set()

    for sheet, placed in _pack_sheets(packed_tiles):
        found, used = _decode_sheet(
            sheet,
            placed,
            psm=11,
            min_conf=min_conf,
            symbol_colors=symbol_colors,
            next_id=next_id + len(out),
        )
        out.extend(found)
        consumed.update(used)

    unmatched = [t for t in packed_tiles if not any(p.id in consumed for p in t[1].paths)][
        :MAX_RETRY_CLUSTERS
    ]
    if unmatched:
        for strip, placed in _pack_strips(unmatched):
            found, used = _decode_sheet(
                strip,
                placed,
                psm=6,
                min_conf=min_conf,
                symbol_colors=symbol_colors,
                next_id=next_id + len(out),
            )
            out.extend(found)
            consumed.update(used)

    return out, consumed


def read_outlined_texts(pdf_file: Path, page: Page, *, min_conf: float = 40.0) -> list[Text]:
    """OCR filled and stroked glyph clusters, preserving each cluster's colour."""
    del pdf_file  # rasterized directly from vector coordinates in page.paths
    return read_outlined(page, min_conf=min_conf)[0]
