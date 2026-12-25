import pytest
from hypothesis import given
from hypothesis import strategies as st

from schem2net import geometry
from schem2net.geometry import GridIndex, UnionFind


def test_distance_to_segment():
    seg = ((0, 0), (10, 0))
    assert geometry.distance_to_segment((5, 3), seg) == pytest.approx(3)
    assert geometry.distance_to_segment((-4, 3), seg) == pytest.approx(5)
    assert geometry.is_interior((5, 0), seg, 0.01)
    assert not geometry.is_interior((10, 0), seg, 0.01)


def test_bbox_gap():
    assert geometry.bbox_gap((0, 0, 1, 1), (2, 0, 3, 1)) == pytest.approx(1)
    assert geometry.bbox_gap((0, 0, 2, 2), (1, 1, 3, 3)) == 0


def test_grid_index_finds_boxes_across_cells():
    index = GridIndex(cell=1.0)
    index.add(7, (0.5, 0.5, 3.5, 0.6))
    assert 7 in index.near((3.0, 0.5), 0.1)
    assert 7 not in index.near((10, 10), 0.1)


boxes = st.tuples(*[st.floats(-20, 20)] * 4).map(
    lambda b: (min(b[0], b[2]), min(b[1], b[3]), max(b[0], b[2]), max(b[1], b[3]))
)


@given(st.lists(boxes, max_size=20), st.lists(boxes, max_size=10))
def test_grid_index_finds_the_same_whether_boxes_are_kept_whole_or_in_cells(added, queries):
    """Boxes over many cells, such as a line a broken file runs far off its page, are
    kept whole so the index stays small; what a search finds is the same."""
    cells, whole = GridIndex(cell=1.0), GridIndex(cell=1.0)
    whole.WIDE = 4
    for k, box in enumerate(added):
        cells.add(k, box)
        whole.add(k, box)
    for box in queries:
        assert cells.within(box) == whole.within(box)
    whole.add(99, (0, 0, 1e9, 1))
    assert 99 in whole.near((5e8, 0.5), 0.1) and 99 not in whole.near((0, 5), 0.1)


@given(st.lists(st.tuples(st.integers(0, 30), st.integers(0, 30)), max_size=60))
def test_union_find_matches_components(edges):
    uf = UnionFind()
    for a, b in edges:
        uf.union(a, b)
    for a, b in edges:
        assert uf.find(a) == uf.find(b)
    members = [x for group in uf.groups().values() for x in group]
    assert len(members) == len(set(members))


def test_in_bbox_checks_closed_boundaries():
    box = (1.0, 2.0, 4.0, 5.0)
    assert geometry.in_bbox((2.5, 3.5), box)
    assert geometry.in_bbox((1.0, 2.0), box)
    assert geometry.in_bbox((4.0, 5.0), box)
    assert not geometry.in_bbox((0.99, 3.5), box)
    assert not geometry.in_bbox((2.5, 5.01), box)


def test_grid_index_populates_initial_boxes():
    initial = [(0.5, 0.5, 1.5, 1.5), (4.0, 4.0, 5.0, 5.0)]
    from_init = GridIndex(cell=1.0, boxes=initial)
    manual = GridIndex(cell=1.0)
    for k, box in enumerate(initial):
        manual.add(k, box)
    assert from_init.near((1.0, 1.0), 0.1) == manual.near((1.0, 1.0), 0.1) == {0}
    assert from_init.near((4.5, 4.5), 0.1) == manual.near((4.5, 4.5), 0.1) == {1}


def test_union_bboxes_folds_boxes_and_rejects_empty():
    assert geometry.union_bboxes([(1.0, 2.0, 3.0, 4.0)]) == (1.0, 2.0, 3.0, 4.0)
    assert geometry.union_bboxes(
        [(0.0, 1.0, 2.0, 3.0), (-1.0, 2.0, 1.5, 5.0), (0.5, -2.0, 4.0, 1.0)]
    ) == (-1.0, -2.0, 4.0, 5.0)
    assert geometry.union_bboxes(b for b in [(0, 0, 1, 2), (2, 1, 3, 4)]) == (0, 0, 3, 4)
    with pytest.raises(TypeError):
        geometry.union_bboxes([])


@pytest.mark.parametrize("points", [5, 200])
def test_polylines_offer_every_segment_near_a_point(points):
    """A short line offers all its segments, a long one those found by place."""
    line = [(i * 1.7, (i % 3) * 4.0) for i in range(points)]
    lines = geometry.Polylines([line])
    for x in range(0, 8 * points, 3):
        for y in (-1.0, 0.0, 3.0, 8.5):
            p = (x / 4, y)
            wanted = {s for s in geometry.segments(line) if geometry.distance_to_segment(p, s) <= 1}
            assert wanted <= set(lines.near(0, p, 1.0))
