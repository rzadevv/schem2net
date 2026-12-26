"""Find the scale a page was printed at, from the grid its wires were drawn on.

Schematic editors snap wire ends to a grid, so on a page printed 1:1 their
coordinates are multiples of it, give or take an offset. A sheet printed to fit the
paper keeps that pattern at another spacing; the spacing whose phase best agrees
across all wire ends gives the scale, and the page is scaled back before it is read.

A grid also fits at every spacing that divides it, so a page is taken as 1:1 when
its ends fit any of the generator's usual grids as printed. Otherwise the scale
nearest 1:1 at which the standard grid fits is taken.
"""

import math
from dataclasses import replace
from itertools import pairwise

import numpy as np

from schem2net.geometry import bbox_of, longest_side
from schem2net.primitives import Page
from schem2net.profile import Profile

SCALES = np.arange(0.15, 2.5, 0.001)  # scales tried: print-to-fit shrinks or enlarges sheets
MIN_ENDS = 8  # distinct wire-end coordinates per axis, on average, for an estimate
SHORT = 1.0  # mm; shorter lines may be strokes of letters taken for wires
MIN_AGREEMENT = 0.5  # how well the phases must agree at the chosen spacing
COARSER_AGREEMENT = 0.35  # the same, for a coarser grid nearer 1:1
PEAK = 0.005  # a peak is searched for this far either side of a scale
SAME = 0.005  # scales this close to 1 are taken as 1
PIN_PITCH = 2.54  # mm between neighbouring pins in a row, in nearly every library
MIN_ROWS = 20  # pin spacings needed to judge a page's pitch
PITCH_SLACK = 0.1  # share by which the pitch may miss a multiple of the standard one
STANDARD_SHARE = 0.2  # of steps at the standard pitch, enough to show it is the page's
READABLE = 1.0  # mm; few schematics are lettered smaller


def scale(page: Page, profile: Profile, exported: bool = True) -> float:
    """The page's scale against the source drawing, 1.0 when unsure. A page from the
    generator's own exporter is at its fixed scale, where it has one; a printed one
    is found from its grid."""
    if profile.page_scale and exported:
        return profile.page_scale
    if not profile.wire_grids:
        return 1.0
    ends = [
        point
        for path in page.paths
        if profile.is_("wire", path.stroke)
        for sub in path.subpaths
        if len(sub) >= 2 and not path.fill and longest_side(bbox_of(sub)) >= SHORT
        for point in sub
    ]
    xs = np.unique(np.round([x for x, _ in ends], 2))
    ys = np.unique(np.round([y for _, y in ends], 2))
    count = (len(xs) + len(ys)) / 2
    if count < MIN_ENDS or min(len(xs), len(ys)) < MIN_ENDS / 2:
        return 1.0
    # Few points agree with some spacing by chance; many cannot.
    enough = max(MIN_AGREEMENT, profile.grid_agreement, 2.5 / np.sqrt(count))
    one = int(np.argmin(np.abs(SCALES - 1.0)))
    for grid in profile.wire_grids:
        near_one = _around(one, _agreement(xs, grid), _agreement(ys, grid))
        if near_one >= enough:
            return 1.0
    grid = profile.wire_grids[0]
    agreement = (_agreement(xs, grid) + _agreement(ys, grid)) / 2
    best = int(np.argmax(agreement))
    if agreement[best] < enough:
        return 1.0
    found = float(SCALES[best])
    # The grid fits at a half, a third or any whole share of the true scale as well as
    # at it; a coarser fit, nearer 1:1, is the true one.
    for times in range(int(SCALES[-1] / found), 1, -1):
        near = np.flatnonzero(np.abs(SCALES - times * found) <= PEAK * times * found)
        if not len(near) or abs(np.log(times * found)) >= abs(np.log(found)):
            continue
        peak = near[np.argmax(agreement[near])]
        if agreement[peak] >= max(COARSER_AGREEMENT, 2 / np.sqrt(count)):
            found = float(SCALES[peak])
            break
    return 1.0 if abs(found - 1) < SAME else found


def _around(k: int, ax: np.ndarray, ay: np.ndarray) -> float:
    """The best agreement of both axes within a hair of scale k."""
    lo, hi = max(k - 2, 0), k + 3
    return float(((ax[lo:hi] + ay[lo:hi]) / 2).max())


def rescale(page: Page, factor: float) -> Page:
    """The page with every coordinate and size multiplied by factor."""

    def box(b):
        return tuple(v * factor for v in b)

    paths = [
        replace(
            p,
            subpaths=[[(x * factor, y * factor) for x, y in sub] for sub in p.subpaths],
            width=p.width * factor,
        )
        for p in page.paths
    ]
    texts = [
        replace(t, bbox=box(t.bbox), size=t.size * factor, shrink=t.shrink * factor)
        for t in page.texts
    ]
    return replace(
        page,
        width=page.width * factor,
        height=page.height * factor,
        paths=paths,
        texts=texts,
        marks=[(name, box(b)) for name, b in page.marks],
    )


def _agreement(values: np.ndarray, grid: float) -> np.ndarray:
    """For each scale, how closely the values fall on one grid of that spacing (0 to 1)."""
    if not len(values):
        return np.zeros(len(SCALES))
    phases = 2 * np.pi * values[None, :] / (grid * SCALES[:, None])
    return np.abs(np.exp(1j * phases).mean(axis=1))


def pitch_factor(symbols, lettering: float = math.inf) -> float:
    """How many times the standard pin pitch the page's pins are apart: 2.0 where rows
    of pins step 5.08 mm, 0.5 where 1.27 mm, and 1.0 otherwise or when unsure. A wire
    grid fits a page at any whole share of its true scale; the pins tell which.
    Some libraries space pins two steps apart, so where a fair share of rows step
    2.54 mm, that is the pitch. More steps than two may be those of wide parts on a page of
    true size: there its `lettering`, in mm, would get too small to read."""
    steps = []
    for symbol in symbols:
        if len(symbol.pins) < 4:
            continue
        rows: dict[tuple[bool, float], list[float]] = {}
        for pin in symbol.pins:
            (_, y0), (x1, y1) = pin.line
            across = abs(y1 - y0) < 0.01  # a horizontal pin: its row runs down the page
            key = (across, round(x1 if across else y1, 1))
            rows.setdefault(key, []).append(y1 if across else x1)
        for at in rows.values():
            at.sort()
            steps += [b - a for a, b in pairwise(at) if b - a > 0.1]
    if len(steps) < MIN_ROWS:
        return 1.0
    # Pins may skip a step, so rows of the standard pitch, if a fair share, set it.
    standard = np.mean([abs(s / PIN_PITCH - 1) < PITCH_SLACK for s in steps])
    step = float(np.median(steps))
    factor = float(round(step / PIN_PITCH)) if step > 0.75 * PIN_PITCH else 0.5
    if factor > 1 and standard >= STANDARD_SHARE:
        return 1.0
    if factor > 2 and lettering / factor < READABLE:
        return 1.0
    # The slack stays that of one step, or any large step would pass.
    return factor if abs(step / PIN_PITCH - factor) < PITCH_SLACK * min(1, factor) else 1.0
