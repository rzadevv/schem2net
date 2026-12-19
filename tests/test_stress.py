"""Unit tests for Phase 0 bench diagnostics, --learned runner wiring, and stress transforms."""

import json
from pathlib import Path

import pytest

from schem2net import profile
from schem2net.bench import diagnose, runner, stress
from schem2net.primitives import Page, Text
from schem2net.primitives import Path as ShapePath


def test_diagnose_report_computes_power_accuracy_and_review_precision(tmp_path):
    report = {
        "corpus": "a",
        "split": "dev",
        "folds": None,
        "learned": None,
        "designs": {
            "d1": {
                "pins": 100,
                "pins_correct": 80,
                "signal_pins": 60,
                "signal_pins_correct": 54,
                "nets": 20,
                "nets_exact": 16,
                "refs_true": 10,
                "refs_common": 9,
                "values_known": 10,
                "values_correct": 7,
                "pins_wrong": 10,
                "pins_wrong_flagged": 8,
                "flagged_nets": 5,
                "wrong_flagged": 4,
                "pin_issues": 5,
                "pin_issues_wrong": 2,
                "pins_missed": 10,
                "pins_extra": 1,
            }
        },
    }
    p = tmp_path / "r.json"
    p.write_text(json.dumps(report), encoding="utf-8")
    out = diagnose.diagnose_report(p)
    t = out["total"]
    assert t["pin_accuracy"] == pytest.approx(0.80)
    assert t["signal_pin_accuracy"] == pytest.approx(0.90)
    assert t["power_pin_accuracy"] == pytest.approx(26 / 40)
    assert t["power_gap"] == pytest.approx((26 / 40) - 0.90)
    assert t["silent_error_rate"] == pytest.approx(0.02)
    assert t["review_precision"] == pytest.approx(0.60)


def test_stress_transforms_are_deterministic_and_preserve_structure():
    page = Page(
        1,
        100,
        80,
        paths=[
            ShapePath(1, [[(10, 10), (30, 10)]], 0.2, (0, 150, 0), None, seq=1),
            ShapePath(2, [[(40, 10), (45, 10), (45, 20)]], 0.2, (132, 0, 0), None, seq=2),
        ],
        texts=[Text(1, "R1", (12, 5, 16, 8), 1.3, 0.0, (0, 100, 100), 3)],
    )
    themed = stress.transform_page(page, "S1_theme")
    assert themed.paths[0].stroke != page.paths[0].stroke
    assert themed.texts[0].color != page.texts[0].color

    mono = stress.transform_page(page, "S2_mono")
    assert all(p.stroke == (0, 0, 0) for p in mono.paths if p.stroke)
    assert all(t.color == (0, 0, 0) for t in mono.texts)

    scaled_a = stress.transform_page(page, "S4_scaled", seed=42)
    scaled_b = stress.transform_page(page, "S4_scaled", seed=42)
    assert scaled_a.paths[0].subpaths == scaled_b.paths[0].subpaths
    assert scaled_a.paths[0].subpaths[0][1][0] == pytest.approx(15.0, abs=0.05)

    shuf_a = stress.transform_page(page, "S5_shuffled", seed=7)
    shuf_b = stress.transform_page(page, "S5_shuffled", seed=7)
    assert [p.seq for p in shuf_a.paths] == [p.seq for p in shuf_b.paths]
    assert len(shuf_a.paths) >= len(page.paths)


def test_runner_passes_learned_dir(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(profile, "use_learned", lambda path: seen.append(path))

    class _DummyProj:
        name = "d1"

    class _DummyCorpus:
        projects = [_DummyProj()]

        @staticmethod
        def in_split(_p, _s):
            return True

        @staticmethod
        def split(_p):
            return "dev"

        @staticmethod
        def build_dir(_p):
            return tmp_path

    # Directly test _judge to avoid spawning a subprocess in unit tests.
    monkeypatch.setattr(runner.kicad, "read_netlist", lambda _p: object())
    out = runner._judge(tmp_path, tmp_path / "cand", lambda _p: object(), lambda _a, _b: 123)
    assert out == 123
    assert seen == [Path(tmp_path / "cand")]
