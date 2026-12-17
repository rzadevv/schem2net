import json
import os
import re
import subprocess
import sys
import time

import pytest

from schem2net import export, pipeline, report
from schem2net.ir import Design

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
def window(app, monkeypatch):
    from PySide6.QtCore import QEvent

    from schem2net.gui.app import Window

    errors = []
    monkeypatch.setattr(Window, "_error", lambda self, title, text: errors.append(text))
    window = Window()
    window.errors = errors
    window.resize(1280, 800)
    window.show()
    yield window
    window.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _wait(app, done, seconds=60):
    end = time.time() + seconds
    while not done() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert done()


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
    window._report_crashed(
        QWebEnginePage.RenderProcessTerminationStatus.AbnormalTerminationStatus, 1
    )
    window._update()
    assert window.report_index is None
    assert window.page_label.text() == ""
