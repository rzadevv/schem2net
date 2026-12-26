"""Numbering pins from KiCad's symbol libraries."""

import hashlib
import os
from pathlib import Path

import pytest

from schem2net import export, fields, files, library, pipeline
from schem2net.ir import Design, Source
from schem2net.nets import Netlister
from schem2net.primitives import Text
from schem2net.scene import Scene
from schem2net.symbols import Pin, Symbol

from .conftest import KICAD_INK, resistor_page

CHIP = """(kicad_symbol_lib
  (version 20241209)
  (symbol "CHIP"
    (symbol "CHIP_1_1"
      (pin input line (at -7.62 2.54 0) (length 2.54) (name "IN") (number "1"))
      (pin power_in line (at 0 -7.62 90) (length 2.54) (name "GND") (number "2"))
      (pin passive line (at 0 -7.62 90) (length 2.54) (hide yes) (name "GND") (number "3"))
      (pin output line (at 7.62 2.54 180) (length 2.54) (name "OUT") (number "4"))
    )
    (symbol "CHIP_1_2"
      (pin input line (at -7.62 0 0) (length 2.54) (name "IN") (number "1"))
    )
  )
  (symbol "CHIP2" (extends "CHIP"))
  (symbol "LINK"
    (symbol "LINK_0_1"
      (pin passive line (at 0 3.81 270) (length 1.27) (name "~") (number "1"))
      (pin passive line (at 0 -3.81 90) (length 1.27) (name "~") (number "2"))
    )
  )
)
"""


def _library(tmp_path):
    (tmp_path / "Parts.kicad_sym").write_text(CHIP)
    return library.index(tmp_path)


def _pin(body, tip, number=None):
    return Pin(0, (body, tip), number)


def test_index_reads_units_hidden_pins_and_derived_symbols(tmp_path):
    parts = _library(tmp_path)
    name, pins = parts["chip"][0]
    assert name == "Parts:CHIP"
    # The alternate body style draws pin 1 again; it is left out.
    assert [(p.number, p.unit, p.hidden) for p in pins] == [
        ("1", 1, False),
        ("2", 1, False),
        ("3", 1, True),
        ("4", 1, False),
    ]
    assert [p.number for p in parts["chip2"][0][1]] == ["1", "2", "3", "4"]


def test_stacked_and_named_pins_take_their_numbers(tmp_path):
    """Drawn at (100, 50), y downwards: pin 1's number is shown, the ground pin only
    by its name, the output not at all. Pin 3 lies hidden under pin 2."""
    chip = Symbol([], (90, 40, 110, 60), value="CHIP")
    chip.pins = [
        _pin((95.08, 47.46), (92.38, 47.46), "1"),
        _pin((100, 55.08), (100, 57.62), "GND"),
        _pin((104.92, 47.46), (107.62, 47.46)),
    ]
    gained = library.resolve([chip], _library(tmp_path))

    assert sorted((p.number, p.at) for p in chip.pins) == [
        ("1", (92.38, 47.46)),
        ("2", (100, 57.62)),
        ("3", (100, 57.62)),
        ("4", (107.62, 47.46)),
    ]
    assert gained == 3


def test_a_number_the_library_disagrees_with_leaves_the_part_alone(tmp_path):
    chip = Symbol([], (90, 40, 110, 60), value="CHIP")
    chip.pins = [_pin((95.08, 47.46), (92.38, 47.46), "7"), _pin((100, 55.08), (100, 57.62))]
    assert library.resolve([chip], _library(tmp_path)) == 0
    assert [p.number for p in chip.pins] == ["7", None]


def test_a_part_that_fits_two_ways_is_left_unnumbered(tmp_path):
    """Turned half round, a two-pin part fits as well, with its numbers swapped."""
    link = Symbol([], (0, 0, 10, 10), value="LINK")
    link.pins = [_pin((5, 3.73), (5, 2.46)), _pin((5, 6.27), (5, 7.54))]
    assert library.resolve([link], _library(tmp_path)) == 0
    assert [p.number for p in link.pins] == [None, None]


def test_a_renumbered_pin_keeps_its_number_when_the_rest_fit(tmp_path):
    """The designer's copy calls the input 9; the drawing still fits the library."""
    lines = [
        f'(pin passive line (at {x} 0 270) (length 2.54) (name "P{n}") (number "{n}"))'
        for n, x in enumerate(range(0, 30, 3), start=1)
    ]
    lines.append(
        '(pin passive line (at 0 0 270) (length 2.54) (hide yes) (name "P1") (number "11"))'
    )
    text = '(kicad_symbol_lib (symbol "ROW" (symbol "ROW_1_1" ' + " ".join(lines) + ")))"
    (tmp_path / "Rows.kicad_sym").write_text(text)
    row = Symbol([], (0, 0, 40, 10), value="ROW")
    row.pins = [_pin((x + 10, 2.54), (x + 10, 0), str(n)) for n, x in enumerate(range(0, 30, 3), 1)]
    row.pins[4].number = "9"  # where the library has 5

    library.resolve([row], library.index(tmp_path))
    assert sorted(p.number for p in row.pins) == sorted(
        ["1", "11", "2", "3", "4", "9", "6", "7", "8", "9", "10"]
    )


def test_a_redrawn_symbol_still_adds_the_pins_stacked_under_its_numbers(tmp_path):
    """Moved since the design, the symbol no longer fits; its numbers still match."""
    chip = Symbol([], (0, 0, 40, 40), value="CHIP")
    chip.pins = [
        _pin((5, 5), (2, 5), "1"),
        _pin((20, 30), (20, 33), "2"),
        _pin((35, 5), (38, 5), "4"),
    ]
    library.resolve([chip], _library(tmp_path))
    assert sorted(p.number for p in chip.pins) == ["1", "2", "3", "4"]


def test_a_part_whose_value_was_misread_is_found_by_the_name_printed_beside_it(tmp_path):
    chip = Symbol([], (90, 40, 110, 60), value="4")  # a pad number taken for the value
    chip.pins = [
        _pin((95.08, 47.46), (92.38, 47.46), "1"),
        _pin((100, 55.08), (100, 57.62), "GND"),
        _pin((104.92, 47.46), (107.62, 47.46)),
    ]
    printed = [Text(0, "CHIP", (100, 36, 106, 38), 1.27, 0.0, None)]
    library.resolve([chip], _library(tmp_path), texts=printed)
    assert sorted(p.number for p in chip.pins) == ["1", "2", "3", "4"]


LBR = """<?xml version="1.0" encoding="utf-8"?>
<eagle version="9.6.2"><drawing><library>
<symbols>
  <symbol name="AMP">
    <pin name="IN" x="-7.62" y="0" length="short"/>
    <pin name="OUT" x="7.62" y="0" length="short" rot="R180"/>
  </symbol>
  <symbol name="SUPPLY">
    <pin name="V+" x="0" y="5.08" length="short" rot="R270"/>
    <pin name="GND@1" x="0" y="-5.08" length="short" rot="R90"/>
  </symbol>
</symbols>
<devicesets>
  <deviceset name="DUAL_AMP" prefix="U">
    <gates>
      <gate name="A" symbol="AMP" x="0" y="0"/>
      <gate name="B" symbol="AMP" x="0" y="10"/>
      <gate name="P" symbol="SUPPLY" x="0" y="20" addlevel="request"/>
    </gates>
    <devices>
      <device name="-SOIC" package="SO8">
        <connects>
          <connect gate="A" pin="IN" pad="3"/><connect gate="A" pin="OUT" pad="1"/>
          <connect gate="B" pin="IN" pad="5"/><connect gate="B" pin="OUT" pad="7"/>
          <connect gate="P" pin="V+" pad="8"/><connect gate="P" pin="GND@1" pad="4 9"/>
        </connects>
        <technologies><technology name="">
          <attribute name="VALUE" value="LM358"/>
        </technology></technologies>
      </device>
    </devices>
  </deviceset>
</devicesets>
</library></drawing></eagle>
"""


@pytest.mark.parametrize("value", ["CHIP3-N8", "CHI-P"])
def test_a_near_name_serves_only_where_its_symbol_lies_over_the_drawing(tmp_path, value):
    (tmp_path / "Parts.kicad_sym").write_text(
        CHIP.replace("CHIP", "CHIP3" if value == "CHIP3-N8" else "CHI-P_SOT")
    )
    parts = library.index(tmp_path)
    drawn = [
        _pin((95, 97.46), (92.38, 97.46), "1"),
        _pin((100, 105), (100, 107.62), "2"),
        _pin((105, 97.46), (107.62, 97.46), "4"),
    ]
    chip = Symbol([], (92, 97, 108, 108), drawn, ref="U1", value=value)
    module = Symbol(
        [], (0, 0, 9, 9), [_pin((0, y), (9, y), n) for y, n in ((1, "1"), (2, "2"), (3, "4"))]
    )
    module.ref, module.value = "U2", value
    bare = Symbol([], chip.bbox, [_pin(*p.line) for p in drawn], ref="U3", value=value)

    library.resolve([chip, module, bare], parts)

    assert sorted(p.number for p in chip.pins) == ["1", "2", "3", "4"]
    assert sorted(p.number for p in module.pins) == ["1", "2", "4"]
    assert [p.number for p in bare.pins] == [None] * 3  # its relations share the outline


def test_eagle_devices_are_indexed_by_the_values_eagle_prints(tmp_path):
    (tmp_path / "Amps.lbr").write_text(LBR)
    parts = library.index_eagle(tmp_path)
    assert set(parts) == {"dual_amp", "dual_amp-soic", "lm358"}
    name, pins = parts["lm358"][0]
    assert name == "Amps:DUAL_AMP-SOIC"
    # A lettered gate is the unit of its letter, as a designator such as U1B names it;
    # a pin with two pads keeps the first.
    assert [(p.number, p.name, p.unit) for p in pins] == [
        ("3", "IN", 1),
        ("1", "OUT", 1),
        ("5", "IN", 2),
        ("7", "OUT", 2),
        ("8", "V+", 16),
        ("4", "GND", 16),
    ]


def test_numbered_units_disambiguate_identical_library_gates(tmp_path):
    (tmp_path / "Amps.lbr").write_text(LBR)
    for unit in ("B", ".2", "G2", "G$2", "-2"):
        amp = Symbol([], (-8, -1, 8, 1), value="LM358", unit=unit)
        amp.pins = [_pin((-5.08, 0), (-7.62, 0), "IN"), _pin((5.08, 0), (7.62, 0))]
        library.resolve([amp], library.index_eagle(tmp_path))
        assert [p.number for p in amp.pins] == ["5", "7"], unit


def test_a_missing_library_unit_cannot_borrow_another_units_pins(tmp_path):
    for numbers in (("1", None, None), ("1", "2", "4")):
        chip = Symbol([], (90, 40, 110, 60), value="CHIP", unit="B")
        chip.pins = [
            _pin((95.08, 47.46), (92.38, 47.46), numbers[0]),
            _pin((100, 55.08), (100, 57.62), numbers[1]),
            _pin((104.92, 47.46), (107.62, 47.46), numbers[2]),
        ]
        assert library.resolve([chip], _library(tmp_path)) == 0
        assert [p.number for p in chip.pins] == list(numbers)


def test_no_index_is_read_unless_its_folder_is_given(tmp_path):
    pins = [library.LibPin("1", "A", 0, (0.0, 0.0), False)]
    library.save({"r": [("Device:R", pins)]}, library.path(tmp_path, "kicad"))
    assert library.load(tmp_path, "kicad") == {"r": [("Device:R", pins)]}
    assert library.load(None, "kicad") == {} and library.fingerprint(None, "kicad") is None
    assert library.fingerprint(tmp_path, "kicad").startswith("kicad-symbols.json.gz ")


def _indexed_pin(number):
    return {"r": [("Device:R", [library.LibPin(number, "A", 0, (0.0, 0.0), False)])]}


@pytest.mark.parametrize("change", ["replace", "remove", "create"])
def test_extraction_records_the_fingerprint_of_the_pins_it_loaded(tmp_path, monkeypatch, change):
    folder = tmp_path / "parts"
    folder.mkdir()
    index = library.path(folder)
    expected = {} if change == "create" else _indexed_pin("1")
    if expected:
        library.save(expected, index)
    fingerprint = library.fingerprint(folder)

    def change_after(original):
        def read(*args, **kwargs):
            result = original(*args, **kwargs)
            if change == "remove":
                index.unlink()
            else:
                library.save(_indexed_pin("2"), index)
            return result

        return read

    # Exercise replacement after the pins are loaded, before extraction uses them.
    monkeypatch.setattr(library, "read", change_after(library.read))
    seen = []
    monkeypatch.setattr(library, "resolve", lambda symbols, parts, *args: seen.append(parts))
    pdf = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator="Eeschema (KiCad 8.0)")
    design = pipeline.extract(pdf, embedded=False, library_dir=folder)
    assert seen == [expected]
    assert design.source.library == fingerprint


def test_snapshot_hashes_the_bytes_it_parsed_when_the_file_changes(tmp_path, monkeypatch):
    index = library.path(tmp_path)
    first, second = _indexed_pin("1"), _indexed_pin("2")
    library.save(first, index)
    expected = f"{index.name} {hashlib.sha256(index.read_bytes()).hexdigest()[:12]}"
    read_bytes = Path.read_bytes
    replaced = []

    def read_then_replace(file):
        data = read_bytes(file)
        if file == index and not replaced:
            replaced.append(True)
            library.save(second, index)
        return data

    monkeypatch.setattr(Path, "read_bytes", read_then_replace)
    assert library.read(tmp_path) == (first, expected)
    assert library.read(tmp_path) == (second, library.fingerprint(tmp_path))


def test_failed_index_serialization_preserves_the_existing_library(tmp_path):
    index = library.path(tmp_path)
    library.save(_indexed_pin("1"), index)
    before = index.read_bytes()
    broken = {"r": [("Device:R", [library.LibPin("1", object(), 0, (0.0, 0.0), False)])]}
    with pytest.raises(TypeError):
        library.save(broken, index)
    assert index.read_bytes() == before
    assert set(tmp_path.iterdir()) == {index}


def test_failed_index_replacement_preserves_the_existing_library(tmp_path, monkeypatch):
    index = library.path(tmp_path)
    library.save(_indexed_pin("1"), index)
    before = index.read_bytes()

    def fail(*args):
        raise OSError("replacement failed")

    monkeypatch.setattr(files.os, "replace", fail)
    with pytest.raises(OSError, match="replacement failed"):
        library.save(_indexed_pin("2"), index)
    assert index.read_bytes() == before
    assert set(tmp_path.iterdir()) == {index}


def test_index_save_replaces_a_symlink_without_overwriting_its_target(tmp_path):
    source = tmp_path / "source.kicad_sym"
    source.write_text(CHIP)
    index = library.path(tmp_path)
    index.symlink_to(source)
    expected = _indexed_pin("1")
    library.save(expected, index)
    assert source.read_text() == CHIP
    assert not index.is_symlink()
    assert library.load(tmp_path) == expected


@pytest.mark.parametrize("present", [False, True])
def test_library_cache_refreshes_after_external_index_creation_or_replacement(tmp_path, present):
    index = library.path(tmp_path)
    initial = _indexed_pin("1") if present else {}
    if present:
        library.save(initial, index)
    assert library.load(tmp_path) == initial
    before = library.fingerprint(tmp_path)
    replacement = tmp_path / "new.json.gz"
    expected = _indexed_pin("2")
    library.save(expected, replacement)
    if present:
        # Replacing a file need not change its size or modification time.
        old = index.stat()
        os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(index)
    assert library.load(tmp_path) == expected
    expected_hash = hashlib.sha256(index.read_bytes()).hexdigest()[:12]
    assert library.fingerprint(tmp_path) == f"{index.name} {expected_hash}"
    assert library.fingerprint(tmp_path) != before


def test_library_cache_forgets_a_removed_index(tmp_path):
    index = library.path(tmp_path)
    library.save(_indexed_pin("1"), index)
    assert library.load(tmp_path)
    assert library.fingerprint(tmp_path)
    index.unlink()
    assert library.load(tmp_path) == {}
    assert library.fingerprint(tmp_path) is None


def test_index_symlinks_keep_the_index_name_and_refresh_when_retargeted(tmp_path):
    index = library.path(tmp_path)
    for number in ("1", "2"):
        target = tmp_path / f"version-{number}.gz"
        expected = _indexed_pin(number)
        library.save(expected, target)
        index.unlink(missing_ok=True)
        index.symlink_to(target)
        assert library.load(tmp_path) == expected
        digest = hashlib.sha256(target.read_bytes()).hexdigest()[:12]
        assert library.fingerprint(tmp_path) == f"{index.name} {digest}"


def test_library_pin_names_never_become_board_pad_numbers(tmp_path):
    chip = Symbol([], (90, 40, 110, 60), ref="U1", value="CHIP")
    chip.pins = [
        _pin((95.08, 47.46), (92.38, 47.46), "1"),
        _pin((100, 55.08), (100, 57.62)),
        _pin((104.92, 47.46), (107.62, 47.46)),
    ]
    library.resolve([chip], _library(tmp_path), by_name=True)
    fields.names_apart([chip])
    assert [(p.number, p.name) for p in chip.pins] == [
        ("1", None),
        (None, "GND"),
        (None, "OUT"),
    ]
    for i, pin in enumerate(chip.pins):
        pin.shape = i
    netlister = Netlister()
    netlister.add_page(Scene(page=1, wires=[((100, 57.62), (107.62, 47.46))]), [chip])
    found = netlister.result()
    design = Design(source=Source(file="x"), components=found.components, nets=found.nets)
    assert [p.how for p in design.components[0].pins] == [None, "library", "library"]
    assert all(p[1].startswith("?") for net in design.nets for p in net.pins)
    assert '(pin "GND")' not in export.kicad_netlist(design)
    assert '(pin "OUT")' not in export.kicad_netlist(design)


def test_single_library_file_can_be_indexed_from_python_and_cli(tmp_path):
    import subprocess
    import sys

    kicad_file = tmp_path / "Parts.kicad_sym"
    kicad_file.write_text(CHIP)
    assert "chip" in library.index(kicad_file)

    lbr_file = tmp_path / "Amps.lbr"
    lbr_file.write_text(LBR)
    assert "lm358" in library.index_eagle(lbr_file)

    for index_kind, source in (("kicad", kicad_file), ("eagle", lbr_file)):
        out = tmp_path / f"out-{index_kind}"
        result = subprocess.run(
            [sys.executable, "-c", "from schem2net.cli import main; main()",
             "index-library", str(source), "-o", str(out)],
            capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        assert result.returncode == 0, result.stderr
        assert library.load(out, index_kind)


def test_index_handles_unusual_unit_names_and_blank_eagle_pads(tmp_path):
    (tmp_path / "Weird.kicad_sym").write_text(
        '(kicad_symbol_lib (symbol "PART" (symbol "BODY" '
        '(pin passive line (at 0 0 0) (name "A") (number "1"))) (symbol)))'
    )
    parts = library.index(tmp_path)
    assert [(p.number, p.unit) for p in parts["part"][0][1]] == [("1", 0)]

    blank_pad = LBR.replace('pad="3"', 'pad="   "').replace('x="-7.62"', 'x=""')
    (tmp_path / "Blank.lbr").write_text(blank_pad)
    eagle_parts = library.index_eagle(tmp_path)
    assert "lm358" in eagle_parts


def test_a_part_is_told_by_its_printed_pinout():
    """The symbol is the designer's own and shows no value: names and numbers tell the part."""
    from schem2net import library, symbols
    from schem2net.primitives import Text
    from schem2net.scene import Scene

    names = ["V_{IN}", "EN", "FB", "SW", "BOOT", "PG", "MODE", "GND", "V_{IN}", "GND", "SW"]
    pins = [library.LibPin(str(k), n, 1, (0, k), k > 8) for k, n in enumerate(names, 1)]
    parts = {"sic431a": [("Regulator:SIC431A", pins)]}

    def read(drawn, parts=parts):
        scene, own = Scene(page=1), []
        for k, (number, name) in enumerate(drawn):
            y = 5.0 * k
            scene.pin_numbers.append(Text(k, number, (1, y - 1, 2, y), 1.0, 0.0, None, 100 + k))
            scene.name_of[100 + k] = name
            own.append(symbols.Pin(k, ((3.0, y), (0.0, y)), number=number, how="read"))
        symbol = symbols.Symbol([], (3, 0, 9, 50), own, ref="U1")
        library.recognise([(scene, [symbol])], parts)
        return [(p.number, p.at, p.how) for p in symbol.pins[len(drawn) :]]

    shown = [(str(k), n.strip("V_{}")) for k, n in enumerate(names[:8], 1)]
    shown = [(k, "VIN" if n == "IN" else n) for k, n in shown]
    added = [
        ("10", (0.0, 35.0), "library"),
        ("11", (0.0, 15.0), "library"),
        ("9", (0.0, 0.0), "library"),
    ]
    assert read(shown) == added
    assert read([*shown[:7], ("8", "AGND")]) == []  # one name differs: another part
    assert read(shown[:7]) == []  # too few to tell a part by
    # A lone pin unseen may be the pad of another package.
    assert read(shown, {"x": [("X:X", pins[:9])]}) == []
    # Two parts that would add different pins say nothing.
    other = [*pins[:8], *(library.LibPin(str(k), "GND", 1, (0, k), True) for k in (9, 10))]
    assert read(shown, {**parts, "y": [("Y:Y", other)]}) == []
