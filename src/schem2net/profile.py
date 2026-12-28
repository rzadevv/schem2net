"""Generator profiles: the drawing conventions of one EDA tool, stored as data."""

import tomllib
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path

import numpy as np

from schem2net.primitives import Color

_learned: Path | None = None  # a folder of learned files read in place of the shipped ones


def use_learned(folder: Path | None) -> None:
    """Read every learned file from this folder, as the bench does with models learned
    without the design it reads; None goes back to the shipped ones."""
    global _learned
    _learned = folder


def learned_file(name: str):
    """A learned file of profiles/, or of the folder set with use_learned."""
    if _learned is not None:
        return _learned / name
    return font_file(name)


def font_file(name: str):
    """A file of profiles/ that is not learned: a table built from a font itself."""
    return resources.files("schem2net").joinpath("profiles", name)


def learned_arrays(path) -> dict[str, np.ndarray]:
    """The arrays of a learned .npz file; none where it was not learned."""
    return _arrays(path) if path.is_file() else {}


@cache
def _arrays(path) -> dict[str, np.ndarray]:
    with path.open("rb") as f:
        return dict(np.load(f))


@dataclass(frozen=True)
class Profile:
    name: str
    colors: dict[str, frozenset[Color]]
    pin_max_width: float
    pin_min_length: float
    # Of its colours, those of parts converted from other tools: no sign of this one.
    converted: frozenset[Color] = frozenset()
    pin_numbers_above: bool = False
    pin_numbers_overhang: bool = False  # a number may overhang the tip of a short pin
    pins_in_order: bool = False  # a part's pins are drawn in the order of their numbers
    # By a two-pin part's letters, whether its pin 1 is drawn "first" or "last".
    pin_one_drawn: dict[str, str] = field(default_factory=dict)
    hidden_pin_one_at_bottom: bool = False
    pins_of_one_width: bool = False  # every pin on a page is drawn as thin as the others
    pins_at_body_edge: bool = False
    pinless_at_body_edge: bool = False  # only parts drawn with no pin line at all
    flags_on_pins: bool = False  # port flags may sit straight on a pin's tip
    symbols_in_pieces: bool = False  # symbols drawn as separate lines, as ground bars
    black_to_scale: bool = False  # a shrunk black print's roles are told at true size
    lines_in_pieces: bool = False  # outlines printed one line at a time
    pin_name_gap: float = 1.5  # mm between a pin's inner end and its name
    diode_pin_one_is_anode: bool = False
    diode_pin_names: tuple[str, ...] = ()  # cathode and anode pads, where named so
    diode_ends_vary: bool = False  # libraries number a diode, an LED most of all, either way
    plus_pin_names: tuple[str, ...] = ()  # pads of a part with a + by one, where named so
    pads_turn_from_two: bool = False  # a three-pad jumper that shows its 2: 3 follows in turn
    pin_numbers_have_digits: bool = False  # a text with no digit by a pin is its name
    dotted_units: bool = False  # units are written U3.1; elsewhere a dot is in the name
    learned_grouping: bool = False  # groups split where the learned model links nothing
    # A transistor's pads by role, for each package a part's value may name, as
    # SOT23 = { G = "1", S = "2", D = "3" }; none known yet.
    pin_roles: dict[str, dict[str, str]] = field(default_factory=dict)
    # The usual pads by role, for a transistor whose value names none of those packages.
    role_pads: dict[str, str] = field(default_factory=dict)
    pin_library: str | None = None  # symbol library that numbers the pins left unnumbered
    fields_follow_symbol: bool = False
    pins_after_fields: bool = False  # each symbol's pins are drawn after its texts
    labels_follow_flags: bool = False  # each flag's name, in the label colour, follows it
    drawn_by_part: bool = False  # each part drawn whole, with designators between parts
    designator_first: bool = False
    inks_by_order: bool = False  # what is drawn after what tells the inks of a theme apart
    pin_names_first: bool = False  # each pin's name is drawn right before its number
    bars_follow_labels: bool = False  # the bar over a label is drawn right after it
    value_before_designator: bool = False  # each part's value is drawn right before its designator
    names_by_layer: bool = False  # all part names drawn together, and all values
    wires_drawn_together: bool = False
    thick_wires_are_buses: bool = False
    wire_grids: tuple[float, ...] = ()  # mm; usual grids of wire ends, standard first
    grid_agreement: float = 0.0  # a scale needs this agreement with the grid, where more than usual
    page_scale: float | None = None  # the exporter's fixed scale, where it has one
    infer_wire_colour: bool = False
    designators_in_any_colour: bool = False
    designators_in_pin_colour: bool = False
    designators_outside: bool = False  # the libraries place designators outside the body
    labels_span_pages: bool = False
    ports_apart: bool = False  # a port and a net label of one name are two nets
    off_sheet_connectors: bool = False  # nets named at double chevrons, on every sheet
    power_pins_without_length: bool = False  # a power symbol draws no pin
    names_case_blind: bool = False  # net names differing only in case are one net
    labels_in_outlines: bool = False
    labels_on_wires: bool = False  # a field-coloured name laid along a wire is its label
    labels_hang: bool = False  # an upright label turned to stay readable hangs from its wire
    labels_show_sheet: bool = False  # "NAME/2": the sheet the net goes on to
    one_name_per_net: bool = False  # two different labels on one net: something is misread
    text_font: str | None = None
    attribute_texts: str | None = None  # printed library attributes, which name nothing
    texts_by_shape: bool = True  # texts in colours of no role take a role learned from shape
    not_power_nets: frozenset[str] = frozenset()
    power_names_in_labels: bool = False
    label_name_gap: float | None = None  # mm from a flag to its name in the label colour
    power_name_gap: float | None = None  # mm from a power symbol to its name
    unnamed_ground: str | None = None
    ground_signs: dict[str, str] = field(default_factory=dict)  # hidden names, by sign
    ground_stems: bool = False  # the unnamed ground's sign has a stem that reads as a pin
    sheet_file_prefix: str | None = None
    sheet_path_prefix: str | None = None
    sheet_file_suffixes: tuple[str, ...] = ()

    def is_(self, role: str, color: Color | None) -> bool:
        return color is not None and color in self.colors.get(role, frozenset())


# Roles a profile may give colours to.
COLOUR_ROLES = frozenset(
    {"wire", "bus", "pin", "symbol", "hier_label", "sheet_pin", "note", "local_label"}
    | {"global_label", "pin_number", "field", "designator", "label_anchor"}
)
COLOUR_TABLES = ("colors", "converted")
SECTIONS = ("pins", "order", "power", "sheets", "wires", "labels", "text", "page", "parts")


class _Table(dict):
    """A TOML table that keeps the keys read from it, so a misspelt one is caught."""

    def __init__(self, *args):
        super().__init__(*args)
        self.read: set[str] = set()

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)


def load(name: str) -> Profile:
    text = (
        resources.files("schem2net")
        .joinpath("profiles", f"{name}.toml")
        .read_text(encoding="utf-8")
    )
    return parse(name, tomllib.loads(text))


def parse(name: str, data: dict) -> Profile:
    """A profile from its TOML tables. A section, key or colour role it does not know is
    an error rather than a default quietly taken."""
    unknown = [f"[{k}]" for k in data.keys() - {*COLOUR_TABLES, *SECTIONS}]
    unknown += [f"colors.{role}" for role in data["colors"].keys() - COLOUR_ROLES]
    unknown += [f"converted.{r}" for r in data.get("converted", {}).keys() - data["colors"].keys()]
    own, converted = (
        {role: frozenset(map(tuple, values)) for role, values in data.get(k, {}).items()}
        for k in COLOUR_TABLES
    )
    tables = {k: _Table(data.get(k, {})) for k in SECTIONS}
    pins, order, power, sheets, wires, labels, text, page, parts = tables.values()
    profile = Profile(
        name=name,
        colors={role: own[role] | converted.get(role, frozenset()) for role in own},
        converted=frozenset().union(*converted.values()) - frozenset().union(*own.values()),
        pin_max_width=pins["max_width"],
        pin_min_length=pins["min_length"],
        pin_numbers_above=pins.get("numbers_above", False),
        pin_numbers_overhang=pins.get("numbers_overhang", False),
        pins_in_order=pins.get("in_order", False),
        pin_one_drawn=pins.get("one_drawn", {}),
        hidden_pin_one_at_bottom=pins.get("hidden_one_at_bottom", False),
        pins_of_one_width=pins.get("one_width", False),
        pins_at_body_edge=bool(pins.get("at_body_edge", False)),
        pinless_at_body_edge=pins.get("at_body_edge") == "pinless",
        flags_on_pins=pins.get("flags_on_tips", False),
        symbols_in_pieces=order.get("symbols_in_pieces", False),
        black_to_scale=wires.get("black_to_scale", False),
        lines_in_pieces=order.get("lines_in_pieces", False),
        pin_name_gap=pins.get("name_gap", 1.5),
        diode_pin_one_is_anode=pins.get("diode_one_is_anode", False),
        diode_pin_names=tuple(pins.get("diode_names", ())),
        diode_ends_vary=pins.get("diode_ends_vary", False),
        plus_pin_names=tuple(pins.get("plus_names", ())),
        pads_turn_from_two=pins.get("turn_from_two", False),
        pin_roles=pins.get("roles", {}),
        role_pads=pins.get("role_pads", {}),
        pin_numbers_have_digits=pins.get("numbers_have_digits", False),
        dotted_units=parts.get("dotted_units", False),
        learned_grouping=parts.get("grouping") == "learned",
        pin_library=pins.get("library"),
        fields_follow_symbol=order.get("fields_follow_symbol", False),
        pins_after_fields=order.get("pins_after_fields", False),
        labels_follow_flags=order.get("labels_follow_flags", False),
        drawn_by_part=order.get("by_part", False) or order.get("fields_follow_symbol", False),
        designator_first=order.get("designator_first", False),
        inks_by_order=order.get("inks_by_order", False),
        pin_names_first=order.get("pin_names_first", False),
        bars_follow_labels=order.get("bars_follow_labels", False),
        value_before_designator=order.get("value_before_designator", False),
        names_by_layer=order.get("names_by_layer", False),
        wires_drawn_together=order.get("wires_drawn_together", False),
        thick_wires_are_buses=wires.get("thick_are_buses", False),
        infer_wire_colour=wires.get("infer_colour", False),
        wire_grids=tuple(_listed(wires.get("grid", []))),
        grid_agreement=wires.get("grid_agreement", 0.0),
        page_scale=page.get("scale"),
        designators_in_any_colour=order.get("designators_in_any_colour", False),
        designators_in_pin_colour=order.get("designators_in_pin_colour", False),
        designators_outside=order.get("designators_outside", False),
        labels_span_pages=labels.get("span_pages", False),
        ports_apart=labels.get("ports_apart", False),
        off_sheet_connectors=labels.get("off_sheet_connectors", False),
        power_pins_without_length=power.get("pins_without_length", False),
        names_case_blind=labels.get("case_blind", False),
        labels_in_outlines=labels.get("in_outlines", False),
        labels_on_wires=labels.get("on_wires", False),
        labels_hang=labels.get("hang", False),
        labels_show_sheet=labels.get("sheet_reference", False),
        one_name_per_net=labels.get("one_name", False),
        text_font=text.get("font"),
        attribute_texts=text.get("attributes"),
        texts_by_shape=text.get("by_shape", True),
        not_power_nets=frozenset(power.get("not_nets", [])),
        power_names_in_labels=power.get("names_in_labels", False),
        label_name_gap=power.get("label_gap"),
        power_name_gap=power.get("name_gap"),
        unnamed_ground=power.get("unnamed_ground"),
        ground_signs=power.get("ground_signs", {}),
        ground_stems=power.get("ground_stems", False),
        sheet_file_prefix=sheets.get("file_prefix"),
        sheet_path_prefix=sheets.get("path_prefix"),
        sheet_file_suffixes=tuple(s.lower() for s in _listed(sheets.get("file_suffixes", []))),
    )
    unknown += [f"{k}.{key}" for k, table in tables.items() for key in table.keys() - table.read]
    if unknown:
        raise ValueError(f"profile {name}: unknown {', '.join(sorted(unknown))}")
    return profile


def _listed(value) -> list:
    return value if isinstance(value, list) else [value]
