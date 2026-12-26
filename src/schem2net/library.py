"""Part libraries: the pins of each symbol, read from KiCad's symbol libraries.

A PDF often leaves pin numbers out. ICs are drawn with pin names and hidden numbers, and
pins stacked on one another, such as an FPGA's hundred ground balls under one drawn
pin, show one number at most. The symbol library has them all. Libraries are indexed
once (`schem2net index-library DIR -o FOLDER`) into a folder that a reading is then
pointed at; a part whose value names a symbol there is checked against the pins drawn
before any number is taken from it (see `resolve`).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import zlib
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING
from xml.etree import ElementTree

from pydantic import FiniteFloat, NonNegativeInt, TypeAdapter, ValidationError

from schem2net import sexpr
from schem2net.files import write_bytes
from schem2net.geometry import GridIndex, grown

if TYPE_CHECKING:
    from schem2net.primitives import Text
    from schem2net.scene import Scene
    from schem2net.symbols import Pin, Symbol


@dataclass(frozen=True, slots=True)
class LibPin:
    number: str
    name: str
    unit: int  # 0: drawn in every unit
    at: tuple[float, float]
    hidden: bool


Library = dict[str, list[tuple[str, list[LibPin]]]]  # value -> (lib:symbol, pins)
_PinRow = tuple[str, str, NonNegativeInt, FiniteFloat, FiniteFloat, bool]
_INDEX_ROWS = TypeAdapter(dict[str, list[tuple[str, list[_PinRow]]]])


class InputError(ValueError):
    """An external library index cannot be read or has invalid pin records."""


def index(root: Path) -> Library:
    """Every symbol of the KiCad libraries under root, by its name in lower case.

    Reads a .kicad_sym file, a folder of .kicad_sym libraries, or a .kicad_symdir
    directory holding one file per symbol.
    """
    out: Library = defaultdict(list)
    libraries: dict[str, list[Path]] = defaultdict(list)
    for path in _files(root, ".kicad_sym"):
        lib = path.parent.stem if path.parent.suffix == ".kicad_symdir" else path.stem
        libraries[lib].append(path)
    for lib, paths in libraries.items():
        symbols: dict[str, sexpr.Node] = {}
        for path in paths:
            try:
                tree = sexpr.parse(path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            for node in sexpr.children(tree, "symbol"):
                if len(node) >= 2 and isinstance(node[1], str):
                    symbols[node[1]] = node
        for name in symbols:
            pins = _pins(name, symbols)
            if pins:
                out[name.lower()].append((f"{lib}:{name}", pins))
    return dict(out)


def index_eagle(root: Path) -> Library:
    """Every device of the Eagle libraries (.lbr) under root, by the values Eagle prints
    for it: its device set's name, filled in with technology and device, and any VALUE
    attribute. A gate is a unit; a pin's number is its first pad, as in a netlist."""
    out: Library = defaultdict(list)
    for path in _files(root, ".lbr"):
        try:
            tree = ElementTree.parse(path).getroot()
        except ElementTree.ParseError:
            continue
        for library in tree.iter("library"):
            symbols = {s.get("name"): s for s in library.iter("symbol")}
            for deviceset in library.iter("deviceset"):
                for device, keys, pins in _devices(deviceset, symbols):
                    name = f"{path.stem}:{deviceset.get('name')}{device}"
                    for key in keys:
                        out[key.lower()].append((name, pins))
    return dict(out)


def _files(root: Path, suffix: str) -> list[Path]:
    if root.is_file():
        return [root] if root.name.lower().endswith(suffix) else []
    return sorted(
        Path(folder) / name
        for folder, _, names in os.walk(root)
        for name in names
        if name.lower().endswith(suffix)
    )


def _devices(deviceset, symbols):
    gates = list(deviceset.iter("gate"))
    letters = all(len(g.get("name", "")) == 1 and g.get("name").isalpha() for g in gates)
    units = {
        g.get("name"): ord(g.get("name").upper()) - ord("A") + 1 if letters else k
        for k, g in enumerate(gates, 1)
    }
    base = deviceset.get("name", "")
    for device in deviceset.iter("device"):
        pads = {
            (c.get("gate"), c.get("pin")): c.get("pad", "").split()[0]
            for c in device.iter("connect")
            if c.get("pad", "").strip()
        }
        pins = []
        for gate in gates:
            symbol = symbols.get(gate.get("symbol"))
            if symbol is None:
                continue
            for pin in symbol.iter("pin"):
                name = pin.get("name", "")
                pins.append(
                    LibPin(
                        number=pads.get((gate.get("name"), name), name),
                        name=name.split("@")[0],
                        unit=units[gate.get("name")] if len(gates) > 1 else 0,
                        at=(
                            round(float(pin.get("x") or 0), 2),
                            round(float(pin.get("y") or 0), 2),
                        ),
                        hidden=False,
                    )
                )
        if not pins:
            continue
        keys = {base.replace("*", "").replace("?", "")}
        for technology in device.iter("technology"):
            full = base.replace("*", technology.get("name", ""))
            dev = device.get("name", "")
            keys.add(full.replace("?", dev) if "?" in full else full + dev)
            keys |= {
                a.get("value", "") for a in technology.iter("attribute") if a.get("name") == "VALUE"
            }
        yield device.get("name", ""), {k for k in keys if k}, pins


def _pins(name: str, symbols: dict[str, sexpr.Node], depth: int = 0) -> list[LibPin]:
    node = symbols[name]
    parent = sexpr.value(node, "extends")
    if parent is not None:  # a derived symbol is drawn as its parent
        return _pins(parent, symbols, depth + 1) if parent in symbols and depth < 8 else []
    pins = []
    for unit in sexpr.children(node, "symbol"):
        if len(unit) < 2 or not isinstance(unit[1], str):
            continue
        number, style = _unit(unit[1])
        if style == 2:  # the alternate body style draws the same pins again
            continue
        for pin in sexpr.children(unit, "pin"):
            at = sexpr.child(pin, "at")
            hide = sexpr.child(pin, "hide")
            pins.append(
                LibPin(
                    number=_text(pin, "number"),
                    name=_text(pin, "name"),
                    unit=number,
                    at=_coords(at),
                    hidden="hide" in pin[1:] or (hide is not None and hide[1:] != ["no"]),
                )
            )
    return pins


def _coords(at: sexpr.Node | None) -> tuple[float, float]:
    if not at or len(at) < 3:
        return (0.0, 0.0)
    try:
        return (round(float(at[1]), 2), round(float(at[2]), 2))
    except (TypeError, ValueError):
        return (0.0, 0.0)


def _unit(name: str) -> tuple[int, int]:
    """The unit and body style of a unit's drawing, from its name: SYMBOL_unit_style."""
    try:
        *_, unit, style = name.rsplit("_", 2)
        return int(unit), int(style)
    except ValueError:
        return 0, 1


def _text(pin: sexpr.Node, head: str) -> str:
    node = sexpr.child(pin, head)
    return node[1] if node and len(node) > 1 and isinstance(node[1], str) else ""


def save(library: Library, path: Path) -> None:
    rows = {
        key: [
            [symbol, [[p.number, p.name, p.unit, *p.at, p.hidden] for p in pins]]
            for symbol, pins in entries
        ]
        for key, entries in library.items()
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(rows, separators=(",", ":")).encode("utf-8")
    write_bytes(path, gzip.compress(data, mtime=0))


def path(folder: Path, kind: str = "kicad") -> Path:
    """Where the index of a kind of library is kept in a folder of them."""
    return Path(folder) / f"{kind}-symbols.json.gz"


def fingerprint(folder: Path | None, kind: str = "kicad") -> str | None:
    """Which index a design was read with, as its file name and the start of its hash, so
    two readings of one PDF that differ can be told apart; None where none was used."""
    try:
        return _fingerprint(*entry) if (entry := _indexed_file(folder, kind)) else None
    except TimeoutError:
        raise
    except OSError as exc:
        raise InputError(f"{path(folder, kind)}: cannot read library index ({exc})") from None


@lru_cache(maxsize=16)
def _fingerprint(index: Path, stamp: tuple[int, ...]) -> str:
    return f"{index.name} {hashlib.sha256(index.read_bytes()).hexdigest()[:12]}"


def load(folder: Path | None, kind: str = "kicad") -> Library:
    """The indexed library of a kind in a folder, or an empty one where there is none."""
    return read(folder, kind)[0]


def read(folder: Path | None, kind: str = "kicad") -> tuple[Library, str | None]:
    """Pins and their fingerprint from the same index bytes, or an empty snapshot."""
    try:
        return _load(*entry) if (entry := _indexed_file(folder, kind)) else ({}, None)
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        field = ".".join(map(str, error["loc"])) or "JSON"
        raise InputError(
            f"{path(folder, kind)}: invalid library index ({field}: {error['msg']})"
        ) from None
    except TimeoutError:
        raise  # the extraction budget reports this as a netlist construction timeout
    except (OSError, EOFError, zlib.error) as exc:
        raise InputError(f"{path(folder, kind)}: cannot read library index ({exc})") from None


def _indexed_file(folder: Path | None, kind: str) -> tuple[Path, tuple[int, ...]] | None:
    """Key cached reads by file identity as well as size and nanosecond timestamps."""
    if folder is None:
        return None
    index = path(folder, kind).absolute()
    try:
        info = index.stat()
    except FileNotFoundError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    return index, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=16)
def _load(index: Path, stamp: tuple[int, ...]) -> tuple[Library, str]:
    data = index.read_bytes()
    rows = _INDEX_ROWS.validate_json(gzip.decompress(data), strict=True)
    parts = {
        key: [
            (symbol, [LibPin(n, nm, u, (x, y), h) for n, nm, u, x, y, h in pins])
            for symbol, pins in entries
        ]
        for key, entries in rows.items()
    }
    return parts, f"{index.name} {hashlib.sha256(data).hexdigest()[:12]}"


# The eight ways a symbol can be turned and mirrored, as (a, b, c, d) in
# x' = a x + b y, y' = c x + d y. Libraries count y upwards, pages downwards.
ORIENTATIONS = (
    (1, 0, 0, -1),
    (0, 1, 1, 0),
    (-1, 0, 0, 1),
    (0, -1, -1, 0),
    (-1, 0, 0, -1),
    (0, -1, 1, 0),
    (1, 0, 0, 1),
    (0, 1, -1, 0),
)
TOUCH = 0.05  # mm between a drawn pin end and the library's
CELL = 1.0  # mm, of the grid used to look pin ends up
COVER = 0.8  # share of a unit's shown pins that must be drawn
RENUMBERED = 0.1  # share of the numbers read that may differ from the library's
NEAR = 5.0  # mm around a part searched for texts that name it
MIN_NAME = 5  # characters of a part number that tell it from others
MIN_PINOUT = 8  # named pins that tell a part by its pinout
NUMBER_REACH = 6.0  # mm from a pin's tip to its number
MIN_SHAPE = 3  # pins that make a part's shape tell it from others


# Kinds whose pads depend on the package, which a drawing does not show, so that only
# the names of pins are taken from them.
BY_NAME = {"eagle"}


def resolve(
    symbols: list[Symbol], library: Library, by_name: bool = False, texts: list[Text] = ()
) -> int:
    """Resolve the pins of parts whose value names a library symbol, and add the pins
    stacked under them. Returns how many pins gained a number or name.

    The symbol is placed over the drawing: every drawn pin end must meet a library pin
    end, in one of the unit's eight orientations, and the numbers and names already read
    must agree, but for a few the designer renumbered, which keep their own. Only a fit
    that leaves no doubt is used. A symbol redrawn since the design no longer fits; if
    every number read is still its own, the hidden pins stacked under them are added.

    By name, or where the library's packages number the pins apart, the pins read with
    neither number nor name are given the names of the library's pins, and nothing else.

    The part is looked up by its value, and failing that by the texts printed around
    it, as a value may have been read wrongly; two pins say too little to go on then.
    Where neither is in the library, a name that the value extends, or that extends the
    value, serves if its symbol lies over the drawing.
    """
    index = GridIndex(cell=5.0, boxes=(t.bbox for t in texts))
    gained = 0
    for symbol in symbols:
        if symbol.power or not symbol.pins:
            continue
        unit = _unit_number(symbol.unit)
        value = (symbol.value or "").strip().lower()
        entries = library.get(value, [])
        placed = [f for entry in entries for f in _fits(symbol, entry[1], unit)]
        if not placed and len(symbol.pins) >= MIN_SHAPE:
            box = grown(symbol.bbox, NEAR)
            keys = {texts[k].text.strip().lower() for k in index.within(box)}
            others = [e for key in sorted(keys) for e in library.get(key, ())]
            placed = [f for entry in others for f in _fits(symbol, entry[1], unit)]
            entries = others if placed else entries
        # Relations of one part share an outline and number it apart: a number must agree.
        numbered = len(symbol.pins) >= MIN_SHAPE and any(p.number for p in symbol.pins)
        if not entries and not by_name and numbered:
            entries = [e for name in _alike(value, library) for e in library[name]]
            placed = [f for entry in entries for f in _fits(symbol, entry[1], unit)]
            # A module may take its chip's name, and number its own few pins as the chip does.
            entries = entries if placed else []
        if not entries:
            continue
        named = by_name
        fits = {_numbering(f, by_name=named) for f in placed}
        if not fits and not named:
            fits = {_stacked(symbol, entry[1], unit) for entry in entries} - {None}
        elif len(fits) > 1 and not named:
            # Packages of one part number its pins apart; the pins' names still hold.
            named = True
            fits = {_numbering(f, by_name=True) for f in placed}
        if len(fits) != 1:
            continue
        numbering = fits.pop()
        for pin, numbers in zip(list(symbol.pins), numbering, strict=True):
            if named:
                if not pin.number and not pin.name and len(numbers) == 1:
                    pin.name = numbers[0]
                    pin.how = "library"
                    gained += 1
                continue
            if not numbers:
                continue
            first = pin.number if pin.number in numbers else numbers[0]
            gained += pin.number != first
            if pin.number != first or pin.how not in ("read", "row"):
                pin.how = "library"
            pin.number = first
            for number in numbers:
                if number != first:
                    symbol.pins.append(replace(pin, number=number, how="library"))
                    gained += 1
    return gained


def recognise(pages: list[tuple[Scene, list[Symbol]]], library: Library) -> int:
    """Add the hidden pins of parts whose printed pinout is a library part's, whatever they
    are called and however their symbol is drawn: every pin that shows a name has the
    library's name for its number, and there are enough of them to tell the part by. An
    unseen pin is under the one pin seen that has its name. One pin alone unseen may be the
    pad below another package of the chip, and is left. Returns how many were added."""
    seen: dict[str, dict[str, tuple[Symbol, Pin, str]]] = defaultdict(dict)
    for scene, symbols in pages if library else ():
        numbers = [t for t in scene.pin_numbers if t.seq in scene.name_of]
        index = GridIndex(cell=5.0, boxes=(t.bbox for t in numbers))
        for symbol in symbols:
            for pin in symbol.pins if symbol.ref else ():
                spot = (*pin.at, *pin.at)
                names = {
                    scene.name_of[numbers[k].seq]
                    for k in index.within(grown(spot, NUMBER_REACH))
                    if numbers[k].text.strip() == pin.number
                }
                if pin.number:
                    name = _plain(names.pop()) if len(names) == 1 else ""
                    seen[symbol.ref][pin.number] = symbol, pin, name
    pinouts = {
        ref: {number: name for number, (_, _, name) in pins.items() if name not in ("", number)}
        for ref, pins in seen.items()
    }
    pinouts = {ref: pinout for ref, pinout in pinouts.items() if len(pinout) >= MIN_PINOUT}
    probes: dict[tuple[str, str], list[str]] = defaultdict(list)
    for ref, pinout in pinouts.items():
        probes[next(iter(pinout.items()))].append(ref)
    found: dict[str, set[tuple[tuple[str, str], ...]]] = defaultdict(set)
    for entries in library.values() if probes else ():
        for _, pins in entries:
            refs = [r for p in pins for r in probes.get((p.number, _plain(p.name)), ())]
            named = {p.number: _plain(p.name) for p in pins} if refs else {}
            for ref in refs:
                if seen[ref].keys() <= named.keys() and pinouts[ref].items() <= named.items():
                    found[ref].add(_under_names(named, seen[ref].keys()))
    gained = 0
    for ref, hidden in found.items():
        if len(hidden) != 1:
            continue
        for number, carrier in hidden.pop():
            symbol, pin, _ = seen[ref][carrier]
            symbol.pins.append(replace(pin, number=number, how="library"))
            gained += 1
    return gained


def _under_names(named: dict[str, str], seen: Collection[str]) -> tuple[tuple[str, str], ...]:
    """Each number of a part that is not seen, with the only one seen of the same name."""
    unseen = sorted(named.keys() - seen)
    if len(unseen) < 2:
        return ()
    carriers: dict[str, list[str]] = defaultdict(list)
    for number in seen:
        carriers[named[number]].append(number)
    return tuple(
        (number, carriers[named[number]][0])
        for number in unseen
        if named[number] and len(carriers[named[number]]) == 1
    )


@lru_cache(maxsize=100_000)
def _plain(name: str) -> str:
    """A pin's name without its marks: V_{DD} as VDD, ~{RESET} as RESET."""
    return re.sub(r"[^A-Z0-9+\-/]", "", name.upper())


def _alike(value: str, library: Library) -> list[str]:
    """The longest of the library's names that a part number runs on from, as an order code
    does with its package or memory size, and the names that run on from it."""
    if len(value) < MIN_NAME:
        return []
    shorter = (value[:n] for n in range(len(value) - 1, MIN_NAME - 1, -1))
    longest = next((name for name in shorter if name in library), None)
    return [longest] * bool(longest) + [name for name in library if name.startswith(value)]


def _fits(symbol: Symbol, pins: list[LibPin], unit: int | None):
    """For each way a unit of the library symbol lies over the drawn one, the library
    pins under each drawn pin end; none under a pin whose number disagrees. A unit
    named on the drawing is the only one tried."""
    units = sorted({p.unit for p in pins} - {0}) or [0]
    if unit is not None:
        units = [unit]
    tips = [p.at for p in symbol.pins]
    labels = [p.number for p in symbol.pins]
    labelled = [k for k, label in enumerate(labels) if label]
    allowed = int(RENUMBERED * len(labelled))
    for unit in units:
        mine = [p for p in pins if p.unit in (unit, 0)]
        for a, b, c, d in ORIENTATIONS:
            placed: dict[tuple[float, float], list[LibPin]] = defaultdict(list)
            for p in mine:
                x, y = p.at
                placed[(a * x + b * y, c * x + d * y)].append(p)
            shown = {spot for spot, ps in placed.items() if not all(p.hidden for p in ps)}
            if len(placed) < len(tips):
                continue
            index: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
            for spot in placed:
                index[_key(*spot)].append(spot)
            for anchor in labelled[: allowed + 1] or [0]:
                for spot, under in placed.items():
                    if labels[anchor] and not _agrees(labels[anchor], under):
                        continue
                    dx, dy = tips[anchor][0] - spot[0], tips[anchor][1] - spot[1]
                    found, wrong = [], 0
                    for (x, y), label in zip(tips, labels, strict=True):
                        at = _near(index, x - dx, y - dy)
                        if at is None:
                            break
                        if label and not _agrees(label, placed[at]):
                            wrong += 1
                            at = None
                        found.append(at)
                    else:
                        # The drawing shows the unit: most of its pins, none twice.
                        spots = [at for at in found if at is not None]
                        if (
                            wrong <= allowed
                            and len(set(spots)) == len(spots)
                            and len(found) >= COVER * len(shown)
                        ):
                            yield [placed[at] if at else [] for at in found]


def _stacked(
    symbol: Symbol, pins: list[LibPin], unit: int | None = None
) -> tuple[tuple[str, ...], ...] | None:
    """For a symbol that no longer fits, the numbers of the hidden pins of the same name
    stacked under each drawn pin, when every drawn pin's number is the library's."""
    numbers = [p.number for p in symbol.pins]
    if unit is not None:
        pins = [p for p in pins if p.unit in (0, unit)]
    by_number = {p.number: p for p in pins}
    if not numbers or any(n not in by_number for n in numbers):
        return None
    out = []
    for number in numbers:
        pin = by_number[number]
        under = [
            p.number
            for p in pins
            if p.unit == pin.unit and p.at == pin.at and p.name == pin.name and p.hidden
        ]
        out.append(tuple(sorted({number, *under})))
    return tuple(out)


def _unit_number(unit: str | None) -> int | None:
    """Lettered units, or numbered gates as G$2, .2 and -2."""
    if unit and len(unit) == 1 and "A" <= unit <= "Z":
        return ord(unit) - ord("A") + 1
    if unit and (match := re.fullmatch(r"(?:G\$?|[.-])?([1-9]\d*)", unit)):
        return int(match[1])
    return None


def _key(x: float, y: float) -> tuple[int, int]:
    return round(x / CELL), round(y / CELL)


def _near(index, x: float, y: float) -> tuple[float, float] | None:
    kx, ky = _key(x, y)
    for i in (kx - 1, kx, kx + 1):
        for j in (ky - 1, ky, ky + 1):
            for spot in index.get((i, j), ()):
                if abs(spot[0] - x) < TOUCH and abs(spot[1] - y) < TOUCH:
                    return spot
    return None


def _agrees(label: str, pins: list[LibPin]) -> bool:
    return any(label in (p.number, p.name) for p in pins)


def _numbering(under: list[list[LibPin]], by_name: bool = False) -> tuple[tuple[str, ...], ...]:
    """The numbers, or names, under each drawn pin; none where the drawing numbers it
    otherwise."""
    return tuple(tuple(sorted({p.name if by_name else p.number for p in ps})) for ps in under)
