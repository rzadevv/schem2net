"""Reference designators, such as R12 or U5A."""

import re

# Prefix, number, optional unit: "R12", "U5A", "SW_POWER0", "Bat+1", "U$4", Eagle's
# gates, as in "U2G1", and EasyEDA's numbered units, as in "U3.1".
REFDES = re.compile(r"^([A-Za-z][A-Za-z_+\-$]*?)(\d+)([A-Z]|G\$?\d+|\.[1-9])?$")
PIN_NAME = re.compile(r"^P\$\d+$")  # Eagle's own, for a pin given none; parts get U$1
DIELECTRIC = re.compile(r"^(C0G|[XYZ][4-9][LPRSTUV])$")  # of a capacitor, as X7R: EIA RS-198
TAPERED = re.compile(r"^[ABCW]\d+[KM]$")  # the value of a potentiometer, as A25K: its taper first
# OrCAD numbers the units of a part split over many sheets after a dash: "U4-18". Only
# after a usual prefix, as a library name such as XR22417-48 has the same form.
NUMBERED_UNIT = re.compile(r"^([A-Z]{1,3})(\d+)(-\d{1,2})$")
# Eagle writes a gate's own name after its part's: "IC1PORTA_L", "U5PWR", "BUS1-4". A
# digit further on is that of a part number, as in L78L05.
GATE = re.compile(r"^([A-Z]{1,5}\d+)([A-Z][A-Z_/]+|-\d{1,2})$")
# Names only a supply has, however long: 3V3, AVDD, +BATT, VIN1. VD1 and VT1 are parts.
SUPPLY_LIKE = re.compile(
    r"^[+-]|[+-]$|^\d|GND|V(CC|DD|EE|SS|BAT|BUS|IN|OUT)|\dV\d*$|^V(?![A-Z]{1,2}\d+$)"
)
# Some exporters insert a space between prefix and number ("TP 19", "SW 1").
SPACED_REF = re.compile(r"^([A-Z]{1,3})\s+(\d+)([A-Z])?$")
COMMON_PREFIXES = {
    "A", "BT", "C", "CN", "CON", "D", "DS", "F", "FB", "FD", "FID", "H", "IC", "J", "JP", "K",
    "L", "LCD", "LED", "LS", "M", "MH", "P", "Q", "R", "RN", "RV", "S", "SW", "T", "TH", "TP",
    "U", "VR", "X", "Y", "Z",
}  # fmt: skip
TWO_TERMINAL_PREFIXES = {"C", "F", "FB", "L", "R"}  # at most a few pins, as a choke has


def is_common_ref(text: str) -> bool:
    match = split_ref(text)
    # Eagle names parts it was given no prefix for "U$1", "C$2" and so on.
    return bool(match) and match.group(1).rstrip("$") in COMMON_PREFIXES


def number_gates(words: list[str]) -> dict[str, str]:
    """Gates called by a word, where a page shows others of the same part, written as
    Eagle writes gates it names itself: IC1PORTA and IC1PORTB as IC1G1 and IC1G2."""
    shown: dict[str, set[str]] = {}
    for word in words:
        match = GATE.match(word)
        if match or ((match := split_ref(word)) and match.group(3)):
            shown.setdefault(word[: match.start(match.lastindex)], set()).add(word)
    return {
        word: f"{ref}G{k}"
        for ref, gates in shown.items()
        if len(gates) > 1 and is_common_ref(ref)
        for k, word in enumerate(sorted(gates), 1)
        if (match := GATE.match(word)) and match.group(2)[0] != "-"
    }


def split_ref(text: str) -> re.Match | None:
    """The designator's prefix, number and unit, if it is one of a usual form."""
    numbered = NUMBERED_UNIT.match(text)
    if numbered and numbered.group(1) in COMMON_PREFIXES:
        return numbered
    match = REFDES.match(text)
    if match:
        return None if any(p.match(text) for p in (PIN_NAME, DIELECTRIC, TAPERED)) else match
    spaced = SPACED_REF.match(text.strip())
    if spaced and spaced.group(1) in COMMON_PREFIXES:
        return spaced
    return None


# A part value such as 100nF, 4.7uH, 10k or 0R, which is never a net name.
PART_VALUE = re.compile(r"^\d+([.,]\d+)?\s*[pnuμµmkKMG]?\s*(F|H|R|Ω|ohms?)?$")
# A part value followed by ratings/package specs (10uF/6.3V, 10k/1%, 100uF/16V/LOWESR/...)
SPEC_VALUE = re.compile(r"^\d+([.,]\d+)?\s*(?:[kKM]|[pnuμµmkKMG]?\s*(?:F|H|R|Ω|ohms?))/")
# A do-not-populate wrapper around a part value (NA(2.2uF), NA(0R), DNP(10k))
UNPOP_VALUE = re.compile(r"^(?:NA|DNP|NM|NC)\((.+)\)$", re.I)


def is_part_value(text: str) -> bool:
    """True for bare, rated/spec-suffixed, or DNP-wrapped component values and dielectrics."""
    s = text.strip()
    if not s:
        return False
    if PART_VALUE.match(s) or SPEC_VALUE.match(s) or DIELECTRIC.match(s):
        return True
    wrapped = UNPOP_VALUE.match(s)
    if wrapped:
        inner = wrapped.group(1).strip()
        return bool(PART_VALUE.match(inner) or SPEC_VALUE.match(inner))
    return False
