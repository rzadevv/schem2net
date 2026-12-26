"""Stage 1: identify the generator and the kind of each page."""

import itertools
import re
from collections import Counter
from dataclasses import replace
from typing import Literal

import numpy as np
from scipy.optimize import linear_sum_assignment

from schem2net.primitives import Document, Page

# Matched against the PDF Creator and Producer fields, lower-cased.
SIGNATURES = {
    "kicad": ("kicad", "eeschema"),
    "altium": ("altium", "llpdflib"),  # llPDFLib is the PDF engine inside Altium
    "orcad": ("orcad", "capture cis", "cadence"),
    "eagle": ("eagle",),
    "easyeda": ("jspdf",),  # EasyEDA exports its schematics through jsPDF
}

SNAP = 3  # colour steps a printer may shift an ink by
QUARTZ_SHIFT = 60  # and macOS, converting Eagle's green (0, 128, 0) to (58, 122, 28)
GREY = 50  # steps between the channels of an ink that is close to a grey
LINE_ROLES = ("wire", "bus", "symbol", "pin", "hier_label", "sheet_pin", "note")
TEXT_ROLES = (
    "field", "pin_number", "designator", "local_label", "global_label", "hier_label", "bus", "note",
)  # fmt: skip
GUESS_SHARE = 0.6  # share of the ink a profile's colours must cover to be taken
GUESS_WIRES = 10  # paths in the wire colour needed besides
MIN_WIRES = 10  # wire-coloured lines that make a sparse page a schematic
MIN_TEXTS = 50  # with this many texts

PageKind = Literal["vector", "raster", "empty", "board", "table"]

# Schematic pages carry roughly one text per one to three paths. Board prints
# draw their lettering as strokes, so they have almost no text; parts lists and
# other tables are almost all text.
BOARD_TEXT_RATIO = 0.1
BOARD_PATH = re.compile(r"[\\/][^\\/\n]+\.brd(?![a-z])")  # as C:\boards\radio.brd
SHEET_LINE = re.compile(r"\.sch \(Sheet: \d+/\d+\)$")  # as /home/me/radio.sch (Sheet: 1/2)
TABLE_TEXT_RATIO = 5.0
LETTER_GAP = 3.0  # mm between letters set one by one, with a space between them
LETTER_LAP = 0.8  # mm two of them may overlap by, or one, as _, lie clear of the next one's foot


def signed_by(doc: Document) -> str | None:
    """The generator the PDF says it was made with."""
    producer = " ".join(doc.metadata.get(k, "") for k in ("Creator", "Producer")).lower()
    for name, needles in SIGNATURES.items():
        if any(needle in producer for needle in needles):
            return name
    return None


def detect_generator(doc: Document) -> str:
    signed = signed_by(doc)
    if signed:
        return signed
    # Eagle schematics printed through a PDF printer keep only the file name.
    if doc.metadata.get("Title", "").lower().endswith(".sch"):
        return "eagle"
    return "unknown"


def has_sheet_line(doc: Document) -> bool:
    """Whether a page shows the line Eagle prints below a sheet, with its file and number."""
    return any(SHEET_LINE.search(t.text) for page in doc.pages for t in page.texts)


def named_by_file(doc: Document, profiles: dict) -> str | None:
    """The generator whose sheet files a title block names: PCIE_ADP.SchDoc is Altium's."""
    words = [t.text.strip().lower() for page in doc.pages for t in page.texts]
    found = {
        name
        for name, rules in profiles.items()
        if rules.sheet_file_suffixes and any(w.endswith(rules.sheet_file_suffixes) for w in words)
    }
    return found.pop() if len(found) == 1 else None


def guess_by_colour(doc: Document, profiles: dict, converted: bool = False) -> str | None:
    """The generator whose colours the drawing is in, for a PDF that does not say who
    made it, such as one printed from a browser: the profile whose wire colour is
    there and whose colours, give or take a printer's rounding, cover most of the ink.
    Colours of parts `converted` from other tools count only if asked for. Equal matches use
    profile name order so a reading does not depend on hash seeds."""
    inks = Counter(
        p.stroke or p.fill for page in doc.pages for p in page.paths if p.stroke or p.fill
    )
    total = sum(inks.values())
    best, found = GUESS_SHARE, None
    for name, rules in sorted(profiles.items()):
        borrowed = frozenset() if converted else rules.converted
        known = set().union(*rules.colors.values()) - borrowed
        wires = sum(n for ink, n in inks.items() if _near(ink, rules.colors["wire"] - borrowed))
        share = sum(n for ink, n in inks.items() if _near(ink, known)) / max(total, 1)
        if wires >= GUESS_WIRES and share > best:
            best, found = share, name
    return found


def from_quartz(doc: Document) -> bool:
    """Whether macOS wrote the file, which converts every ink to another colour space."""
    return "Quartz" in doc.metadata.get("Producer", "")


def unshifted(doc: Document, profiles: dict) -> str | None:
    """The generator whose colours lie closest to those of a drawing printed on macOS,
    which converts every ink to another colour space, if they cover most of its ink; its
    pages' inks are set back."""
    if not from_quartz(doc):
        return None
    inks = Counter(
        p.stroke or p.fill for page in doc.pages for p in page.paths if p.stroke or p.fill
    )
    # Texts tell too: greys come through as they are, and Eagle's names are grey.
    inks.update(t.color for page in doc.pages for t in page.texts if t.visible and t.color)
    best, found = 0.0, None
    for name, rules in sorted(profiles.items()):
        known = set().union(*rules.colors.values()) - rules.converted
        wires = sum(
            n
            for ink, n in inks.items()
            if not _is_grey(ink)
            and _near(ink, rules.colors["wire"] - rules.converted, QUARTZ_SHIFT)
        )
        away = {ink: min(_distance(ink, c) for c in known) for ink in inks}
        fit = sum(n * max(0.0, 1 - away[ink] / QUARTZ_SHIFT) for ink, n in inks.items())
        share = sum(n for ink, n in inks.items() if away[ink] <= QUARTZ_SHIFT)
        if wires >= GUESS_WIRES and share > GUESS_SHARE * sum(inks.values()) and fit > best:
            best, found = fit, name
    if found:
        doc.pages = [snap_colours(page, profiles[found], QUARTZ_SHIFT) for page in doc.pages]
    return found


def unshift_apart(doc: Document, rules) -> None:
    """Set the inks macOS shifted back to the profile's own, each to another: shifted, the
    red of KiCad's symbols lies nearer to that of its pin numbers than to itself."""

    def pairs(inks, roles):
        alike = {}  # each ink's stand-in: the same colour may come out a step apart
        for ink in sorted({ink for ink in inks if ink and not _is_grey(ink)}):
            alike[ink] = next((a for a in alike.values() if _distance(a, ink) <= SNAP), ink)
        inks = sorted(set(alike.values()))
        known = sorted({c for r in roles for c in rules.colors.get(r, ()) if not _is_grey(c)})
        if not inks or not known:
            return {}
        away = np.array([[_distance(ink, c) for c in known] for ink in inks])
        cost = np.where(away <= QUARTZ_SHIFT, away, QUARTZ_SHIFT * len(inks) * 2)
        found = zip(*linear_sum_assignment(cost), strict=True)
        back = {inks[i]: known[k] for i, k in found if away[i, k] <= QUARTZ_SHIFT}
        return {ink: back[a] for ink, a in alike.items() if a in back}

    paths = [p for page in doc.pages for p in page.paths]
    lines = pairs((ink for p in paths for ink in (p.stroke, p.fill)), LINE_ROLES)
    words = pairs((t.color for page in doc.pages for t in page.texts), TEXT_ROLES)
    for page in doc.pages:
        page.paths = [
            replace(p, stroke=lines.get(p.stroke, p.stroke), fill=lines.get(p.fill, p.fill))
            for p in page.paths
        ]
        page.texts = [replace(t, color=words.get(t.color, t.color)) for t in page.texts]


def snap_colours(page: Page, rules, reach: int = SNAP) -> Page:
    """The page with each ink a printer shifted a little set back to the profile's own:
    lines to the colours of drawn roles, text to those of text roles."""

    def palette(roles):
        return set().union(*(rules.colors.get(r, frozenset()) for r in roles))

    lines, words = palette(LINE_ROLES), palette(TEXT_ROLES)

    def snapped(colour, known):
        if colour is None or colour in known or (reach > SNAP and _is_grey(colour)):
            return colour
        near = [k for k in known if _distance(colour, k) <= reach]
        return min(near, key=lambda k: _distance(colour, k)) if near else colour

    paths = [
        replace(p, stroke=snapped(p.stroke, lines), fill=snapped(p.fill, lines)) for p in page.paths
    ]
    texts = [replace(t, color=snapped(t.color, words)) for t in page.texts]
    return replace(page, paths=paths, texts=texts)


def _is_grey(ink) -> bool:
    """Close to a grey: a conversion of colours leaves those as they are."""
    return max(ink) - min(ink) <= GREY


def _near(colour, colours, reach: int = SNAP) -> bool:
    return any(_distance(colour, c) <= reach for c in colours)


def _distance(a, b) -> int:
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def joined_lines(page: Page, rules) -> Page:
    """The page with outlines that were printed one line at a time joined back up: a
    line drawn right after another, in its ink, from where that one ended carries the
    same outline on. Wires are left as they are."""
    paths, last_seq = [], None
    for path in sorted(page.paths, key=lambda p: p.seq):
        last = paths[-1] if paths else None
        if (
            last is not None
            and path.seq == last_seq + 1
            and _single_line(path)
            and len(last.subpaths) == 1
            and not last.fill
            and (path.stroke, path.width) == (last.stroke, last.width)
            and not rules.is_("wire", path.stroke)
            and path.subpaths[0][0] == last.subpaths[0][-1]
            and last.subpaths[0][0] != last.subpaths[0][-1]  # not closed yet
        ):
            paths[-1] = replace(last, subpaths=[last.subpaths[0] + [path.subpaths[0][1]]])
        else:
            paths.append(path)
        last_seq = path.seq
    return replace(page, paths=paths)


def _single_line(path) -> bool:
    return not path.fill and len(path.subpaths) == 1 and len(path.subpaths[0]) == 2


def has_wires(page: Page, rules) -> bool:
    """True if the page has wires in the generator's colour and text besides: a schematic,
    however dense its drawing. Board prints have neither."""
    wires = sum(
        1
        for p in page.paths
        if rules.is_("wire", p.stroke) and not p.fill and p.subpaths and len(p.subpaths[0]) >= 2
    )
    return wires >= MIN_WIRES and sum(t.visible for t in page.texts) >= MIN_TEXTS


def is_board_print(page: Page) -> bool:
    """Whether the page shows the path of an Eagle board, which Eagle prints below it. It
    may be set letter by letter; a note that names a board's file is no path, nor with a
    slash in a text elsewhere on the page."""
    words = "".join(t.text for t in page.texts[:1])
    for a, b in itertools.pairwise(page.texts):
        across, up = (
            max(a.bbox[k], b.bbox[k]) - min(a.bbox[k + 2], b.bbox[k + 2]) for k in (0, 1)
        )  # the gaps between them
        if round(b.angle) % 180 == 90:
            across, up = up, across
        follows = -LETTER_LAP <= across <= LETTER_GAP and up <= LETTER_LAP
        words += b.text if follows else "\n" + b.text
    return bool(BOARD_PATH.search(words))


def page_kind(page: Page, text_as_strokes: bool = False) -> PageKind:
    """With text drawn as strokes, text counts say nothing, so only empty and scanned
    pages are told apart."""
    texts = sum(t.visible for t in page.texts)
    if len(page.paths) >= 20 and text_as_strokes:
        return "vector"
    if len(page.paths) >= 20:
        ratio = texts / len(page.paths)
        if ratio < BOARD_TEXT_RATIO:
            return "board"
        if ratio > TABLE_TEXT_RATIO:
            return "table"
        return "vector"
    if page.images:
        return "raster"
    return "vector" if page.paths or page.texts else "empty"
