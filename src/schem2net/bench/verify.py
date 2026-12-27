"""Admit a built design only on evidence that its PDF, source and truth are one design.

Nothing here reads the extractor's output, so eligibility cannot favour designs it reads
well: the evidence is the source, the truth netlist, the PDF's own text layer and
metadata, and the repository's history. See docs/benchmark.md, "Verifying a corpus".
"""

import hashlib
import itertools
import json
import math
import re
import statistics
import subprocess
import tomllib
import zipfile
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

import pypdfium2 as pdfium

from schem2net import ingest, kicad, pdf, sexpr
from schem2net.bench import corpus as corpora
from schem2net.bench.score import score
from schem2net.primitives import Document
from schem2net.refdes import split_ref

TIERS = ("exploratory", "development", "independent")
REF_COVERAGE = 0.95  # of the truth's designators, printed in the PDF's text
EXTRA_REFS = 0.05  # designators printed that the truth lacks, beyond 3
NAME_COVERAGE = 0.8  # of the truth's chosen net names, printed
WIRES_DRAWN = 0.95  # of an EasyEDA source's wire ends, drawn; not in seals older than it
EASYEDA_UNITS = (0.254, 25.4 / 72)  # mm its unit is printed as: 10 mil, or a point
# Names a tool makes up for an unnamed net: KiCad, Eagle, Altium, OrCAD, EasyEDA.
AUTO_NAME = re.compile(r"^(Net-\(|unconnected-\(|N\$\d+$|Net[A-Z]+\w*_\w+$|N\d{3,}$|Net_\d+$|\$)")
BALL = re.compile(r"([A-HJ-NPR-Y]{1,2})(\d{1,2})")  # a ball grid's pin: rows skip I O Q S Z
VECTOR = 50  # line or shape objects a page of a vector drawing has at least
WORD_GAP = 0.3  # of a letter's size: letters further apart than this are two words
TOKEN = re.compile(r"[^\s,;:(){}<>\"']+")


def verify(corpus: corpora.Corpus, references: list[Path], github=None) -> dict:
    """The corpus's seal: its settings and a record for each project, of what it is, its
    files' hashes, the evidence that its PDF and truth are one design, and whether it is
    admitted."""
    tier = corpus.tier
    if tier not in TIERS:
        raise ValueError(f"tier {tier!r} is not one of {', '.join(TIERS)}")
    if tier == "independent" and corpus.holdout_share != 1.0:
        raise ValueError("an independent corpus is held out whole: holdout_share = 1.0")
    seen = ledger(corpus.root, corpus.name)
    own = (corpus.root / "build" / corpus.name).resolve()
    others = {
        str(out): nets
        for out, nets in reference_nets(references).items()
        if own not in out.resolve().parents
    }
    records = {
        p.name: _check(corpus, p, seen, others, github or _fork_of)
        for p in sorted(corpus.projects, key=lambda p: p.name)
    }
    for r in records.values():  # a rendering stands or falls with its design
        base = records.get(r.get("variant_of"))
        if base and base["decision"] != "verified" and r["decision"] == "verified":
            r["reasons"].append(f"rendering: {base['name']}, which it renders, is not admitted")
            r["decision"] = "quarantine"
    return {"settings": settings(corpus), "designs": list(records.values())}


def settings(corpus: corpora.Corpus) -> dict:
    """What decides which designs a corpus holds and admits, beside its manifest."""
    return {
        "tier": corpus.tier,
        "test_share": corpus.test_share,
        "holdout_share": corpus.holdout_share,
        "checks": {
            "ref_coverage": REF_COVERAGE,
            "extra_refs": EXTRA_REFS,
            "name_coverage": NAME_COVERAGE,
            "same_design": corpora.SAME_DESIGN,
            "word_gap": WORD_GAP,
            "vector": VECTOR,
        },
    }


def drift(corpus: corpora.Corpus, sealed: dict) -> list[str]:
    """How the corpus as it stands differs from its seal, short of reading its files
    again: settings, designs added or removed, and each design's manifest and group."""
    current = {
        "settings": settings(corpus),
        "designs": [
            {"name": p.name, "manifest": asdict(p), "group": _group_of(corpus, p)}
            for p in corpus.projects
        ],
    }
    return check_sealed(current, sealed, ("manifest", "group"))


def ledger(root: Path, own: str) -> dict[str, str]:
    """Repositories already used, as normalised URLs, with where: every other corpus
    manifest and the November 5 panel."""
    found = {}
    for path in sorted(root.glob("corpus_*.toml")):
        name = path.stem.removeprefix("corpus_")
        if name == own:
            continue
        for p in tomllib.loads(path.read_text(encoding="utf-8"))["project"]:
            for key in ("repo", "zip_url", "pdf_url"):
                if p.get(key):
                    found.setdefault(_normal(p[key]), f"corpus {name}")
    panel = root / "release-2026-11-05-panel.json"
    if panel.exists():
        for row in json.loads(panel.read_text(encoding="utf-8")):
            found.setdefault(_normal("https://github.com/" + row["repository"]), "Nov 5 panel")
    return found


def reference_nets(dirs: list[Path]) -> dict[Path, frozenset]:
    """The true nets of every built design under these folders."""
    return {
        truth.parent: corpora.true_nets(truth.parent)
        for d in dirs
        for truth in sorted(d.rglob("truth.net"))
    }


def check_sealed(
    seal: dict, sealed: dict, keys=("manifest", "group", "files", "decision")
) -> list[str]:
    """What changed since the corpus was sealed: its settings, the designs it holds,
    and each design's manifest, group, input files and decision."""
    now, then = seal["settings"], sealed["settings"]
    changed = [
        f"settings: {k} changed"
        for k in sorted(now.keys() | then.keys())
        if now.get(k) != then.get(k)
    ]
    after = {r["name"]: r for r in seal["designs"]}
    before = {r["name"]: r for r in sealed["designs"]}
    changed += [f"{n}: not in the seal" for n in sorted(after.keys() - before.keys())]
    changed += [f"{n}: no longer in the corpus" for n in sorted(before.keys() - after.keys())]
    for n in sorted(after.keys() & before.keys()):
        new, old = after[n], before[n]
        for key in keys:
            if key == "files":
                files, old_files = new.get("files", {}), old.get("files", {})
                changed += [
                    f"{n}: {label} changed"
                    for label in sorted(files.keys() | old_files.keys())
                    if files.get(label) != old_files.get(label)
                ]
            elif key == "decision" and new["decision"] != old["decision"]:
                changed.append(f"{n}: {old['decision']}, now {new['decision']}")
            elif key not in ("files", "decision") and new.get(key) != old.get(key):
                changed.append(f"{n}: {key} changed")
    return changed


def _group_of(corpus, project) -> str | None:
    return corpus.groups.get(project.name) if corpus.is_built(project) else None


def _check(corpus, project, seen, others, fork_of) -> dict:
    out = corpus.build_dir(project)
    record = {
        "name": project.name,
        "generator": generator(project),
        "group": _group_of(corpus, project),
        "manifest": asdict(project),
        "tier": corpus.tier,
    }
    blocking, notes = [], []
    record["reasons"], record["notes"] = blocking, notes
    if not corpus.is_built(project):
        blocking.append("scope: not built: no schematic.pdf or truth.net")
        record["decision"] = "missing"
        return record

    files = {"pdf": content_sha(out / "schematic.pdf"), "truth": content_sha(out / "truth.net")}
    if (out / "board.net").exists():
        files["board"] = content_sha(out / "board.net")
    clone = _clone(corpus, project)
    for label, path in _sources(project).items():
        files[label] = _blob(clone, project.commit, path) if clone else None
    record["files"] = files
    if project.repo:
        blocking += _built_from(project, out, files, clone)

    _lineage(project, seen, fork_of, record, blocking, notes)
    truth = kicad.read_netlist(out / "truth.net")
    nets = corpora.true_nets(out)
    if not nets:
        blocking.append("scope: the truth has no connected nets")
    near = max(((corpora.jaccard(nets, n), k) for k, n in others.items()), default=(0.0, None))
    record["closest"] = {"design": near[1], "shared_nets": round(near[0], 3)}
    if near[0] >= corpora.SAME_DESIGN:
        blocking.append(f"provenance: the same design as {near[1]} ({near[0]:.0%} of nets)")
    if project.variant_of:
        record["variant_of"] = project.variant_of
        base = next((q for q in corpus.projects if q.name == project.variant_of), None)
        if base is not None and base.variant_of:
            blocking.append(f"rendering: {project.variant_of} is itself a rendering")
        elif base is None or not corpus.is_built(base):
            blocking.append(f"rendering: {project.variant_of}, which it renders, is not built")
        elif corpora.true_nets(corpus.build_dir(base)) != nets:
            blocking.append(f"mismatch: its netlist differs from {project.variant_of}'s")

    # "none": the source grants no licence. Absent or undetermined is no answer at all.
    if not project.license or project.license.lower() in ("noassertion", "unknown"):
        blocking.append("provenance: licence not determined")
    elif project.license.lower() == "none":
        notes.append("no licence granted: score locally, never redistribute")
    if clone and project.license:
        record["license_file"] = _license_file(clone, project.commit)

    try:
        doc = pdfium.PdfDocument(out / "schematic.pdf")
    except pdfium.PdfiumError as e:
        blocking.append(f"scope: the PDF cannot be read: {e}")
        record["decision"] = "quarantine"
        return record
    try:
        meta = doc.get_metadata_dict(skip_empty=True)
        text = " ".join(_words(page) for page in doc)
        pages = len(doc)
        drawn = sum(1 for page in doc for _ in page.get_objects([pdfium.raw.FPDF_PAGEOBJ_PATH]))
    finally:
        doc.close()
    record["pdf"] = {
        "producer": meta.get("Producer"),
        "creator": meta.get("Creator"),
        "created": meta.get("CreationDate"),
        "pages": pages,
    }
    record["source_version"] = _version(clone, project)
    sheets = _sheets(out)
    record["sheets"] = sheets
    if drawn < VECTOR * pages:
        blocking.append(
            "scope: not a vector drawing: an image of one, which schem2net does not read"
        )
    if sheets and pages < sheets:
        blocking.append(f"mismatch: the PDF has {pages} pages for {sheets} sheets")

    tokens = TOKEN.findall(text)
    record["evidence"] = _evidence(project, out, truth, tokens, clone, record, blocking, notes)
    if record["evidence"] == "revision only" and not (clone and project.pdf):
        blocking.append("evidence: no readable text, and no commit ties the PDF to its source")
    made = ingest.signed_by(Document([], meta))
    if record["evidence"] == "revision only" and made not in (None, record["generator"]):
        blocking.append(f"mismatch: the PDF has no readable text and is by {made}, not its source")
    if project.easyeda and (share := _wires_drawn(out)) is not None:
        record["wires_drawn"] = round(share, 3)
        if share < WIRES_DRAWN:
            blocking.append(f"mismatch: {1 - share:.0%} of the source's wire ends not on the PDF")
    record["decision"] = "quarantine" if blocking else "verified"
    return record


def _evidence(project, out, truth, tokens, clone, record, blocking, notes) -> str:
    """How the PDF is known to show the truth's design: exported from the source with
    it, carrying the schematic's own netlist, or agreeing in printed text."""
    carried = (out / "board.net").exists() and content_sha(out / "truth.net") != content_sha(
        out / "board.net"
    )
    if carried:
        board = kicad.read_netlist(out / "board.net")
        agree = score(truth, board).metrics()["pin_accuracy"] or 0.0
        record["board_agreement"] = round(agree, 3)
        notes.append("the PDF carries its netlist: read it drawing-only")
    elif project.pcb:
        notes.append("truth from the board, which can drift from the drawing")
    if not project.pdf and not project.pdf_url and not project.pcb:
        image = project.image or corpora.IMAGE
        options = corpora.EXPORT_PDF[5:] if project.export is None else project.export
        record["export"] = {"image": image, "image_id": _image_id(image), "options": options}
        return "export"

    if clone and project.pdf:
        changed = {
            label: _last_change(clone, project.commit, path)
            for label, path in _sources(project).items()
        }
        record["last_changed"] = changed
        pdf_time = changed.get("pdf_file")
        if pdf_time and any(t and t > pdf_time for k, t in changed.items() if k != "pdf_file"):
            blocking.append("mismatch: the PDF is older than the source's last change")

    refs = {c.ref for c in truth.components if not c.ref.startswith("#")}
    printed = set(tokens)
    if not (printed & refs) and len(tokens) < 3 * max(len(refs), 1):
        notes.append("the PDF has no usable text layer")
        return "carried netlist" if carried else "revision only"

    found = refs & (printed | {_base(t) for t in printed})
    # A designator run into its own value, as some printers set them: R100100.0.
    values = {c.ref: c.value.split()[0] for c in truth.components if c.value and c.value.split()}
    for t in printed:
        for k in range(2, min(len(t), 12)):
            if t[:k] in values and t[k:].startswith(values[t[:k]]):
                found.add(t[:k])
    # Not printed by design: designators the source hides, and a repeated channel's
    # instances (1U1, U1_CH2) where the channel's own designator (U1) is printed.
    unprinted = (refs - found) & _hidden(project, out, clone)
    drawn = {t for t in printed if split_ref(t)}
    channels = {
        r
        for r in refs - found - unprinted
        for b in drawn
        if r != b
        and ((re.fullmatch(r"\d+_?", r[: -len(b)]) and r.endswith(b)) or r.startswith(b + "_"))
    }
    missing = refs - found - unprinted - channels
    prefixes = {m.group(1) for r in refs if (m := split_ref(r))}
    # Pin names and numbers print beside pins; on a ball grid, a ball's row and column
    # read like a designator (C14), so a grid's rows are no evidence of extra parts.
    numbers: dict[str, set[str]] = {}
    for ref, num in [(c.ref, q.num) for c in truth.components for q in c.pins] + [
        tuple(q) for n in truth.nets for q in n.pins
    ]:
        numbers.setdefault(ref, set()).add(num)
    pins = set().union(*numbers.values(), {q.name for c in truth.components for q in c.pins})
    balls = [[m for n in nums if (m := BALL.fullmatch(n))] for nums in numbers.values()]
    rows = {m.group(1) for grid in balls if len(grid) >= 8 for m in grid}
    extra = sorted(
        {
            t
            for t in printed
            if _base(t) not in refs
            and t not in pins
            and (m := split_ref(t))
            and m.group(1) in prefixes
            and m.group(1) not in rows
            and not m.group(3)
        }
    )
    names = {_short(n.name) for n in truth.nets if n.name and not AUTO_NAME.match(_short(n.name))}
    buses = {t.split("[", 1)[0] for t in printed if "[" in t}
    named = {n for n in names if n in printed or n.rstrip("0123456789") in buses - {""}}
    record["text"] = {
        "refs": len(refs),
        "refs_printed": round(len(found) / len(refs), 3) if refs else None,
        "refs_missing": sorted(missing)[:20],
        "refs_unprinted": sorted(unprinted),
        "refs_channel": sorted(channels),
        "refs_extra": extra[:20],
        "names": len(names),
        "names_printed": round(len(named) / len(names), 3) if names else None,
    }
    if unprinted:
        notes.append(f"{len(unprinted)} parts the source does not print")
    if channels:
        notes.append(f"{len(channels)} instances of repeated channels, drawn once")
    if refs and len(missing) > (1 - REF_COVERAGE) * len(refs):
        blocking.append(f"mismatch: {len(missing)} of {len(refs)} designators not in the PDF")
    if len(extra) > max(3, EXTRA_REFS * len(refs)):
        blocking.append(f"mismatch: the PDF names {len(extra)} parts the truth lacks")
    if names and len(named) < NAME_COVERAGE * len(names):
        blocking.append(
            f"mismatch: {len(names) - len(named)} of {len(names)} net names not in the PDF"
        )
    return "carried netlist" if carried else "text"


def _lineage(project, seen, fork_of, record, blocking, notes) -> None:
    """Not a repository, owner or fork parent an earlier set used."""
    url = project.repo or project.zip_url or project.pdf_url
    if not url:
        return
    repo = _normal(url)
    owners = {_owner(r): where for r, where in seen.items() if _owner(r)}
    if repo in seen:
        blocking.append(f"provenance: repository already in {seen[repo]}")
    elif _owner(repo) in owners:
        blocking.append(f"provenance: owner already in {owners[_owner(repo)]}")
    parent = fork_of(repo)
    record["fork_of"] = parent
    if parent == "unchecked":
        notes.append("fork status unchecked")
        if record["tier"] == "independent":
            blocking.append("provenance: fork status unchecked")
    elif parent and (_normal(parent) in seen or _owner(_normal(parent)) in owners):
        blocking.append(f"provenance: a fork of {parent}, already used")


def generator(project) -> str:
    if project.eagle:
        return "eagle"
    if project.easyeda:
        return "easyeda"
    if project.pcb:
        return "orcad" if project.pcb.lower().endswith(".brd") else "altium"
    return "kicad"


def _sources(project) -> dict[str, str]:
    """Repository files the design comes from, by label."""
    found = {
        "schematic_file": project.schematic or project.eagle or project.easyeda,
        "pdf_file": project.pdf if project.repo else None,
        "pcb_file": project.pcb if project.repo else None,
    }
    return {k: v for k, v in found.items() if v}


def _sheets(out: Path) -> int | None:
    """Sheets the truth says the design has, where its format says."""
    if (out / "schematic.sch").exists():
        return len(
            re.findall(
                r"<sheet>", (out / "schematic.sch").read_text(errors="replace", encoding="utf-8")
            )
        )
    found = re.findall(
        r"\(sheet \(number ", (out / "truth.net").read_text(errors="replace", encoding="utf-8")
    )
    return len(found) or None


def _wires_drawn(out: Path) -> float | None:
    """The share of an EasyEDA source's wire ends that its PDF draws, each sheet laid on
    the page at the size and place that fit it best: a source edited since its PDF was made
    may print the same names. None where the source has no wires to lay."""
    source = out / "schematic.json"
    if not source.exists() or zipfile.is_zipfile(source):
        return None  # no EasyEDA (Std) drawing
    data = json.loads(source.read_text(encoding="utf-8"))
    pages = []
    for page in pdf.read(out / "schematic.pdf").pages:
        lines = [s for p in page.paths for sub in p.subpaths for s in itertools.pairwise(sub)]
        pages.append((lines, {(round(4 * x), round(4 * y)) for line in lines for x, y in line}))
    found = total = 0
    for sheet in data.get("schematics") or [{"dataStr": data}]:
        body = sheet.get("dataStr") or {}
        body = json.loads(body) if isinstance(body, str) else body
        wires = []
        for shape in body.get("shape", []):
            if shape.startswith("W~"):
                values = [float(v) for v in shape.split("~")[1].split()]
                wires += itertools.pairwise(zip(values[::2], values[1::2], strict=False))
        total += 2 * len(wires)
        best = 0
        for page in pages:
            best = max(best, _laid(wires, *page))
            if best == 2 * len(wires):
                break
        found += best
    return found / total if total else None


def _laid(wires: list, lines: list, drawn: set) -> int:
    """How many of the wires' ends meet the end of a drawn line at the best size and place.
    `drawn` holds those ends in quarters of a millimetre."""
    ends = [p for wire in wires for p in wire]
    longest = sorted(lines, key=lambda s: -math.dist(*s))[:5000]  # wires, not letters' strokes
    corners = {p for line in longest for p in line}
    # Whatever the size, the wires' lengths and those of their lines share one ratio.
    lengths = sorted({round(math.dist(*w), 1) for w in wires if math.dist(*w) >= 30})[-60:]
    printed = sorted({round(math.dist(*s), 2) for s in longest if math.dist(*s) >= 5})[-400:]
    ratios = defaultdict(list)
    for a, b in itertools.product(lengths, printed):
        if 0.1 < b / a < 1.2:
            ratios[round(b / a, 3)].append(b / a)
    likely = sorted(ratios.values(), key=len)[-6:]
    best = 0
    for size in (*EASYEDA_UNITS, *map(statistics.median, likely)):
        shifts = Counter(
            (round(px - size * x, 1), round(py - size * y, 1))
            for x, y in ends[:: len(ends) // 60 + 1]
            for px, py in corners
        )
        for (dx, dy), _ in shifts.most_common(6):
            met = 0
            for x, y in ends:
                gx, gy = round(4 * (size * x + dx)), round(4 * (size * y + dy))
                met += any((gx + i, gy + j) in drawn for i in (-1, 0, 1) for j in (-1, 0, 1))
            if met == len(ends):
                return met
            best = max(best, met)
    return best


def _hidden(project, out: Path, clone: Path | None) -> set[str]:
    """Designators the source draws hidden: EasyEDA's text flag, KiCad's `hide`."""
    if project.easyeda:
        text = (out / "schematic.json").read_text(errors="replace", encoding="utf-8")
        return set(re.findall(r"~comment~([^~]+)~0~", text))
    if not (project.schematic and clone):
        return set()  # Eagle, Altium and OrCAD sources are not read here
    found = set()
    for path in clone.rglob("*.kicad_sch"):
        for symbol in sexpr.children(
            sexpr.parse(path.read_text(errors="replace", encoding="utf-8")), "symbol"
        ):
            ref = next((p for p in sexpr.children(symbol, "property") if p[1] == "Reference"), None)
            if ref is not None and _hides(ref):
                found |= {ref[2], *_find_all(symbol, "reference")}
    return found


def _hides(node) -> bool:
    """A KiCad node marked hidden: a bare `hide`, or `(hide yes)`, at any depth."""
    return any(
        n == "hide" or (isinstance(n, list) and (n[:2] == ["hide", "yes"] or _hides(n)))
        for n in node[1:]
    )


def _find_all(node, head: str) -> list[str]:
    found = []
    for n in node:
        if isinstance(n, list):
            found += [n[1]] if n and n[0] == head and len(n) > 1 else _find_all(n, head)
    return found


def _version(clone, project) -> str | None:
    path = project.schematic or project.eagle or project.easyeda
    if not (clone and path):
        return None
    head = _git(clone, "show", f"{project.commit}:{path}")[:200_000]
    for pattern in (
        r'\(generator_version "([^"]+)"',
        r"\(version (\d+)\)",
        r'<eagle version="([^"]+)"',
        r'"editorVersion"\s*:\s*"([^"]+)"',
    ):
        if m := re.search(pattern, head):
            return m.group(1)
    return None


def _license_file(clone, commit) -> dict | None:
    # NUL-separated: names may hold spaces ("Eagle Licence/"); only files are licences.
    for entry in _git(clone, "ls-tree", "-z", commit).split("\0"):
        info, _, name = entry.partition("\t")
        if info.split()[1:2] == ["blob"] and re.match(r"(licen[cs]e|copying)", name, re.I):
            return {"path": name, "blob": _blob(clone, commit, name)}
    return None


def _fork_of(repo: str) -> str | None:
    """The repository a GitHub repository was forked from, "unchecked" if unknown."""
    if not repo.startswith("https://github.com/"):
        return None
    name = repo.removeprefix("https://github.com/")
    try:
        found = subprocess.run(
            ["gh", "api", f"repos/{name}", "--jq", "[.fork, .source.html_url // null]"],
            check=True, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return "unchecked"
    fork, source = json.loads(found.stdout)
    return source if fork else None


def _image_id(image: str) -> str | None:
    try:
        found = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            check=True, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip()


def _clone(corpus, project) -> Path | None:
    if not project.repo:
        return None
    slug = corpora.repo_slug(project.repo)
    for d in (corpus.root / "cache" / project.name, corpus.root / "cache" / "repos" / slug):
        if (d / ".git").exists() and corpora.origin(d) == project.repo:
            return d
    return None


def _built_from(project, out: Path, files: dict, clone: Path | None) -> list[str]:
    """That the build is of the manifest's files at its commit: a published PDF byte for
    byte, and every source the build recorded using (generated PDFs, boards, truths)."""
    found = [] if clone else ["provenance: no clone of the manifest's repository to check against"]
    if files.get("pdf_file") and corpora.git_blob(out / "schematic.pdf") != files["pdf_file"]:
        found.append("provenance: the built PDF is not the manifest's PDF at its commit")
    path = out / corpora.INPUTS
    if not path.exists():
        return [*found, "provenance: the build does not record what it was made from; rebuild it"]
    used = json.loads(path.read_text(encoding="utf-8"))
    if (used.get("repo"), used.get("commit")) != (project.repo, project.commit):
        found.append("provenance: built from another repository or commit than the manifest's")
    found += [
        f"provenance: the built {label.removesuffix('_file')} is not the manifest's at its commit"
        for label in _sources(project)
        if label != "pdf_file" and used.get("files", {}).get(label) != files.get(label)
    ]
    return found


def _blob(clone: Path, commit: str, path: str) -> str:
    return "git:" + _git(clone, "rev-parse", f"{commit}:{path}").strip()


def _last_change(clone: Path, commit: str, path: str) -> int | None:
    found = _git(clone, "log", "-1", "--format=%ct", commit, "--", path).strip()
    return int(found) if found else None


def _git(clone: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(clone), *args], check=True, capture_output=True, text=True,
        errors="replace",
    ).stdout  # fmt: skip


def content_sha(path: Path) -> str:
    """Of the file's content, without the export time KiCad writes into PDFs and
    netlists, so a design exported twice from one source hashes alike."""
    data = re.sub(rb"(/(?:CreationDate|ModDate)\s*)\([^)]*\)", rb"\1()", path.read_bytes())
    return hashlib.sha256(re.sub(rb'\(date "[^"]*"\)', b'(date "")', data)).hexdigest()


def _normal(url: str) -> str:
    return url.lower().rstrip("/").removesuffix(".git")


def _owner(url: str) -> str | None:
    parts = url.split("/")
    return (
        "/".join(parts[2:4]) if url.startswith("https://github.com/") and len(parts) > 4 else None
    )


def _short(name: str) -> str:
    """A net name as printed: KiCad's sheet path dropped."""
    return name.rsplit("/", 1)[-1]


def _base(token: str) -> str:
    """A designator without the unit printed after it: U1 of U1A, IC2 of IC2G$1."""
    m = split_ref(token)
    return m.group(1) + m.group(2) if m else token


def _words(page) -> str:
    """The page's text, a word to each run of letters along one line, as drawn: a PDF
    may run two labels together in its text order, or store turned text a letter a
    line. Spaces in the file part words; those the reader adds do not."""
    text = page.get_textpage()
    words, word, last = [], "", None
    for i, ch in enumerate(text.get_text_range()):
        if not ch.strip() and pdfium.raw.FPDFText_IsGenerated(text.raw, i) == 1:
            continue  # a space the reader guessed: the letters' places decide
        if not ch.strip():
            words.append(word)
            word, last = "", None
            continue
        loose = pdfium.raw.FS_RECTF()  # the letter's advance and the font's height
        pdfium.raw.FPDFText_GetLooseCharBox(text.raw, i, loose)
        box = (loose.left, loose.bottom, loose.right, loose.top)
        way = round(math.degrees(pdfium.raw.FPDFText_GetCharAngle(text.raw, i)) / 90) % 4
        here = (box, way)
        order = _same_word(last, here) if last else 1
        if not order:
            words.append(word)
            word = ""
        word, last = (word + ch if order >= 0 else ch + word), here
    text.close()
    return " ".join([*words, word])


def _same_word(a, b) -> int:
    """1 if the second letter follows the first in one word, -1 if it comes before it,
    0 if they are apart: one direction, sharing most of their line, the second just
    after the first in it. Boxes are each letter's advance by the font's height, so
    letters of a word meet."""
    (p, way), (q, way_too) = a, b
    if way != way_too:
        return 0
    across = 0 if way % 2 else 1
    size = max(p[2] - p[0], p[3] - p[1], q[2] - q[0], q[3] - q[1])
    shared = min(p[across + 2], q[across + 2]) - max(p[across], q[across])
    height = min(p[across + 2] - p[across], q[across + 2] - q[across])
    # How far the second starts past the end of the first, reading right, down, left,
    # up: pdfium turns letters clockwise.
    steps = (q[0] - p[2], p[1] - q[3], p[0] - q[2], q[1] - p[3])
    if shared < height / 2:
        return 0
    if -0.3 * size <= steps[way] <= WORD_GAP * size:
        return 1
    if way == 2 and -0.3 * size <= steps[0] <= WORD_GAP * size:
        return -1  # upside-down letters, listed left to right
    return 0
