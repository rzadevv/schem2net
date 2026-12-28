"""An HTML page that draws the extracted nets over the schematic.

Each net gets its own colour. Pins of low-confidence nets are circled in red;
problems found by the checks, such as wire ends touching nothing, and pin numbers
the drawing does not show, are marked in orange. Everything to check is listed in
one queue, most serious first; clicking an entry shows where it is, and clicking a
net in the list highlights the net.
"""

import base64
import math
import re
import zlib
from collections import Counter
from html import escape
from pathlib import Path

from schem2net import pdf, svg
from schem2net.ir import LOW_CONFIDENCE, Design, Net, net_label, unnumbered
from schem2net.pipeline import Extraction, PageResult

STYLE = """
:root { --bg: #fff; --fg: #1d2127; --muted: #6b7280; --line: #e5e7eb; --paper: #fff;
        --ink: #b8bcc4; --warn: #d97706; --bad: #dc2626; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #16181c; --fg: #e5e7eb; --muted: #9ca3af; --line: #2d3139; --paper: #202328;
          --ink: #555b66; }
}
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.4 system-ui, sans-serif; background: var(--bg); color: var(--fg);
       display: grid; grid-template-columns: 300px 1fr; height: 100vh; }
aside { border-right: 1px solid var(--line); overflow: auto; padding: 16px; }
main { overflow: auto; padding: 16px; }
h1 { font-size: 16px; margin: 0 0 4px; word-break: break-all; }
.meta { color: var(--muted); margin-bottom: 12px; }
.issues { color: var(--muted); margin-bottom: 12px; }
ul { list-style: none; margin: 0; padding: 0; }
li { padding: 4px 6px; border-radius: 4px; cursor: pointer; display: flex; gap: 8px; }
li:hover, li.on { background: var(--line); }
li .n { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
li .c { color: var(--muted); font-variant-numeric: tabular-nums; }
li.low .c { color: var(--bad); }
.swatch { width: 10px; height: 10px; border-radius: 2px; margin-top: 5px; flex: none; }
section { margin-bottom: 24px; }
h2 { font-size: 14px; color: var(--muted); font-weight: normal; }
svg { width: 100%; height: auto; background: var(--paper); border: 1px solid var(--line); }
.ink { stroke: var(--ink); fill: none; }
.printed { opacity: 0.55; }
@media (prefers-color-scheme: dark) { .printed { filter: invert(1); opacity: 0.5; } }
.txt { fill: var(--ink); font-family: sans-serif; }
.low { stroke: var(--bad); fill: none; }
.unnumbered { stroke: var(--warn); fill: none; }
.guess { stroke: var(--warn); fill: none; stroke-dasharray: 0.4 0.3; }
.mark.on { stroke: var(--fg); stroke-width: 0.6; }
.todo { max-height: 45vh; overflow: auto; margin-bottom: 12px; }
.todo h2 { color: var(--fg); font-weight: 600; margin: 0 0 6px; }
details { margin-bottom: 6px; }
summary { cursor: pointer; }
.todo ol { list-style: none; margin: 2px 0 0 14px; padding: 0; }
.todo li { white-space: pre-wrap; }  /* a note may have lines */
body.focus [data-net] { opacity: 0.12; }
body.focus [data-net].on { opacity: 1; }
@media (max-width: 700px) {
  body { grid-template-columns: 1fr; height: auto; }
  aside { border-right: 0; border-bottom: 1px solid var(--line); max-height: 40vh; }
}
"""

SCRIPT = """
// One listener for all entries: the desktop application replaces them after a correction.
document.addEventListener('click', e => {
  const item = e.target.closest('li[data-mark], li[data-net]');
  if (item) (item.dataset.mark ? showMark : showNet)(item);
});
function showMark(item) {
  document.querySelectorAll('.mark.on, li[data-mark].on').forEach(e => e.classList.remove('on'));
  const mark = document.getElementById(item.dataset.mark);
  item.classList.add('on');
  if (mark) {
    mark.classList.add('on');
    const svg = mark.ownerSVGElement;
    svg.dataset.full = svg.dataset.full || svg.getAttribute('viewBox');
    const x = +mark.getAttribute('cx'), y = +mark.getAttribute('cy');
    svg.setAttribute("viewBox", `${x - 40} ${y - 27} 80 55`);
    svg.scrollIntoView({block: 'center', behavior: 'smooth'});
  }
}
function showNet(item) {
  const same = item.classList.contains('on');
  document.querySelectorAll('.on').forEach(e => e.classList.remove('on'));
  document.body.classList.toggle('focus', !same);
  if (!same) {
    const selector = `[data-net="${CSS.escape(item.dataset.net)}"]`;
    document.querySelectorAll(selector).forEach(e => e.classList.add('on'));
    const first = document.querySelector(`svg ${selector}`);
    if (first) first.scrollIntoView({block: 'center', behavior: 'smooth'});
  }
}
// Double-click a page to see all of it again.
for (const svg of document.querySelectorAll('main svg')) {
  svg.addEventListener('dblclick', () => {
    if (svg.dataset.full) svg.setAttribute('viewBox', svg.dataset.full);
  });
}
"""


ISSUE_TEXT = {
    "dangling_wire": "wire end touching nothing",
    "unnumbered_pin": "pin without a number",
    "unattached_label": "label on no wire or pin",
    "designator_without_part": "designator with no part found",
    "duplicate_pin": "pin number used twice in one part",
    "duplicate_designator": "one designator on two parts",
    "unannotated_part": "part not yet numbered, left out",
    "unnamed_part": "part or sign with no name found, left out",
    "power_nets_merged": "two power nets joined",
    "net_names_merged": "two names on one net, where the tool allows one",
    "shorted_part": "both ends of a part on one net",
    "unconnected_pin": "pin on no net, without a no-connect flag",
    "connected_no_connect": "pin flagged no-connect but connected",
    "board_page": "board drawing, skipped",
    "table_page": "table, skipped",
    "raster_page": "scanned page, skipped",
    "pin_number_guessed": "pin numbers not shown as such, guessed",
    "low_confidence_net": "net joined on weak evidence",
    "generator_guessed": "drawing tool not known, guessed",
    "page_failed": "page that could not be read",
}
# The review queue, grouped: first what most often means a wrong connection.
ORDER = [
    "page_failed",
    "generator_guessed",
    "power_nets_merged",
    "net_names_merged",
    "shorted_part",
    "duplicate_designator",
    "unannotated_part",
    "unnamed_part",
    "low_confidence_net",
    "pin_number_guessed",
    "duplicate_pin",
    "connected_no_connect",
    "unattached_label",
    "unnumbered_pin",
    "designator_without_part",
    "unconnected_pin",
    "dangling_wire",
]
OPEN_GROUPS = 3  # groups shown unfolded
# Said of every reading: nothing in it can tell what the sheet leaves out.
UNSEEN = "Only what the sheet shows is read: a pin that a symbol hides, though connected, is not."


def coverage(design: Design, read: list[int]) -> list[tuple[str, int]]:
    """What the reading lacks or is unsure of, counted; `read` are the pages it was read
    from. An empty answer is no proof that nothing is wrong."""
    kinds = Counter(issue.kind for issue in design.issues)
    guessed = {
        tuple(pin) for i in design.issues if i.kind == "pin_number_guessed" for pin in i.pins
    }
    joined = {tuple(pin) for net in design.nets if len(net.pins) > 1 for pin in net.pins}
    pins = {(part.ref, pin.num) for part in design.components for pin in part.pins}
    counts = [
        # None read, yet parts found: they are from the netlist the PDF carries
        ("Pages not read", design.source.pages - len(read) if read or not design.components else 0),
        ("Unnamed parts left out", kinds["unannotated_part"] + kinds["unnamed_part"]),
        ("Names without a part", kinds["designator_without_part"]),
        ("Guessed pin numbers", len(guessed)),
        ("Pins without a number", sum(unnumbered(number) for _, number in pins)),
        ("Weakly joined nets", sum(n.confidence < LOW_CONFIDENCE for n in design.nets)),
        ("Pins joined to nothing", len(pins - joined)),  # some are meant to be
    ]
    return [(text, count) for text, count in counts if count]


def render(
    extraction: Extraction,
    pictures: dict[int, str] | None = None,
    review_made: tuple[set[str], dict[str, str], list[str]] | None = None,
    queue: list[dict] | None = None,
) -> str:
    """The page; `pictures` holds, by page number, an image of each page as printed, as
    a data URI, to draw what was read over it. `review_made` is what a reader did: the ids
    of the entries ticked off, the notes by "net:n3", "part:R1" or "issue:m2", and a line
    for each correction. `queue` is the review list those ids are of, where it is not the
    one `review` makes anew: a correction that settles an entry shifts the ids after it."""
    pictures = pictures or {}
    design = extraction.design
    low = [n for n in design.nets if n.confidence < LOW_CONFIDENCE]
    todo = review(design, extraction) if queue is None else queue
    marks = overlay(extraction, todo)
    read = [result.page.number for result in extraction.pages if result.scene is not None]
    pages = "\n".join(
        _page(result, marks[result.page.number], pictures.get(result.page.number))
        for result in extraction.pages
        if result.scene is not None
    )
    title = escape(design.source.file)
    meta = (
        f"{escape(design.source.generator)} · {design.source.pages} pages · "
        f"{len(design.components)} parts · {len(design.nets)} nets · "
        f"{len(low)} low confidence · {len(design.issues)} issues"
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} nets</title>
<style>{STYLE}</style>
</head>
<body>
<aside>
<h1>{title}</h1>
<div class="meta">{meta}</div>
{_review_made(design, todo, *review_made) if review_made else ""}<div id="entries">
{entries(design, todo, read)}
</div>
</aside>
<main>
{pages}
</main>
<script>{SCRIPT}</script>
</body>
</html>
"""


def _review_made(
    design: Design, todo: list[dict], checked: set[str], notes: dict[str, str], changes: list[str]
) -> str:
    ticked = [item for item in todo if item["id"] in checked]
    about = {f"net:{net.id}": net_label(net) for net in design.nets}
    about |= {
        f"issue:{t['id']}": f"{ISSUE_TEXT.get(t['kind'], t['kind'])}: {t['what']}" for t in todo
    }

    def listed(title, rows):
        items = "".join(f"<li>{escape(row)}</li>" for row in rows)
        return f"<details open><summary>{title} ({len(rows)})</summary><ol>{items}</ol></details>"

    return (
        '<div class="todo"><h2>Review</h2>'
        f'<p class="meta">{len(ticked)} of {len(todo)} entries ticked off; '
        f"{len(todo) - len(ticked)} not checked. A tick is the reader's word, not a "
        "verification of the netlist.</p>"
        + listed("Ticked off", [about[f"issue:{t['id']}"] for t in ticked])
        + listed("Notes", [f"{about.get(k, k.partition(':')[2])} — {v}" for k, v in notes.items()])
        + listed("Corrections", changes)
        + "</div>\n"
    )


def entries(design: Design, todo: list[dict], read: list[int]) -> str:
    """The lists beside the drawing: what the reading lacks, what to check, and the nets."""
    items = "\n".join(_net_item(net) for net in design.nets)
    lacks = "".join(f"<li>{escape(text)}: {count}</li>" for text, count in coverage(design, read))
    return (
        f'<div class="todo"><h2>Not read or uncertain</h2><ol>{lacks}</ol>'
        f'<p class="meta">{escape(UNSEEN)}</p></div>\n'
        f"{_todo_list(todo)}\n<ul>\n{items}\n</ul>"
    )


def overlay(extraction: Extraction, todo: list[dict]) -> dict[int, str]:
    """What is drawn over each page read, by its number: nets, pins and what to check."""
    nets = {net.id: net for net in extraction.design.nets}
    net_of_pin = {pin: net.id for net in extraction.design.nets for pin in net.pins}
    return {
        result.page.number: _marks(result, extraction.wire_nets, net_of_pin, nets, todo)
        for result in extraction.pages
        if result.scene is not None
    }


def pictures(file: str | Path, extraction: Extraction) -> dict[int, str]:
    """The pages read, as printed, by number, as data URIs for `render`."""
    read = [result.page.number for result in extraction.pages if result.scene is not None]
    return {
        number: f"data:image/png;base64,{base64.b64encode(png).decode()}"
        for number, png in pdf.page_pngs(file, read).items()
    }


def printed(html: str) -> dict[int, str]:
    """The pictures of the pages in a report `render` wrote, as `pictures` gave them."""
    found = re.findall(r'aria-label="Page (\d+)">\n<image class="printed" href="([^"]*)"', html)
    return {int(number): picture for number, picture in found}


def review(design, extraction: Extraction) -> list[dict]:
    """Everything a reviewer should look at, with where it is: issues, and nets joined
    on weak evidence at their first located pin. Guessed numbers are marked at each pin."""
    where = {}
    for result in extraction.pages:
        for symbol in result.symbols:
            for pin in symbol.pins:
                if pin.number is not None:
                    where.setdefault((symbol.ref, pin.number), (result.page.number, pin.at))
    todo = []
    for issue in design.issues:
        spots = [where[tuple(p)] for p in issue.pins if tuple(p) in where]
        if not spots and issue.page is not None and issue.at:
            spots = [(issue.page, issue.at)]
        what = issue.detail or ", ".join(f"{r}.{n}" for r, n in issue.pins)
        if not what and issue.page is not None:
            what = f"page {issue.page}"
        todo.append(
            {
                "kind": issue.kind,
                "severity": issue.severity,
                "what": what,
                "spots": spots,
                "pins": issue.pins,
            }
        )
    for net in design.nets:
        if net.confidence < LOW_CONFIDENCE and net.pins:
            spot = next((where[tuple(pin)] for pin in net.pins if tuple(pin) in where), None)
            todo.append(
                {
                    "kind": "low_confidence_net",
                    "severity": "warn",
                    "what": net_label(net),
                    "spots": [spot] if spot else [],
                    "pins": net.pins,
                    "net": net.id,
                }
            )
    rank = {kind: k for k, kind in enumerate(ORDER)}
    todo.sort(key=lambda t: rank.get(t["kind"], len(ORDER)))
    for k, item in enumerate(todo):
        item["id"] = f"m{k}"
    return todo


def _todo_list(todo: list[dict]) -> str:
    if not todo:
        return '<p class="meta">Nothing to check.</p>'
    groups: dict[str, list[dict]] = {}
    for item in todo:
        groups.setdefault(item["kind"], []).append(item)
    out = [
        f'<div class="todo"><h2>To check ({len(todo)})</h2>'
        '<p class="meta">Click an entry to zoom to it; double-click the page to zoom out.</p>'
    ]
    for k, (kind, items) in enumerate(groups.items()):
        rows = "".join(
            "<li" + (f' data-mark="{t["id"]}"' if t["spots"] else "") + ">"
            f'<span class="n" title="{escape(t["what"])}">{escape(t["what"])}</span></li>'
            for t in items
        )
        label = escape(ISSUE_TEXT.get(kind, kind))
        state = " open" if k < OPEN_GROUPS else ""
        out.append(
            f"<details{state}><summary>{label} ({len(items)})</summary><ol>{rows}</ol></details>"
        )
    out.append("</div>")
    return "".join(out)


def _net_item(net: Net) -> str:
    low = ' class="low"' if net.confidence < LOW_CONFIDENCE else ""
    name = escape(net_label(net))
    return (
        f'<li{low} data-net="{escape(net.id)}">'
        f'<span class="swatch" style="background:{_color(net.id)}"></span>'
        f'<span class="n" title="{name}">{name}</span>'
        f'<span class="c">{len(net.pins)} · {net.confidence:.2f}</span></li>'
    )


def _page(result: PageResult, marks: str, picture: str | None = None) -> str:
    page, scene = result.page, result.scene
    out = [
        f"<section><h2>Page {page.number}{' · ' + escape(scene.path) if scene.path else ''}</h2>",
        f'<svg viewBox="0 0 {page.width:.1f} {page.height:.1f}" role="img" '
        f'aria-label="Page {page.number}">',
    ]
    if picture:  # the page as printed shows the drawing; what was read goes over it
        out.append(
            f'<image class="printed" href="{escape(picture)}" x="0" y="0" width="{page.width:.2f}" '
            f'height="{page.height:.2f}" preserveAspectRatio="none"/>'
        )
    else:
        for shape in scene.shapes:
            points = " ".join(f"{x:.2f},{y:.2f}" for x, y in shape.points)
            out.append(f'<polyline class="ink" stroke-width="0.15" points="{points}"/>')
        for text in page.texts:
            if not text.visible:
                continue
            x, y = svg.baseline_start(text)
            rotate = f' transform="rotate({-text.angle:.1f} {x:.2f} {y:.2f})"' if text.angle else ""
            out.append(
                f'<text class="txt" x="{x:.2f}" y="{y:.2f}" font-size="{text.size:.2f}"{rotate}>'
                f"{escape(text.text)}</text>"
            )
    out.append(f'<g class="read">\n{marks}\n</g>\n</svg></section>')
    return "\n".join(out)


def _marks(
    result: PageResult, wire_nets: dict, net_of_pin: dict, nets: dict[str, Net], todo: list
) -> str:
    page, scene, out = result.page, result.scene, []
    for i, ((ax, ay), (bx, by)) in enumerate(scene.wires):
        net = wire_nets.get((page.number, i))
        color = _color(net) if net else "var(--ink)"
        attr = f' data-net="{escape(net)}"' if net else ""
        title = f"<title>{escape(nets[net].name or net)}</title>" if net else ""
        out.append(
            f'<line{attr} x1="{ax:.2f}" y1="{ay:.2f}" x2="{bx:.2f}" y2="{by:.2f}" '
            f'stroke="{color}" stroke-width="0.35">{title}</line>'
        )
    for symbol in result.symbols:
        if symbol.power:
            continue
        for pin in symbol.pins:
            x, y = pin.at
            if pin.number is None:
                out.append(f'<circle class="unnumbered" cx="{x:.2f}" cy="{y:.2f}" r="1.2"/>')
                continue
            net = net_of_pin.get((symbol.ref, pin.number))
            if not net:
                continue
            out.append(
                f'<circle data-net="{escape(net)}" cx="{x:.2f}" cy="{y:.2f}" r="0.5" '
                f'fill="{_color(net)}"><title>{escape(symbol.ref)}.{escape(pin.number)}</title></circle>'
            )
            if nets[net].confidence < LOW_CONFIDENCE:
                out.append(
                    f'<circle class="low" data-net="{escape(net)}" '
                    f'cx="{x:.2f}" cy="{y:.2f}" r="1.2"/>'
                )
    for item in todo:
        text = escape(ISSUE_TEXT.get(item["kind"], item["kind"]))
        guess = item["kind"] == "pin_number_guessed"
        for k, (on, (x, y)) in enumerate(item["spots"]):
            if on != page.number:
                continue
            mark = f' id="{item["id"]}"' if k == 0 else ""
            out.append(
                f'<circle{mark} class="mark {"guess" if guess else "unnumbered"}" '
                f'cx="{x:.2f}" cy="{y:.2f}" r="{1.6 if guess else 0.8}">'
                f"<title>{text}</title></circle>"
            )
    return "\n".join(out)


def hue(net_id: str) -> float:
    """A stable, well-spread hue for each net, in degrees."""
    try:
        value = (int(net_id[1:]) * 137.508) % 360
        if math.isfinite(value):
            return value
    except (ValueError, OverflowError):
        pass
    return (zlib.crc32(net_id.encode("utf-8")) * 137.508) % 360


def _color(net_id: str) -> str:
    return f"hsl({hue(net_id):.0f} 70% 42%)"
