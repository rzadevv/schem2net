"""Reports retain identifiers and metadata as data in HTML and SVG."""

import os
import re
import subprocess
import sys
from html.parser import HTMLParser

import pytest

from schem2net import pdf, pipeline, report, svg
from schem2net.ir import Component, Design, Net, Pin, Source
from schem2net.primitives import Page, Text
from schem2net.scene import Scene
from schem2net.symbols import Pin as DrawnPin
from schem2net.symbols import Symbol


class ParsedReport(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.text = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def drawing(net_id="n1", generator="kicad"):
    symbol = Symbol(
        [], (0, 0, 10, 10), ref="U1",
        pins=[DrawnPin(0, ((2, 2), (2, 3)), "1"), DrawnPin(1, ((8, 2), (8, 3)), "2")],
    )  # fmt: skip
    design = Design(
        source=Source(file="board.pdf", generator=generator, pages=1),
        components=[Component(ref="U1", pins=[Pin(num="1"), Pin(num="2")])],
        nets=[Net(id=net_id, name="DATA", pins=[("U1", "1"), ("U1", "2")], confidence=0.5)],
    )
    page = pipeline.PageResult(
        Page(number=1, width=50, height=40),
        Scene(page=1, wires=[((2, 3), (8, 3))]),
        [symbol],
    )
    return pipeline.Extraction(design, [page], {(1, 0): net_id})


@pytest.mark.parametrize(
    "net_id", ["n1", "power rail", 'net"] <b>', "路径/信号", '"1', "n" + "9" * 400]
)
def test_report_retains_net_ids_in_every_overlay(net_id):
    parsed = ParsedReport(report.render(drawing(net_id)))
    ids = [attrs["data-net"] for _, attrs in parsed.elements if "data-net" in attrs]
    assert len(ids) == 6  # list item, wire, two pins and their confidence markers
    assert ids == [net_id] * 6
    assert 0 <= report.hue(net_id) < 360


def test_generator_metadata_is_rendered_as_text():
    generator = '<b data-injected="yes">custom EDA</b>'
    parsed = ParsedReport(report.render(drawing(generator=generator)))
    assert not any("data-injected" in attrs for _, attrs in parsed.elements)
    assert generator in "".join(parsed.text)


def test_background_image_uri_remains_one_attribute():
    uri = 'data:image/png;base64,abc" data-injected="yes'
    parsed = ParsedReport(report.render(drawing(), {1: uri}))
    images = [attrs for tag, attrs in parsed.elements if tag == "image"]
    assert images[0]["href"] == uri
    assert not any("data-injected" in attrs for _, attrs in parsed.elements)


@pytest.mark.parametrize(
    "drawn,spots",
    [(["2"], [(1, (8, 3))]), (["1", "2"], [(1, (2, 3))]), ([], [])],
)
def test_weak_net_review_uses_the_first_pin_with_a_drawn_position(drawn, spots):
    extraction = drawing()
    symbol = extraction.pages[0].symbols[0]
    symbol.pins = [pin for pin in symbol.pins if pin.number in drawn]
    (entry,) = report.review(extraction.design, extraction)
    assert entry["spots"] == spots
    assert entry["pins"] == extraction.design.nets[0].pins
    parsed = ParsedReport(report.render(extraction))
    links = [attrs for tag, attrs in parsed.elements if tag == "li" and "data-mark" in attrs]
    marks = [
        attrs
        for tag, attrs in parsed.elements
        if tag == "circle" and attrs.get("id") == entry["id"]
    ]
    if spots:
        assert links[0]["data-mark"] == entry["id"]
        assert (float(marks[0]["cx"]), float(marks[0]["cy"])) == spots[0][1]
    else:
        assert links == marks == []


def test_weak_net_can_link_to_a_located_pin_on_a_later_page():
    extraction = drawing()
    result = extraction.pages[0]
    result.symbols[0].pins = result.symbols[0].pins[1:]
    result.page.number = result.scene.page = 2
    extraction.design.source.pages = 2
    extraction.pages.insert(0, pipeline.PageResult(Page(1, 50, 40), Scene(page=1)))
    (entry,) = report.review(extraction.design, extraction)
    assert entry["spots"] == [(2, (8, 3))]
    parsed = ParsedReport(report.render(extraction))
    (mark,) = [
        attrs
        for tag, attrs in parsed.elements
        if tag == "circle" and attrs.get("id") == entry["id"]
    ]
    assert (float(mark["cx"]), float(mark["cy"])) == (8, 3)


@pytest.mark.parametrize(
    "net_id,expected", [("n1", 137.508), ("n2", 275.016), ("n10", 295.08), ("n999", 210.492)]
)
def test_existing_net_colours_are_preserved(net_id, expected):
    assert report.hue(net_id) == pytest.approx(expected)


def test_custom_net_colours_are_independent_of_python_hash_seed():
    outputs = []
    for seed in ("1", "927"):
        result = subprocess.run(
            [sys.executable, "-c", "from schem2net.report import hue; print(hue('power rail'))"],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True, text=True, check=True, timeout=30,
        )  # fmt: skip
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1]


def test_no_pdf_report_omits_hidden_text_and_anchors_rotated_text():
    extracted = drawing()
    page = extracted.pages[0].page
    page.texts = [
        Text(0, "VISIBLE", (10, 20, 14, 28), 1.5, 90, None, visible=True),
        Text(1, "HIDDEN_LAYER", (5, 5, 10, 7), 1.5, 0, None, visible=False),
    ]
    parsed = ParsedReport(report.render(extracted))
    texts = [
        (attrs["x"], attrs["y"], attrs.get("transform"))
        for tag, attrs in parsed.elements
        if tag == "text"
    ]
    assert texts == [("14.00", "28.00", "rotate(-90.0 14.00 28.00)")]
    assert "HIDDEN_LAYER" not in "".join(parsed.text)


@pytest.mark.parametrize(
    "angle,origin",
    [(0, (10, 40)), (90, (30, 40)), (180, (30, 20)), (270, (10, 20)), (13.4, (10, 40))],
)
def test_vector_report_places_rotated_text_at_its_reading_start(angle, origin):
    extraction = drawing()
    extraction.pages[0].page.texts = [Text(0, "ROTATED", (10, 20, 30, 40), 2, angle, None)]
    parsed = ParsedReport(report.render(extraction))
    (attrs,) = [attrs for tag, attrs in parsed.elements if tag == "text"]
    assert (float(attrs["x"]), float(attrs["y"])) == origin
    if angle:
        transform = re.fullmatch(r"rotate\(([^ ]+) ([^ ]+) ([^ ]+)\)", attrs["transform"])
        assert transform is not None
        assert tuple(map(float, transform.groups())) == (-angle, *origin)
    else:
        assert "transform" not in attrs


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_report_and_svg_agree_on_text_read_from_a_rotated_pdf(tmp_path, pdf_builder, rotation):
    builder = pdf_builder()
    builder.text("ROTATED", 100, 200)
    page = pdf.read(builder.save(tmp_path / "rotated.pdf", rotation=rotation)).pages[0]
    extraction = pipeline.Extraction(
        Design(source=Source(file="rotated.pdf", pages=1)),
        [pipeline.PageResult(page, Scene(page=1))],
    )
    parsed = ParsedReport(report.render(extraction))
    expected = ParsedReport(svg.render(page))
    (actual,) = [attrs for tag, attrs in parsed.elements if tag == "text"]
    (drawn,) = [attrs for tag, attrs in expected.elements if tag == "text"]
    assert float(actual["x"]) == pytest.approx(float(drawn["x"]), abs=0.01)
    assert float(actual["y"]) == pytest.approx(float(drawn["y"]), abs=0.01)
