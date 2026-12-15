"""Paired comparisons must use the same source-group membership in both runs."""

import json
from dataclasses import asdict

import pytest
from typer.testing import CliRunner

from schem2net import cli
from schem2net.bench.score import Counts


def compare(tmp_path, before_groups, after_groups, regression=False):
    paths = [tmp_path / "before.json", tmp_path / "after.json"]
    for side, (path, groups) in enumerate(zip(paths, [before_groups, after_groups], strict=True)):
        designs = {
            f"d{i}": asdict(
                Counts(
                    designs=1,
                    pins=100,
                    pins_correct=(70 if i < 4 else 100) if regression and side else 90,
                )
            )
            for i in range(8)
        }
        path.write_text(
            json.dumps({"designs": designs, **({"groups": groups} if groups is not None else {})})
        )
    return CliRunner().invoke(cli.app, ["bench-compare", *map(str, paths)])


@pytest.mark.parametrize("reverse", [False, True])
def test_comparison_refuses_split_or_merged_source_groups(tmp_path, reverse):
    shared = {f"d{i}": "one-source" for i in range(8)}
    separate = {f"d{i}": f"source-{i}" for i in range(8)}
    before, after = (separate, shared) if reverse else (shared, separate)
    result = compare(tmp_path, before, after)
    assert result.exit_code == 1, result.output
    assert "cannot compare" in result.output and "source groups" in result.output


def test_regression_cannot_pass_by_splitting_the_candidate_group(tmp_path):
    shared = {f"d{i}": "one-source" for i in range(8)}
    separate = {f"d{i}": f"source-{i}" for i in range(8)}
    assert compare(tmp_path, shared, shared, regression=True).exit_code == 1
    result = compare(tmp_path, shared, separate, regression=True)
    assert result.exit_code == 1, result.output
    assert "source groups" in result.output


def test_equivalent_group_renames_keep_the_same_comparison(tmp_path):
    groups = {f"d{i}": f"source-{i // 2}" for i in range(8)}
    renamed = {name: "renamed-" + group for name, group in reversed(list(groups.items()))}
    original = compare(tmp_path, groups, groups)
    changed = compare(tmp_path, groups, renamed)
    assert original.exit_code == changed.exit_code == 0
    assert original.output == changed.output


@pytest.mark.parametrize("legacy_side", [0, 1])
def test_one_legacy_run_can_use_the_other_runs_groups(tmp_path, legacy_side):
    groups = {f"d{i}": "one-source" for i in range(8)}
    metadata = [groups, groups]
    metadata[legacy_side] = None
    result = compare(tmp_path, *metadata)
    assert result.exit_code == 0, result.output
    assert "8 designs in 1 groups" in result.output
