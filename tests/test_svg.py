from schem2net import svg
from schem2net.primitives import Page, Path, Text


def test_render_draws_paths_and_escaped_rotated_text():
    page = Page(1, 100.0, 50.0)
    page.paths.append(Path(7, [[(0, 0), (10, 5)]], 0.0, (255, 0, 0), None))
    page.paths.append(Path(8, [[(1, 1), (2, 2)]], 0.2, None, (0, 0, 255)))
    page.texts.append(Text(3, "R1 <&>", (10, 10, 20, 12), 2.0, 90, None))
    page.texts.append(Text(4, "up", (30, 10, 40, 12), 2.0, 0, (0, 128, 0)))

    out = svg.render(page)

    assert out.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100.00 50.00"')
    assert out.endswith("</svg>")
    # strokeless fill and fillless stroke; hairlines get a minimum visible width
    assert 'data-id="7" points="0.000,0.000 10.000,5.000" fill="none" stroke="#ff0000"' in out
    assert 'stroke-width="0.050"' in out
    assert 'data-id="8"' in out and 'fill="#0000ff" stroke="none"' in out
    assert "R1 &lt;&amp;&gt;" in out
    assert 'fill="black" transform="rotate(-90.0 20.000 12.000)"' in out
    assert 'fill="#008000" transform="rotate(0.0 30.000 12.000)"' in out
