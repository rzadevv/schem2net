"""Break bench JSON reports down by signal vs. power accuracy, safety, and worst designs."""

import json
import sys
from pathlib import Path


def _ratio(num: int | float, den: int | float) -> float | None:
    return (num / den) if den else None


def _design_metrics(raw: dict) -> dict[str, float | int | None]:
    pins = raw.get("pins", 0)
    pins_ok = raw.get("pins_correct", 0)
    sig_pins = raw.get("signal_pins", 0)
    sig_ok = raw.get("signal_pins_correct", 0)
    pwr_pins = max(pins - sig_pins, 0)
    pwr_ok = max(pins_ok - sig_ok, 0)
    pin_acc = _ratio(pins_ok, pins)
    sig_acc = _ratio(sig_ok, sig_pins)
    pwr_acc = _ratio(pwr_ok, pwr_pins)
    pwr_gap = (pwr_acc - sig_acc) if (pwr_acc is not None and sig_acc is not None) else None
    wrong = raw.get("pins_wrong", 0)
    wrong_flagged = raw.get("pins_wrong_flagged", 0)
    flagged_nets = raw.get("flagged_nets", 0)
    wrong_flagged_nets = raw.get("wrong_flagged", 0)
    pin_issues = raw.get("pin_issues", 0)
    pin_issues_wrong = raw.get("pin_issues_wrong", 0)
    review_total = flagged_nets + pin_issues
    return {
        "pins": pins,
        "power_pins": pwr_pins,
        "pin_accuracy": pin_acc,
        "signal_pin_accuracy": sig_acc,
        "power_pin_accuracy": pwr_acc,
        "power_gap": pwr_gap,
        "net_exact": _ratio(raw.get("nets_exact", 0), raw.get("nets", 0)),
        "component_recall": _ratio(raw.get("refs_common", 0), raw.get("refs_true", 0)),
        "value_accuracy": _ratio(raw.get("values_correct", 0), raw.get("values_known", 0)),
        "silent_error_rate": _ratio(wrong - wrong_flagged, pins),
        "pin_flag_recall": _ratio(wrong_flagged, wrong),
        "review_precision": _ratio(wrong_flagged_nets + pin_issues_wrong, review_total),
        "review_items_per_100_pins": _ratio(100 * review_total, pins),
        "missed_pin_rate": _ratio(raw.get("pins_missed", 0), pins),
        "extra_pin_rate": _ratio(raw.get("pins_extra", 0), pins),
    }


def diagnose_report(json_path: Path) -> dict:
    """Compute corpus-level and worst-5-design diagnostics from a bench JSON file."""
    data = json.loads(json_path.read_text(encoding="utf-8"))
    designs = data.get("designs", {})
    totals: dict[str, int] = {}
    per_design: list[tuple[str, dict]] = []
    for name, raw in sorted(designs.items()):
        for k, v in raw.items():
            if isinstance(v, int):
                totals[k] = totals.get(k, 0) + v
        per_design.append((name, _design_metrics(raw)))
    worst = sorted(
        per_design,
        key=lambda item: item[1]["pin_accuracy"] if item[1]["pin_accuracy"] is not None else 1.0,
    )[:5]
    return {
        "file": str(json_path),
        "corpus": data.get("corpus"),
        "split": data.get("split"),
        "folds": data.get("folds"),
        "learned": data.get("learned"),
        "designs": len(designs),
        "total": _design_metrics(totals),
        "worst": worst,
    }


def _fmt(value: float | int | None, signed: bool = False) -> str:
    if value is None:
        return "     n/a"
    if isinstance(value, int):
        return f"{value:8d}"
    return f"{value:+8.4f}" if signed else f"{value:8.4f}"


def main(argv: list[str] | None = None) -> int:
    paths = [Path(arg) for arg in (argv if argv is not None else sys.argv[1:])]
    if not paths:
        print("usage: python -m schem2net.bench.diagnose REPORT.json [...]", file=sys.stderr)
        return 2
    header = (
        f"{'corpus':8} {'n':>3} {'pins':>6} {'pin_acc':>8} {'sig_acc':>8} {'pwr_acc':>8} "
        f"{'pwr_gap':>8} {'net_ex':>8} {'ref_rec':>8} {'val_acc':>8} {'silent':>8} "
        f"{'flag_r':>8} {'rev_p':>8} {'rev/100':>8} {'missed':>8}"
    )
    print(header)
    reports = [diagnose_report(p) for p in paths]
    for rep in reports:
        t = rep["total"]
        print(
            f"{str(rep['corpus'] or Path(rep['file']).stem):8} {rep['designs']:3d} "
            f"{t['pins']:6d} {_fmt(t['pin_accuracy'])} {_fmt(t['signal_pin_accuracy'])} "
            f"{_fmt(t['power_pin_accuracy'])} {_fmt(t['power_gap'], signed=True)} "
            f"{_fmt(t['net_exact'])} {_fmt(t['component_recall'])} {_fmt(t['value_accuracy'])} "
            f"{_fmt(t['silent_error_rate'])} {_fmt(t['pin_flag_recall'])} "
            f"{_fmt(t['review_precision'])} {_fmt(t['review_items_per_100_pins'])} "
            f"{_fmt(t['missed_pin_rate'])}"
        )
    print()
    for rep in reports:
        print(f"Worst 5 designs in corpus {rep['corpus']} ({rep['file']}):")
        for name, m in rep["worst"]:
            print(
                f"  {name[:40]:40} pins={m['pins']:4d} pin={_fmt(m['pin_accuracy']).strip()} "
                f"sig={_fmt(m['signal_pin_accuracy']).strip()} "
                f"pwr={_fmt(m['power_pin_accuracy']).strip()} "
                f"ref_rec={_fmt(m['component_recall']).strip()} "
                f"rev_p={_fmt(m['review_precision']).strip()} "
                f"silent={_fmt(m['silent_error_rate']).strip()}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
