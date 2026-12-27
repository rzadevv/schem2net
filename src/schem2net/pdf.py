"""Read vector primitives from a PDF using PDFium."""

import ctypes
import math
import signal
import struct
import threading
import zlib
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path as FilePath
from time import monotonic

import pypdfium2 as pdfium
from pypdfium2 import raw

from schem2net.primitives import BBox, Color, Document, Page, Path, Point, Text

MM_PER_PT = 25.4 / 72
BEZIER_STEPS = 8
WORD_GAP = 2.0  # font sizes between words of one text object that are separate texts
# Past these a file is no schematic, and reading it would only exhaust the memory: the
# densest page benched holds 330,000 objects, the longest document 73 pages.
MAX_PAGES = 1000
MAX_OBJECTS = 1_500_000  # visited objects, including forms, images and duplicate paths
PAGE_SECONDS = 1200

# Affine matrix (a, b, c, d, e, f) in PDF row-vector convention.
Matrix = tuple[float, float, float, float, float, float]


class InputError(Exception):
    """Input that cannot be read as asked: not a PDF, locked with a password, or a page
    the PDF does not have."""


@contextmanager
def _opened(file: str | FilePath):
    try:
        pdf = pdfium.PdfDocument(file)
    except pdfium.PdfiumError as e:
        raise InputError(f"{file}: not a PDF that can be read ({e})") from None
    with closing(pdf):
        yield pdf


def page_count(file: str | FilePath) -> int:
    with _opened(file) as pdf:
        return len(pdf)


def read(
    file: str | FilePath, *, page_seconds: float = PAGE_SECONDS, each: Callable = map
) -> Document:
    """Every page's primitives. `each` is map(), or a pool's, to read pages side by side."""
    with _opened(file) as pdf:
        if len(pdf) > MAX_PAGES:
            raise InputError(f"{file}: {len(pdf)} pages, more than {MAX_PAGES}")
        own = pdf if each is map else None
        pages = list(each(partial(_read_numbered, file, page_seconds, own), range(len(pdf))))
        return Document(pages=pages, metadata=pdf.get_metadata_dict(skip_empty=True))


def _read_numbered(
    file: str | FilePath, page_seconds: float, pdf: pdfium.PdfDocument | None, i: int
) -> Page:
    """Page i of the file, opened anew where another process has it open."""
    if pdf is None:
        with _opened(file) as pdf:
            return _read_numbered(file, page_seconds, pdf, i)
    try:
        with time_limit(page_seconds), closing(pdf[i]) as page:
            return _read_page(page, i + 1)
    except TimeoutError as e:
        return Page(i + 1, 0, 0, read_error=f"TimeoutError: {e}")
    except pdfium.PdfiumError as e:
        raise InputError(f"{file}: a page that cannot be read ({e})") from None


def _read_page(page: pdfium.PdfPage, number: int) -> Page:
    transform, width, height = _page_transform(page)
    out = Page(number=number, width=width, height=height, to_mm=transform)
    count = raw.FPDFPage_CountObjects(page.raw)
    if count > MAX_OBJECTS:
        return Page(number=number, width=width, height=height, too_large=True)
    try:
        with closing(page.get_textpage()) as textpage:
            objects = (raw.FPDFPage_GetObject(page.raw, i) for i in range(count))
            _collect(objects, transform, textpage.raw, out, _chars(textpage.raw, transform))
    except _TooLarge as e:
        return Page(
            number=number,
            width=width,
            height=height,
            too_large=True,
            read_error=f"ValueError: {e}" if str(e) else None,
        )
    return out


@contextmanager
def time_limit(seconds: float):
    """Limit PDF processing on a main thread with POSIX interval timers.

    Python handles the signal when a native call returns; this is not a hard limit
    on PDFium itself. Threads and systems without setitimer run without a timer.
    """
    if threading.current_thread() is not threading.main_thread() or not hasattr(
        signal, "setitimer"
    ):
        yield
        return

    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("time limit must be finite and nonnegative")
    previous = signal.getsignal(signal.SIGALRM)
    started = monotonic()
    # Pause the caller's timer while installing our handler, keeping its deadline.
    remaining, interval = signal.setitimer(signal.ITIMER_REAL, 0)
    outer = started + remaining if remaining else math.inf
    deadline = started + seconds if seconds else math.inf

    def arm():
        next_alarm = min(deadline, outer)
        delay = max(next_alarm - monotonic(), 1e-6) if math.isfinite(next_alarm) else 0
        signal.setitimer(signal.ITIMER_REAL, delay)

    def stop(signum, frame):
        nonlocal outer
        if outer <= deadline:
            # Consume the caller's alarm before dispatching it; a returning handler
            # must not cancel our deadline, and periodic alarms retain their phase.
            outer = (
                outer + interval * max(1, math.floor((monotonic() - outer) / interval) + 1)
                if interval
                else math.inf
            )
            if callable(previous):
                previous(signum, frame)
            elif previous == signal.SIG_DFL:
                signal.signal(signum, signal.SIG_DFL)
                signal.raise_signal(signum)
            arm()
        else:
            raise TimeoutError(f"read for more than {seconds} s")

    try:
        signal.signal(signal.SIGALRM, stop)
        arm()
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if math.isfinite(outer):
            signal.setitimer(signal.ITIMER_REAL, max(outer - monotonic(), 1e-6), interval)


class _TooLarge(Exception):
    pass


def rect_bbox(matrix: Matrix, left: float, bottom: float, right: float, top: float) -> BBox:
    corners = [_apply(matrix, x, y) for x in (left, right) for y in (bottom, top)]
    xs, ys = zip(*corners, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _chars(textpage, transform: Matrix) -> dict[int, list[tuple[str, BBox]]]:
    """Each text object's characters with their boxes, by the object's address."""
    found: dict[int, list[tuple[str, BBox]]] = {}
    sides = [ctypes.c_double() for _ in range(4)]
    for i in range(raw.FPDFText_CountChars(textpage)):
        obj = raw.FPDFText_GetTextObject(textpage, i)
        if not obj or not raw.FPDFText_GetCharBox(textpage, i, *map(ctypes.byref, sides)):
            continue
        left, right, bottom, top = (v.value for v in sides)
        char = chr(raw.FPDFText_GetUnicode(textpage, i))
        key = ctypes.cast(obj, ctypes.c_void_p).value
        found.setdefault(key, []).append((char, rect_bbox(transform, left, bottom, right, top)))
    return found


MAX_FORM_DEPTH = 32


def _collect(
    objects,
    parent: Matrix,
    textpage,
    out: Page,
    chars,
    depth: int = 0,
    remaining: list[int] | None = None,
) -> None:
    if remaining is None:
        remaining = [MAX_OBJECTS]
    for obj in objects:
        if remaining[0] <= 0:
            raise _TooLarge
        remaining[0] -= 1
        kind = raw.FPDFPageObj_GetType(obj)
        matrix = _multiply(_object_matrix(obj), parent)
        if kind == raw.FPDF_PAGEOBJ_PATH:
            if _clipped_out(obj):
                continue
            path = _read_path(obj, matrix, len(out.paths))
            if path and not _repeats_end(path, out.paths[-1] if out.paths else None):
                path.seq = len(out.paths) + len(out.texts)
                out.paths.append(path)
        elif kind == raw.FPDF_PAGEOBJ_TEXT:
            if _clipped_out(obj):
                continue
            text = _read_text(obj, matrix, parent, textpage, len(out.texts))
            key = ctypes.cast(obj, ctypes.c_void_p).value
            for part in _apart(text, chars.get(key, [])) if text else []:
                part.id = len(out.texts)
                part.seq = len(out.paths) + len(out.texts)
                out.texts.append(part)
        elif kind == raw.FPDF_PAGEOBJ_IMAGE:
            out.images += 1
        elif kind == raw.FPDF_PAGEOBJ_FORM:
            count = raw.FPDFFormObj_CountObjects(obj)
            if count > remaining[0]:
                raise _TooLarge
            if count and depth >= MAX_FORM_DEPTH:
                raise _TooLarge(f"forms nested more than {MAX_FORM_DEPTH} levels")
            children = (raw.FPDFFormObj_GetObject(obj, i) for i in range(count))
            _collect(children, matrix, textpage, out, chars, depth + 1, remaining)


def _clipped_out(obj) -> bool:
    """True when an object's bounds lie completely outside any active PDF clip path."""
    clip = raw.FPDFPageObj_GetClipPath(obj)
    npaths = raw.FPDFClipPath_CountPaths(clip) if clip else 0
    if npaths <= 0:
        return False
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    if not raw.FPDFPageObj_GetBounds(obj, *(ctypes.byref(v) for v in (left, bottom, right, top))):
        return False
    ox0, oy0, ox1, oy1 = left.value, bottom.value, right.value, top.value
    x, y = ctypes.c_float(), ctypes.c_float()
    eps = 0.1  # pt; keep ink touching the clip boundary
    for p in range(npaths):
        nsegs = raw.FPDFClipPath_CountPathSegments(clip, p)
        if nsegs < 2:
            continue
        x0 = y0 = math.inf
        x1 = y1 = -math.inf
        for s in range(nsegs):
            seg = raw.FPDFClipPath_GetPathSegment(clip, p, s)
            raw.FPDFPathSegment_GetPoint(seg, ctypes.byref(x), ctypes.byref(y))
            x0, x1 = min(x0, x.value), max(x1, x.value)
            y0, y1 = min(y0, y.value), max(y1, y.value)
            if ox1 >= x0 - eps and ox0 <= x1 + eps and oy1 >= y0 - eps and oy0 <= y1 + eps:
                break  # reaches into the clip's bounds; more points only widen them
        else:
            return True
    return False


def _repeats_end(path: Path, last: Path | None) -> bool:
    """A line of no length at the end of the line just drawn, in its ink, which some
    printers add after every line: it draws nothing new."""
    return (
        last is not None
        and path.fill is None
        and path.stroke == last.stroke
        and path.width == last.width
        and all(p == last.subpaths[-1][-1] for sub in path.subpaths for p in sub)
    )


def _read_path(obj, matrix: Matrix, id: int) -> Path | None:
    fill_mode, stroked = ctypes.c_int(), ctypes.c_int()
    raw.FPDFPath_GetDrawMode(obj, ctypes.byref(fill_mode), ctypes.byref(stroked))
    if not fill_mode.value and not stroked.value:
        return None

    subpaths: list[list[Point]] = []
    current: list[Point] = []
    controls: list[Point] = []
    curved = False
    x, y = ctypes.c_float(), ctypes.c_float()

    for i in range(raw.FPDFPath_CountSegments(obj)):
        segment = raw.FPDFPath_GetPathSegment(obj, i)
        raw.FPDFPathSegment_GetPoint(segment, ctypes.byref(x), ctypes.byref(y))
        point = _apply(matrix, x.value, y.value)
        kind = raw.FPDFPathSegment_GetType(segment)

        if kind == raw.FPDF_SEGMENT_MOVETO:
            if len(current) > 1:
                subpaths.append(current)
            current = [point]
            controls.clear()
        elif kind == raw.FPDF_SEGMENT_LINETO:
            # Some printers repeat a line's end; a dot is a line to its own start.
            if len(current) < 2 or point != current[-1]:
                current.append(point)
        elif kind == raw.FPDF_SEGMENT_BEZIERTO:
            if not current:
                continue
            controls.append(point)
            if len(controls) == 3:
                current.extend(_bezier(current[-1], *controls))
                controls.clear()
                curved = True

        if raw.FPDFPathSegment_GetClose(segment) and current:
            current.append(current[0])

    if len(current) > 1:
        subpaths.append(current)
    if not subpaths:
        return None

    width = ctypes.c_float()
    raw.FPDFPageObj_GetStrokeWidth(obj, ctypes.byref(width))
    return Path(
        id=id,
        subpaths=subpaths,
        width=width.value * _scale(matrix),
        stroke=_color(raw.FPDFPageObj_GetStrokeColor, obj) if stroked.value else None,
        fill=_color(raw.FPDFPageObj_GetFillColor, obj) if fill_mode.value else None,
        curved=curved,
        dashed=bool(stroked.value and raw.FPDFPageObj_GetDashCount(obj) > 0),
    )


def _read_text(obj, matrix: Matrix, parent: Matrix, textpage, id: int) -> Text | None:
    length = raw.FPDFTextObj_GetText(obj, textpage, None, 0)
    buffer = ctypes.create_string_buffer(length)
    raw.FPDFTextObj_GetText(
        obj, textpage, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ushort)), length
    )
    content = buffer.raw.decode("utf-16-le").rstrip("\x00").strip()
    # PDFium reads a dash that ends a line as a hyphen breaking a word, and returns it as
    # the control character 2.
    content = content.replace("\x02", "-")
    if not content:
        return None

    size = ctypes.c_float()
    raw.FPDFTextObj_GetFontSize(obj, ctypes.byref(size))
    a, b, *_ = matrix
    return Text(
        id=id,
        text=content,
        bbox=_bounds(obj, parent),
        size=size.value * _scale(matrix),
        angle=round(math.degrees(math.atan2(-b, a)), 1) % 360,
        color=_color(raw.FPDFPageObj_GetFillColor, obj),
        visible=raw.FPDFTextObj_GetTextRenderMode(obj)
        not in (raw.FPDF_TEXTRENDERMODE_INVISIBLE, raw.FPDF_TEXTRENDERMODE_CLIP),
    )


def _apart(text: Text, chars: list[tuple[str, BBox]]) -> list[Text]:
    """A text object whose words lie far apart is texts that a printer joined into one
    object, such as a part's designator and its value written on one line, in either order."""
    angle = math.radians(text.angle)
    along = (math.cos(angle), -math.sin(angle))  # reading direction, y down

    def span(box: BBox) -> tuple[float, float]:
        ends = [x * along[0] + y * along[1] for x in box[::2] for y in box[1::2]]
        return min(ends), max(ends)

    words: list[list[tuple[str, BBox | None]]] = [[]]
    end = None
    for char, box in chars:
        if char.isspace():
            words[-1].append((char, None))
            continue
        start, stop = span(box)
        # Ahead of the last letter, or back before it: a value, then its designator.
        if end is not None and abs(start - end) > WORD_GAP * text.size:
            words.append([])
        words[-1].append((char, box))
        end = stop
    if len(words) < 2:
        return [text]
    parts = []
    for word in words:
        boxes = [box for _, box in word if box]
        box = (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )
        parts.append(replace(text, text="".join(c for c, _ in word).strip(), bbox=box))
    return parts


def _page_transform(page: pdfium.PdfPage) -> tuple[Matrix, float, float]:
    """Map PDF user space to displayed millimetres, top-left origin."""
    left, bottom, right, top = page.get_cropbox()
    w, h = right - left, top - bottom
    rotation = page.get_rotation()
    rotate: Matrix = {
        0: (1, 0, 0, 1, 0, 0),
        90: (0, -1, 1, 0, 0, w),
        180: (-1, 0, 0, -1, w, h),
        270: (0, 1, -1, 0, h, 0),
    }[rotation]
    shown_w, shown_h = (h, w) if rotation in (90, 270) else (w, h)
    k = MM_PER_PT
    matrix = _multiply(
        _multiply((1, 0, 0, 1, -left, -bottom), rotate), (k, 0, 0, -k, 0, k * shown_h)
    )
    return matrix, shown_w * k, shown_h * k


def _object_matrix(obj) -> Matrix:
    m = raw.FS_MATRIX()
    if not raw.FPDFPageObj_GetMatrix(obj, ctypes.byref(m)):
        return (1, 0, 0, 1, 0, 0)
    return (m.a, m.b, m.c, m.d, m.e, m.f)


def _bounds(obj, matrix: Matrix) -> BBox:
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    raw.FPDFPageObj_GetBounds(obj, *(ctypes.byref(v) for v in (left, bottom, right, top)))
    return rect_bbox(matrix, left.value, bottom.value, right.value, top.value)


def _color(getter, obj) -> Color | None:
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    if not getter(obj, *(ctypes.byref(v) for v in (r, g, b, a))):
        return None
    if a.value == 0:
        return None
    return r.value, g.value, b.value


def _multiply(m: Matrix, n: Matrix) -> Matrix:
    """Return the matrix that applies m, then n."""
    a, b, c, d, e, f = m
    p, q, r, s, t, u = n
    return (
        a * p + b * r,
        a * q + b * s,
        c * p + d * r,
        c * q + d * s,
        e * p + f * r + t,
        e * q + f * s + u,
    )


def _apply(m: Matrix, x: float, y: float) -> Point:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _scale(m: Matrix) -> float:
    a, b, c, d, _, _ = m
    return math.sqrt(abs(a * d - b * c))


def _bezier(p0: Point, p1: Point, p2: Point, p3: Point) -> list[Point]:
    """Flatten a cubic Bezier with adaptive steps so chord error stays small on large arcs."""
    # Upper bound on curve deviation from its straight chord (Wang / control-point lerp).
    d1 = math.hypot(p1[0] - (2 * p0[0] + p3[0]) / 3, p1[1] - (2 * p0[1] + p3[1]) / 3)
    d2 = math.hypot(p2[0] - (p0[0] + 2 * p3[0]) / 3, p2[1] - (p0[1] + 2 * p3[1]) / 3)
    bound = 0.75 * max(d1, d2)
    steps = (
        max(BEZIER_STEPS, min(64, math.ceil(2.0 * math.sqrt(bound / 0.1))))
        if bound
        else BEZIER_STEPS
    )
    points = []
    for i in range(1, steps + 1):
        t = i / steps
        s = 1 - t
        points.append(
            (
                s**3 * p0[0] + 3 * s * s * t * p1[0] + 3 * s * t * t * p2[0] + t**3 * p3[0],
                s**3 * p0[1] + 3 * s * s * t * p1[1] + 3 * s * t * t * p2[1] + t**3 * p3[1],
            )
        )
    return points


PICTURE_DENSITY = 9  # pixels per mm of a page drawn under what was read from it
PICTURE_PIXELS = (1800, 4000)  # the fewest and most pixels across


def page_pngs(file: str | FilePath, numbers: list[int]) -> dict[int, bytes]:
    """Pages, by number from 1, as they are shown, rendered in grey as PNGs fine enough
    to read when zoomed in, to lay under what was read from them."""
    if not numbers:
        return {}
    pdf = pdfium.PdfDocument(file)
    out = {}
    try:
        for number in numbers:
            with closing(pdf[number - 1]) as page:
                across = max(page.get_size())  # points
                if across <= 0:
                    continue
                lo, hi = PICTURE_PIXELS
                width = min(hi, max(lo, across * MM_PER_PT * PICTURE_DENSITY))
                pixels = page.render(scale=width / across, grayscale=True).to_numpy()
                out[number] = _png(pixels[:, :, 0] if pixels.ndim == 3 else pixels)
    finally:
        pdf.close()
    return out


def part_png(file: str | FilePath, number: int, size: tuple, box: tuple) -> bytes:
    """The part of a page, by number from 1, inside a box of pixels, where the page as it
    is shown would measure `size` pixels: a grey PNG, as `page_pngs` gives of all of it."""
    (width, height), (x0, y0, x1, y1) = size, box
    pdf = pdfium.PdfDocument(file)
    try:
        with closing(pdf[number - 1]) as page:
            across, down = page.get_size()
            # As left, bottom, right and top; nudged inwards, since pdfium cuts whole pixels
            cut = [x0 / width * across, (height - y1) / height * down]
            cut += [(width - x1) / width * across, y0 / height * down]
            cut = tuple(max(0.0, c - 1e-4) for c in cut)
            pixels = page.render(scale=width / across, crop=cut, grayscale=True).to_numpy()
            return _png(pixels[:, :, 0] if pixels.ndim == 3 else pixels)
    finally:
        pdf.close()


def _png(grey) -> bytes:
    """A greyscale PNG of an 8-bit image."""
    height, width = grey.shape
    rows = b"".join(b"\x00" + grey[y].tobytes() for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 6))
        + chunk(b"IEND", b"")
    )
