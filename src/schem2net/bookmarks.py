"""What a PDF carries in its bookmarks.

Altium's Smart PDF export can include net information: a "Components" list,
and a "Nets" list in which every net has a "Pins" entry listing pins as
REF-PIN, such as C1-2. When it is there it is exact, so it is used as is.

KiCad's lists the symbols of each page, each bookmark named by the designator, shown on
the page or not, and leading to the box of the symbol with its texts.
"""

import re
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
from pypdfium2 import raw

from schem2net.ir import Component, Design, Evidence, Net, Pin, Source
from schem2net.pdf import rect_bbox
from schem2net.primitives import BBox


@dataclass
class _Node:
    title: str
    children: list["_Node"] = field(default_factory=list)


BLOCK = re.compile(r"(.+) \[[^\]]+\]")  # an instance and its schematic: MCU Module [MCU]
SHEET = re.compile(r"P\d+: ")


def read(file: str | Path, source: Source) -> Design | None:
    """The netlist in the file's bookmarks, or None if it has none."""
    pdf = pdfium.PdfDocument(file)
    try:
        outline = [(item.level, item.get_title()) for item in pdf.get_toc(max_depth=32)]
    finally:
        pdf.close()
    return from_outline(outline, source)


def blocks(file: str | Path) -> dict[int, str]:
    """The hierarchical block each page is of, by page index, from OrCAD's design hierarchy:
    `Root [DEMO] > P2: Diagram > MCU Module [MCU] > P5: MCU`: the outermost, as blocks inside
    it meet on its own pages. Pages of the root are left out."""
    with closing(pdfium.PdfDocument(file)) as pdf:
        outline = [
            (item.level, item.get_title(), dest.get_index() if (dest := item.get_dest()) else None)
            for item in pdf.get_toc(max_depth=32)
        ]
    return blocks_from_outline(outline)


def blocks_from_outline(outline: list[tuple[int, str, int | None]]) -> dict[int, str]:
    if not outline or outline[0][1] != "Design Hierarchy":
        return {}
    found, above = {}, []  # the blocks above: level, name
    for level, title, page in outline[1:]:
        while above and above[-1][0] >= level:
            above.pop()
        if block := BLOCK.fullmatch(title):
            above.append((level, block[1]))
        elif page is not None and SHEET.match(title) and len(above) > 1:
            found[page] = above[1][1]
    return found


def marks(
    file: str | Path, to_mm: list[tuple[float, ...] | None]
) -> dict[int, list[tuple[str, BBox]]]:
    """The names and boxes, in millimetres from a page's top left, of KiCad's list of
    symbols, by page index: the ends of the tree that lead to a box, below a page's
    bookmark and its group's, as `Root (Page 1) > Symbols > R1`. `to_mm` holds each
    page's matrix from the file's points; a page without one, not read, gets no names."""
    found: dict[int, list[tuple[str, BBox]]] = {}
    with closing(pdfium.PdfDocument(file)) as pdf:
        for item in pdf.get_toc(max_depth=32):
            dest = None if item.level < 2 or item.get_count() else item.get_dest()
            index = dest.get_index() if dest else None
            view, at = dest.get_view() if dest else (None, [])
            if view != raw.PDFDEST_VIEW_FITR or len(at) != 4:
                continue
            if index is not None and index < len(to_mm) and to_mm[index]:
                box = rect_bbox(to_mm[index], *at)
                found.setdefault(index, []).append((item.get_title(), box))
    return found


def from_outline(outline: Iterable[tuple[int, str]], source: Source) -> Design | None:
    """The netlist in a bookmark outline given as (level, title) pairs."""
    tree = _tree(outline)
    # A part left without a designator is listed too, under no name to know it by.
    refs = {c.title for node in _find(tree, "Components") for c in node.children if c.title}
    members: dict[str, set[tuple[str, str]]] = {}
    for nets in _find(tree, "Nets"):
        for net in nets.children:
            for pins in (c for c in net.children if c.title == "Pins"):
                for pin in pins.children:
                    split = _split(pin.title, refs)
                    if split:
                        members.setdefault(net.title, set()).add(split)
    if not members:
        return None

    parts: dict[str, list[str]] = {ref: [] for ref in refs}
    for pins in members.values():
        for ref, num in pins:
            parts.setdefault(ref, []).append(num)
    components = [
        Component(ref=ref, pins=[Pin(num=n) for n in sorted(set(nums))])
        for ref, nums in sorted(parts.items())
    ]
    nets = [
        Net(
            id=f"n{i}",
            name=name,
            names_seen=[name],
            pins=sorted(pins),
            evidence=[Evidence(type="bookmarks", count=len(pins))],
        )
        for i, (name, pins) in enumerate(sorted(members.items()), 1)
    ]
    return Design(source=source, components=components, nets=nets)


def _tree(outline: Iterable[tuple[int, str]]) -> _Node:
    root = _Node("")
    stack = [(-1, root)]
    for level, title in outline:
        node = _Node(title)
        while stack[-1][0] >= level:
            stack.pop()
        stack[-1][1].children.append(node)
        stack.append((level, node))
    return root


def _find(node: _Node, title: str):
    for child in node.children:
        if child.title == title:
            yield child
        else:
            yield from _find(child, title)


def _split(text: str, refs: set[str]) -> tuple[str, str] | None:
    """Split "C1-2" into designator and pin, preferring a known designator."""
    # Try the longest prefix first without scanning every component for every pin.
    end = text.rfind("-")
    while end != -1:
        ref = text[:end]
        if ref in refs:
            return ref, text[end + 1 :]
        end = text.rfind("-", 0, end)
    ref, _, pin = text.partition("-")
    return (ref, pin) if ref and pin else None
