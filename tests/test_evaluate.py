import hashlib
import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from schem2net import kicad
from schem2net.bench import evaluate, learn, reader
from schem2net.bench.corpus import Project
from schem2net.bench.verify import content_sha
from tests.test_verify import REFS, built, corpus, seal


def reading(out, prediction):
    seal = out.parents[2] / "verified_p.json"  # bench/build/p/<name>
    return {
        "pdf": content_sha(out / "schematic.pdf"),
        "seal": hashlib.sha256(seal.read_bytes()).hexdigest(),
        "stats": {"seconds": 1.0, "peak_rss_mb": 100},
        "prediction": prediction.model_dump(mode="json", by_alias=True),
    }


@pytest.fixture
def pilot(bench):
    out = built(bench, "ok", REFS, [])
    built(bench, "copy", ["C5", "C6"], [])  # quarantined below
    built(bench, "failed", ["R1", "R9"], [])
    projects = [Project(name=n, group=n, license="MIT") for n in ("ok", "copy", "failed")]
    loaded = corpus(bench, projects)
    with pytest.raises(ValueError, match="verify-corpus"):
        evaluate.admitted(loaded)
    found = seal(bench, projects)
    for r in found["designs"]:
        if r["name"] == "copy":
            r["decision"] = "quarantine"
    (bench / "verified_p.json").write_text(json.dumps(found))
    return loaded, out


def test_only_verified_unchanged_designs_are_scored(pilot, tmp_path):
    loaded, out = pilot
    assert [p.name for p in evaluate.admitted(loaded)] == ["failed", "ok"]
    preds = tmp_path / "preds"
    preds.mkdir()
    (preds / "run.json").write_text(json.dumps({"seal": evaluate._seal(loaded)}))
    reader.write(preds / "ok.json", reading(out, kicad.read_netlist(out / "truth.net")))
    with pytest.raises(FileExistsError):
        reader.write(preds / "ok.json", {})
    assert sorted(p.name for p in preds.iterdir()) == ["ok.json", "run.json"]  # no part left
    with pytest.raises(ValueError, match="failed has not been read"):
        evaluate.report(loaded, preds)
    failed = loaded.build_dir(loaded.projects[2]) / "schematic.pdf"
    reader.write(
        preds / "failed.failed.json",
        {"pdf": "0" * 64, "seal": evaluate._seal(loaded), "error": "MemoryError"},
    )
    with pytest.raises(ValueError, match="failed failed on another PDF"):
        evaluate.report(loaded, preds)
    (preds / "failed.failed.json").unlink()
    reader.write(
        preds / "failed.failed.json",
        {"pdf": content_sha(failed), "seal": evaluate._seal(loaded), "error": "MemoryError"},
    )
    report = evaluate.report(loaded, preds)
    assert report["designs"]["ok"]["pins_correct"] == report["designs"]["ok"]["pins"] == 6
    assert report["designs"]["failed"]["pins_correct"] == 0
    assert report["extra"]["ok"]["merges"] == 0 and report["extra"]["failed"]["failed"]
    assert report["size"] == {"designs": 2, "groups": 2}

    (out / "schematic.pdf").write_bytes((out / "schematic.pdf").read_bytes() + b"\n")
    record = json.loads((loaded.root / "verified_p.json").read_text())
    for r in record["designs"]:
        if r["name"] == "ok":
            r["files"]["pdf"] = content_sha(out / "schematic.pdf")  # resealed
    (loaded.root / "verified_p.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="read under another seal"):  # resealing voids readings
        evaluate.report(loaded, preds)
    (preds / "run.json").unlink()
    (preds / "run.json").write_text(json.dumps({"seal": evaluate._seal(loaded)}))
    with pytest.raises(ValueError, match="under another seal"):  # each reading
        evaluate.report(loaded, preds)  # keeps its seal: a fresh run.json changes nothing
    (out / "truth.net").write_text((out / "truth.net").read_text().replace("R1", "R7"))
    with pytest.raises(ValueError, match="ok: truth changed since it was verified"):
        evaluate.admitted(loaded)


def test_a_reading_that_dies_is_recorded_once(pilot, tmp_path, monkeypatch):
    loaded, _ = pilot
    run = subprocess.run
    calls = []

    def fake(cmd, **kwargs):
        if "--environment" in cmd:
            return run(cmd, **kwargs)
        calls.append(cmd)  # killed without a word, as a segfault is
        return subprocess.CompletedProcess(cmd, -11, "", "")

    monkeypatch.setattr(evaluate.subprocess, "run", fake)
    preds = tmp_path / "preds"
    evaluate.extract(loaded, preds)
    assert len(calls) == 2
    assert json.loads((preds / "ok.failed.json").read_text())["error"] == "exit -11"
    evaluate.extract(loaded, preds)  # read again: nothing left to read
    assert len(calls) == 2

    run_json = preds / "run.json"
    record = json.loads(run_json.read_text())
    run_json.unlink()
    run_json.write_text(json.dumps({**record, "fonts": {"count": 1049, "sha256": "x"}}))
    with pytest.raises(ValueError, match="platform or seal"):  # another machine's fonts
        evaluate.extract(loaded, preds)
    run_json.unlink()
    run_json.write_text(json.dumps({**record, "seal": "0" * 64}))
    with pytest.raises(ValueError, match="platform or seal"):  # read under an older seal
        evaluate.extract(loaded, preds)


def test_a_corpus_that_drifted_from_its_seal_is_not_scored(pilot):
    loaded, _ = pilot
    assert len(evaluate.admitted(loaded)) == 2  # unchanged
    p = loaded.projects
    changes = {
        "added": [*p, replace(p[0], name="extra")],
        "removed": p[:2],
        "moved": [replace(p[0], commit="b" * 40), *p[1:]],
        "regrouped": [replace(p[0], group="copy"), *p[1:]],
    }
    for projects in changes.values():
        with pytest.raises(ValueError, match="does not seal this corpus"):
            evaluate.admitted(replace(loaded, projects=projects))
    with pytest.raises(ValueError, match="settings: tier changed"):
        evaluate.admitted(replace(loaded, tier="development"))


def test_observable_pins_leave_out_parts_no_drawing_names(pilot, tmp_path):
    loaded, out = pilot
    path = loaded.root / "verified_p.json"
    sealed = json.loads(path.read_text())
    for r in sealed["designs"]:
        if r["name"] == "ok":
            r["text"] = {"refs_unprinted": ["U1"], "refs_channel": ["U2"]}
    path.write_text(json.dumps(sealed))
    preds = tmp_path / "preds"
    preds.mkdir()
    (preds / "run.json").write_text(json.dumps({"seal": evaluate._seal(loaded)}))
    reader.write(preds / "ok.json", reading(out, kicad.read_netlist(out / "truth.net")))
    reader.write(
        preds / "failed.failed.json", {"pdf": "x", "seal": evaluate._seal(loaded), "error": "x"}
    )
    with pytest.raises(ValueError):  # the failure is tied to another PDF
        evaluate.report(loaded, preds)
    (preds / "failed.failed.json").unlink()
    failed = loaded.build_dir(loaded.projects[2]) / "schematic.pdf"
    reader.write(
        preds / "failed.failed.json",
        {"pdf": content_sha(failed), "seal": evaluate._seal(loaded), "error": "x"},
    )
    report = evaluate.report(loaded, preds)
    assert report["designs"]["ok"]["pins"] == 6  # strict: every true pin
    assert report["observable_designs"]["ok"]["pins"] == 4  # without U1 and U2
    assert report["extra"]["ok"]["unprinted_pins"] == 1


def test_renderings_are_reported_beside_their_design_never_counted(bench, tmp_path):
    outs = {n: built(bench, n, REFS, []) for n in ("board", "board-bw")}
    projects = [
        Project(name="board", group="board", license="MIT"),
        Project(name="board-bw", group="board", license="MIT", variant_of="board"),
    ]
    loaded = corpus(bench, projects)
    (bench / "verified_p.json").write_text(json.dumps(seal(bench, projects)))
    preds = tmp_path / "preds"
    preds.mkdir()
    (preds / "run.json").write_text(json.dumps({"seal": evaluate._seal(loaded)}))
    for name, out in outs.items():
        reader.write(preds / f"{name}.json", reading(out, kicad.read_netlist(out / "truth.net")))
    report = evaluate.report(loaded, preds)
    assert report["size"] == {"designs": 1, "groups": 1}
    assert list(report["designs"]) == ["board"] and list(report["rendering_counts"]) == ["board-bw"]
    assert report["renderings"] == {"board": {"board": 1.0, "board-bw": 1.0}}
    assert report["by_generator"]["kicad"]["designs"] == 1


class _DirectPool:
    def __init__(self, max_workers: int):
        self.max_workers = max_workers

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def map(self, fn, items):
        return [fn(item) for item in items]


def test_learn_dev_designs_filters_split_source_and_missing_corpora(tmp_path, monkeypatch):
    projects = [
        SimpleNamespace(name="p_pdf", eagle="", easyeda=""),
        SimpleNamespace(name="p_eagle", eagle="board.sch", easyeda=""),
        SimpleNamespace(name="p_easy", eagle="", easyeda="board.json"),
        SimpleNamespace(name="p_test", eagle="test.sch", easyeda=""),
    ]
    loaded = SimpleNamespace(
        projects=projects,
        build_dir=lambda p: tmp_path / p.name,
        fold=lambda p: 1 if p.name == "p_easy" else 0,
        in_split=lambda p, split: split == "dev" and p.name != "p_test",
    )

    def fake_load(name, _bench_dir):
        if name == "z":
            raise FileNotFoundError(name)
        return loaded

    monkeypatch.setattr(learn.corpora, "load", fake_load)

    all_dev = learn.dev_designs(learn.Kind("az", lambda d: d, lambda r, o, w: ""), tmp_path)
    assert all_dev == [
        (("a", tmp_path / "p_pdf"), 0),
        (("a", tmp_path / "p_eagle"), 0),
        (("a", tmp_path / "p_easy"), 1),
    ]

    sourced = learn.dev_designs(
        learn.Kind("az", lambda d: d, lambda r, o, w: "", from_source=True), tmp_path
    )
    assert sourced == [
        (("a", tmp_path / "p_eagle"), 0),
        (("a", tmp_path / "p_easy"), 1),
    ]


def test_learn_reads_the_listed_dev_designs_as_their_generator(tmp_path, monkeypatch):
    projects = [SimpleNamespace(name="board"), SimpleNamespace(name="unseen")]
    loaded = SimpleNamespace(
        projects=projects,
        build_dir=lambda p: tmp_path / p.name,
        fold=lambda p: 2,
        in_split=lambda p, split: split == "dev" and p.name == "board",
    )
    monkeypatch.setattr(learn.corpora, "load", lambda _name, _dir: loaded)
    (tmp_path / "list.txt").write_text("# why\nw board kicad\nw unseen kicad\n")

    kind = learn.Kind("", lambda d: d, lambda r, o, w: "", listed="list.txt")
    assert learn.dev_designs(kind, tmp_path) == [(("kicad", tmp_path / "board"), 2)]


def test_learn_dispatches_uniformly_with_and_without_folds(tmp_path, monkeypatch):
    monkeypatch.setattr(learn, "ProcessPoolExecutor", _DirectPool)
    monkeypatch.setattr(learn.corpora, "FOLDS", 2)

    design_folds = {
        (("a", tmp_path / "d0"), 0),
        (("a", tmp_path / "d1"), 1),
    }
    monkeypatch.setattr(learn, "dev_designs", lambda _kind, _dir: sorted(design_folds))

    calls = []

    def fake_write(rows, out, workers):
        calls.append(([d.name for (_, d), _ in rows], out, workers))
        return f"written({len(rows)}, w={workers})"

    monkeypatch.setitem(learn.KINDS, "font", learn.Kind("c", lambda d: d[1].name, fake_write))

    out_plain = tmp_path / "plain"
    lines = learn.learn(["font"], tmp_path, out_plain, workers=3, folds=False)
    assert lines == [f"{out_plain}/written(2, w=3)"]
    assert calls == [(["d0", "d1"], out_plain, 3)]

    calls.clear()
    out_folds = tmp_path / "folds"
    lines = learn.learn(["font"], tmp_path, out_folds, workers=4, folds=True)
    assert lines == [
        f"{out_folds / 'fold-0'}/written(1, w=4)",
        f"{out_folds / 'fold-1'}/written(1, w=4)",
    ]
    assert calls == [
        (["d1"], out_folds / "fold-0", 4),
        (["d0"], out_folds / "fold-1", 4),
    ]


def test_learn_write_helpers_accept_uniform_signature_and_save_npz(tmp_path, monkeypatch):
    monkeypatch.setattr(learn.roles, "train", lambda by_gen: {"w": np.array([len(by_gen)])})
    monkeypatch.setattr(learn.designators, "train", lambda ex: {"d": np.array([len(ex)])})
    monkeypatch.setattr(learn.groups, "train", lambda ex: {"g": np.array([len(ex)])})

    role_msg = learn._write_roles([(("a", tmp_path), [(None, [1, 2])])], tmp_path, 2)
    assert role_msg == "roles.npz: paths of kicad 2"
    assert (tmp_path / "roles.npz").exists()

    desig_msg = learn._write_designators(
        [(("a", tmp_path), [("kicad", np.zeros((2, 1)), np.array([0, -1]))])], tmp_path, 2
    )
    assert desig_msg == "designators.npz: 1 designs, texts {'kicad': 1}"
    assert (tmp_path / "designators.npz").exists()

    group_msg = learn._write_groups(
        [(("c", tmp_path), ("kicad", np.zeros((2, 1)), np.array([1, -1])))], tmp_path, 2
    )
    assert group_msg == "groups.npz: 1 pairs of shapes in 1 designs"
    assert (tmp_path / "groups.npz").exists()


def test_an_older_extractor_without_a_font_table_is_probed(tmp_path, monkeypatch):
    """The comparator is probed with its own package, which may know no such tables."""
    from schem2net import profile
    from schem2net.bench import reader

    monkeypatch.delattr(profile, "font_file")
    monkeypatch.setattr(profile, "learned_file", lambda name: tmp_path / name)
    for name in reader.LEARNED:
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(reader, "FONTS", ("kicad_font.json", "absent.json"))
    files = reader.environment(None)["files"]
    assert sorted(files) == sorted((*reader.LEARNED, "kicad_font.json"))
