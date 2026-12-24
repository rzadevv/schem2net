"""Read a verified corpus once, then score the saved predictions.

Extraction and scoring are apart: each design is read in a process of its own, with
the shipped models, drawing only, under a memory ceiling, and its prediction and
timing are written once and never overwritten. Scoring reads only what was saved, so
it can be repeated without reading the PDFs again. Only designs `verify-corpus`
admitted are read; a corpus held out whole needs SCHEM2NET_HOLDOUT=1, as `bench` does.
"""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from schem2net import kicad
from schem2net.bench import corpus as corpora
from schem2net.bench import reader
from schem2net.bench.reader import FONTS, LEARNED
from schem2net.bench.score import (
    PIN_MARGIN,
    SILENT_MARGIN,
    Counts,
    compare,
    intervals,
    score,
    summary,
    verdict,
    wiring_mistakes,
)
from schem2net.bench.verify import content_sha, drift, generator
from schem2net.ir import Design

SECONDS = 1800  # a design still being read after this has failed
READER = reader.__file__


def _records(corpus: corpora.Corpus) -> dict[str, dict]:
    path = corpus.root / f"verified_{corpus.name}.json"
    return {r["name"]: r for r in json.loads(path.read_text(encoding="utf-8"))["designs"]}


def admitted(corpus: corpora.Corpus) -> list[corpora.Project]:
    """The corpus's designs verify-corpus admitted, each checked to be unchanged."""
    path = corpus.root / f"verified_{corpus.name}.json"
    if not path.exists():
        raise ValueError(f"{path} is missing: run verify-corpus {corpus.name} first")
    # The corpus must be the one sealed: no design added, removed or regrouped, no
    # source moved to another revision, no setting changed.
    changed = drift(corpus, json.loads(path.read_text(encoding="utf-8")))
    if changed:
        raise ValueError(f"{path} does not seal this corpus: {'; '.join(changed[:5])}")
    records = _records(corpus)
    split = "holdout" if corpus.tier == "independent" else "all"
    found = []
    for p in sorted(corpus.projects, key=lambda p: p.name):
        record = records.get(p.name)
        if not record or record["decision"] != "verified" or not corpus.in_split(p, split):
            continue
        out = corpus.build_dir(p)
        for label, file in (("pdf", "schematic.pdf"), ("truth", "truth.net")):
            if content_sha(out / file) != record["files"][label]:
                raise ValueError(f"{p.name}: {label} changed since it was verified")
        found.append(p)
    return found


def extract(
    corpus: corpora.Corpus,
    out: Path,
    workers: int = 2,
    library: Path | None = None,
    python: str = sys.executable,
):
    """Read each admitted design not read yet into out/<name>.json, with the schem2net
    installed for `python`: the candidate's own, or a comparator's."""
    out.mkdir(parents=True, exist_ok=True)
    # Another release is read as installed: no source tree of the runner's may shadow it.
    dropped = {"SCHEM2NET_LIBRARY"} | ({"PYTHONPATH"} if python != sys.executable else set())
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONHASHSEED="0")
    record = out / "run.json"
    seal = _seal(corpus)
    expected = {**_probe(env, python, library), "seal": seal}
    if not record.exists():
        reader.write(record, expected)
    if json.loads(record.read_text(encoding="utf-8")) != expected:
        raise ValueError(f"{out} was read with other code, models, library, platform or seal")

    def one(project):
        target = out / project.name
        if any(target.with_suffix(s).exists() for s in (".json", ".failed.json")):
            return
        pdf = corpus.build_dir(project) / "schematic.pdf"
        reading = target.with_suffix(".json")
        cmd = [python, "-P", READER, str(pdf), content_sha(pdf), seal, str(reading)]
        try:
            done = subprocess.run(
                cmd + ([str(library)] if library else []),
                env=env, capture_output=True, text=True, timeout=SECONDS,
            )  # fmt: skip
            error = (done.stderr.strip().splitlines() or [f"exit {done.returncode}"])[-1]
        except subprocess.TimeoutExpired:
            done, error = None, f"still reading after {SECONDS} s"
        if done is None or done.returncode:
            failed = {"pdf": content_sha(pdf), "seal": seal, "error": error}
            reader.write(target.with_suffix(".failed.json"), failed)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, admitted(corpus)))
    if json.loads(record.read_text(encoding="utf-8")) != expected:
        raise ValueError(f"the code, models, library or platform changed while {out} was read")


def report(corpus: corpora.Corpus, out: Path) -> dict:
    """Scores of the saved predictions: per design, generator and group, with grouped
    intervals, in the form bench-compare reads."""
    run = json.loads((out / "run.json").read_text(encoding="utf-8"))
    if run.get("seal") != _seal(corpus):
        raise ValueError(f"{out} was read under another seal of the corpus")
    designs, observable, extra, groups = {}, {}, {}, {}
    records = _records(corpus)
    for p in admitted(corpus):
        truth = kicad.read_netlist(corpus.build_dir(p) / "truth.net")
        saved = out / f"{p.name}.json"
        if saved.exists():
            reading = json.loads(saved.read_text(encoding="utf-8"))
            if reading.get("seal") != run["seal"]:
                raise ValueError(f"{p.name} was read under another seal of the corpus")
            if reading["pdf"] != content_sha(corpus.build_dir(p) / "schematic.pdf"):
                raise ValueError(f"{p.name} was read from another PDF than the one verified")
            predicted = Design.model_validate(reading["prediction"])
            counts = score(predicted, truth)
            found = {**reading["stats"], **wiring_mistakes(predicted, truth)}
        else:  # the whole design failed: none of its pins is right
            failed = out / f"{p.name}.failed.json"
            if not failed.exists():
                raise ValueError(f"{p.name} has not been read")
            record = json.loads(failed.read_text(encoding="utf-8"))
            if record.get("seal") != run["seal"]:
                raise ValueError(f"{p.name} failed under another seal of the corpus")
            if record["pdf"] != content_sha(corpus.build_dir(p) / "schematic.pdf"):
                raise ValueError(f"{p.name} failed on another PDF than the one verified")
            counts = score(Design(source=truth.source), truth)
            found = {"failed": record["error"]}
        designs[p.name] = counts
        text = records[p.name].get("text") or {}
        # Secondary: only the parts a drawing can name, without those the source does
        # not print and the instances of a channel drawn once.
        hidden = {*text.get("refs_unprinted", []), *text.get("refs_channel", [])}
        seen = _without(truth, hidden)
        observable[p.name] = score(
            predicted if saved.exists() else Design(source=truth.source), seen
        )
        extra[p.name] = {
            "generator": generator(p),
            "evidence": records[p.name]["evidence"],
            "unprinted": text.get("refs_unprinted", []),
            # Scored as any pin: the truth is not changed, but how many there are is shown.
            "unprinted_pins": sum(
                ref in text.get("refs_unprinted", [])
                for n in truth.nets
                if len(set(n.pins)) >= 2
                for ref, _ in set(n.pins)
            ),
            "channels": text.get("refs_channel", []),
            **found,
        }
        if p.variant_of:
            extra[p.name]["variant_of"] = p.variant_of
        groups[p.name] = corpus.groups[p.name]
    # Renderings of a design are reported beside it, not counted as designs of their own.
    names = [n for n in designs if "variant_of" not in extra[n]]
    if not names:
        raise ValueError("no design of the corpus is admitted")
    renderings: dict[str, dict] = {}
    for n, e in extra.items():
        if "variant_of" in e:
            base = e["variant_of"]
            known = designs[base].metrics()["pin_accuracy"] if base in designs else None
            renderings.setdefault(base, {base: known})
            renderings[base][n] = designs[n].metrics()["pin_accuracy"]
    by_generator = {}
    for g in sorted({extra[n]["generator"] for n in names}):
        chosen = [n for n in names if extra[n]["generator"] == g]
        by_generator[g] = {
            "designs": len(chosen),
            "groups": len({groups[n] for n in chosen}),
            "total": summary([designs[n] for n in chosen]),
            "failed": sum("failed" in extra[n] for n in chosen),
        }
    by_evidence = {
        e: summary([designs[n] for n in names if extra[n]["evidence"] == e])
        for e in sorted({extra[n]["evidence"] for n in names})
    }
    return {
        "corpus": corpus.name,
        "tier": corpus.tier,
        "run": run,
        "size": {"designs": len(names), "groups": len({groups[n] for n in names})},
        "total": summary([designs[n] for n in names]),
        "intervals": intervals([designs[n] for n in names], [groups[n] for n in names]),
        "by_generator": by_generator,
        "by_evidence": by_evidence,
        "observable": summary([observable[n] for n in names]),
        "observable_designs": {n: asdict(observable[n]) for n in names},
        "renderings": renderings,
        "designs": {n: asdict(designs[n]) for n in names},  # what bench-compare reads
        "rendering_counts": {n: asdict(c) for n, c in designs.items() if n not in names},
        "extra": extra,
        "groups": {n: groups[n] for n in names},
    }


def _without(truth: Design, refs: set[str]) -> Design:
    """The truth without these parts and their pins."""
    return truth.model_copy(
        update={
            "components": [c for c in truth.components if c.ref not in refs],
            "nets": [
                n.model_copy(update={"pins": [q for q in n.pins if q[0] not in refs]})
                for n in truth.nets
            ],
        }
    )


def _probe(env: dict, python: str, library: Path | None) -> dict:
    """What a reading depends on, asked of the Python the designs are read with: the
    extractor's code, the learned and library files it loads, and its platform."""
    cmd = [python, "-P", READER, "--environment"]
    found = subprocess.run(
        cmd + ([str(library)] if library else []), env=env, capture_output=True, text=True
    )
    if found.returncode:
        raise ValueError(f"cannot load schem2net to read with: {found.stderr.strip()[-300:]}")
    return json.loads(found.stdout)


def _seal(corpus: corpora.Corpus) -> str:
    path = corpus.root / f"verified_{corpus.name}.json"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare_reports(before: Path, after: Path) -> tuple[list[str], list[str]]:
    """Compare two bench runs design by design. Returns (stdout_lines, stderr_lines)."""
    loaded = [json.loads(path.read_text(encoding="utf-8")) for path in (before, after)]
    runs = [run["designs"] for run in loaded]
    names = sorted(runs[0].keys() & runs[1].keys())
    out: list[str] = []
    for path, run in zip((before, after), runs, strict=True):
        if left := sorted(run.keys() - set(names)):
            out.append(f"{path}: {len(left)} designs not in the other run: {', '.join(left)}")
    if runs[0].keys() != runs[1].keys():
        return out, ["cannot compare runs with different designs"]
    if not names:
        return out, ["no designs in common"]

    # Two `evaluate` readings compare only under one seal, on one platform, both with the
    # same library or none; never with a `bench` run.
    probes = [run.get("run") for run in loaded]
    if any(probes) and not all(probes):
        return out, ["cannot compare an evaluate reading with a bench run"]
    if all(probes):
        deps = [p.get("dependencies", {}) for p in probes]
        libs = [
            {k: v for k, v in p.get("files", {}).items() if k not in LEARNED + FONTS}
            for p in probes
        ]
        apart = [
            k
            for k in ("seal", "python", "machine", "pdfium", "fonts", "embedded")
            if probes[0].get(k) != probes[1].get(k)
        ]
        apart += [d for d in deps[0].keys() | deps[1].keys() if deps[0].get(d) != deps[1].get(d)]
        apart += ["library"] * (libs[0] != libs[1])
        if apart:
            return out, [f"cannot compare runs read apart: {', '.join(sorted(apart))}"]

    # Older runs may omit groups; use the available metadata for both.
    recorded = [run.get("groups") or {} for run in loaded]
    if all(recorded):
        # A group's first design identifies its membership even if its name changes.
        memberships = []
        for mapping in recorded:
            first: dict[str, str] = {}
            memberships.append([first.setdefault(mapping.get(n, n), n) for n in names])
        if memberships[0] != memberships[1]:
            return out, ["cannot compare runs with different source groups"]

    known = recorded[1] or recorded[0]
    groups = [known.get(n, n) for n in names]
    counts = [[Counts(**run[n]) for n in names] for run in runs]
    # These totals depend only on truth. A missing denominator can otherwise hide
    # a metric, letting an incomparable run pass the regression gate.
    truth_fields = ("pins", "signal_pins", "nets", "pairs_true", "refs_true")
    different = []
    for name, first, second in zip(names, *counts, strict=True):
        changed = [
            f"{field} {getattr(first, field)} -> {getattr(second, field)}"
            for field in truth_fields
            if getattr(first, field) != getattr(second, field)
        ]
        if changed:
            different.append(f"{name}: {', '.join(changed)}")
    if different:
        return out, ["cannot compare runs with different truth totals:", *different]

    changes = compare(*counts, groups)
    out.append(f"{len(names)} designs in {len(set(groups))} groups")
    out.append(f"{'metric':32} {'before':>8} {'after':>8} {'change':>8}  95% interval")
    for name, (first, second, change, low, high) in changes.items():
        out.append(f"{name:32} {first:8.4f} {second:8.4f} {change:+8.4f}  {low:+.4f} {high:+.4f}")

    pins, silent = changes.get("pin_accuracy"), changes.get("silent_error_rate")
    failed = []
    if pins and pins[4] <= PIN_MARGIN:
        failed.append("pin accuracy is lower")
    if silent and silent[2] > SILENT_MARGIN:
        failed.append("silent errors are higher")
    if sum(c.pages_failed for c in counts[1]) > sum(c.pages_failed for c in counts[0]):
        failed.append("more pages failed")
    if pins and pins[3] > 0:
        out.append("pin accuracy is higher")
    if pins and silent:
        for name, outcome in verdict(changes).items():
            out.append(f"protocol: {name}: {outcome}")
    return out, failed
