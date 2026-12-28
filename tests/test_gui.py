import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from schem2net import export, pipeline, report
from schem2net.gui import corrections
from schem2net.ir import Component, Design, Issue, Net, Pin, Source, net_label

from .conftest import KICAD_INK, PdfBuilder, resistor_page

KICAD = "Eeschema (KiCad 8.0)"


def _worker(file, folder):
    return subprocess.run(
        [sys.executable, "-P", "-m", "schem2net.gui.worker", str(file), str(folder)],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_the_worker_writes_what_the_command_line_does(tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    done = _worker(file, tmp_path)
    assert done.returncode == 0, done.stderr
    extraction = pipeline.run(file)
    assert Design.load(tmp_path / "design.ir.json") == extraction.design
    expected = report.render(extraction, report.pictures(file, extraction))
    assert (tmp_path / "report.html").read_text() == expected
    review = json.loads((tmp_path / "review.json").read_text())
    assert review == json.loads(json.dumps(report.review(extraction.design, extraction)))


def test_the_worker_says_why_it_cannot_read_a_file(tmp_path):
    (tmp_path / "x.pdf").write_text("not a pdf")
    done = _worker(tmp_path / "x.pdf", tmp_path)
    assert done.returncode == 1 and "not a PDF that can be read" in done.stderr
    assert not (tmp_path / "design.ir.json").exists()


def test_the_report_has_the_markup_the_desktop_view_relies_on(tmp_path):
    """view.js finds nets, review entries and pages by these; see its header."""
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    extraction = pipeline.run(file)
    html = report.render(extraction)
    for net in extraction.design.nets:
        assert (
            f'<li data-net="{net.id}">' in html or f'<li class="low" data-net="{net.id}">' in html
        )
    for entry in report.review(extraction.design, extraction):
        if entry["spots"]:
            assert f'data-mark="{entry["id"]}"' in html and f'id="{entry["id"]}"' in html
    assert re.search(
        r'<section><h2>Page 1[^<]*</h2>\s*<svg viewBox="[^"]+" [^>]*aria-label="Page 1"', html
    )


def test_gui_module_does_not_import_cli():
    code = (
        "import sys; import schem2net.gui.app; "
        "assert 'schem2net.cli' not in sys.modules, list(sys.modules)"
    )
    if not os.environ.get("SCHEM2NET_GUI_TESTS"):
        pytest.importorskip("PySide6.QtWebEngineWidgets")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def _led():
    return Design(
        source=Source(file="x"),
        components=[
            Component(ref="D1", value="RED", pins=[Pin(num="1", how="guess"), Pin(num="2")]),
            Component(ref="R1", pins=[Pin(num="1"), Pin(num="2")]),
        ],
        nets=[
            Net(id="n1", name="VCC", pins=[("D1", "1")]),
            Net(id="n2", pins=[("D1", "2"), ("R1", "1")]),
        ],
        issues=[
            Issue(kind="pin_number_guessed", pins=[("D1", "1"), ("D1", "2")], detail="D1"),
            Issue(kind="unconnected_pin", detail="R1.2"),  # as extraction gives it, no pins
        ],
    )


def _reading():
    review = [
        {"kind": i.kind, "what": i.detail, "pins": [list(p) for p in i.pins], "id": f"m{k}"}
        for k, i in enumerate(_led().issues)
    ]
    return corrections.Reading.first(_led(), review)


def _pads(design, index, numbers, nets=None):
    """Rows for `corrections.part`: the numbers, on the nets they are on unless told."""
    part, net_of = design.components[index], corrections.nets_of(design)
    on = [net_of.get((part.ref, pin.num)) for pin in part.pins]
    nets = nets or [net_label(net) if net else "" for net in on]
    return list(zip(range(len(numbers)), numbers, nets, strict=True))


def test_what_a_reading_lacks_is_counted():
    design = _led()
    design.source.pages = 3
    found = dict(report.coverage(design, [1]))
    assert found["Pages not read"] == 2
    assert found["Guessed pin numbers"] == 2
    assert found["Pins joined to nothing"] == 2  # D1.1, alone on VCC, and R1.2
    assert "Names without a part" not in found  # nothing of the kind, so not said
    assert "Pages not read" not in dict(report.coverage(design, []))  # carried by the PDF
    design.components, design.nets, design.issues = [], [], []
    assert dict(report.coverage(design, [])) == {"Pages not read": 3}  # nothing was read


def test_a_note_stays_with_what_it_is_on():
    reading = _reading()
    for key, text in (
        ("net:n1", " supply "),
        ("net:n2", "to R1"),
        ("part:D1", "red"),
        ("issue:m0", "ok"),
    ):
        reading = corrections.note(reading, key, text)
    assert reading.notes["net:n1"] == "supply"
    assert "issue:m0" not in corrections.note(reading, "issue:m0", "  ").notes

    joined = corrections.join(reading, "n2", "n1")
    assert joined.notes["net:n1"] == "supply\nto R1" and "net:n2" not in joined.notes
    renamed = _part(reading, 0, "D9", "RED", ["1", "2"])
    assert renamed.notes["part:D9"] == "red" and "part:D1" not in renamed.notes
    removed = corrections.remove(reading, 0)
    assert "part:D1" not in removed.notes and "net:n1" not in removed.notes  # both gone
    assert (
        corrections.Saved.model_validate_json(
            corrections.Saved(reading=reading).model_dump_json(by_alias=True)
        ).reading.notes
        == reading.notes
    )


def test_every_correction_is_listed():
    reading = _reading()
    assert corrections.changes(reading, reading) == []
    swapped = _part(reading, 0, "D9", "GREEN", ["2", "1"])
    assert corrections.changes(reading, swapped) == [
        "D1 renamed D9",
        "D9.1 is now pin 2",
        "D9.2 is now pin 1",
        "D9: value RED is now GREEN",
    ]
    assert corrections.changes(reading, corrections.remove(reading, 0)) == ["D1 removed"]
    assert corrections.changes(reading, corrections.join(reading, "n2", "n1")) == [
        "D1.2 moved from D1.2, R1.1 to VCC",
        "R1.1 moved from D1.2, R1.1 to VCC",
    ]
    renamed = corrections.net(reading, "n1", "3V3", [("D1", "1")])
    assert corrections.changes(reading, renamed) == ["net VCC is now 3V3"]
    added = _part(reading, 0, "D1", "RED", ["1", "2"])
    added = corrections.part(
        added, 0, "D1", "RED", [*_pads(added.design, 0, ["1", "2"]), (None, "3", "VCC")]
    )
    assert corrections.changes(reading, added) == ["D1.3 added, on VCC"]


def _three_parts(*refs):
    parts = [Component(ref=ref, value="1k", pins=[Pin(num="1")]) for ref in refs]
    nets = [Net(id=f"n{k}", pins=[(ref, "1"), ("J1", str(k))]) for k, ref in enumerate(refs)]
    plug = Component(ref="J1", pins=[Pin(num=str(k)) for k in range(len(refs))])
    design = Design(source=Source(file="x"), components=[*parts, plug], nets=nets)
    return corrections.Reading.first(design, [])


def _renamed(reading, index, ref):
    part = reading.design.components[index]
    rows = _pads(reading.design, index, [p.num for p in part.pins])
    return corrections.part(reading, index, ref, part.value or "", rows)


def test_a_part_without_pins_is_still_the_same_part():
    reading = _three_parts("R1")
    reading = corrections.part(reading, None, "H1", "hole", [])
    reading = corrections.Reading.first(reading.design, [])
    renamed = corrections.part(reading, 2, "MH1", "M3", [])
    assert corrections.changes(reading, renamed) == [
        "H1 renamed MH1",
        "MH1: value hole is now M3",
    ]
    older = renamed.model_copy(update={"origin": None})  # as saved before this was kept
    assert corrections.changes(reading, older) == ["H1 removed", "MH1 added"]


def test_designators_that_change_hands_are_listed():
    reading = _three_parts("R1", "R2")
    swapped = _renamed(_renamed(_renamed(reading, 0, "R9"), 1, "R1"), 0, "R2")
    assert corrections.changes(reading, swapped) == ["R1 renamed R2", "R2 renamed R1"]
    over = _renamed(corrections.remove(reading, 0), 0, "R1")
    assert corrections.changes(reading, over) == ["R1 removed", "R2 renamed R1"]


def test_two_parts_of_one_designator_are_not_told_apart_wrongly():
    reading = _three_parts("R1", "R1")
    reading.design.components[1].value = "22k"
    for corrected in (corrections.remove(reading, 0), _renamed(reading, 0, "R2")):
        lines = corrections.changes(reading, corrected)
        assert "R1 is on two parts, and was corrected: see the drawing" in lines
        assert not [line for line in lines if "value" in line]  # none was edited


def test_joined_weak_nets_keep_both_notes_on_their_issues():
    reading = _three_parts("R1", "R2")
    review = [
        {"kind": "low_confidence_net", "what": key, "pins": [[ref, "1"]], "net": key, "id": key}
        for key, ref in (("n0", "R1"), ("n1", "R2"))
    ]
    reading = reading.model_copy(update={"review": review})
    for key, text in (("issue:n0", "first"), ("issue:n1", "second")):
        reading = corrections.note(reading, key, text)
    joined = corrections.join(reading, "n1", "n0")
    assert joined.notes == {"issue:n0": "first\nsecond"}


def _part(reading, index, ref, value, numbers, nets=None):
    return corrections.part(reading, index, ref, value, _pads(reading.design, index, numbers, nets))


def test_swapped_pins_are_swapped_in_the_nets_and_no_longer_in_doubt():
    before = _reading()
    after = _part(before, 0, "D7", " GREEN ", ["2", "1"])
    design = after.design
    assert [p.num for p in design.components[0].pins] == ["2", "1"]
    assert {p.how for p in design.components[0].pins} == {corrections.CORRECTED}
    assert (design.components[0].ref, design.components[0].value) == ("D7", "GREEN")
    assert [n.pins for n in design.nets] == [[("D7", "2")], [("D7", "1"), ("R1", "1")]]
    assert dict(after.places)["D1", "1"] == ("D7", "2")
    assert [i.kind for i in design.issues] == ["unconnected_pin"]
    assert [e["kind"] for e in after.review] == ["unconnected_pin"]
    assert before == _reading()


def test_nothing_changed_is_no_correction():
    reading = _reading()
    assert _part(reading, 0, "D1", "RED", ["1", "2"]) == reading
    assert corrections.net(reading, "n2", "", reading.design.nets[1].pins) == reading


def test_a_name_corrected_leaves_its_pins_in_doubt():
    design = _part(_reading(), 0, "D7", "RED", ["1", "2"]).design
    assert (design.issues[0].detail, design.issues[0].pins) == ("D7", [("D7", "1"), ("D7", "2")])
    assert design.components[0].pins[0].how == "guess"
    after = _part(_reading(), 1, "R5", "", ["1", "3"])
    assert after.design.issues[1].detail == after.review[1]["what"] == "R5.3"


@pytest.mark.parametrize(
    "ref, numbers, nets, why",
    [
        ("", ["1", "2"], None, "empty"),
        ("R1", ["1", "2"], None, "another component"),
        ("D1", ["1", ""], None, "no number"),
        ("D1", ["1", "1"], None, "Two pins"),
        ("D1", ["1", "2"], ["VCC", "R1.7"], "no pin R1.7"),
        ("D1", ["1", "2"], ["VCC", "R55.1"], "no pin R55.1"),
        ("D1", ["1", "2"], ["", "D1.1"], None),  # it is on VCC as the dialog is filled in
        ("D7", ["1", "2"], ["", "D7.1"], "on no net"),
    ],
)
def test_a_correction_that_cannot_be_is_refused(ref, numbers, nets, why):
    if why is None:
        assert _part(_reading(), 0, ref, "", numbers, nets)
        return
    with pytest.raises(ValueError, match=why):
        _part(_reading(), 0, ref, "", numbers, nets)


def test_a_part_renamed_is_renamed_in_every_issue():
    before = _reading()
    before.design.components[1].units = ["A", "B"]
    before.design.issues += [
        Issue(kind="duplicate_designator", detail=d) for d in ("R1, R15", "R1A", None)
    ]
    after = _part(before, 1, "R4", "", ["1", "2"])
    assert [i.detail for i in after.design.issues[1:]] == ["R4.2", "R4, R15", "R4A", None]


def test_a_pin_drawn_twice_keeps_one_number_and_one_net():
    """As a supply pin on two units: which of them a net joins is not known."""
    before = _reading()
    before.design.components[0].pins.append(Pin(num="2"))
    after = _part(before, 0, "D1", "BLUE", ["1", "2", "2"]).design
    assert after.components[0].value == "BLUE" and after.nets == before.design.nets
    after = _part(before, 0, "D1", "", ["2", "1", "1"]).design
    assert after.nets[1].pins == [("D1", "1"), ("R1", "1")]
    for numbers in (["1", "2", "4"], ["1", "1", "1"]):
        with pytest.raises(ValueError):
            _part(before, 0, "D1", "", numbers)
    with pytest.raises(ValueError, match="one net"):
        _part(before, 0, "D1", "", ["1", "2", "2"], ["VCC", "VCC", ""])


def test_pins_are_put_on_other_nets_by_name_or_by_pin():
    def nets(*names):
        design = _part(_reading(), 1, "R1", "", ["1", "2"], names).design
        return {net_label(n): n.pins for n in design.nets}

    assert nets("VCC", "") == {"VCC": [("D1", "1"), ("R1", "1")], "D1.2": [("D1", "2")]}
    assert nets("D1.1", "OUT")["OUT"] == [("R1", "2")]
    assert nets("D1.2, R1.1", "D1.2")["D1.2, R1.1, R1.2"]
    # Two pins neither of which was on a net make one of their own, together
    alone = _part(_reading(), 0, "D1", "RED", ["1", "2"], ["", ""])
    alone = _part(alone, 1, "R1", "", ["1", "2"], ["D1.1", "D1.1"]).design
    assert [n.pins for n in alone.nets] == [[("D1", "1"), ("R1", "1"), ("R1", "2")]]


def test_pins_and_parts_are_added_and_removed():
    reading = corrections.part(_reading(), None, "C1", "1u", [(None, "1", "VCC"), (None, "2", "")])
    assert reading.design.components[2].value == "1u"
    assert reading.design.nets[0].pins == [("C1", "1"), ("D1", "1")]
    without = corrections.part(reading, 1, "R1", "", [(0, "1", "D1.2, R1.1")])
    assert [p.num for p in without.design.components[1].pins] == ["1"]
    assert dict(without.places)["R1", "2"] is None
    assert [e["what"] for e in without.review] == ["D1"]  # its open pin was no pin
    bare = corrections.remove(corrections.remove(reading, 0), 0)
    assert [c.ref for c in bare.design.components] == ["C1"]
    assert [n.pins for n in bare.design.nets] == [[("C1", "1")]]
    assert bare.review == [] and bare.design.issues == [] and bare.joined == {"n2": None}


def test_an_open_pin_put_on_a_net_is_no_longer_an_issue():
    after = _part(_reading(), 1, "R1", "", ["1", "2"], ["D1.2, R1.1", "VCC"])
    assert [i.kind for i in after.design.issues] == ["pin_number_guessed"]
    assert [e["what"] for e in after.review] == ["D1"]


def test_a_pin_on_two_nets_leaves_only_the_one_corrected():
    """As where one designator is on two parts."""
    before = _reading()
    before.design.nets[0].pins.append(("R1", "1"))
    kept = _part(before, 1, "R1", "10k", ["1", "2"], ["VCC / D1.2, R1.1", ""]).design
    assert kept.nets == before.design.nets
    moved = _part(before, 1, "R1", "", ["1", "2"], ["VCC", ""]).design
    assert [n.pins for n in moved.nets] == [[("D1", "1"), ("R1", "1")], [("D1", "2")]]
    for rest in ("", None):
        split = corrections.net(before, "n1", "VCC", [("D1", "1")], "", rest).design
        assert [n.pins for n in split.nets] == [[("D1", "1")], [("D1", "2"), ("R1", "1")]]
    # Joining one of its nets to a third leaves the other as it is
    before.design.nets.append(Net(id="n3", name="OUT", pins=[("R1", "2")]))
    joined = corrections.join(before, "n1", "n3").design
    assert [n.pins for n in joined.nets] == [
        [("D1", "2"), ("R1", "1")],
        [("D1", "1"), ("R1", "1"), ("R1", "2")],
    ]


def test_the_old_name_of_a_net_may_go_to_the_pins_split_off():
    split = corrections.net(_reading(), "n2", "NEW", [("D1", "2")], "", "OLD")
    again = corrections.net(split, "n2", "NEWER", [("D1", "2")], "R1.2", None)
    swapped = corrections.net(again, "n2", "X", [("D1", "2")], "", "NEWER").design
    assert {n.name: n.pins for n in swapped.nets} == {
        "VCC": [("D1", "1")],
        "X": [("D1", "2")],
        "NEWER": [("R1", "2")],
        "OLD": [("R1", "1")],
    }
    hues = {report.hue(n.id) for n in swapped.nets}
    assert len(hues) == 4  # a net split off is seen to be another


def test_a_net_is_renamed_but_not_to_the_name_of_another():
    def name(key, name):
        reading = _reading()
        pins = corrections._net(reading.design, key).pins
        return corrections.net(reading, key, name, pins).design

    assert name("n2", "LED").nets[1].name == "LED"
    assert name("n1", " ").nets[0].name is None
    with pytest.raises(ValueError, match="another net"):
        name("n2", "VCC")
    with pytest.raises(ValueError, match="another net"):  # one without a name, as it is shown
        name("n1", net_label(_led().nets[1]).strip())


def _noted(*notes):
    """The reading above with issues of these kinds, details and pins instead of its own."""
    design = _led()
    design.issues = [Issue(kind=kind, detail=about, pins=pins) for kind, about, pins in notes]
    review = [
        {"id": f"m{k}", "kind": kind, "what": about, "pins": [list(p) for p in pins], "spots": []}
        for k, (kind, about, pins) in enumerate(notes)
    ]
    return corrections.Reading.first(design, review)


def _open(reading):
    issues = [(i.kind, i.detail) for i in reading.design.issues]
    assert issues == [(e["kind"], e["what"]) for e in reading.review]
    return [about for _, about in issues]


def test_what_a_correction_settles_is_no_longer_an_issue():
    lost = ("designator_without_part", "J1", [])
    assert _open(corrections.part(_noted(lost), None, "J2", "", [(None, "1", "VCC")])) == ["J1"]
    assert _open(corrections.part(_noted(lost), None, "J1", "", [(None, "1", "VCC")])) == []

    crossed = ("connected_no_connect", "D1.1", [])
    assert _open(_part(_noted(crossed), 0, "D1", "", ["1", "2"], ["", "D1.2"])) == []
    assert _open(_part(_noted(crossed), 0, "D1", "", ["1", "2"], ["NEW", "D1.2"])) == ["D1.1"]

    both = [("R1", "1"), ("R1", "2"), ("D1", "2")]
    short = _noted(("shorted_part", "R1", both))
    short.design.nets[1].pins = both
    assert _open(_part(short, 1, "R7", "", ["1", "2"])) == ["R7"]
    assert _open(_part(short, 1, "R1", "", ["1", "2"], ["D1.2", "VCC"])) == []


def test_a_part_removed_is_named_by_no_issue_left_on_others():
    on = [("D1", "2"), ("R1", "1")]
    noted = _noted(("shorted_part", "D1", on), ("pin_number_guessed", "R1", on))
    assert _open(corrections.remove(noted, 0)) == ["R1"]
    two = _noted(("shorted_part", "D1, R1", on))
    two.design.nets[1].pins = [("R1", "1"), ("R1", "2")]
    assert _open(corrections.remove(two, 0)) == ["R1"]


def test_a_weak_net_split_or_joined_is_listed_once_as_it_is():
    weak = {"kind": "low_confidence_net", "spots": [], "what": "", "pins": []}
    reading = _reading()
    reading.review = [weak | {"id": f"m{k}", "net": f"n{k}"} for k in (1, 2)]
    after = corrections.net(reading, "n2", "A", [("R1", "1")], rest="")
    assert [(e["net"], e["what"], e["pins"]) for e in after.review] == [
        ("n1", "VCC", [["D1", "1"]]),
        ("n2", "A", [["R1", "1"]]),
    ]
    assert [e["net"] for e in corrections.join(after, "n1", "n2").review] == ["n2"]


def test_a_number_corrected_is_no_longer_marked_as_guessed():
    reading = _reading()
    for k, pin in enumerate(reading.design.components[0].pins):
        pin.at = (float(k), 5.0)
    reading.review[0]["spots"] = [[1, [0.0, 5.0]], [1, [1.0, 5.0]]]
    after = _part(reading, 0, "D1", "", ["3", "2"])
    assert after.review[0]["spots"] == [[1, [1.0, 5.0]]]


def test_a_net_may_be_named_as_a_port_of_a_microcontroller():
    after = _part(_reading(), 1, "R1", "", ["1", "2"], ["D1.2", "P1.2"])
    assert after.design.nets[-1].name == "P1.2"


def test_a_net_is_split_joined_and_extended():
    reading = _reading()
    split = corrections.net(reading, "n2", "A", [("D1", "2")], "R1.2", "").design
    assert [(n.name, n.pins) for n in split.nets] == [
        ("VCC", [("D1", "1")]),
        ("A", [("D1", "2"), ("R1", "2")]),
        (None, [("R1", "1")]),
    ]
    off = corrections.net(reading, "n2", "", [("D1", "2")]).design
    assert ("R1", "1") not in corrections.nets_of(off)
    with pytest.raises(ValueError, match="No pin is left"):
        corrections.net(reading, "n2", "", [])
    joined = corrections.join(reading, "n2", "n1")
    assert [n.pins for n in joined.design.nets] == [[("D1", "1"), ("D1", "2"), ("R1", "1")]]
    assert joined.joined == {"n2": "n1"}
    Design.model_validate(joined.design.model_dump())


def test_the_drawing_follows_the_corrections(tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    extraction = pipeline.run(file)
    review = report.review(extraction.design, extraction)
    reading = corrections.Reading.first(extraction.design, review)
    assert report.render(corrections.drawn(extraction, reading)) == report.render(extraction)
    one, two = [n.id for n in extraction.design.nets][:2]
    reading = corrections.join(reading, one, two)
    numbers = _pads(reading.design, 0, ["1", "2"])
    html = report.render(
        corrections.drawn(extraction, corrections.part(reading, 0, "R9", "", numbers))
    )
    assert f'data-net="{one}"' not in html and "<title>R9.1</title>" in html
    assert f'<line data-net="{two}"' in html and "<title>R1.1</title>" not in html
    gone = report.render(corrections.drawn(extraction, corrections.remove(reading, 0)))
    assert "<title>R1.1</title>" not in gone


def test_pins_without_a_number_are_drawn_with_the_one_given(tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    extraction = pipeline.run(file)
    symbol = next(s for s in extraction.pages[0].symbols if s.ref == "R1")
    pin = next(p for p in symbol.pins if p.number == "2")
    component = extraction.design.components[0]
    assert component.ref == "R1"
    pin.number = None
    next(p for p in component.pins if p.num == "2").num = "?1"
    for net in extraction.design.nets:
        net.pins = [("R1", "?1") if p == ("R1", "2") else p for p in net.pins]
    reading = corrections.Reading.first(extraction.design, [])
    rows = [row for row in _pads(reading.design, 0, [p.num for p in component.pins])]
    open_pin = 'class="unnumbered" cx'

    def html(reading):
        return report.render(corrections.drawn(extraction, reading))

    renamed = html(corrections.part(reading, 0, "R9", "", rows))
    assert "<title>R9.1</title>" in renamed and open_pin in renamed
    rows = [(k, "2" if n == "?1" else n, net) for k, n, net in rows]
    numbered = html(corrections.part(reading, 0, "R1", "", rows))
    marks = numbered.split('<g class="read">')[1]
    assert "<title>R1.2</title>" in marks
    assert marks.count(open_pin) == html(reading).split('<g class="read">')[1].count(open_pin) - 1


# The window itself, where Qt and its web view are installed.


@pytest.fixture(scope="module")
def app():
    if not os.environ.get("SCHEM2NET_GUI_TESTS"):  # set where Qt must load, as in CI
        pytest.importorskip("PySide6.QtWebEngineWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # Headless, Chromium has no GL to draw with, and crashes repainting the report.
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    from PySide6.QtWidgets import QApplication

    from schem2net.gui.app import application

    return QApplication.instance() or application([])


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    from PySide6.QtCore import QEvent, QSettings

    from schem2net.gui import app as gui
    from schem2net.gui.app import Window

    monkeypatch.setattr(gui, "_saves", lambda: tmp_path / "saves")
    folder = str(tmp_path / "settings")  # not the settings of whoever runs the tests
    QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, folder)

    errors = []
    monkeypatch.setattr(Window, "_error", lambda self, title, text: errors.append(text))
    window = Window()
    window.errors = errors
    window.resize(1280, 800)
    window.show()
    yield window
    window.unsaved = False  # nothing to ask about
    window.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _wait(app, done, seconds=60):
    end = time.time() + seconds
    while not done() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert done()


def _wait_for(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _js(app, window, code):
    from schem2net.gui.app import WORLD

    result = []
    window.web.page().runJavaScript(f"JSON.stringify({code})", WORLD, result.append)
    _wait(app, lambda: result)
    return json.loads(result[0])


def _click(tree, item):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    center = tree.visualItemRect(item).center()
    QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=center)


def _extracted(app, window, file):
    assert window.open(file)
    window.extract()
    _wait(app, lambda: window.process is None and window.report_pages)


def test_a_correction_sends_the_page_only_the_sheets_it_changes(app, window, tmp_path):
    _extracted(app, window, resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD))
    sent, run = [], window._run
    window._run = lambda code: (sent.append(code), run(code))[1]
    net = window.design.nets[0]
    part = window.design.components[0]
    numbers = [p.num for p in part.pins]
    on_screen = "[...document.querySelectorAll('main svg .read')].map(e => e.innerHTML)"

    def redrawn(reading):
        sent.clear()
        window._change(reading, "x")
        return next(code for code in sent if code.startswith("s2n.redraw("))

    def rename(name):
        return corrections.net(window.reading, net.id, name, list(net.pins), "", None)

    window.nets.setCurrentItem(window.nets.topLevelItem(0))  # its wires are highlighted
    assert not redrawn(rename("ONE")).endswith(", {})")  # the first sends every sheet
    value = _part(window.reading, 0, part.ref, "99k", numbers)
    assert redrawn(value).endswith(", {})")  # a value is not drawn over the sheet
    assert not redrawn(rename("TWO")).endswith(", {})")
    drawn = corrections.drawn(window.extraction, window.reading)
    full = report.overlay(drawn, window.review)
    assert window.on_page == full
    shown = _js(app, window, on_screen)
    assert len(shown) == len(full) and "TWO" in shown[0] and "ONE" not in shown[0]

    # A sheet not sent keeps its drawing, but nothing on it stays highlighted
    window.nets.setCurrentItem(window.nets.topLevelItem(0))
    lit = "document.querySelectorAll('main .on').length"
    _wait(app, lambda: _js(app, window, lit))
    window._run("s2n.redraw('<ul></ul>', {})")  # as where the net selected is gone
    assert _js(app, window, lit) == 0

    window.web.reload()
    window.report_index = None  # as where the view has crashed: what it held is gone
    _wait(app, lambda: window.report_index is not None and "TWO" in _js(app, window, on_screen)[0])


def test_the_report_that_loads_shows_what_was_chosen_meanwhile(app, window, tmp_path):
    _extracted(app, window, resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD))
    window.nets.setCurrentItem(window.nets.topLevelItem(0))
    window.plain_action.setChecked(True)  # as pressed during a reload, too early for the page
    lit = "document.querySelectorAll('main .on').length"
    window._run("s2n.clear()")
    _wait(app, lambda: _js(app, window, lit) == 0)
    window.report_index = None  # the page's next word is taken as its first
    window._run("tell()")
    window.web.page().titleChanged.emit("s2n 0 of 1")
    _wait(app, lambda: _js(app, window, lit))
    assert _js(app, window, "document.body.classList.contains('s2n-plain')")


def test_a_report_back_without_its_script_is_said_to_be(app, window, tmp_path):
    _extracted(app, window, resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD))
    window._report_checked("object")
    assert not window.errors
    window._report_checked("undefined")
    assert "extract the file again" in window.errors[0]


def test_a_file_that_is_no_pdf_leaves_the_window_as_it_was(window, tmp_path):
    (tmp_path / "x.pdf").write_text("not a pdf")
    assert not window.open(tmp_path / "x.pdf")
    assert not window.open(tmp_path / "missing.pdf")
    assert window.file is None and len(window.errors) == 2
    assert not window.extract_action.isEnabled()


def test_extraction_fills_the_lists_and_drives_the_report(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    design = pipeline.extract(file)
    assert window.nets.topLevelItemCount() == len(design.nets)
    assert window.parts.topLevelItemCount() == len(design.components)
    assert window.tabs.currentWidget() is window.web
    assert window.report_pages == [1]

    vin = next(n for n in design.nets if n.name == "VIN")
    item = next(
        window.nets.topLevelItem(k)
        for k in range(window.nets.topLevelItemCount())
        if window.nets.topLevelItem(k).text(0) == "VIN"
    )
    _click(window.nets, item)
    lit = f"document.querySelectorAll('svg [data-net=\"{vin.id}\"].on').length"
    _wait(app, lambda: _js(app, window, lit) > 0)
    assert _js(app, window, "document.body.classList.contains('focus')")
    _click(window.nets, item)  # the same net again clears it
    _wait(app, lambda: not _js(app, window, "document.body.classList.contains('focus')"))

    summary = {
        window.properties.topLevelItem(k).text(0): window.properties.topLevelItem(k).text(1)
        for k in range(window.properties.topLevelItemCount())
    }
    assert summary["Drawn with"] == "KiCad"
    assert summary["Nets read from"] == "the drawing, 1 of 1 pages"
    assert summary["Part library"] == "none"

    # R3.2 is left open: the review queue's one entry, marked on the drawing
    assert [e["what"] for e in window.review] == ["R3.2"]
    window.issues.setCurrentItem(window.issues.topLevelItem(0).child(0))
    _wait(app, lambda: _js(app, window, "document.querySelectorAll('.mark.on').length") == 1)
    assert window.properties.topLevelItem(0).text(1) == "pin on no net, without a no-connect flag"
    window.clear()
    _wait(app, lambda: _js(app, window, "document.querySelectorAll('.on').length") == 0)


def test_the_sheet_alone_can_be_shown(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    assert not window.plain_action.isEnabled()
    _extracted(app, window, file)
    rows = [window.properties.topLevelItem(k) for k in range(window.properties.topLevelItemCount())]
    lacks = next(row for row in rows if row.text(0) == "Not read or unsure")
    said = {lacks.child(k).text(0): lacks.child(k).text(1) for k in range(lacks.childCount())}
    assert said["Pins joined to nothing"].isdigit()
    assert said["Never read"] == "pins a symbol hides"
    hidden = "getComputedStyle(document.querySelector('.read')).display == 'none'"
    assert not _js(app, window, hidden)
    window.plain_action.trigger()
    _wait(app, lambda: _js(app, window, hidden))
    assert _js(app, window, "getComputedStyle(document.querySelector('.printed')).opacity") == "1"
    window.plain_action.trigger()
    _wait(app, lambda: not _js(app, window, hidden))
    window.plain_action.trigger()
    window.extract()  # a new report starts with all shown
    assert not window.plain_action.isChecked()


def test_a_note_is_shown_saved_and_taken_back(app, window, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QInputDialog

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    assert not window.note_action.isEnabled()
    window.parts.setCurrentItem(window.parts.topLevelItem(0))
    ref = window.parts.topLevelItem(0).text(0)
    said = "<b>check the value</b>"  # shown as written
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args: (said, True))
    window.note_action.trigger()
    top = window.properties.topLevelItem(0)
    assert (top.text(0), top.text(1)) == ("Note", said)
    assert window.reading.notes == {f"part:{ref}": said}
    window.extract()  # read again, the note is back
    _wait(app, lambda: window.process is None and window.report_pages)
    assert window.reading.notes == {f"part:{ref}": said}
    window.discard()
    assert window.reading.notes == {}
    window.undo()
    assert window.reading.notes == {f"part:{ref}": said}


def test_the_pictures_are_read_back_from_the_report(tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    extraction = pipeline.run(file)
    pictures = report.pictures(file, extraction)
    assert pictures and report.printed(report.render(extraction, pictures)) == pictures
    assert report.printed(report.render(extraction)) == {}


def test_the_exported_report_says_what_was_reviewed(app, window, monkeypatch, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QInputDialog

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    assert "<h2>Review</h2>" not in window._report()
    window.issues.setCurrentItem(window.issues.topLevelItem(0).child(0))
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args: ("<b>meant", True))
    window.note_action.trigger()
    page = window._report()
    assert "0 of 1 entries ticked off; 1 not checked" in page
    assert 'class="printed" href="data:image/png' in page  # still over the drawing
    assert "&lt;b&gt;meant" in page and "<b>meant" not in page
    window.issues.topLevelItem(0).child(0).setCheckState(0, Qt.CheckState.Checked)
    assert "1 of 1 entries ticked off; 0 not checked" in window._report()


def test_another_pdf_of_the_schematic_is_compared_with(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    other = resistor_page(KICAD_INK, label="VOUT2").save(tmp_path / "s.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.compare_with(Path(os.path.relpath(file)))  # the worker runs in another folder
    _wait(app, lambda: window.comparison.reading is None)
    assert window.comparison.other and not window.errors
    window.compare_with(file)  # the same drawing differs in nothing
    assert window.stop_action.isEnabled()
    _wait(app, lambda: window.comparison.reading is None)
    assert window.comparison.other.source.file == "r.pdf" and window.comparison.disagreed == []
    window.compare_with(other)
    _wait(app, lambda: window.comparison.reading is None)
    assert window.comparison.other.source.file == "s.pdf"
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "r.pdf").write_bytes(other.read_bytes())
    window.compare_with(tmp_path / "old" / "r.pdf")  # one name with the open file
    _wait(app, lambda: window.comparison.reading is None)
    assert window.comparison.other.source.file == "old/r.pdf"
    window.compare_with(other)
    _wait(app, lambda: window.comparison.reading is None)

    (tmp_path / "x.pdf").write_text("not a pdf")
    window.compare_with(tmp_path / "x.pdf")
    _wait(app, lambda: window.comparison.reading is None)
    assert "not a PDF that can be read" in window.errors[-1]
    assert window.comparison.other.source.file == "s.pdf"  # the comparison made stays

    window.compare_with(file)
    window.stop()
    assert (
        window.comparison.reading is None
        and window.design
        and window.comparison.other.source.file == "s.pdf"
    )
    window.compare_with(file)
    assert window.open(other)  # opening another file gives the reading up
    assert window.comparison.reading is None


def test_the_report_ticks_the_entry_ticked_after_one_before_it_is_settled(app, window, tmp_path):
    from PySide6.QtCore import Qt

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    # as if the queue had an entry before R3.2's that a correction then settled
    window.reading.review[0]["id"] = "m7"
    window._refill()
    window.issues.topLevelItem(0).child(0).setCheckState(0, Qt.CheckState.Checked)
    ticked = window._report().split("Ticked off (1)")[1].split("</details>")[0]
    assert "R3.2" in ticked and 'id="m7"' in window._report()


def test_a_comparison_ended_while_a_pdf_is_read_stays_ended(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.compare_with(file)
    _wait(app, lambda: window.comparison.reading is None)
    window.compare_with(file)
    window.no_compare_action.trigger()
    assert window.comparison.reading is None and window.comparison.other is None


def test_the_worker_writes_the_design_alone_when_asked(tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    out = tmp_path / "out"
    out.mkdir()
    command = [sys.executable, "-P", "-m", "schem2net.gui.worker", "--design-only", file, out]
    subprocess.run(command, check=True, timeout=120)
    assert [f.name for f in out.iterdir()] == ["design.ir.json"]
    assert Design.load(out / "design.ir.json") == pipeline.extract(file)


def test_a_reader_that_fails_to_start_at_once_leaves_nothing_busy(
    app, window, tmp_path, monkeypatch
):
    from PySide6.QtCore import QProcess

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    monkeypatch.setattr(  # as where no more files can be opened
        QProcess, "start", lambda self: self.errorOccurred.emit(QProcess.ProcessError.FailedToStart)
    )
    window.compare_with(file)
    assert "Cannot compare" not in window.statusBar().currentMessage()
    assert len(window.errors) == 1 and window.comparison.reading is None
    assert not window.busy.isVisible() and not window.stop_action.isEnabled()
    window.extract()
    assert len(window.errors) == 2 and window.process is None
    assert not window.busy.isVisible() and not window.stop_action.isEnabled()


def test_a_pdf_compared_with_is_given_up_with_another_library(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.compare_with(file)
    _wait(app, lambda: window.comparison.reading is None)
    assert window.comparison.other
    window._set_library(None)
    assert window.comparison.other is None
    _wait(app, lambda: window.process is None and window.report_pages)


def test_a_net_name_is_text_wherever_it_shows(app, window, tmp_path):
    name = """</script><b>"x'"""
    file = resistor_page(KICAD_INK, label=name).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    item = next(
        window.nets.topLevelItem(k)
        for k in range(window.nets.topLevelItemCount())
        if window.nets.topLevelItem(k).text(0) == name
    )
    _click(window.nets, item)
    net = item.data(0, 256)
    _wait(
        app,
        lambda: _js(
            app, window, f"document.querySelectorAll('svg [data-net=\"{net}\"].on').length"
        ),
    )
    assert _js(app, window, "document.querySelectorAll('aside b, main b').length") == 0
    assert (
        _js(app, window, f"document.querySelector('li[data-net=\"{net}\"] .n').textContent") == name
    )
    assert window.properties.topLevelItem(0).text(1) == name


@pytest.mark.parametrize("net_id", ["power rail", 'net"] <b>', "路径/信号"])
def test_report_clicking_custom_identifiers_highlights_only_that_net(app, net_id):
    from PySide6.QtCore import QEvent
    from PySide6.QtWebEngineWidgets import QWebEngineView

    from schem2net.ir import Net

    from .test_report import drawing

    extraction = drawing(net_id)
    extraction.design.nets.append(Net(id="other", name="OTHER"))
    view, loaded = QWebEngineView(), []
    view.loadFinished.connect(loaded.append)

    def js(code):
        result = []
        view.page().runJavaScript(f"JSON.stringify({code})", result.append)
        _wait(app, lambda: result)
        return json.loads(result[0])

    try:
        view.show()
        view.setHtml(report.render(extraction))
        _wait(app, lambda: loaded)
        assert loaded[-1]
        click = (
            "(() => { Array.from(document.querySelectorAll('li[data-net]'))"
            f".find(e => e.dataset.net === {json.dumps(net_id)}).click(); return true; }})()"
        )
        assert js(click)
        assert (
            js("Array.from(document.querySelectorAll('.on')).map(e => e.dataset.net)")
            == [net_id] * 6
        )
        assert js(click)
        assert js("document.querySelectorAll('.on').length") == 0
    finally:
        view.close()
        view.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_the_report_cannot_leave_or_read_other_files(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    (tmp_path / "secret.txt").write_text("secret")
    _extracted(app, window, file)
    report = window.web.url()
    page = window.web.page()
    page.runJavaScript(f"location.href = {json.dumps((tmp_path / 'secret.txt').as_uri())}", 0)
    page.runJavaScript("location.href = 'https://example.com/'", 0)
    end = time.time() + 2
    while time.time() < end:
        app.processEvents()
    assert window.web.url() == report
    seen = []
    page.titleChanged.connect(lambda title: seen.append(title) if title.startswith("got") else 0)
    page.runJavaScript(
        f"fetch({json.dumps(window._output('design.ir.json').as_uri())})"
        ".then(() => document.title = 'got it', () => document.title = 'got nothing')",
        0,
    )
    _wait(app, lambda: seen)
    assert seen == ["got nothing"]


def test_a_netlist_export_says_which_pins_it_leaves_out(app, window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    _extracted(app, window, resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD))
    nets = window.design.nets
    nets[1].pins.append(nets[0].pins[0])  # one pin on two nets
    for action, name in zip(window.exports, ("r.net", "r.ir.json"), strict=False):
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *a, name=name, **k: (str(tmp_path / name), "")
        )
        action.trigger()
    assert len(window.errors) == 1 and ".".join(nets[0].pins[0]) in window.errors[0]


def test_exports_write_what_the_exporters_give(app, window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    names = iter(["r.net", "r.ir.json", "r.html"])
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / next(names)), "")
    )
    for action in window.exports:
        action.trigger()
    design = pipeline.extract(file)
    assert (tmp_path / "r.net").read_text() == export.kicad_netlist(design)
    assert Design.load(tmp_path / "r.ir.json") == design
    assert (tmp_path / "r.html").read_text() == window._output("report.html").read_text()

    # A name typed without a suffix gets the format's, and asks before replacing a file
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "r"), ""))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.No)
    (tmp_path / "r.net").write_text("mine")
    window.exports[0].trigger()
    assert (tmp_path / "r.net").read_text() == "mine"


@pytest.mark.parametrize("action", [0, 1, 2])
@pytest.mark.parametrize("kind", ["same", "symlink", "hardlink"])
def test_export_cannot_replace_the_open_pdf(app, window, tmp_path, monkeypatch, action, kind):
    from PySide6.QtWidgets import QFileDialog

    from .test_output_safety import alias_of

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    output = alias_of(file, kind)
    before = file.read_bytes()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(output), ""))
    window.exports[action].trigger()
    assert file.read_bytes() == output.read_bytes() == before
    assert any("overwrite input" in error for error in window.errors)
    assert not any(error.startswith(f"{output}: {output}:") for error in window.errors)
    assert window.design is not None and window.exports[action].isEnabled()
    if kind == "symlink":
        assert output.is_symlink()


def test_filtering_issues_by_their_kind_keeps_its_entries(app, window, tmp_path):
    from schem2net.gui.app import _filter

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    group = window.issues.topLevelItem(0)
    _filter(window.issues, "no-connect")
    assert not group.isHidden() and not group.child(0).isHidden()
    _filter(window.issues, "R9")
    assert group.isHidden()


def test_the_part_library_chosen_goes_to_the_worker(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    assert window.open(file)
    window._set_library(tmp_path)
    window.extract()
    assert window.process.arguments()[-1] == str(tmp_path)
    window.stop()
    window._set_library(None)
    window.extract()
    assert window.process.arguments()[-1] == window.out.path()


def test_the_part_library_chosen_is_kept_for_next_time(app, window, tmp_path, monkeypatch):
    from schem2net.gui.app import Window

    def next_time():
        again = Window()
        again.close()
        return again.library

    monkeypatch.setenv("SCHEM2NET_LIBRARY", "/default")
    assert str(next_time()) == "/default"
    (tmp_path / "parts").mkdir()
    window._set_library(tmp_path / "parts")
    assert next_time() == tmp_path / "parts"
    (tmp_path / "parts").rmdir()
    assert str(next_time()) == "/default"
    window._set_library(None)
    assert next_time() is None


def test_stopping_keeps_nothing(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    assert window.open(file)
    window.extract()
    folder = window.out.path()
    window.stop()
    assert window.process is None and window.out is None and window.design is None
    assert not os.path.exists(folder)
    assert window.extract_action.isEnabled() and not window.exports[0].isEnabled()


def test_a_drawing_with_no_part_has_nothing_to_export(app, window, tmp_path):
    file = PdfBuilder().save(tmp_path / "blank.pdf", creator=KICAD)
    assert window.open(file)
    window.extract()
    _wait(app, lambda: window.process is None)
    assert window.design is not None and not window.design.components
    assert window.errors and "No component" in window.errors[-1]
    assert not any(action.isEnabled() for action in window.exports)


def test_report_crash_resets_page_status_without_failing_state_update(app, window, tmp_path):
    from PySide6.QtWebEngineCore import QWebEnginePage

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.nets.setCurrentItem(window.nets.topLevelItem(0))
    window._report_crashed(
        QWebEnginePage.RenderProcessTerminationStatus.AbnormalTerminationStatus, 1
    )
    window._update()
    assert window.nets.currentItem() is None  # so that picking it again shows it
    assert window.report_index is None
    assert window.page_label.text() == ""


def _answer(monkeypatch, dialog, *values):
    """Answer a dialog that asks for a correction."""
    from PySide6.QtWidgets import QDialog

    monkeypatch.setattr(dialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(dialog, "values", lambda self: values)


def _rename_part(window, monkeypatch, index, ref):
    from schem2net.gui.app import PartDialog, _find

    window._select(window.parts_dock, window.parts, _find(window.parts, str(index)))
    _, value, rows = PartDialog(window, window.design, index).values()
    with monkeypatch.context() as patch:
        _answer(patch, PartDialog, ref, value, rows)
        window.correct_action.trigger()


def test_a_correction_goes_to_the_lists_the_drawing_and_exports_and_can_be_undone(
    app, window, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QFileDialog, QLineEdit

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    before = window.design
    window.parts.parent().findChild(QLineEdit).setText("R9")
    _rename_part(window, monkeypatch, 0, "R9")
    assert not window.errors
    assert window.parts.topLevelItem(1).isHidden()  # the filter still holds
    assert window.parts.currentItem().text(0) == "R9"
    titles = "[...document.querySelectorAll('main .read title')].map((e) => e.textContent)"
    _wait(app, lambda: "R9.1" in _js(app, window, titles))
    outs = iter(["r.net", "r.html"])
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / next(outs)), "")
    )
    window.exports[0].trigger()
    window.exports[2].trigger()
    text = (tmp_path / "r.net").read_text()
    assert text == export.kicad_netlist(window.design) and '"R9"' in text
    assert "<title>R9.1</title>" in (tmp_path / "r.html").read_text()

    window.checked.add("m0")
    window.undo_action.trigger()
    assert window.checked == {"m0"}  # ticks are not corrections
    assert window.design == before and window.parts.currentItem().text(0) == "R1"
    assert not window.undo_action.isEnabled()
    _wait(app, lambda: "R1.1" in _js(app, window, titles))


def test_a_net_is_corrected_wherever_it_is_listed(app, window, tmp_path, monkeypatch):
    from schem2net.gui.app import NetDialog, Window, _find

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    window.reading.review = [
        {
            "id": "m0",
            "kind": "low_confidence_net",
            "severity": "warn",
            "what": "VIN",
            "spots": [],
            "pins": [list(p) for p in vin.pins],
            "net": vin.id,
        }
    ]
    window._select(window.nets_dock, window.nets, _find(window.nets, vin.id))
    _, *pins = NetDialog(window, window.design, vin).values()
    _answer(monkeypatch, NetDialog, "A1²", *pins)
    window.correct()
    assert window.nets.currentItem().text(0) == window.review[0]["what"] == "A1²"

    # The name of another net joins the two, once that is agreed to
    other = next(n for n in window.design.nets if n.id != vin.id)
    window._apply(lambda: corrections.net(window.reading, other.id, "B", other.pins))
    _answer(monkeypatch, NetDialog, "B", *pins)
    asked = []
    monkeypatch.setattr(Window, "_ask", lambda self, text: asked.append(text) or True)
    count = len(window.design.nets)
    window.correct()
    assert "Join" in asked[0] and len(window.design.nets) == count - 1
    assert window.picked == ("nets", other.id) and window.nets.currentItem().text(0) == "B"
    wires = f"document.querySelectorAll('main line[data-net=\"{vin.id}\"]').length"
    _wait(app, lambda: _js(app, window, wires) == 0)
    lit = "document.querySelectorAll('main line.on').length"
    _wait(app, lambda: _js(app, window, lit) > 0)


def test_pins_split_off_may_take_the_name_of_a_net_joined_to_another(app, window):
    window.reading = window.base = _reading()
    other, net = window.design.nets
    net.name = "A"
    changed = window._net_corrected(net, "VCC", ([("R1", "1")], "", "A"), other)
    assert {n.name: n.pins for n in changed.design.nets} == {
        "VCC": [("D1", "1"), ("R1", "1")],
        "A": [("D1", "2")],
    }


def test_a_folder_that_cannot_be_entered_leaves_the_extraction(window, monkeypatch):
    from pathlib import Path

    def refused(*args):
        raise PermissionError

    window.reading = window.base = _reading()
    monkeypatch.setattr(Path, "is_file", refused)
    assert "could not be read" in window._restore()


def test_the_dialogs_give_what_was_entered(app, window):
    from PySide6.QtCore import Qt

    from schem2net.gui.app import NetDialog, PartDialog

    dialog = PartDialog(window, _led(), 1)
    assert dialog.values() == ("R1", "", [(0, "1", "D1.2, R1.1"), (1, "2", "")])
    dialog.pins.selectRow(0)
    dialog._remove()
    dialog._add()
    dialog.pins.item(1, 0).setText("3")
    dialog.pins.item(1, 2).setText("VCC")
    assert dialog.values()[2] == [(1, "2", ""), (None, "3", "VCC")]

    design = _led()
    design.components[1].pins = [Pin(num=n) for n in ("10", "2", "1")]
    rows = PartDialog(window, design, 1).values()[2]
    assert [row[:2] for row in rows] == [(2, "1"), (1, "2"), (0, "10")]

    dialog = NetDialog(window, _led(), _led().nets[1])
    pins = _led().nets[1].pins
    assert dialog.values() == ("", pins, "", "") and not dialog.rest.isEnabled()
    dialog.pins.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert dialog.values()[1] == pins[1:] and dialog.rest.isEnabled()
    dialog.rest.setCurrentText("No net")
    assert dialog.values()[3] is None
    dialog.rest.setCurrentText("VCC")
    assert dialog.values()[3] == "VCC"


def test_a_component_is_added_and_removed(app, window, tmp_path, monkeypatch):
    from schem2net.gui.app import PartDialog, _find

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    count = len(window.design.components)
    _answer(monkeypatch, PartDialog, "J1", "", [(None, "1", "VIN")])
    window.add_action.trigger()
    assert window.parts.currentItem().text(0) == "J1"
    assert any(("J1", "1") in n.pins for n in window.design.nets if n.name == "VIN")
    window._select(window.parts_dock, window.parts, _find(window.parts, "0"))
    window.remove_action.trigger()
    assert window.picked is None and len(window.design.components) == count
    window._select(window.parts_dock, window.parts, _find(window.parts, str(count - 1)))
    window.undo_action.trigger()
    assert window.parts.currentItem().text(0) == "J1"  # not what has its old place
    window.discard_action.trigger()
    assert window.reading is window.base and not window.discard_action.isEnabled()
    window.undo_action.trigger()
    assert len(window.design.components) == count + 1


def test_corrections_and_ticks_are_there_the_next_time(app, window, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    _rename_part(window, monkeypatch, 0, "R9")
    window.issues.topLevelItem(0).child(0).setCheckState(0, Qt.CheckState.Checked)
    corrected = window.design
    _extracted(app, window, file)
    assert window.design == corrected and window.checked == {"m0"}
    assert "corrections are back" in window.statusBar().currentMessage()
    titles = "[...document.querySelectorAll('main .read title')].map((e) => e.textContent)"
    _wait(app, lambda: "R9.1" in _js(app, window, titles))
    window.discard_action.trigger()
    window.issues.topLevelItem(0).child(0).setCheckState(0, Qt.CheckState.Unchecked)
    assert not list((tmp_path / "saves").iterdir())  # nothing left to keep


def test_corrections_follow_the_file_under_another_name(app, window, tmp_path, monkeypatch):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    _rename_part(window, monkeypatch, 0, "R9")
    _extracted(app, window, file.rename(tmp_path / "board.pdf"))
    assert window.design.components[0].ref == "R9"
    assert window.design.source.file == "board.pdf"


def test_another_window_does_not_write_over_corrections(app, window, tmp_path, monkeypatch):
    from schem2net.gui.app import Window

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    other = Window()
    try:
        _extracted(app, other, file)
        _rename_part(window, monkeypatch, 0, "R9")
        kept = window.kept.read_text()
        other.checked.add("m0")
        other._keep()
        other.checked.clear()
        other._keep()
        assert window.kept.read_text() == kept
    finally:
        other.close()


def test_corrections_that_cannot_be_saved_are_not_dropped_unasked(
    app, window, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QFileDialog

    from schem2net.gui.app import Window

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    (tmp_path / "saves").write_text("no folder")
    _rename_part(window, monkeypatch, 0, "R9")
    assert "could not be saved" in window.statusBar().currentMessage()
    corrected, asked = window.design, []
    monkeypatch.setattr(Window, "_ask", lambda self, *a: asked.append(a))  # answers no
    window.extract_again()
    window._set_library(tmp_path)
    assert not window.open(file) and not window.close()
    assert len(asked) == 4 and window.design is corrected and window.library is None
    for action, still in ((window.exports[3], True), (window.exports[0], False)):
        out = tmp_path / f"out{still}"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_, out=out: (str(out), ""))
        action.trigger()
        assert window.unsaved is still  # a list of parts holds no nets; a netlist does


def test_a_saved_file_that_cannot_be_read_leaves_the_extraction(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.kept.parent.mkdir()
    window.kept.write_text("{")
    _extracted(app, window, file)
    assert window.reading is window.base
    assert "could not be read" in window.statusBar().currentMessage()
    window.checked.add("m0")
    window._keep()
    assert window.kept.with_suffix(".unreadable").read_text() == "{"


def test_a_correction_is_kept_though_it_cannot_be_drawn(app, window, tmp_path, monkeypatch):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    monkeypatch.setattr(window, "_redraw", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        window._change(_part(window.reading, 0, "R9", "", ["1", "2"]), "")
    assert '"R9"' in window.kept.read_text()

    window.kept.write_bytes(b"\xff\xfe")  # damaged since
    window._keep()
    assert window.unsaved and "could not be saved" in window.statusBar().currentMessage()


def test_a_pin_in_the_properties_leads_to_its_net_and_back(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)

    def pin():
        rows = [
            window.properties.topLevelItem(k) for k in range(window.properties.topLevelItemCount())
        ]
        return next(row for row in rows if row.text(0).startswith("Pins")).child(0)

    window.nets.setCurrentItem(window.nets.topLevelItem(0))
    net = window.picked
    window._go(pin())
    assert window.picked[0] == "components"
    window._go(
        next(
            pin().parent().child(k) for k in range(2) if pin().parent().child(k).data(0, 256) == net
        )
    )
    assert window.picked == net


INTERRUPT = """
import sys
from PySide6.QtCore import QSettings
from schem2net.gui import app as gui

QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, sys.argv[2])
sys.argv = ["schem2net-gui", sys.argv[1]]
opens = gui.Window.open
gui.Window.open = lambda *a: (
    gui.QTimer.singleShot(500, lambda: print("running", flush=True)), opens(*a)
)
gui.main()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="no such signal to send")
def test_ctrl_c_quits_even_while_an_error_is_shown(app, tmp_path):
    process = subprocess.Popen(
        [sys.executable, "-c", INTERRUPT, str(tmp_path / "missing.pdf"), str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline() == "running\n"
        process.send_signal(signal.SIGINT)
        assert process.wait(10) == 0
    finally:
        process.kill()
        process.stdout.close()


def test_issues_are_gone_through_and_ticked_off(app, window, tmp_path):
    from PySide6.QtCore import Qt

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.next_issue_action.trigger()
    item = window.issues.topLevelItem(0).child(0)
    assert window.issues.currentItem() is item and window.picked == ("issues", "m0")
    assert window.correct_action.isEnabled()  # of the part the issue is about
    assert not window.remove_action.isEnabled()  # which Del does not take away
    item.setCheckState(0, Qt.CheckState.Checked)
    assert window.issues_dock.windowTitle() == "Issues (1 of 1)"
    assert not window.next_issue_action.isEnabled()


def test_an_issue_on_several_parts_corrects_the_one_it_names(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.next_issue_action.trigger()
    window.review[0] = {**window.review[0], "what": "R2", "pins": [["R1", "1"], ["R2", "1"]]}
    assert window.design.components[window._part_picked()].ref == "R2"


def test_a_click_on_the_drawing_selects_what_is_there(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    window._report_title(f"s2n-at 1 0 0 {vin.id}")
    assert window.picked == ("nets", vin.id)
    x0, y0, x1, y1 = window.design.components[1].bbox
    window._report_title(f"s2n-at 1 {(x0 + x1) / 2} {(y0 + y1) / 2}")
    assert window.picked == ("components", "1")
    window._report_title("s2n-at 1 0 0")
    assert window.picked is None
    asked = []
    window.correct_action.triggered.disconnect()
    window.correct = lambda: asked.append(window.picked)
    window._report_title(f"s2n-edit 1 0 0 {vin.id}")
    assert asked == [("nets", vin.id)]
    window._report_title("s2n-edit 1 0 0")  # nothing there
    assert len(asked) == 1


def test_a_real_click_on_a_wire_selects_its_net(app, window, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    code = f"""(() => {{ const b = document.querySelector('svg line[data-net="{vin.id}"]')
        .getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }})()"""
    view = "document.querySelector('main svg').getAttribute('viewBox')"
    before = _js(app, window, view)

    def clicked():  # the page may still be settling the first time
        x, y = _js(app, window, code)
        spot = QPoint(round(x), round(y) + 2)
        QTest.mouseClick(window.web.focusProxy(), Qt.MouseButton.LeftButton, pos=spot)
        _wait_for(app, 0.3)
        return window.picked == ("nets", vin.id)

    _wait(app, clicked, 15)
    assert _js(app, window, view) == before  # what was clicked stays where it is


def test_the_view_can_be_moved_all_over_a_page_and_is_drawn_sharp(app, window, tmp_path):
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    whole = "document.querySelector('main svg').getAttribute('viewBox')"
    before = _js(app, window, whole)
    window._found("components", "0")
    _wait_for(app, 0.3)
    assert _js(app, window, whole) == before  # zoomed, and not cut off around the part
    assert _js(app, window, "s2n.zoom") > 1
    fine = """(() => { const i = document.querySelector('.s2n-fine'); if (!i) return null;
        const b = i.getBoundingClientRect(), p = new Image(); p.src = i.getAttribute('href');
        const page = i.ownerSVGElement.getBoundingClientRect();
        return [b.width, p.naturalWidth, b.left <= Math.max(0, page.left) + 2,
                b.right >= Math.min(innerWidth, page.right) - 2]; })()"""
    _wait(app, lambda: _js(app, window, fine), 10)
    shown, drawn, *covered = _js(app, window, fine)
    assert abs(drawn / shown - window.devicePixelRatioF()) < 0.02 and all(covered)

    at = _js(app, window, "[scrollX, scrollY]")
    picked, view, start = window.picked, window.web.focusProxy(), QPoint(500, 300)
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=start)
    for k in range(1, 9):
        spot = QPointF(start - QPoint(5 * k, 5 * k))
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            spot,
            view.mapToGlobal(spot),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        app.sendEvent(view, move)
        _wait_for(app, 0.02)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=spot.toPoint())
    _wait_for(app, 0.3)
    after = _js(app, window, "[scrollX, scrollY]")
    assert [round(a - b) for a, b in zip(at, after, strict=True)] == [-40, -40]
    assert window.picked == picked  # a drag is no click


def test_the_sharp_part_of_a_page_is_that_part_of_it(tmp_path):
    import io

    from schem2net import pdf

    page = PdfBuilder(600, 400)
    page.line((60, 40), (540, 360), width=6)
    for turn in (0, 90):
        file = page.save(tmp_path / f"{turn}.pdf", rotation=turn)
        size = (1200, 800) if turn == 0 else (800, 1200)
        whole = _pixels(io.BytesIO(pdf.part_png(file, 1, size, (0, 0, *size))))
        part = _pixels(io.BytesIO(pdf.part_png(file, 1, size, (300, 250, 700, 650))))
        assert len(whole) == size[1] and len(whole[0]) == size[0]
        there = b"".join(row[300:700] for row in whole[250:650])
        differ = [abs(a - b) for a, b in zip(b"".join(part), there, strict=True)]
        assert max(differ) < 3  # the edges of a line are smoothed anew
        assert min(there) < 50


def _pixels(png) -> list[bytes]:
    """The rows of a grey PNG with no filters, as schem2net writes them."""
    import struct
    import zlib

    data = png.read()
    width, height = struct.unpack(">II", data[16:24])
    size = struct.unpack(">I", data[33:37])[0]
    rows = zlib.decompress(data[41 : 41 + size])
    return [rows[k * (width + 1) + 1 : (k + 1) * (width + 1)] for k in range(height)]


def test_a_file_written_anew_is_not_drawn_over_what_was_read(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    painted = []
    window.painter.painted.connect(lambda *_: painted.append(1))
    wanted = [(1, (600, 400), (0, 0, 600, 400))]
    window.painter.ask(wanted)
    _wait(app, lambda: painted, 10)
    PdfBuilder().save(file)
    window.painter.pool.submit(int).result()
    _wait_for(app, 0.2)
    painted.clear()
    window.painter.ask(wanted)
    window.painter.pool.submit(int).result()
    _wait_for(app, 0.2)
    assert not painted
    window.extract_again()  # which reads the file as it is now
    window.painter.ask(wanted)
    _wait(app, lambda: painted, 10)
    window.painter.close()
    window.painter.ask(wanted)  # as from a page still settling while the window closes


def test_everything_is_found_from_one_box(app, window, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    ref, number = vin.pins[0]
    assert window.finder.matches(ref)[0][:1] == (ref,)
    assert window.finder.matches(f"{ref}.{number}".lower())[0][3:] == ("nets", vin.id)
    window.nets_dock.widget().findChild(type(window.finder).__mro__[1]).setText("none such")
    window.find_action.trigger()
    QTest.keyClicks(window.finder, "vin")
    assert window.finder.found.item(0).text().startswith("VIN    net, ")
    QTest.keyClick(window.finder, Qt.Key.Key_Return)
    assert window.picked == ("nets", vin.id)
    assert not window.nets.currentItem().isHidden()  # though its list is filtered
    assert window.finder.matches("  ") == []
    window.tabs.setCurrentWidget(window.drawing)
    window._found("nets", vin.id)  # again, though it is selected already
    assert window.tabs.currentWidget() is window.web

    design = _led()
    design.components[0].pins[0].name = "SCL"
    design.components.append(design.components[1])  # two of one name
    window.finder.fill(design)
    assert [m[0] for m in window.finder.matches("scl")] == ["D1.1"]
    assert window.finder.matches("no net") == []
    chosen = []
    window.finder.chosen.connect(lambda *to: chosen.append(to))
    window.finder.chosen.disconnect(window._found)
    window.finder._search("R1")
    index = window.finder.completer().completionModel().index(1, 0)
    window.finder.completer().activated[type(index)].emit(index)
    assert chosen == [("components", "2")]


def test_back_and_forward_go_through_what_was_selected(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    window._found("components", "0")
    window._found("components", "1")
    window._found("nets", vin.id)
    assert not window.forward_action.isEnabled()
    window._apply(lambda: corrections.remove(window.reading, 0))
    window.back_action.trigger()
    assert window.picked == ("components", "0")  # the second, now the first of the list
    window.back_action.trigger()  # the one removed is nowhere to go
    assert window.picked == ("components", "0")
    window.forward_action.trigger()
    assert window.picked == ("nets", vin.id)
    window.clear_action.trigger()
    window.back_action.trigger()
    assert window.picked == ("nets", vin.id)


def test_differences_from_a_netlist_go_as_they_are_corrected(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    mine = next(k for k, n in enumerate(window.design.nets) if n is vin)
    ref, number = vin.pins[0]
    board = window.design.model_copy(deep=True)
    board.nets[mine].pins.append(("X1", "1"))
    board.components.append(Component(ref="X1", pins=[Pin(num="1")]))
    other = next(n for n in board.nets if len(n.pins) > 1 and n.id != vin.id)
    board.nets[mine].pins.remove((ref, number))
    other.pins.append((ref, number))
    (tmp_path / "board.net").write_text(export.kicad_netlist(board))
    assert not window.differences_dock.isVisible()
    window.compare_with(tmp_path / "board.net")
    kinds = [d["kind"] for d in window.comparison.disagreed]
    assert "part_missing" in kinds and window.differences.topLevelItemCount() == len(set(kinds))

    on_a_net = next(d for d in window.comparison.disagreed if d["pin"])
    window._found("differences", f"{on_a_net['kind']} {on_a_net['what']}")
    assert window.design.components[window._part_picked()].ref == on_a_net["part"]
    assert window.correct_action.isEnabled() and not window.remove_action.isEnabled()
    _wait_for(app, 0.3)
    assert _js(app, window, "document.querySelectorAll('.s2n-part').length") == 2

    added = [(None, "1", net_label(vin))]
    window._apply(lambda: corrections.part(window.reading, None, "X1", "", added))
    assert "part_missing" not in [d["kind"] for d in window.comparison.disagreed]
    (tmp_path / "bad.net").write_text("(kicad_sch)")
    window.compare_with(tmp_path / "bad.net")
    assert "no KiCad netlist" in window.errors[-1] and window.comparison.other
    window.extract()
    window.stop()
    assert not window.no_compare_action.isEnabled()  # with nothing read to go back to
    window.extract()  # the comparison is made again with the new reading
    _wait(app, lambda: window.process is None and window.report_pages)
    assert window.comparison.disagreed
    assert app.overrideCursor() is None  # shown while a big board is read
    window.no_compare_action.trigger()
    assert not window.differences_dock.isVisible() and window.comparison.disagreed == []


def test_a_correction_taken_back_is_made_again(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window._apply(lambda: corrections.remove(window.reading, 0))
    corrected = window.reading
    window.undo_action.trigger()
    assert window.reading == window.base
    window.redo_action.trigger()
    assert window.reading == corrected and not window.redo_action.isEnabled()
    window.undo_action.trigger()
    window._apply(lambda: corrections.remove(window.reading, 1))
    assert not window.redo_action.isEnabled()  # another correction was made instead


def test_a_weak_net_is_corrected_from_its_issue_and_ticked_off(app, window, tmp_path):
    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    first = window.review[0]
    weak = {**first, "id": "m9", "kind": "low_confidence_net", "net": vin.id, "what": "VIN"}
    window.review.append(weak)
    window._refill()
    window._found("issues", "m9")
    assert window._net_picked() is vin and window.correct_action.isEnabled()
    assert "Copy &Pins" in [a.text() for a in window.menu().actions()]
    window.check_action.trigger()
    assert window.checked == {"m9"} and window.picked == ("issues", first["id"])


def test_files_opened_are_offered_again(app, window, tmp_path):
    from schem2net.gui.app import Window

    names = ["a.pdf", "b.pdf", "a.pdf"]
    for name in names:
        window.open(resistor_page(KICAD_INK).save(tmp_path / name, creator=KICAD))
    (tmp_path / "b.pdf").unlink()
    again = Window()
    assert [again.recent.item(k).text().split()[0] for k in range(again.recent.count())] == [
        "a.pdf"
    ]
    again.close()


SIZES = """
import os
import sys
from pathlib import Path
from PySide6.QtCore import QSettings
from schem2net.gui import app as gui

QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, sys.argv[2])
gui.Window.extract = lambda self: None
app = gui.application([])
window = gui.Window()
window.show()
assert window.open(Path(sys.argv[1]))
for width in range(1000, 1480):
    window.resize(width, 900)
    for _ in range(3):
        app.processEvents()
print("every size", flush=True)
os._exit(0)
"""


def test_no_window_size_freezes_the_fitted_page(app, tmp_path):
    """In a process of its own, since a frozen one never comes back."""
    file = PdfBuilder(842, 596).save(tmp_path / "a4.pdf", creator=KICAD)
    done = subprocess.run(
        [sys.executable, "-c", SIZES, str(file), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert "every size" in done.stdout, done.stderr
