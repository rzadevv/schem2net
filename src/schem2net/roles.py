"""Find the roles of paths and texts on a page printed without colour.

Generators draw wires, symbols, labels and fields in colours of their own, and the
profiles read roles from them. A page printed in black or grey loses that, so the
role of each path is predicted from its shape, what it touches and the paths drawn
around it, and the role of each text from what it says and what it sits on. The
models are learned from colour pages, where the colours themselves say what each
path and text is. The page is then given the profile's colours and read as usual.
"""

import bisect
from collections import Counter
from dataclasses import replace
from functools import cache
from itertools import compress, pairwise

import numpy as np

from schem2net import geometry, scene, strokes
from schem2net.geometry import contains, grown, longest_side
from schem2net.primitives import Page, Path, Text
from schem2net.profile import Profile, learned_arrays, learned_file

# Roles, in the order a colour is matched against them: a colour two roles share
# goes to the first.
MODEL_FILE = "roles.npz"
PATH_ROLES = ("wire", "bus", "pin", "symbol", "hier_label", "sheet_pin", "note")
TEXT_ROLES = ("local_label", "global_label", "hier_label", "pin_number", "field", "bus", "note")
LOCAL_LABEL = TEXT_ROLES.index("local_label")
# Each text role, and none, as a row, against its family as a column: net labels of
# every kind are one family.
_FAMILY = [("label" if role.endswith("_label") else role) for role in (*TEXT_ROLES, "none")]
ROLE_FAMILIES = np.array([[f == g for g in dict.fromkeys(_FAMILY)] for f in _FAMILY], dtype=float)

TOUCH = 0.05  # mm between ends that meet
DOT = 1.5  # mm; filled shapes smaller than this may be junction dots
# Path columns ahead of the second pass's guesses. The shipped Eagle and OrCAD models
# were learned with these alone, so later columns go after the guesses.
FIRST_COLUMNS = 22
CONTEXT = 5  # paths drawn before and after that a path is compared with
NEAR = 3.0  # mm around a text searched for what it sits on
ALONG_GAP = 1.0  # mm between a net label and the wire it sits on
FAR = 20.0  # mm between two things drawn in turn, at most
OWN_DRAWING = 1.0  # mm from a text to drawing in its own colour that goes with it
WIDTH_SLACK = 0.1  # by which lines of one width may differ, printed
GREY_SPREAD = 8  # an ink whose red, green and blue differ by no more than this is grey


def colourless(page: Page) -> bool:
    """True if every path is inked in black or grey: printed without colour. (Generators
    may use black or grey for some roles, but never for all of them.)"""
    inks = {p.stroke or p.fill for p in page.paths if p.stroke or p.fill}
    return bool(inks) and all(max(c) - min(c) <= GREY_SPREAD for c in inks)


def path_role(path: Path, profile: Profile) -> int:
    """The role a path's colour gives it, as an index; len(PATH_ROLES) for none."""
    return _role(path.stroke or path.fill, profile, PATH_ROLES)


def text_role(text: Text, profile: Profile) -> int:
    field_colors = profile.colors.get("field", frozenset())
    pin_colors = profile.colors.get("pin_number", frozenset())
    # When a profile's field colours are a subset of its pin_number colours (Eagle),
    # prefer field so grey/black texts stay class 4 while pin-only colours stay class 3.
    if field_colors and field_colors <= pin_colors:
        if profile.is_("field", text.color):
            return TEXT_ROLES.index("field")
        if profile.is_("pin_number", text.color):
            return TEXT_ROLES.index("pin_number")
    return _role(text.color, profile, TEXT_ROLES)


def drawing(page: Page, profile: Profile) -> list[Path]:
    """The paths whose roles are found: one of each copy, lettering left out, in order."""
    paths = [p for p in scene.unique_paths(page.paths) if p.subpaths and p.subpaths[0]]
    if profile.text_font:
        _, lettering = strokes.read(paths, profile.text_font)
        paths = [p for p in paths if p.seq not in lettering]
    return sorted(paths, key=lambda p: p.seq)


def contacts(paths: list[Path]) -> list[tuple[list[int], list[int]]]:
    """For each path and each of its two ends, the paths ending there and the paths
    passing through it: (meeting, crossing) per end, so four lists per path."""
    ends = [(p.subpaths[0][0], p.subpaths[0][-1]) for p in paths]
    index = geometry.GridIndex(cell=2.0, boxes=(p.bbox for p in paths))
    boxes = [grown(geometry.bbox_of(p.subpaths[0]), TOUCH) for p in paths]
    lines = geometry.Polylines([p.subpaths[0] for p in paths])
    out = []
    for k in range(len(paths)):
        per_end = []
        for e in ends[k]:
            meet, land = [], []
            for j in index.near(e, 2 * TOUCH):
                if j == k or not geometry.in_bbox(e, boxes[j]):
                    continue
                if any(geometry.distance(e, f) < TOUCH for f in ends[j]):
                    meet.append(j)
                elif any(
                    geometry.distance_to_segment(e, s) < TOUCH for s in lines.near(j, e, TOUCH)
                ):
                    land.append(j)
            per_end.append((meet, land))
        out.append(tuple(per_end))
    return out


def _drawn_beside(items: list, others: list) -> list[tuple[int | None, int | None]]:
    """For each item, the last of the others drawn before it and the first drawn after."""
    order = sorted(range(len(others)), key=lambda j: others[j].seq)
    seqs = [others[j].seq for j in order]
    out = []
    for item in items:
        before = bisect.bisect_left(seqs, item.seq)
        after = bisect.bisect_right(seqs, item.seq)
        out.append(
            (order[before - 1] if before else None, order[after] if after < len(order) else None)
        )
    return out


def _ranks(*kinds: list) -> list[list[int]]:
    """The place of each thing in the order all of them are drawn in."""
    order = sorted((x.seq, a, k) for a, xs in enumerate(kinds) for k, x in enumerate(xs))
    out = [[0] * len(xs) for xs in kinds]
    for place, (_, a, k) in enumerate(order):
        out[a][k] = place
    return out


def _in_turn(item, place: int, others: list, places: list[int], j: int | None) -> list[float]:
    """How far off, and how many places apart in drawing order, a thing drawn in turn with
    this one is: a part's fields come right after its lines, a number right after its pin."""
    if j is None:
        return [FAR, 99]
    return [min(geometry.bbox_gap(item.bbox, others[j].bbox), FAR), min(abs(places[j] - place), 99)]


def path_features(paths: list[Path], texts: list[Text], touching=None) -> np.ndarray:
    """One row per path, in drawing order: its shape, its contacts, its neighbours."""
    n = len(paths)
    touching = touching if touching is not None else contacts(paths)
    ends = [(p.subpaths[0][0], p.subpaths[0][-1]) for p in paths]
    widths = [round(p.width, 3) for p in paths]
    lines = [len(p.subpaths) == 1 and len(p.subpaths[0]) == 2 and not p.fill for p in paths]
    line_widths = [w for w, line in zip(widths, lines, strict=True) if line]
    common = max(set(line_widths), key=line_widths.count, default=0.0)
    dots = geometry.GridIndex(cell=2.0)
    for k, p in enumerate(paths):
        if p.fill and longest_side(p.bbox) < DOT:
            dots.add(k, p.bbox)
    text_index = geometry.GridIndex(cell=5.0, boxes=(t.bbox for t in texts))
    beside = _drawn_beside(paths, texts)
    rank, text_rank = _ranks(paths, texts)

    rows = []
    for k, p in enumerate(paths):
        x0, y0, x1, y1 = p.bbox
        sub = p.subpaths[0]
        a, b = ends[k]
        length = sum(geometry.distance(u, v) for u, v in pairwise(sub))
        axis = lines[k] and (abs(a[0] - b[0]) < 1e-3 or abs(a[1] - b[1]) < 1e-3)
        meets = [len(meet) for meet, _ in touching[k]]
        lands = [len(land) for _, land in touching[k]]
        on_dot = lines[k] and any(dots.near(e, 0.3) for e in (a, b))
        near = text_index.within(grown(p.bbox, NEAR))
        text_gap = min((geometry.bbox_gap(p.bbox, texts[j].bbox) for j in near), default=NEAR)
        around = [j for j in range(max(0, k - CONTEXT), min(n, k + CONTEXT + 1)) if j != k]
        alike = sum(lines[j] and widths[j] == widths[k] for j in around) / max(len(around), 1)
        run = 1
        if lines[k]:
            j = k - 1
            while j >= 0 and lines[j] and widths[j] == widths[k]:
                run, j = run + 1, j - 1
            j = k + 1
            while j < n and lines[j] and widths[j] == widths[k]:
                run, j = run + 1, j + 1
        rows.append(
            [
                len(sub),
                len(p.subpaths),
                len(sub) > 2 and geometry.distance(sub[0], sub[-1]) < 1e-3,
                p.fill is not None,
                p.stroke is not None,
                p.curved,
                lines[k],
                axis,
                length,
                p.width,
                widths[k] == common,
                longest_side(p.bbox),
                min(x1 - x0, y1 - y0),
                min(meets),
                max(meets),
                min(lands),
                max(lands),
                on_dot,
                text_gap,
                alike,
                np.log1p(run),
                k / max(n - 1, 1),
                *(v for j in beside[k] for v in _in_turn(p, rank[k], texts, text_rank, j)),
            ]
        )
    return _matrix(rows)


def second_features(base: np.ndarray, guesses: np.ndarray) -> np.ndarray:
    """The second pass's rows: each path's own columns and the guesses around it."""
    return np.hstack([base[:, :FIRST_COLUMNS], guesses, base[:, FIRST_COLUMNS:]])


def context_features(scores: np.ndarray, touching, n: int) -> np.ndarray:
    """One row per path from first guesses at every path's role, as scores per role:
    its own, the lowest and highest over its two ends of what meets it there, and the
    mean over the paths drawn around it. A line is a wire if wires carry on from it."""
    width = scores.shape[1]
    rows = []
    for k in range(n):
        per_end = []
        for meet, land in touching[k]:
            near = meet + land
            per_end.append(scores[near].mean(axis=0) if near else np.zeros(width))
        around = [j for j in range(max(0, k - CONTEXT), min(n, k + CONTEXT + 1)) if j != k]
        drawn = scores[around].mean(axis=0) if around else np.zeros(width)
        rows.append(np.concatenate([scores[k], np.minimum(*per_end), np.maximum(*per_end), drawn]))
    return np.asarray(rows) if rows else np.zeros((0, 4 * width))


def text_features(texts: list[Text], paths: list[Path], roles: list[int]) -> np.ndarray:
    """One row per text: what it says, and the paths of each role it sits on or near."""
    wire, symbol = PATH_ROLES.index("wire"), PATH_ROLES.index("symbol")
    pin = PATH_ROLES.index("pin")
    wires = [s for p, r in zip(paths, roles, strict=True) if r == wire for s in _segments(p)]
    wire_boxes = [geometry.bbox_of(s) for s in wires]
    wire_index = geometry.GridIndex(cell=5.0, boxes=wire_boxes)
    wire_ends = [(*e, *e) for s in wires for e in s]
    wire_end_index = geometry.GridIndex(cell=5.0, boxes=wire_ends)
    marks = [p for p, r in zip(paths, roles, strict=True) if r in (symbol, pin)]
    mark_ends = [(*e, *e) for p in marks for e in (p.subpaths[0][0], p.subpaths[0][-1])]
    mark_end_index = geometry.GridIndex(cell=5.0, boxes=mark_ends)
    closed = [
        p
        for p in paths
        if len(p.subpaths[0]) > 3 and geometry.distance(p.subpaths[0][0], p.subpaths[0][-1]) < 1e-3
    ]
    closed_ids = {id(p) for p in closed}
    bodies = [
        p.bbox for p, r in zip(paths, roles, strict=True) if r == symbol and id(p) in closed_ids
    ]
    body_index = geometry.GridIndex(cell=5.0, boxes=bodies)
    closed_index = geometry.GridIndex(cell=5.0, boxes=(p.bbox for p in closed))
    text_index = geometry.GridIndex(cell=5.0, boxes=(t.bbox for t in texts))
    copies = Counter((t.text, t.bbox) for t in texts)
    beside = _drawn_beside(texts, paths)
    rank, path_rank = _ranks(texts, paths)
    order = sorted(range(len(texts)), key=lambda k: rank[k])
    place = {k: i for i, k in enumerate(order)}
    usual = float(np.median([t.size for t in texts])) if texts else 1.0

    def in_turn(k: int) -> list[float]:
        t, out = texts[k], []
        for j in beside[k]:  # the last path before it, the first after it
            role = len(PATH_ROLES) if j is None else roles[j]
            out += [float(role == r) for r in range(len(PATH_ROLES))]
            out += _in_turn(t, rank[k], paths, path_rank, j)
        for step in (-1, 1):  # the texts drawn before and after it
            i = place[k] + step
            j = order[i] if 0 <= i < len(order) else None
            u = None if j is None else texts[j]
            out += _in_turn(t, rank[k], texts, rank, j)
            out += [
                u is not None and u.text.strip().isdigit(),
                u is not None and round(u.angle) == round(t.angle),
                u.size / t.size if u is not None and t.size else 0.0,
                len(u.text.strip()) if u is not None else 0,
            ]
        return [*out, copies[t.text, t.bbox], t.size / usual if usual else 1.0]

    rows = []
    for k, t in enumerate(texts):
        x0, y0, x1, y1 = t.bbox
        near_box = grown(t.bbox, NEAR)
        s = t.text.strip()
        wire_gap = _gap(t.bbox, wire_boxes, wire_index.within(near_box))
        end_gap = _gap(t.bbox, wire_ends, wire_end_index.within(near_box))
        mark_gap = _gap(t.bbox, mark_ends, mark_end_index.within(near_box))
        holders = [
            closed[j]
            for j in closed_index.within(t.bbox)
            if contains(closed[j].bbox, t.bbox)
            and longest_side(closed[j].bbox) < 6 * max(x1 - x0, y1 - y0, 1)
        ]
        holder = min(holders, key=lambda p: longest_side(p.bbox), default=None)
        others = [j for j in text_index.within(near_box) if j != k]
        along = _along(t.bbox, [wires[j] for j in wire_index.within(near_box)])
        inside = any(contains(bodies[j], t.bbox) for j in body_index.within(t.bbox))
        rows.append(
            [
                len(s),
                sum(c.isdigit() for c in s) / max(len(s), 1),
                sum(c.isalpha() for c in s) / max(len(s), 1),
                sum(c.isupper() for c in s) / max(sum(c.isalpha() for c in s), 1),
                s.isdigit(),
                any(c in s for c in "/_+-"),
                t.size,
                round(t.angle) % 180 == 90,
                wire_gap,
                end_gap,
                mark_gap,
                holder is not None,
                longest_side(holder.bbox) if holder else 0.0,
                len(others),
                along,
                inside,
                *in_turn(k),
            ]
        )
    return _matrix(rows)


def _along(box, segments) -> float:
    """The share of a text's length that a wire runs along, just past its long side, as
    under a net label."""
    x0, y0, x1, y1 = box
    best = 0.0
    for (ax, ay), (bx, by) in segments:
        across = abs(ay - by) < 1e-3 and x1 > x0  # by the top or bottom of the text
        upward = abs(ax - bx) < 1e-3 and y1 > y0  # by either side of turned text
        if across and min(abs(ay - y0), abs(ay - y1)) <= ALONG_GAP:
            shared = min(x1, max(ax, bx)) - max(x0, min(ax, bx))
            best = max(best, shared / (x1 - x0))
        elif upward and min(abs(ax - x0), abs(ax - x1)) <= ALONG_GAP:
            shared = min(y1, max(ay, by)) - max(y0, min(ay, by))
            best = max(best, shared / (y1 - y0))
    return best


def recolour(page: Page, profile: Profile, models=None) -> Page:
    """The page with each path and text given the profile's colour for its predicted role.
    Text drawn as strokes, and anything whose role the profile has no colour for, keeps
    its ink."""
    models = models or _models(profile.name)
    if models is None:
        return page
    first, second, *texts_models = models
    texts_model = texts_models[-1]  # the one for black pages
    paths = drawing(page, profile)
    texts = [t for t in page.texts if t.visible]
    if not paths:
        return page
    touching = contacts(paths)
    base = path_features(paths, texts, touching)
    guesses = context_features(first.scores(base), touching, len(paths))
    path_roles = [int(r) for r in second.predict(second_features(base, guesses))]
    if profile.pins_of_one_width:
        path_roles = _one_width(paths, path_roles)
    text_roles = (
        [int(r) for r in texts_model.predict(text_features(texts, paths, path_roles))]
        if texts
        else []
    )
    text_role = {id(t): r for t, r in zip(texts, text_roles, strict=True)}
    groups = _runs(texts)
    # Rejoining repairs disagreement between fragments. An already consistent run
    # keeps its original prediction and fragment-based neighbourhood features.
    if any(len({text_role[id(t)] for t in pieces}) > 1 for _, pieces in groups):
        whole = [joined for joined, _ in groups]
        joined_roles = texts_model.predict(text_features(whole, paths, path_roles))
        for (_, pieces), r in zip(groups, joined_roles, strict=True):
            if len({text_role[id(t)] for t in pieces}) > 1:
                for t in pieces:
                    text_role[id(t)] = int(r)
    # Copies of one path, which the page may hold, take the role found for the first.
    role_of = {_shape_key(p): r for p, r in zip(paths, path_roles, strict=True)}

    def coloured(p: Path) -> Path:
        colour = _colour(profile, PATH_ROLES, role_of.get(_shape_key(p)))
        if colour is None:
            return p
        return replace(p, stroke=colour if p.stroke else None, fill=colour if p.fill else None)

    text_colour = {id(t): _colour(profile, TEXT_ROLES, text_role[id(t)]) for t in texts}
    return replace(
        page,
        paths=[coloured(p) for p in page.paths],
        texts=[replace(t, color=text_colour.get(id(t)) or t.color) for t in page.texts],
    )


def _one_width(paths: list[Path], path_roles: list[int]) -> list[int]:
    """The roles, with no line a wire or a pin that is drawn thinner or thicker than most
    wires are. Junction dots, in the wires' colour, may be."""
    wire, pin, symbol = map(PATH_ROLES.index, ("wire", "pin", "symbol"))
    lines = [not p.fill and all(len(sub) == 2 for sub in p.subpaths) for p in paths]
    drawn = Counter(
        round(p.width, 3)
        for p, role, line in zip(paths, path_roles, lines, strict=True)
        if line and role == wire
    )
    if not drawn:
        return path_roles
    usual = max(drawn, key=drawn.get)
    return [
        symbol
        if line and role in (wire, pin) and abs(path.width - usual) > WIDTH_SLACK * usual
        else role
        for path, role, line in zip(paths, path_roles, lines, strict=True)
    ]


def name_unknown_texts(page: Page, profile: Profile, models=None) -> Page:
    """The page with each visible text in a colour the profile gives no role, such as a
    label in a theme of the designer's own, given the colour of the role predicted for
    it. Everything in a known colour keeps it."""
    known = set().union(*profile.colors.values())
    unknown = [t for t in page.texts if t.visible and t.color not in known]
    if not unknown:
        return page
    models = models or _models(profile.name)
    if models is None:
        return page
    texts_model = models[2]
    paths = drawing(page, profile)
    own = scene.own_colours(paths, profile)  # as training reads them
    path_roles = [path_role(p, own) for p in paths]
    # A string the PDF splits into pieces is one text, with one role.
    groups = _runs([t for t in page.texts if t.visible])
    whole = [joined for joined, _ in groups]
    asked = [joined.color not in known for joined in whole]
    scores = texts_model.scores(text_features(whole, paths, path_roles)[asked], TEXT_ROLES)
    whole, groups = list(compress(whole, asked)), list(compress(groups, asked))
    # A theme gives each kind of text its colour, so the texts of one colour are judged
    # together, though a theme may give net labels of every kind one colour: a text keeps
    # the role it is judged to have alone where that is of its colour's kind, and takes
    # the likeliest role of that kind for its colour where not.
    pooled: dict = {}
    for joined, row in zip(whole, scores, strict=True):
        pooled[joined.color] = pooled.get(joined.color, 0.0) + row
    index = geometry.GridIndex(cell=2.0, boxes=(p.bbox for p in paths))
    colour = {}
    for (joined, pieces), row in zip(groups, scores, strict=True):
        family = ROLE_FAMILIES[:, int(np.argmax(pooled[joined.color] @ ROLE_FAMILIES))]
        role = int(np.argmax(row))
        if not family[role]:
            role = int(np.argmax(pooled[joined.color] * family))
        if role == LOCAL_LABEL and _drawn_with(joined, paths, index):
            continue
        colour.update((id(piece), _colour(profile, TEXT_ROLES, role)) for piece in pieces)
    return replace(page, texts=[replace(t, color=colour.get(id(t)) or t.color) for t in page.texts])


def _drawn_with(text: Text, paths: list[Path], index: geometry.GridIndex) -> bool:
    """Whether drawing in the text's own colour sits right by it, other than a line it
    lies along or a junction dot. A net label has none; the name on a directive or a
    flag is drawn with its mark."""
    horizontal = round(text.angle) % 180 == 0
    for k in index.within(grown(text.bbox, OWN_DRAWING)):
        p = paths[k]
        if (p.stroke or p.fill) != text.color:
            continue
        if geometry.bbox_gap(p.bbox, text.bbox) > OWN_DRAWING:
            continue
        segments = _segments(p)
        if len(segments) == 1 and geometry.is_horizontal(segments[0]) == horizontal:
            continue  # the wire it is laid along
        if p.fill and not p.stroke and longest_side(p.bbox) < DOT:
            continue
        return True
    return False


def _runs(texts: list[Text]) -> list[tuple[Text, list[Text]]]:
    """Texts joined as the scene joins them, each with the pieces it is made of."""
    out: list[tuple[Text, list[Text]]] = []
    for text in sorted(texts, key=lambda t: t.seq):
        if out and scene.continues(out[-1][0], text):
            joined, pieces = out[-1]
            box = geometry.union_bbox(joined.bbox, text.bbox)
            out[-1] = (
                replace(joined, text=joined.text + text.text, bbox=box, seq=text.seq),
                [*pieces, text],
            )
        else:
            out.append((text, [text]))
    return out


class Forest:
    """Gradient-boosted trees: one tree per class in each round, their leaf values summed
    into a score per class. Node arrays of all trees are stored end to end."""

    def __init__(self, arrays: dict, prefix: str):
        def get(name):
            return arrays[f"{prefix}.{name}"]

        self.classes = get("classes")
        self.baseline = get("baseline").astype(float)
        self.starts, self.depths = get("starts"), get("depths")
        self.feature, self.threshold = get("feature").astype(int), get("threshold")
        self.value = get("value")
        # Where each node leads, right then left, among the nodes of all trees; a leaf
        # leads to itself.
        left, right = get("left").astype(int), get("right").astype(int)
        nodes = np.arange(len(left))
        first = self.starts[np.searchsorted(self.starts, nodes, side="right") - 1].astype(int)
        leads = np.stack((right + first, left + first), axis=1)
        self.leads = np.where(left[:, None] < 0, nodes[:, None], leads).ravel()

    def predict(self, rows: np.ndarray) -> np.ndarray:
        if len(self.classes) == 1:
            return np.full(len(rows), self.classes[0])
        return self.classes[self.raw(rows).argmax(axis=1)]

    def scores(self, rows: np.ndarray, roles: tuple[str, ...] = PATH_ROLES) -> np.ndarray:
        """How likely each row is to have each role, one column per role and one for
        none."""
        out = np.zeros((len(rows), len(roles) + 1))
        if len(self.classes) == 1:
            out[:, self.classes[0]] = 1.0
            return out
        raw = self.raw(rows)
        odds = np.exp(raw - raw.max(axis=1, keepdims=True))
        out[:, self.classes] = odds / odds.sum(axis=1, keepdims=True)
        return out

    def raw(self, rows: np.ndarray) -> np.ndarray:
        scores = np.tile(self.baseline, (len(rows), 1))
        cells, offsets = rows.ravel(), np.arange(len(rows)) * rows.shape[1]
        per_round = len(self.baseline)
        for t, (start, depth) in enumerate(zip(self.starts, self.depths, strict=True)):
            scores[:, t % per_round] += self._run(int(start), int(depth), cells, offsets)
        return scores

    def _run(self, start: int, depth: int, cells: np.ndarray, offsets: np.ndarray) -> np.ndarray:
        """The tree's value for each row, whose features begin at its offset in `cells`."""
        node = np.full(len(offsets), start)
        for _ in range(depth):
            asked = cells.take(offsets + self.feature.take(node))
            node = self.leads.take(2 * node + (asked <= self.threshold.take(node)))
        return self.value[node]


def learned(generator: str) -> bool:
    """Whether roles were learned for the generator's pages printed in black."""
    return _models(generator) is not None


def _models(generator: str):
    """The learned models of a generator, or None where none were learned."""
    return _forests(learned_file(MODEL_FILE), generator)


@cache
def _forests(path, generator: str):
    arrays = learned_arrays(path)
    if f"{generator}.paths.classes" not in arrays:
        return None
    # Black pages may have a text model of their own, apart from the one that names the
    # texts a designer coloured: see docs/learned-assets.md.
    black = "black_texts" if f"{generator}.black_texts.classes" in arrays else "texts"
    kinds = ("paths", "paths2", "texts", black)
    return tuple(Forest(arrays, f"{generator}.{kind}") for kind in kinds)


@cache
def forest(path, generator: str) -> Forest | None:
    """One learned forest stored under `generator` in `path`, or None if absent."""
    arrays = learned_arrays(path)
    return Forest(arrays, generator) if f"{generator}.classes" in arrays else None


def _role(colour, profile: Profile, roles: tuple[str, ...]) -> int:
    for k, role in enumerate(roles):
        if profile.is_(role, colour):
            return k
    return len(roles)


def _colour(profile: Profile, roles: tuple[str, ...], k: int | None):
    if k is None or k >= len(roles) or not profile.colors.get(roles[k]):
        return None
    # Where designators have a colour of their own, fields take it: values share it.
    if roles[k] == "field" and profile.colors.get("designator"):
        return min(profile.colors["designator"])
    return min(profile.colors[roles[k]])


def _matrix(rows: list[list]) -> np.ndarray:
    return np.asarray(rows, dtype=float) if rows else np.zeros((0, 0))


def _segments(p: Path):
    return [s for sub in p.subpaths for s in pairwise(sub)]


def _gap(box, boxes, near) -> float:
    """The distance from box to the nearest of the given boxes, at most NEAR."""
    return min((geometry.bbox_gap(box, boxes[j]) for j in near), default=NEAR)


def _shape_key(p: Path) -> tuple:
    return tuple((round(x, 3), round(y, 3)) for sub in p.subpaths for x, y in sub)
