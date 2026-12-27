import json
import os
import re
import subprocess
import sys
import time

import pytest

from schem2net import export, pipeline, report
from schem2net.gui import corrections
from schem2net.ir import Component, Design, Issue, Net, Pin, Source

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
            Issue(kind="unconnected_pin", pins=[("R1", "2")], detail="R1.2"),
        ],
    )


def test_swapped_pins_are_swapped_in_the_nets_and_no_longer_in_doubt():
    before = _led()
    after, moved, _ = corrections.part(before, 0, "D7", " GREEN ", ["2", "1"])
    assert [p.num for p in after.components[0].pins] == ["2", "1"]
    assert {p.how for p in after.components[0].pins} == {corrections.CORRECTED}
    assert (after.components[0].ref, after.components[0].value) == ("D7", "GREEN")
    assert [n.pins for n in after.nets] == [[("D7", "2")], [("D7", "1"), ("R1", "1")]]
    assert moved == {("D1", "1"): ("D7", "2"), ("D1", "2"): ("D7", "1")}
    assert [i.kind for i in after.issues] == ["unconnected_pin"]
    assert before == _led()


def test_a_name_corrected_leaves_its_pins_in_doubt():
    after, *_ = corrections.part(_led(), 0, "D7", "RED", ["1", "2"])
    assert (after.issues[0].detail, after.issues[0].pins) == ("D7", [("D7", "1"), ("D7", "2")])
    assert after.components[0].pins[0].how == "guess"
    after, *_ = corrections.part(_led(), 1, "R5", "", ["1", "3"])
    assert (after.issues[1].detail, after.issues[1].pins) == ("R5.3", [("R5", "3")])


@pytest.mark.parametrize(
    "ref, numbers, why",
    [
        ("", ["1", "2"], "empty"),
        ("R1", ["1", "2"], "another component"),
        ("D1", ["1", ""], "no number"),
        ("D1", ["1", "1"], "Two pins"),
    ],
)
def test_a_correction_that_cannot_be_is_refused(ref, numbers, why):
    with pytest.raises(ValueError, match=why):
        corrections.part(_led(), 0, ref, "", numbers)


def test_a_part_renamed_is_renamed_in_every_issue():
    before = _led()
    before.components[1].units = ["A", "B"]
    before.issues += [Issue(kind="shorted_part", detail=d) for d in ("R1, R15", "R1A", None)]
    after, *_ = corrections.part(before, 1, "R4", "", ["1", "2"])
    assert [i.detail for i in after.issues[1:]] == ["R4.2", "R4, R15", "R4A", None]


def test_a_pin_drawn_twice_keeps_one_number():
    """As a supply pin on two units: which of them a net joins is not known."""
    before = _led()
    before.components[0].pins.append(Pin(num="2"))
    after, *_ = corrections.part(before, 0, "D1", "BLUE", ["1", "2", "2"])
    assert after.components[0].value == "BLUE" and after.nets == before.nets
    after, *_ = corrections.part(before, 0, "D1", "", ["2", "1", "1"])
    assert after.nets[1].pins == [("D1", "1"), ("R1", "1")]
    for numbers in (["1", "2", "4"], ["1", "1", "1"]):
        with pytest.raises(ValueError):
            corrections.part(before, 0, "D1", "", numbers)


def test_a_net_is_renamed_but_not_to_the_name_of_another():
    assert corrections.net_name(_led(), "n2", "LED").nets[1].name == "LED"
    assert corrections.net_name(_led(), "n1", " ").nets[0].name is None
    with pytest.raises(ValueError, match="another net"):
        corrections.net_name(_led(), "n2", "VCC")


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

    from schem2net.gui.app import Window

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
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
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


def _pads(window, monkeypatch, *values):
    """Answer the dialog that corrects a part."""
    from PySide6.QtWidgets import QDialog

    from schem2net.gui.app import PartDialog

    monkeypatch.setattr(PartDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(PartDialog, "values", lambda self: values)


def test_a_correction_goes_to_the_lists_and_exports_and_can_be_undone(
    app, window, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QFileDialog, QLineEdit

    from schem2net.gui.app import _find

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    before = window.design
    window._select(window.parts_dock, window.parts, _find(window.parts, "0"))
    _pads(window, monkeypatch, "R9", "1k", ["2", "1"])
    window.parts.parent().findChild(QLineEdit).setText("R9")
    window.correct_action.trigger()
    assert not window.errors and window.unsaved
    assert window.parts.topLevelItem(1).isHidden()  # the filter still holds
    assert window.parts.currentItem().text(0) == "R9"
    out = tmp_path / "r.net"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    window.exports[0].trigger()
    assert out.read_text() == export.kicad_netlist(window.design) and '"R9"' in out.read_text()
    assert not window.unsaved

    window.checked.add(0)
    window.undo_action.trigger()
    assert window.checked == {0}  # ticks are not corrections
    assert window.design == before and window.parts.currentItem().text(0) == "R1"
    assert not window.undo_action.isEnabled()


def test_a_net_is_renamed_wherever_it_is_listed(app, window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from schem2net.gui.app import _find

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    vin = next(n for n in window.design.nets if n.name == "VIN")
    window.review = [
        {
            "kind": "low_confidence_net",
            "severity": "warn",
            "what": "VIN",
            "spots": [],
            "pins": [list(p) for p in vin.pins],  # as read from the worker's JSON
        }
    ]
    window._select(window.nets_dock, window.nets, _find(window.nets, vin.id))
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("A1²", True))
    window.correct()
    assert window.nets.currentItem().text(0) == window.review[0]["what"] == "A1²"


def test_corrections_not_exported_are_not_dropped_unasked(app, window, tmp_path, monkeypatch):
    from schem2net.gui.app import Window, _find

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window._select(window.parts_dock, window.parts, _find(window.parts, "0"))
    _pads(window, monkeypatch, "R9", "1k", ["1", "2"])
    window.correct()
    corrected, asked = window.design, []
    monkeypatch.setattr(Window, "_replace", lambda self, *a: asked.append(a))  # answers no
    window.extract_again()
    window._set_library(tmp_path)
    assert not window.open(file) and not window.close()
    assert len(asked) == 4 and window.design is corrected and window.library is None


def test_issues_are_gone_through_and_ticked_off(app, window, tmp_path):
    from PySide6.QtCore import Qt

    file = resistor_page(KICAD_INK).save(tmp_path / "r.pdf", creator=KICAD)
    _extracted(app, window, file)
    window.next_issue_action.trigger()
    item = window.issues.topLevelItem(0).child(0)
    assert window.issues.currentItem() is item and window.picked == ("issues", "0")
    assert window.correct_action.isEnabled()  # of the part the issue is about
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
