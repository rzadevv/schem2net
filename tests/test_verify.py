import json
import math
import os
import shutil
import subprocess
from dataclasses import replace

import pypdfium2 as pdfium
import pytest

from schem2net import export, kicad
from schem2net.bench import corpus as corpora
from schem2net.bench import verify as verifying
from schem2net.bench.corpus import Corpus, Project
from schem2net.bench.verify import _words, check_sealed, verify
from schem2net.ir import Component, Design, Net, Pin, Source
from tests.conftest import PdfBuilder, _set_creator


def pdf(path, words, drawn=True):
    """A one-page PDF whose text layer holds these words, with lines drawn or not."""
    page = PdfBuilder()
    for k in range(60 if drawn else 0):  # a vector drawing's wires
        page.line((100, 10 + 5 * k), (200, 10 + 5 * k))
    for i, w in enumerate(words):
        page.text(*w) if isinstance(w, tuple) else page.text(w, 20, 780 - 12 * i)
    page.save(path)


def truth(path, refs, names=()):
    """A netlist joining pin 1 of each part in pairs, the nets named as given."""
    nets = [
        Net(id=str(k), name=names[k] if k < len(names) else f"N${k}", pins=[(a, "1"), (b, "1")])
        for k, (a, b) in enumerate(zip(refs[::2], refs[1::2], strict=False))
    ]
    design = Design(
        source=Source(file="x"),
        components=[Component(ref=r, pins=[Pin(num="1")]) for r in refs],
        nets=nets,
    )
    path.write_text(export.kicad_netlist(design))


def git(repo, *args, when="2026-01-01T00:00:00"):
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True, text=True, env=env,
    ).stdout.strip()  # fmt: skip


def built(bench, name, refs, words, names=()):
    out = bench / "build" / "p" / name
    out.mkdir(parents=True)
    pdf(out / "schematic.pdf", words)
    truth(out / "truth.net", refs, names)
    return out


def corpus(bench, projects, tier="exploratory", holdout_share=0.0):
    return Corpus(
        name="p",
        root=bench,
        test_share=0.0,
        projects=projects,
        holdout_share=holdout_share,
        tier=tier,
    )


def seal(bench, projects, refs=(), tier="exploratory", holdout_share=0.0, forks=None):
    projects = [replace(p, group=p.group or p.name) for p in projects]
    return verify(
        corpus(bench, projects, tier, holdout_share),
        [bench / "build", *refs],
        github=lambda repo: (forks or {}).get(repo),
    )


def records(bench, projects, *args, **kwargs):
    return {r["name"]: r for r in seal(bench, projects, *args, **kwargs)["designs"]}


REFS = ["R1", "R2", "C1", "C2", "U1", "U2"]


@pytest.fixture
def unchecked_builds(monkeypatch):
    """Builds made by hand of repositories never cloned, for tests of other rules:
    build provenance has tests of its own."""
    monkeypatch.setattr(verifying, "_built_from", lambda *args: [])


def test_an_export_is_verified_and_hashed(bench):
    built(bench, "ok", REFS, [])
    found = records(bench, [Project(name="ok", license="MIT")])["ok"]
    assert found["decision"] == "verified" and found["evidence"] == "export"
    assert set(found["files"]) == {"pdf", "truth"} and found["generator"] == "kicad"


def test_a_published_pdf_must_print_the_truths_parts_and_names(bench):
    names = ["SDA", "SCL", "D3"]
    words = ["R1", "R2", "C1", ("C", 300, 400), ("2", 307.5, 400), "U1A", "U2", "SDA", "SCL"]
    built(bench, "good", REFS, [*words, "D[0..7]"], names)
    built(bench, "other", REFS, ["R1", "R2", "R7", "R8", "R9", "R11", "C1", "C2"])
    built(bench, "unread", REFS, [])
    projects = [
        Project(name=n, pdf="s.pdf", pcb="b.PcbDoc", license="MIT")
        for n in ("good", "other", "unread")
    ]
    found = records(bench, projects)
    assert found["good"]["decision"] == "verified", found["good"]["reasons"]
    assert found["good"]["text"]["refs_printed"] == 1.0  # C2 drawn a letter at a time
    assert found["good"]["text"]["names_printed"] == 1.0  # D3 by its bus D[0..7]
    reasons = " ".join(found["other"]["reasons"])
    assert "2 of 6 designators not in the PDF" in reasons
    assert "names 4 parts the truth lacks" in reasons
    assert found["unread"]["evidence"] == "revision only"  # no commit ties it to a source
    assert found["unread"]["reasons"][0].startswith("evidence: no readable text")


def board_repo(bench, owner):
    """A repository holding board.sch and board.pdf, cloned as build-corpus clones it."""
    repo = bench / "cache" / "repos" / f"{owner}_board"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "remote", "add", "origin", f"https://github.com/{owner}/board")
    return repo


def built_from(bench, repo, project, refs, words, when="2026-01-15T00:00:00"):
    """A build of the project as build-corpus makes it: the repository's PDF, the
    truth, and the inputs it used. The PDF is committed first, as published."""
    out = built(bench, project.name, refs, words)
    (repo / "board.pdf").write_bytes((out / "schematic.pdf").read_bytes())
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "print", when=when)
    return recorded(repo, replace(project, commit=git(repo, "rev-parse", "HEAD")), out)


def recorded(repo, project, out):
    used = {"schematic_file": repo / "board.sch", "pdf_file": out / "schematic.pdf"}
    corpora._record_inputs(project, out, used)
    return project


def test_a_pdf_older_than_its_source_is_quarantined(bench):
    repo = board_repo(bench, "me")
    (repo / "board.sch").write_text('<eagle version="9.6.2"><sheet></sheet></eagle>')
    project = Project(
        name="stale", repo="https://github.com/me/board",
        eagle="board.sch", pdf="board.pdf", license="CERN-OHL-S-2.0",
    )  # fmt: skip
    project = built_from(bench, repo, project, REFS, REFS)
    (repo / "board.sch").write_text('<eagle version="9.6.2"><sheet></sheet>changed</eagle>')
    git(repo, "commit", "-qam", "edit", when="2026-02-01T00:00:00")
    head = git(repo, "rev-parse", "HEAD")
    project = recorded(repo, replace(project, commit=head), bench / "build" / "p" / "stale")
    found = records(bench, [project])["stale"]
    assert found["reasons"] == ["mismatch: the PDF is older than the source's last change"]
    assert found["files"]["schematic_file"].startswith("git:")
    assert found["source_version"] == "9.6.2" and found["license_file"] is None

    # Printed again after the change, its text outlined: hard to read, not a mismatch.
    fresh = replace(project, name="fresh")
    fresh = built_from(bench, repo, fresh, ["R7", "R8"], [], when="2026-03-01T00:00:00")
    found = records(bench, [fresh], tier="independent", holdout_share=1.0)["fresh"]
    assert found["decision"] == "verified" and found["evidence"] == "revision only"

    # Made by another program, nothing but the folder ties it to the source.
    pdf_file = bench / "build" / "p" / "fresh" / "schematic.pdf"
    _set_creator(pdf_file, "KiCad 8.0")
    shutil.copy(pdf_file, repo / "board.pdf")
    git(repo, "commit", "-qam", "other", when="2026-04-01T00:00:00")
    other = replace(fresh, commit=git(repo, "rev-parse", "HEAD"))
    recorded(repo, other, pdf_file.parent)
    found = records(bench, [other])["fresh"]
    assert found["decision"] == "quarantine"
    assert "by kicad, not its source" in found["reasons"][0]


def test_a_build_is_of_the_manifests_files_at_its_commit(bench):
    """Two repositories with files of the same names: a build of one is no build of
    the other, and a build that does not say what it was made from is not trusted."""
    projects = []
    for owner, refs in (("a", REFS), ("b", ["R7", "R8"])):
        repo = board_repo(bench, owner)
        (repo / "board.sch").write_text(f'<eagle version="9.6.2"><sheet></sheet>{owner}</eagle>')
        project = Project(
            name=owner, repo=f"https://github.com/{owner}/board",
            eagle="board.sch", pdf="board.pdf", license="MIT",
        )  # fmt: skip
        projects.append(built_from(bench, repo, project, refs, refs))
    a, b = projects
    assert all(r["reasons"] == [] for r in records(bench, projects).values())

    # a's folder holding b's build, as a renamed project's stale folder can.
    shutil.rmtree(bench / "build" / "p" / "a")
    shutil.copytree(bench / "build" / "p" / "b", bench / "build" / "p" / "a")
    found = records(bench, [a])["a"]
    assert found["decision"] == "quarantine"
    assert set(found["reasons"]) >= {
        "provenance: the built PDF is not the manifest's PDF at its commit",
        "provenance: built from another repository or commit than the manifest's",
        "provenance: the built schematic is not the manifest's at its commit",
    }
    # Nor when the only clone at hand is the other repository's.
    shutil.rmtree(bench / "cache" / "repos" / "a_board")
    found = records(bench, [a])["a"]
    assert set(found["reasons"]) >= {
        "provenance: no clone of the manifest's repository to check against",
        "provenance: built from another repository or commit than the manifest's",
    }
    (bench / "build" / "p" / "a" / corpora.INPUTS).unlink()
    found = records(bench, [a])["a"]
    assert (
        "provenance: the build does not record what it was made from; rebuild it"
        in found["reasons"]
    )


def test_a_build_never_uses_another_repositorys_cached_checkout(tmp_path):
    cache = tmp_path / "cache" / "board"
    cache.mkdir(parents=True)
    git(cache, "init", "-q")
    git(cache, "remote", "add", "origin", "https://github.com/b/board")
    project = Project(name="board", repo="https://github.com/a/board", commit="0" * 40)
    with pytest.raises(ValueError, match="holds https://github.com/b/board"):
        corpora._checkout(project, cache)


def test_used_sources_copies_and_missing_files_are_kept_out(bench, unchecked_builds):
    old = bench / "build" / "a" / "old"
    old.mkdir(parents=True)
    truth(old / "truth.net", REFS)
    built(bench, "copy", REFS, [])
    built(bench, "same-owner", ["R5", "R6"], [])
    built(bench, "fork", ["R7", "R8"], [])
    projects = [
        Project(name="copy", license="MIT"),
        Project(name="same-owner", repo="https://github.com/used/new", license="MIT"),
        Project(name="fork", repo="https://github.com/me/fork", license="MIT"),
        Project(name="absent", license="MIT"),
        Project(name="unlicensed", license=None),
    ]
    built(bench, "unlicensed", ["R9", "R10"], [])
    pdf(built(bench, "scan", ["R11", "R12"], []) / "schematic.pdf", ["R11", "R12"], drawn=False)
    (built(bench, "broken", ["R13", "R14"], []) / "schematic.pdf").write_bytes(b"%PDF-1.4 no")
    built(bench, "zipped", ["R15", "R16"], [])
    projects += [
        Project(name="scan", license="MIT"),
        Project(name="broken", license="MIT"),
        Project(name="zipped", zip_url="https://example.com/pack.zip", license="MIT"),
    ]
    forks = {"https://github.com/me/fork": "https://github.com/used/original"}
    found = records(bench, projects, forks=forks)
    assert "the same design as" in found["copy"]["reasons"][0]
    assert found["same-owner"]["reasons"] == ["provenance: owner already in corpus a"]
    assert found["fork"]["reasons"] == [
        "provenance: a fork of https://github.com/used/original, already used"
    ]
    assert found["absent"]["decision"] == "missing"
    assert found["unlicensed"]["reasons"] == ["provenance: licence not determined"]
    built(bench, "grant", ["R17", "R18"], [])
    for license, decision in (("none", "verified"), ("NOASSERTION", "quarantine")):
        granted = records(bench, [Project(name="grant", license=license)])["grant"]
        assert granted["decision"] == decision  # granted none, or never determined
    assert found["scan"]["reasons"][0].startswith("scope: not a vector drawing")
    assert found["broken"]["reasons"][0].startswith("scope: the PDF cannot be read")
    assert found["zipped"]["reasons"] == ["provenance: repository already in corpus a"]


def test_an_easyeda_source_edited_since_its_pdf_is_a_mismatch(bench, unchecked_builds):
    def wires(moved):
        # The lines pdf() draws, in 10 mil units with y down, from a corner of their own.
        ends = [(100, 10 + 5 * k) for k in range(60)]
        shift = [37 + 11 * k if k < moved else 0 for k in range(60)]
        return [
            f"W~{x / 0.72} {-y / 0.72 + s} {(x + 100) / 0.72} {-y / 0.72 + s}~#008800~1"
            for (x, y), s in zip(ends, shift, strict=True)
        ]

    for name, moved in (("same", 0), ("edited", 20)):
        sheet = {"shape": wires(moved)}
        out = built(bench, name, REFS, REFS)
        # Projects store each sheet as an object or, in older versions, as a string.
        body = json.dumps(sheet) if moved else sheet
        (out / "schematic.json").write_text(json.dumps({"schematics": [{"dataStr": body}]}))
    projects = [
        Project(name=n, easyeda="b.json", pdf="b.pdf", license="MIT") for n in ("same", "edited")
    ]
    truth(bench / "build" / "p" / "edited" / "truth.net", REFS[::-1])  # nets of its own
    found = records(bench, projects)
    assert found["same"]["wires_drawn"] == 1.0
    assert not any("wire ends" in r for r in found["same"]["reasons"])
    assert found["edited"]["wires_drawn"] < 0.8
    assert any("wire ends not on the PDF" in r for r in found["edited"]["reasons"])


def test_an_easyeda_source_is_laid_over_its_pdf_at_any_size(tmp_path):
    """An A3 sheet fitted to the paper: a size rounded to a thousandth is a millimetre off."""
    size = 0.6649  # points a unit
    wires = [((20 * k, 30 + 7 * k), (20 * k + 95 + 13 * (k % 9), 30 + 7 * k)) for k in range(75)]
    wires = [((x0, y0), (x1, y1)) for (x0, y0), (x1, y1) in wires if x1 * size < 1180]
    page = PdfBuilder(width=1190, height=842)
    for a, b in wires:
        page.line(*((size * x, 842 - size * y) for x, y in (a, b)))
    page.save(tmp_path / "schematic.pdf")
    shapes = [f"W~{a[0]} {a[1]} {b[0]} {b[1]}~#008800~1" for a, b in wires]
    (tmp_path / "schematic.json").write_text(json.dumps({"shape": shapes}))
    assert verifying._wires_drawn(tmp_path) == 1.0


def test_an_independent_corpus_is_held_out_whole(bench):
    with pytest.raises(ValueError, match="held out whole"):
        records(bench, [], tier="independent")
    with pytest.raises(ValueError, match="tier"):
        records(bench, [], tier="final")


def test_a_seal_holds_the_corpus_whole(bench, unchecked_builds):
    out = built(bench, "ok", REFS, [])
    built(bench, "other", ["R7", "R8"], [])
    text = (out / "truth.net").read_text()
    (out / "truth.net").write_text(text.replace("(design", '(design (date "2026-11-09T22:54:18")'))
    ok, other = (Project(name=n, repo=f"https://github.com/me/{n}", commit="a" * 40,
                         license="MIT") for n in ("ok", "other"))  # fmt: skip
    sealed = json.loads(json.dumps(seal(bench, [ok, other])))

    # Rebuilt from the same source: only the export time differs.
    (out / "truth.net").write_text(text.replace("(design", '(design (date "2026-11-10T08:00:00")'))
    assert check_sealed(seal(bench, [ok, other]), sealed) == []

    assert check_sealed(seal(bench, [ok]), sealed) == ["other: no longer in the corpus"]
    built(bench, "new", ["R9", "R10"], [])
    added = Project(name="new", license="MIT")
    assert check_sealed(seal(bench, [ok, other, added]), sealed) == ["new: not in the seal"]
    moved = replace(other, commit="b" * 40)
    assert check_sealed(seal(bench, [ok, moved]), sealed) == ["other: manifest changed"]
    regrouped = replace(other, group="ok")
    assert check_sealed(seal(bench, [ok, regrouped]), sealed) == [
        "other: manifest changed",
        "other: group changed",
    ]
    held = check_sealed(seal(bench, [ok, other], tier="development"), sealed)
    assert held == ["settings: tier changed"]
    truth(out / "truth.net", [*REFS, "R3", "R4"])
    assert check_sealed(seal(bench, [ok, other]), sealed) == ["ok: truth changed"]
    (out / "truth.net").write_text(text.replace("(design", '(design (date "2026-11-11T09:00:00")'))
    sealed["designs"][0]["decision"] = "quarantine"
    assert check_sealed(seal(bench, [ok, other]), sealed) == ["ok: quarantine, now verified"]


def test_a_rendering_must_have_its_designs_netlist(bench, unchecked_builds):
    built(bench, "base", REFS, [])
    built(bench, "bw", REFS, [])
    built(bench, "v7", REFS[:4], [])
    built(bench, "unlicensed", ["R7", "R8"], [])
    built(bench, "unlicensed-bw", ["R7", "R8"], [])
    projects = [
        Project(name="base", repo="https://github.com/me/x", license="MIT"),
        Project(name="unlicensed", repo="https://github.com/me/y", license=None),
        Project(
            name="unlicensed-bw",
            repo="https://github.com/me/y",
            license="MIT",
            variant_of="unlicensed",
        ),
        Project(
            name="bw",
            repo="https://github.com/me/x",
            license="MIT",
            export=["-b"],
            variant_of="base",
        ),
        Project(
            name="v7",
            repo="https://github.com/me/x",
            license="MIT",
            image="schem2net-kicad:7.0",
            variant_of="base",
        ),
    ]
    found = records(bench, projects)
    assert found["bw"]["decision"] == "verified"
    assert found["bw"]["export"]["options"] == ["-b"]
    assert found["v7"]["reasons"] == ["mismatch: its netlist differs from base's"]
    assert found["unlicensed-bw"]["reasons"] == [
        "rendering: unlicensed, which it renders, is not admitted"
    ]
    loaded = corpus(bench, projects)
    assert loaded.split(projects[1]) == loaded.split(projects[0]) != "copy"
    assert loaded.groups["bw"] == loaded.groups["base"]


def test_printed_words_follow_lines_and_ball_grids_are_not_parts(bench):
    # A value stacked tight on its designator, as EasyEDA prints them: two words.
    built(bench, "stacked", REFS, [("22", 300, 409), ("R1", 300, 400), "R2", "C1", "C2", "U1"])
    out = built(bench, "grid", ["R1", "R2", "C1", "C2", "U1", "U2"], [*REFS, "C14", "R11"])
    balls = [Pin(num=f"{row}{k}") for row in "ABCR" for k in (1, 2)]
    design = Design(
        source=Source(file="x"),
        components=[
            Component(ref="U1", pins=balls),
            *(Component(ref=r, pins=[Pin(num="1")]) for r in ("R1", "R2", "C1", "C2", "U2")),
        ],
        nets=[
            Net(id="0", pins=[*(("U1", b.num) for b in balls), ("R1", "1")]),
            Net(id="1", pins=[("R2", "1"), ("U2", "1")]),
        ],
    )
    (out / "truth.net").write_text(export.kicad_netlist(design))
    projects = [
        Project(name=n, pdf="s.pdf", pcb="b.PcbDoc", license="MIT") for n in ("stacked", "grid")
    ]
    found = records(bench, projects)
    assert "R1" not in found["stacked"]["text"]["refs_missing"]
    assert found["grid"]["text"]["refs_extra"] == []  # C14 and R11 are balls of U1


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_a_word_drawn_a_letter_at_a_time_reads_whole_however_turned(tmp_path, turn):
    page = PdfBuilder()
    dx, dy = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    for k, letter in enumerate("R12"):
        page.text(letter, 300 + 7 * k * dx, 400 + 7 * k * dy, turn=turn)
    page.text("C5", 100, 700)
    doc = pdfium.PdfDocument(page.save(tmp_path / "t.pdf"))
    assert sorted(_words(doc[0]).split()) == ["C5", "R12"]


def test_parts_not_printed_by_design_are_no_mismatch(bench):
    refs = ["R1", "R2", "R100", "R101", "U1", "U2", "1U3", "2U3", "H1", "H2"]
    words = ["R1", "R2", "R100100.0", "U1", "U2", "U3"]  # R101 run into another value
    out = built(bench, "board", refs, words)
    design = kicad.read_netlist(out / "truth.net")
    for c in design.components:
        c.value = "100.0" if c.ref.startswith("R10") else None
    (out / "truth.net").write_text(export.kicad_netlist(design))
    hidden = [f"T~L~0~0~0~#000080~Arial~~~~~comment~H{k}~0~start~g{k}~0~" for k in (1, 2)]
    (out / "schematic.json").write_text(json.dumps({"shape": hidden}))
    project = Project(name="board", easyeda="b.json", pdf="b.pdf", license="MIT")
    text = records(bench, [project])["board"]["text"]
    assert text["refs_unprinted"] == ["H1", "H2"] and text["refs_channel"] == ["1U3", "2U3"]
    assert text["refs_missing"] == ["R101"]


def test_a_licence_is_a_file_at_the_top_whatever_the_names_beside_it(tmp_path):
    from schem2net.bench.verify import _license_file

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                              capture_output=True, text=True).stdout.strip()  # fmt: skip

    git("init", "-q")
    (tmp_path / "Eagle Licence").mkdir()
    (tmp_path / "Eagle Licence" / "key.txt").write_text("x")
    (tmp_path / "board.sch").write_text("x")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a")
    assert _license_file(tmp_path, git("rev-parse", "HEAD")) is None
    (tmp_path / "COPYING").write_text("terms")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b")
    assert _license_file(tmp_path, git("rev-parse", "HEAD"))["path"] == "COPYING"
