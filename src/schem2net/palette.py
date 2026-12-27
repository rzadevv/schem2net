"""Unsupervised per-page colour-channel to role mapping for custom/dark themes.

When a schematic PDF uses a non-default colour theme (dark mode, hue-rotated, or
custom printer palette) so none of its lines match the profile's wire colour,
collapsing everything to black throws away the colour separation the designer
already drew. This module clusters the page's actual RGB ink channels and assigns
them to the profile's canonical colours using purely colour- and draw-order-invariant
geometric, topological, and text-pattern features.
"""

import itertools
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import replace

from schem2net import geometry, ingest
from schem2net.primitives import Color, Page, Path, Text
from schem2net.profile import Profile
from schem2net.refdes import UNPOP_VALUE, is_common_ref, is_part_value, split_ref

WHITE: Color = (255, 255, 255)
INK_RADIUS = 12  # Chebyshev distance merging nearly identical RGB inks into one channel
MIN_WIRE_ORTHO = 0.70
MAX_WIRE_CLOSED = 0.25
MIN_PIN_ORTHO = 0.5  # crosses on unconnected pins may share their colour
MIN_WIRE_LEN = 1.0  # mm; rejects tiny stroke-font glyph clusters as wires
ONE_INK = 0.8  # share of the texts in one ink that shows the ink tells no kinds apart
UNPOPULATED = {"DNP", "DNF", "DNI", "NM", "NC"}  # written for a part's value
STANDS = (-0.3, 1.0)  # mm from a text's foot to the wire or pin it stands on
LABEL_WIRE_GAP = 2.0  # mm from a text box to the nearest wire segment
MIN_NUMBERED = 0.15  # least share of the pins' lines drawn right after a number
MIN_ORDERED = 3  # designators after an outline, and pins after their number, to go by
LUMA = (0.30, 0.59, 0.11)  # weights of red, green and blue in the grey a colour prints as


def ungreyed(page: Page, profile: Profile) -> Page | None:
    """A page printed in greyscale, in its generator's colours again: each prints as a grey
    of its own, Altium's navy as 14 and its maroon as 38. None unless the greys of the wires
    and of another role are there."""

    def restored(inks: set[Color | None], roles: tuple[str, ...]) -> dict[Color, Color]:
        """The colour of these roles that prints as each grey, which may be that grey itself."""
        greys = {
            c: sum(w * v for w, v in zip(LUMA, c, strict=True))
            for role in roles
            for c in profile.colors.get(role, ())
        }
        back = {}
        for ink in inks:
            if ink and len(set(ink)) == 1:
                off, colour = min((abs(grey - ink[0]), c) for c, grey in greys.items())
                if off <= 1:  # rounding
                    back[ink] = colour
        return back

    # Apart, as KiCad's labels print like its buses.
    drawn = {ink for p in page.paths for ink in (p.stroke, p.fill)}
    lines = restored(drawn, (*ingest.LINE_ROLES, "label_anchor"))
    words = restored({t.color for t in page.texts}, ingest.TEXT_ROLES)
    found = {c for c in lines.values() if len(set(c)) > 1}
    if len(found) < 2 or not any(profile.is_("wire", c) for c in found):
        return None
    return replace(
        page,
        paths=[
            replace(p, stroke=lines.get(p.stroke, p.stroke), fill=lines.get(p.fill, p.fill))
            for p in page.paths
        ],
        texts=[replace(t, color=words.get(t.color, t.color)) for t in page.texts],
    )


def _chebyshev(a: Color, b: Color) -> int:
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def _cluster_inks(counts: Counter[Color]) -> dict[Color, Color]:
    """Map each RGB ink to its representative cluster centre (greedy by frequency)."""
    centres: list[Color] = []
    mapping: dict[Color, Color] = {}
    for color, _ in counts.most_common():
        if color == WHITE:
            continue
        match = next((c for c in centres if _chebyshev(color, c) <= INK_RADIUS), None)
        if match is None:
            centres.append(color)
            match = color
        mapping[color] = match
    return mapping


def _path_stats(paths: list[Path]) -> dict[str, float]:
    n = len(paths)
    if not n:
        return {"count": 0.0, "ortho": 0.0, "closed": 1.0, "median_len": 0.0, "junction": 0.0}
    ortho = 0
    closed = 0
    lengths: list[float] = []
    endpoints: Counter[tuple[float, float]] = Counter()
    for p in paths:
        is_closed = bool(p.fill) or p.curved
        segs = []
        all_axis = True
        for sub in p.subpaths:
            if len(sub) >= 3 and geometry.distance(sub[0], sub[-1]) <= 0.05:
                is_closed = True
            for seg in geometry.segments(sub):
                segs.append(seg)
                if not p.curved:  # the chords of a circle are no lines
                    lengths.append(geometry.distance(*seg))
                if not geometry.is_axis_aligned(seg):
                    all_axis = False
                endpoints[(round(seg[0][0], 1), round(seg[0][1], 1))] += 1
                endpoints[(round(seg[1][0], 1), round(seg[1][1], 1))] += 1
        if is_closed:
            closed += 1
        elif segs and all_axis:
            ortho += 1
    deg_multi = sum(1 for c in endpoints.values() if c >= 2)
    return {
        "count": float(n),
        "ortho": ortho / n,
        "closed": closed / n,
        "median_len": statistics.median(lengths) if lengths else 0.0,
        "junction": deg_multi / max(len(endpoints), 1),
    }


def _by_place(
    texts: list[Text], wires: list[geometry.Segment], pins: list[geometry.Segment], rules: Profile
) -> dict[int, Color]:
    """Roles of texts all in one ink: on a wire stands its label, on a pin its number."""
    lines = [("local_label", w) for w in wires] + [("pin_number", p) for p in pins]
    index = geometry.GridIndex(cell=4.0, boxes=(geometry.bbox_of(s) for _, s in lines))
    out = {}
    for t in texts:
        x0, y0, x1, y1 = t.bbox
        upright = t.angle % 180 == 90
        middle, foot = ((y0 + y1) / 2, x1) if upright else ((x0 + x1) / 2, y1)
        best = (STANDS[1], "field")
        word = t.text.strip()  # a value or a designator over a passing wire names no net
        no_name = is_part_value(word) or is_common_ref(word) or word in UNPOPULATED
        no_name = no_name or UNPOP_VALUE.match(word)
        for k in index.within(geometry.grown(t.bbox, STANDS[1])):
            role, (a, b) = lines[k]
            along, across = (1, 0) if upright else (0, 1)
            level = abs(a[across] - b[across]) < 0.05
            low, high = sorted((a[along], b[along]))
            gap = a[across] - foot
            if role == "local_label" and no_name:
                continue
            if level and low <= middle <= high and STANDS[0] <= gap:
                best = min(best, (gap, role))
        out[id(t)] = min(rules.colors[best[1]])
    return out


def _recolour_texts(
    texts: list[Text], wire_segs: list[geometry.Segment], rules: Profile
) -> dict[int, Color]:
    if not texts:
        return {}
    counts = Counter(t.color for t in texts if t.visible)
    ink_map = _cluster_inks(counts)
    by_ch: dict[Color, list[Text]] = {}
    for t in texts:
        if t.visible and t.color in ink_map:
            by_ch.setdefault(ink_map[t.color], []).append(t)
    if not by_ch:
        return {}

    wire_index = geometry.GridIndex(cell=4.0, boxes=(geometry.bbox_of(w) for w in wire_segs))
    field_col = min(rules.colors["field"]) if rules.colors.get("field") else None
    des_col = min(rules.colors["designator"]) if rules.colors.get("designator") else field_col
    pin_num_col = min(rules.colors["pin_number"]) if rules.colors.get("pin_number") else field_col
    label_col = min(rules.colors["local_label"]) if rules.colors.get("local_label") else field_col

    stats: dict[Color, dict[str, float]] = {}
    for ch, group in by_ch.items():
        n = len(group)
        ref_hits = sum(1 for t in group if is_common_ref(t.text.strip()))
        short_num = sum(
            1
            for t in group
            if 0 < len(t.text.strip()) <= 3
            and t.text.strip().isalnum()
            and any(c.isdigit() for c in t.text)
        )
        near_wire = 0
        if wire_segs:
            for t in group:
                box = geometry.grown(t.bbox, LABEL_WIRE_GAP)
                if any(
                    geometry.bbox_gap(t.bbox, geometry.bbox_of(wire_segs[i])) <= LABEL_WIRE_GAP
                    for i in wire_index.within(box)
                ):
                    near_wire += 1
        stats[ch] = {
            "ref_rate": ref_hits / n,
            "short_num_rate": short_num / n,
            "near_wire_rate": near_wire / n,
        }

    ch_color: dict[Color, Color | None] = {}
    best_ref = max(by_ch, key=lambda c: stats[c]["ref_rate"])
    if stats[best_ref]["ref_rate"] >= 0.15:
        ch_color[best_ref] = des_col
    for ch, st in stats.items():
        if ch in ch_color:
            continue
        if (
            pin_num_col is not None
            and pin_num_col != field_col
            and st["short_num_rate"] >= 0.55
            and st["ref_rate"] < 0.2
        ):
            ch_color[ch] = pin_num_col
        elif (
            label_col is not None
            and label_col != field_col
            and st["near_wire_rate"] >= 0.50
            and st["ref_rate"] < 0.2
        ):
            ch_color[ch] = label_col
        else:
            ch_color[ch] = field_col

    out: dict[int, Color] = {}
    for t in texts:
        if not t.visible or t.color not in ink_map:
            continue
        mapped = ch_color.get(ink_map[t.color])
        if mapped is not None:
            out[id(t)] = mapped
    return out


def recolour_by_channels(page: Page, rules: Profile) -> Page | None:
    """Map a multi-colour custom/dark-theme page back to the profile's canonical colours.

    Returns ``None`` if the page has fewer than two non-white path ink clusters
    (monochrome pages should use the learned ``roles.recolour`` model instead).
    """
    path_counts = Counter(p.stroke or p.fill for p in page.paths if p.stroke or p.fill)
    ink_map = _cluster_inks(path_counts)
    by_ch: dict[Color, list[Path]] = {}
    for p in page.paths:
        ink = p.stroke or p.fill
        if ink and ink in ink_map:
            by_ch.setdefault(ink_map[ink], []).append(p)
    if len(by_ch) < 2:
        return None

    stats = {ch: _path_stats(group) for ch, group in by_ch.items()}
    wire_candidates = [
        ch
        for ch, st in stats.items()
        if st["ortho"] >= MIN_WIRE_ORTHO
        and st["closed"] <= MAX_WIRE_CLOSED
        and st["median_len"] >= MIN_WIRE_LEN
        and st["count"] >= 2
    ]
    if not wire_candidates:
        return None

    # Prefer high orthogonal share, many junctions, and substantial segment count.
    wire_ch = max(
        wire_candidates,
        key=lambda ch: (stats[ch]["ortho"] * (0.5 + stats[ch]["junction"]), stats[ch]["count"]),
    )
    wire_col = min(rules.colors["wire"])
    sym_col = min(rules.colors["symbol"]) if rules.colors.get("symbol") else None
    pin_col = min(rules.colors["pin"]) if rules.colors.get("pin") else sym_col

    wire_segs = [
        seg
        for p in by_ch[wire_ch]
        if not p.fill
        for sub in p.subpaths
        for seg in geometry.segments(sub)
    ]
    wire_index = geometry.GridIndex(cell=4.0, boxes=(geometry.bbox_of(w) for w in wire_segs))

    ch_color: dict[Color, Color | None] = {wire_ch: wire_col}
    for ch, st in stats.items():
        if ch == wire_ch:
            continue
        if (
            pin_col is not None
            and pin_col != sym_col
            and st["ortho"] >= MIN_PIN_ORTHO
            and st["closed"] <= 0.1
            and st["median_len"] <= 6.0
        ):
            touches = 0
            checked = 0
            for p in by_ch[ch][:60]:
                if p.subpaths and len(p.subpaths[0]) == 2:
                    checked += 1
                    if any(
                        any(
                            geometry.distance_to_segment(end, wire_segs[k]) <= 0.25
                            for k in wire_index.near(end, 0.25)
                        )
                        for end in (p.subpaths[0][0], p.subpaths[0][-1])
                    ):
                        touches += 1
            if checked and touches / checked >= 0.4:
                ch_color[ch] = pin_col
                continue
        ch_color[ch] = sym_col

    new_paths = []
    for p in page.paths:
        ink = p.stroke or p.fill
        mapped = ch_color.get(ink_map[ink]) if ink and ink in ink_map else None
        if mapped is None:
            new_paths.append(p)
        else:
            new_paths.append(
                replace(p, stroke=mapped if p.stroke else None, fill=mapped if p.fill else None)
            )
    text_colours = _recolour_texts(page.texts, wire_segs, rules)
    pin_channels = {ch for ch, colour in ch_color.items() if colour == pin_col != sym_col}
    shown = Counter(t.color for t in page.texts if t.visible)
    ink, count = shown.most_common(1)[0] if shown else (None, 0)
    if pin_channels and count >= ONE_INK * shown.total():
        pin_segs = [
            seg
            for ch in pin_channels
            for p in by_ch[ch]
            if len(p.subpaths) == 1 and len(p.subpaths[0]) == 2
            for seg in geometry.segments(p.subpaths[0])
        ]
        mixed = [t for t in page.texts if t.visible and t.color == ink]
        text_colours |= _by_place(mixed, wire_segs, pin_segs, rules)
        if rules.power_names_in_labels:  # and ports in the pins' ink
            label = min(rules.colors["local_label"])
            text_colours |= {
                id(t): label for t in page.texts if t.color != ink and t.color in pin_channels
            }
    new_texts = [replace(t, color=text_colours.get(id(t), t.color)) for t in page.texts]
    return replace(page, paths=new_paths, texts=new_texts)


def recolour_by_order(pages: list[Page], rules: Profile) -> list[Page] | None:
    """OrCAD pages in colours of the designer's own, in Capture's defaults again. Capture
    draws the parts one after another, each whole: its outline, its designator, value and
    other texts, then for each pin its name, its number and its line. So the ink before a
    designator is an outline's, and the one after a number is the pins'. Wires, each with
    its junctions and its name after it, come together before or after the parts, and may
    have colours one by one, or that of the signs for power and ground. None unless
    enough of the pages says so."""
    drawn = [sorted([*p.paths, *p.texts], key=lambda item: item.seq) for p in pages]
    runs = [run for items in drawn for run in _text_runs(items)]
    told = [run for run in runs if len(run[1]) > 1]  # a name like D7 on its own is a wire's
    behind = Counter(_ink(a) for _, texts, a in told if _is_line(a) and _is_number(texts[-1]))
    pin, pins = behind.most_common(1)[0] if behind else (None, 0)
    before = Counter(_ink(b) for b, texts, _ in told if is_common_ref(texts[0].text.strip()))
    outlines = {c for c, n in before.items() if n >= MIN_ORDERED and c != pin}
    lines = [p for page in pages for p in page.paths if _is_line(p) and _ink(p) == pin]
    refs = sum(is_common_ref(t.text.strip()) for page in pages for t in page.texts)
    led = sum(before[c] for c in outlines)
    if led <= refs / 2 or pins < max(MIN_ORDERED, MIN_NUMBERED * len(lines)):
        return None
    pin_length = statistics.median(geometry.distance(*p.subpaths[0]) for p in lines)

    maroon, red = min(rules.colors["wire"]), min(rules.colors["local_label"])
    blue, navy = min(rules.colors["symbol"]), min(rules.colors["designator"])
    number, name = sorted(rules.colors["pin_number"])
    inks: dict[int, Color] = {}  # by path
    for page, items in zip(pages, drawn, strict=True):
        of_parts = {id(p) for p in page.paths if _ink(p) in outlines or _ink(p) == pin}
        wires = _wires(items, of_parts, pin_length)
        met = _ends(p for p in page.paths if id(p) in wires or _ink(p) == pin)
        signs = {_ink(p) for p in page.paths if _is_line(p) and _ends([p]) & met}
        for path in page.paths:
            if id(path) in of_parts:
                inks[id(path)] = red if _ink(path) == pin else blue
            elif id(path) in wires:
                inks[id(path)] = maroon
            elif _ink(path) in signs and _ink(path) != WHITE:
                inks[id(path)] = red

    if maroon not in inks.values():
        return None

    words = {}
    for path, texts, after in runs:
        colours = [number] * len(texts)
        role = inks.get(id(path))
        if role == maroon or role == red and _ink(path) != pin:
            colours[0] = red
        elif role:
            named = role == blue and split_ref(texts[0].text.strip())
            if _is_line(after) and _ink(after) == pin and len(texts) > (2 if named else 1):
                colours[-2] = name
            if named:
                colours[:2] = [navy] * min(2, len(texts))
        words |= {id(t): c for t, c in zip(texts, colours, strict=True)}
    return [
        replace(
            page,
            paths=[
                replace(
                    p,
                    stroke=inks.get(id(p), p.stroke) if p.stroke else None,
                    fill=inks.get(id(p), p.fill) if p.fill else None,
                )
                for p in page.paths
            ],
            texts=[replace(t, color=words.get(id(t), t.color)) for t in page.texts],
        )
        for page in pages
    ]


def _wires(drawn: list[Path | Text], of_parts: set[int], pin_length: float) -> set[int]:
    """The wires of a page and their junctions, by id: lines of one ink that are mostly
    longer than a pin, on the whole page or among those drawn with no part in between,
    where any meets a pin."""
    pins = _ends(p for p in drawn if id(p) in of_parts and _is_line(p))

    def are_wires(lines: list[Path]) -> bool:
        length = statistics.median(
            geometry.distance(p.subpaths[0][0], p.subpaths[0][-1]) for p in lines
        )
        return length > pin_length and bool(_ends(lines) & pins)

    def by_ink(items: Iterable[Path | Text]) -> dict[Color | None, list[Path]]:
        lines = defaultdict(list)
        for item in items:
            if _is_open(item) and id(item) not in of_parts:
                lines[_ink(item)].append(item)
        return lines

    always = {ink for ink, lines in by_ink(drawn).items() if are_wires(lines)}
    wires = set()
    for of_part, stretch in itertools.groupby(drawn, lambda item: id(item) in of_parts):
        for ink, lines in () if of_part else by_ink(stretch).items():
            if ink in always or are_wires(lines):
                wires |= {id(p) for p in lines}
    ends = _ends(p for p in drawn if id(p) in wires)
    dots = [  # drawn after a wire, or after the part whose pin meets one
        p
        for p in drawn
        if isinstance(p, Path)
        and not _is_open(p)
        and geometry.longest_side(p.bbox) < pin_length / 2
    ]
    inks = set()
    for dot in dots:
        x0, y0, x1, y1 = (round(v * 10) for v in dot.bbox)
        if not ends.isdisjoint(itertools.product(range(x0, x1 + 1), range(y0, y1 + 1))):
            inks.add(_ink(dot))
    wires |= {id(p) for p in dots if _ink(p) in inks and id(p) not in of_parts}
    return wires


def _ends(lines: Iterable[Path]) -> set[tuple[int, int]]:
    """Where lines end, in tenths of a millimetre, with the places beside those."""
    return {
        (round(x * 10) + dx, round(y * 10) + dy)
        for line in lines
        if _is_open(line)
        for x, y in (line.subpaths[0][0], line.subpaths[0][-1])
        for dx in (-1, 0, 1)
        for dy in (-1, 0, 1)
    }


def _text_runs(drawn: list[Path | Text]) -> list[tuple]:
    """Texts drawn one after another, each run with the paths drawn before and after it."""
    runs, start = [], None
    for k, item in enumerate([*drawn, None]):
        if isinstance(item, Text):
            start = k if start is None else start
        elif start is not None:
            if start:
                runs.append((drawn[start - 1], drawn[start:k], item))
            start = None
    return runs


def _ink(path: Path) -> Color | None:
    return path.stroke or path.fill


def _is_line(path: Path | Text) -> bool:
    return isinstance(path, Path) and not path.fill and [len(sub) for sub in path.subpaths] == [2]


def _is_open(path: Path | Text) -> bool:
    """A line that may turn, as a wire does, though not back to where it starts."""
    return (
        isinstance(path, Path)
        and not (path.fill or path.curved)
        and len(path.subpaths) == 1
        and len(path.subpaths[0]) > 1
        and path.subpaths[0][0] != path.subpaths[0][-1]
    )


def _is_number(text: Text) -> bool:
    word = text.text.strip()
    return len(word) <= 4 and word.isalnum() and any(c.isdigit() for c in word)
