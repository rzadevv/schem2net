"""A regression gate must compare the same truth, not silently lose a metric."""

import json
from dataclasses import asdict

import pytest
from typer.testing import CliRunner

from schem2net import cli
from schem2net.bench import evaluate
from schem2net.bench.reader import LEARNED
from schem2net.bench.score import Counts


def compare(tmp_path, before, after):
    paths = [tmp_path / "before.json", tmp_path / "after.json"]
    for path, designs in zip(paths, [before, after], strict=True):
        path.write_text(json.dumps({"designs": designs}))
    return CliRunner().invoke(cli.app, ["bench-compare", *map(str, paths)])


@pytest.mark.parametrize("field", ["pins", "signal_pins", "nets", "pairs_true", "refs_true"])
def test_comparison_refuses_a_changed_truth_total(tmp_path, field):
    counts = asdict(Counts(designs=1, pins=100, pins_correct=90))
    before = {"board": counts | {field: 10}}
    after = {"board": counts | {field: 0}}
    result = compare(tmp_path, before, after)
    assert result.exit_code == 1, result.output
    assert "truth" in result.output and "board" in result.output and field in result.output
    assert "metric" not in result.output


def test_truth_totals_are_checked_per_design_not_just_pooled(tmp_path):
    small = asdict(Counts(designs=1, pins=10, pins_correct=9))
    large = asdict(Counts(designs=1, pins=20, pins_correct=18))
    result = compare(tmp_path, {"a": small, "b": large}, {"a": large, "b": small})
    assert result.exit_code == 1, result.output
    assert "truth" in result.output and "a" in result.output and "b" in result.output


def test_prediction_dependent_value_denominators_can_change(tmp_path):
    counts = asdict(Counts(designs=1, pins=10, pins_correct=9, refs_true=2))
    result = compare(tmp_path, {"board": counts}, {"board": counts | {"values_known": 1}})
    assert result.exit_code == 0, result.output


def test_same_zero_pin_truth_remains_comparable(tmp_path):
    counts = asdict(Counts(designs=1, refs_true=2))
    result = compare(tmp_path, {"board": counts}, {"board": counts})
    assert result.exit_code == 0, result.output


def _write_report(path, designs, **extra):
    path.write_text(json.dumps({"designs": designs, **extra}))
    return path


def test_compare_reports_empty_and_regression_and_improvement(tmp_path):
    empty_a = _write_report(tmp_path / "empty_a.json", {})
    empty_b = _write_report(tmp_path / "empty_b.json", {})
    out, failed = evaluate.compare_reports(empty_a, empty_b)
    assert out == []
    assert failed == ["no designs in common"]

    good = asdict(Counts(designs=1, pins=100, pins_correct=95, pins_wrong=5, pins_wrong_flagged=5))
    bad = asdict(
        Counts(
            designs=1,
            pins=100,
            pins_correct=70,
            pins_wrong=30,
            pins_wrong_flagged=0,
            pages_failed=1,
        )
    )
    before = _write_report(tmp_path / "good.json", {"a": good, "b": good})
    after = _write_report(tmp_path / "bad.json", {"a": bad, "b": bad})
    out, failed = evaluate.compare_reports(before, after)
    assert "pin accuracy is lower" in failed
    assert "silent errors are higher" in failed
    assert "more pages failed" in failed
    assert any(line.startswith("protocol: ") for line in out)

    out, failed = evaluate.compare_reports(after, before)
    assert failed == []
    assert "pin accuracy is higher" in out
    assert any(line.startswith("protocol: ") for line in out)


def test_compare_reports_checks_probe_and_group_compatibility(tmp_path):
    counts = asdict(Counts(designs=1, pins=10, pins_correct=9))
    learned_file = next(iter(LEARNED))
    probe = {
        "seal": "s1",
        "python": "3.13",
        "machine": "x86_64",
        "pdfium": "1",
        "fonts": "f1",
        "embedded": True,
        "dependencies": {"numpy": "2.0"},
        "files": {learned_file: "hash1", "lib": "a"},
    }
    plain = _write_report(tmp_path / "plain.json", {"a": counts})
    eval_a = _write_report(tmp_path / "eval_a.json", {"a": counts}, run=probe)
    _, failed = evaluate.compare_reports(plain, eval_a)
    assert failed == ["cannot compare an evaluate reading with a bench run"]

    eval_b = _write_report(
        tmp_path / "eval_b.json",
        {"a": counts},
        run={**probe, "files": {learned_file: "hash2", "lib": "b"}, "seal": "s2"},
    )
    _, failed = evaluate.compare_reports(eval_a, eval_b)
    assert failed == ["cannot compare runs read apart: library, seal"]

    eval_c = _write_report(
        tmp_path / "eval_c.json",
        {"a": counts, "b": counts},
        groups={"a": "g1", "b": "g1"},
    )
    eval_d = _write_report(
        tmp_path / "eval_d.json",
        {"a": counts, "b": counts},
        groups={"a": "g1", "b": "g2"},
    )
    _, failed = evaluate.compare_reports(eval_c, eval_d)
    assert failed == ["cannot compare runs with different source groups"]
