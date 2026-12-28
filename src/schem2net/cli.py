import gc
import json
import sys
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Annotated

import typer

from schem2net import __version__, compare, library, pdf, pipeline, report, svg
from schem2net import export as exporters
from schem2net.files import OutputError, protect_source, stem, write_text
from schem2net.ir import LOW_CONFIDENCE, Design, natural_key
from schem2net.ir import InputError as DesignInputError

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _version(shown: bool) -> None:
    if shown:
        typer.echo(f"schem2net {__version__}")
        raise typer.Exit()


@app.callback()
def _options(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show the version.")
    ] = False,
) -> None:
    """Recover netlists from vector schematic PDFs."""


def main() -> None:
    """The command line, with input it cannot read told in a line rather than a traceback."""
    gc.set_threshold(*pipeline.GC_THRESHOLD)
    try:
        app()
    except (pdf.InputError, DesignInputError, library.InputError, OutputError) as e:
        typer.echo(f"schem2net: {e}", err=True)
        raise SystemExit(1) from None
    except FileNotFoundError as e:
        typer.echo(f"schem2net: {e.filename or e}: no such file", err=True)
        raise SystemExit(1) from None
    except OSError as e:
        location = f"{e.filename}: " if e.filename else ""
        typer.echo(f"schem2net: {location}{e.strerror or e}", err=True)
        raise SystemExit(1) from None


def _a_file(path: Path) -> Path:
    if path.is_dir():  # "" too, which is the folder one is in
        raise typer.BadParameter(f"{path} is a directory")
    return path


InputFile = Annotated[Path, typer.Argument(callback=_a_file)]
DesignFile = Annotated[
    Path, typer.Argument(callback=_a_file, help="A schematic PDF, or JSON written by extract.")
]
BenchDir = Annotated[Path, typer.Option(help="Directory holding the corpus manifests.")]
RegionOption = Annotated[
    str | None,
    typer.Option(help='Read only part of a page: "PAGE:X0,Y0,X1,Y1" in mm from its top left.'),
]
CorpusName = Annotated[str, typer.Argument(help="Corpus name, e.g. a.")]
LibraryOption = Annotated[
    Path | None,
    typer.Option(
        "--library",
        envvar="SCHEM2NET_LIBRARY",
        help="Folder of part library indexes written by index-library; none is read without.",
    ),
]
StrictOption = Annotated[
    bool, typer.Option(help="Fail, writing nothing, when any page could not be read.")
]
OcrOption = Annotated[
    bool,
    typer.Option(
        "--ocr",
        help="Use system tesseract to recover text on raster and outlined-font pages.",
    ),
]


@app.command()
def extract(
    file: InputFile,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    region: RegionOption = None,
    library_dir: LibraryOption = None,
    strict: StrictOption = False,
    ocr: OcrOption = False,
) -> None:
    """Extract a netlist from a schematic PDF and write it as JSON."""
    output = output or file.with_name(stem(file) + ".ir.json")
    protect_source(file, output)
    design = pipeline.extract(
        file, region=_region(region), library_dir=library_dir, ocr=ocr, workers=pipeline.WORKERS
    )
    _refuse(design, strict)
    design.save(output)
    typer.echo(f"{output}: {len(design.components)} components, {len(design.nets)} nets")
    _say(design)


@app.command()
def export(
    file: DesignFile,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    region: RegionOption = None,
    library_dir: LibraryOption = None,
    strict: StrictOption = False,
    ocr: OcrOption = False,
) -> None:
    """Write a KiCad netlist."""
    output = output or file.with_name(stem(file) + ".net")
    protect_source(file, output)
    design = _load(file, _region(region), library_dir, ocr=ocr)
    _refuse(design, strict)
    text = exporters.kicad_netlist(design)
    write_text(output, text)
    typer.echo(output)
    if left := exporters.shared_note(design):
        typer.echo(left, err=True)
    _say(design)


@app.command("compare")
def compare_(
    file: DesignFile,
    netlist: Annotated[
        Path,
        typer.Argument(callback=_a_file, help="KiCad netlist or board, JSON, or another PDF."),
    ],
    library_dir: LibraryOption = None,
) -> None:
    """List where a schematic disagrees with a netlist, a board or another PDF of it; exits
    with code 4 where they do."""
    revision = netlist.suffix.lower() == ".pdf"  # read the same way, after the quick checks
    other = None if revision else compare.read(netlist)
    design = _load(file, library_dir=library_dir)
    _refuse(design)
    if revision:
        other = _load(netlist, library_dir=library_dir)
        _refuse(other)  # one of which nothing was read would miss every part
    found = compare.differences(design, other)
    for entry in found:
        typer.echo(f"{compare.DIFFERENCE_TEXT[entry['kind']]}: {entry['what']}")
    count = "1 difference" if len(found) == 1 else f"{len(found)} differences"
    typer.echo(f"{count} from {netlist.name}", err=True)
    if found:
        raise typer.Exit(4)


def _load(
    file: Path,
    region: pipeline.Region | None = None,
    library_dir: Path | None = None,
    ocr: bool = False,
) -> Design:
    if file.suffix.lower() == ".pdf":
        return pipeline.extract(
            file, region=region, library_dir=library_dir, ocr=ocr, workers=pipeline.WORKERS
        )
    if region is not None:
        raise typer.BadParameter(
            "Cropping requires a PDF input; crop the PDF before saving JSON.",
            param_hint="--region",
        )
    return Design.load(file)


SKIPPED = {"board_page": "a board drawing", "table_page": "a table", "raster_page": "scanned"}


def _refuse(design: Design, strict: bool = False) -> None:
    """Exit with an error, before anything is written, when nothing could be read: an
    earlier output of the same name is left as it was. A PDF of no known tool exits 2;
    one in which no part was found, or with `strict` a page could not be read, exits 3."""
    failed = strict and any(i.kind == "page_failed" for i in design.issues)
    unknown = any(i.kind == "no_profile" for i in design.issues)
    if (not design.components and not unknown) or failed:
        _say(design)
        why = "a page could not be read" if failed else "no part was found on any page"
        typer.echo(f"{design.source.file}: {why}. Nothing was written.", err=True)
        raise typer.Exit(3)
    for issue in design.issues:
        if issue.kind == "no_profile":
            typer.echo(
                f"{design.source.file}: not drawn by a tool schem2net reads (the PDF says: "
                f"{issue.detail}); it reads PDFs from KiCad, Altium, Eagle, EasyEDA and OrCAD. "
                "Nothing was extracted.",
                err=True,
            )
            raise typer.Exit(2)


def _say(design: Design) -> None:
    """Tell the reader what could not be read, and what to check."""
    issues = design.issues
    for issue in issues:
        if issue.kind == "generator_guessed":
            typer.echo(
                f"{design.source.file}: the PDF does not say what drew it, and its colours "
                f"are none schem2net knows; read as {issue.detail}, the closest match. "
                "Check it with care.",
                err=True,
            )
    for issue in issues:
        if issue.kind in SKIPPED:
            typer.echo(f"page {issue.page} skipped: {SKIPPED[issue.kind]}", err=True)
        elif issue.kind == "page_failed":
            typer.echo(f"page {issue.page} could not be read ({issue.detail})", err=True)
    # A guessed pad sits on its net as firmly as a printed one: the net's confidence
    # weighs the wiring, not which pad it is, so the guess is told apart.
    guessed = sorted(
        {f"{ref}.{num}" for i in issues if i.kind == "pin_number_guessed" for ref, num in i.pins},
        key=natural_key,
    )
    if guessed:
        more = f" and {len(guessed) - 6} more" if len(guessed) > 6 else ""
        some = "1 pad number is" if len(guessed) == 1 else f"{len(guessed)} pad numbers are"
        typer.echo(
            f"{some} not printed as such but guessed ({', '.join(guessed[:6])}{more}); "
            "exported netlists use them as real pads, so check them before laying out a board.",
            err=True,
        )
    doubtful = [n for n in design.nets if n.confidence < LOW_CONFIDENCE]
    worth = [i for i in issues if i.kind not in SKIPPED]
    if doubtful or worth:
        typer.echo(
            f"{len(doubtful)} doubtful nets and {len(worth)} issues to check; "
            "`schem2net report` shows where.",
            err=True,
        )


def _region(text: str | None) -> pipeline.Region | None:
    if text is None:
        return None
    try:
        return pipeline.Region.parse(text)
    except ValueError as exc:
        raise typer.BadParameter(
            f'"{text}": {exc}; give PAGE:X0,Y0,X1,Y1 in mm, as 2:10,20,150,100',
            param_hint="--region",
        ) from None


@app.command("report")
def report_(
    file: InputFile,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    region: RegionOption = None,
    pdf_under: Annotated[
        bool, typer.Option("--pdf/--no-pdf", help="Draw the nets over the pages as printed.")
    ] = True,
    library_dir: LibraryOption = None,
    strict: StrictOption = False,
) -> None:
    """Write an HTML page showing the extracted nets over the schematic."""
    output = output or file.with_name(stem(file) + ".html")
    protect_source(file, output)
    extraction = pipeline.run(
        file, region=_region(region), library_dir=library_dir, workers=pipeline.WORKERS
    )
    _refuse(extraction.design, strict)
    pictures = report.pictures(file, extraction) if pdf_under and not region else {}
    write_text(output, report.render(extraction, pictures))
    typer.echo(output)
    _say(extraction.design)


@app.command()
def draw(
    file: InputFile,
    page: Annotated[int, typer.Option(help="Page number, starting at 1.")] = 1,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
) -> None:
    """Draw the primitives of one page as SVG."""
    if page < 1:
        raise typer.BadParameter("pages are numbered from 1", param_hint="--page")
    output = output or file.with_name(f"{stem(file)}.p{page}.svg")
    protect_source(file, output)
    doc = pdf.read(file)
    if page > len(doc.pages):
        raise typer.BadParameter(f"the PDF has {len(doc.pages)} pages", param_hint="--page")
    drawn = doc.pages[page - 1]
    if drawn.read_error or drawn.too_large:
        detail = drawn.read_error or f"more than {pdf.MAX_OBJECTS} drawing objects"
        raise pdf.InputError(f"{file}: page {page}: {detail}")
    write_text(output, svg.render(drawn))
    typer.echo(output)


@app.command("index-library")
def index_library(
    folder: Annotated[
        Path, typer.Argument(help="Symbol libraries: KiCad .kicad_sym, Eagle .lbr, or folders.")
    ],
    output: Annotated[Path, typer.Option("-o", "--output", help="Folder to write the indexes to.")],
) -> None:
    """Index part libraries, from which the pins a PDF leaves unnumbered and the pins
    stacked under one drawn pin are numbered. KiCad installs its own, as in
    /usr/share/kicad/symbols, or get https://gitlab.com/kicad/libraries/kicad-symbols;
    Eagle libraries come from the part makers, such as SparkFun's on GitHub. Each kind
    found replaces the index of that kind in the output folder, which extract and the
    other commands then read with --library."""
    folder.stat()
    found = {"kicad": library.index(folder), "eagle": library.index_eagle(folder)}
    for kind, parts in found.items():
        if parts:
            path = library.path(output, kind)
            library.save(parts, path)
            typer.echo(f"{path}: {sum(len(v) for v in parts.values())} {kind} symbols")
    if not any(found.values()):
        typer.echo(f"no KiCad or Eagle libraries under {folder}", err=True)
        raise typer.Exit(1)


@app.command("build-corpus", hidden=True)
def build_corpus(corpus: CorpusName = "a", bench_dir: BenchDir = Path("bench")) -> None:
    """Render corpus projects to (PDF, netlist) pairs with kicad-cli in Docker."""
    from schem2net.bench import corpus as corpora

    failed = corpora.build(corpora.load(corpus, bench_dir), log=typer.echo)
    if failed:
        typer.echo(f"{len(failed)} projects failed: {', '.join(failed)}", err=True)
        raise typer.Exit(1)


@app.command("verify-corpus", hidden=True)
def verify_corpus(
    corpus: CorpusName,
    bench_dir: BenchDir = Path("bench"),
    against: Annotated[
        list[Path] | None,
        typer.Option(help="More built designs to check for copies; bench/build is always."),
    ] = None,
    seal: Annotated[bool, typer.Option(help="Write the record even if inputs changed.")] = False,
) -> None:
    """Check each built design's PDF, source and truth are one design, without reading
    the extractor's output, and record the evidence in bench/verified_<corpus>.json."""
    from schem2net.bench import corpus as corpora
    from schem2net.bench import verify

    loaded = corpora.load(corpus, bench_dir)
    found = verify.verify(loaded, [bench_dir / "build", *(against or [])])
    records = found["designs"]
    path = bench_dir / f"verified_{corpus}.json"
    changed = (
        verify.check_sealed(found, json.loads(path.read_text(encoding="utf-8")))
        if path.exists()
        else []
    )
    for line in changed:
        typer.echo(line, err=True)
    for r in records:
        typer.echo(f"{r['decision']:10} {r['generator']:8} {r['name']}: {'; '.join(r['reasons'])}")
    if changed and not seal:
        typer.echo(f"the corpus changed since {path} was written; --seal to accept", err=True)
        raise typer.Exit(1)
    path.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    admitted = sum(r["decision"] == "verified" for r in records)
    typer.echo(f"{admitted} of {len(records)} verified; {path}")


@app.command(hidden=True)
def evaluate(
    corpus: CorpusName,
    out: Annotated[Path, typer.Argument(help="Where predictions are written, once each.")],
    bench_dir: BenchDir = Path("bench"),
    workers: Annotated[int, typer.Option(help="designs read at once")] = 2,
    library_dir: LibraryOption = None,
    python: Annotated[
        str, typer.Option(help="Read with the schem2net installed for this Python.")
    ] = sys.executable,
) -> None:
    """Read each verified design of a corpus in a process of its own, then score the
    saved predictions into OUT/report.json, by design, generator and group."""
    from schem2net.bench import corpus as corpora
    from schem2net.bench import evaluate as evaluation

    loaded = corpora.load(corpus, bench_dir)
    try:
        evaluation.extract(loaded, out, workers, library_dir, python)
        found = evaluation.report(loaded, out)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    (out / "report.json").write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    columns = ["pin_accuracy", "net_exact", "connection_f1", "silent_error_rate"]
    typer.echo(
        f"{'generator':10} {'designs':>7} {'groups':>6} "
        + " ".join(f"{c[:12]:>12}" for c in columns)
    )
    every = {**found["size"], "total": found["total"]}
    for name, g in [*found["by_generator"].items(), ("all", every)]:
        cells = " ".join(_fmt(g["total"][c]) for c in columns)
        typer.echo(f"{name:10} {g['designs']:>7} {g['groups']:>6} {cells}")
    failed = [n for n, e in found["extra"].items() if "failed" in e]
    if failed:
        typer.echo(f"{len(failed)} designs failed: {', '.join(failed)}", err=True)


@app.command(hidden=True)
def bench(
    corpus: CorpusName = "a",
    split: Annotated[str, typer.Option(help="dev, test, holdout, or all: dev and test.")] = "dev",
    sample: Annotated[int | None, typer.Option(help="Score a fixed random sample.")] = None,
    bench_dir: BenchDir = Path("bench"),
    json_out: Annotated[Path | None, typer.Option("--json", help="Write metrics as JSON.")] = None,
    drawing_only: Annotated[
        bool, typer.Option(help="Ignore netlists and part lists carried in the PDF's bookmarks.")
    ] = False,
    workers: Annotated[int, typer.Option(help="designs read at once")] = 2,
    library_dir: LibraryOption = None,
    explain: Annotated[
        bool, typer.Option(help="Show where the pins went, and error by confidence.")
    ] = False,
    folds: Annotated[
        Path | None,
        typer.Option(help="Read each dev design with the models of its fold in this folder."),
    ] = None,
    learned: Annotated[
        Path | None,
        typer.Option(help="Read every design with candidate learned models from this folder."),
    ] = None,
) -> None:
    """Score the extractor against a built corpus."""
    from schem2net.bench import corpus as corpora
    from schem2net.bench import explain as explained
    from schem2net.bench import runner
    from schem2net.bench.score import Counts, intervals, score, summary

    if folds and learned:
        raise typer.BadParameter("pass at most one of --folds or --learned")
    if folds and not (folds / "fold-0").is_dir():
        raise typer.BadParameter(f"{folds} has no fold-0; make the folds with build-models")
    if learned and not learned.is_dir():
        raise typer.BadParameter(f"{learned} is not a directory")
    extract = partial(pipeline.extract, embedded=not drawing_only, library_dir=library_dir)
    loaded = corpora.load(corpus, bench_dir)
    results = runner.run(
        loaded,
        split=split,
        sample=sample,
        extract=extract,
        workers=workers,
        judge=explained.judge if explain else score,
        folds=folds,
        learned_dir=learned,
    )
    if not results:
        typer.echo("nothing to score; run build-corpus first", err=True)
        raise typer.Exit(1)
    if explain:
        for line in explained.report([(name, found) for name, (_, found) in results]):
            typer.echo(line)
        typer.echo()
        results = [(name, counts) for name, (counts, _) in results]

    total = sum((counts for _, counts in results), Counts())
    columns = ["pin_accuracy", "signal_pin_accuracy", "net_exact", "connection_f1"]
    typer.echo(f"{'design':32} {'pins':>6} " + " ".join(f"{c[:12]:>12}" for c in columns))
    for name, counts in [*results, ("TOTAL", total)]:
        metrics = counts.metrics()
        typer.echo(
            f"{name[:32]:32} {counts.pins:>6} " + " ".join(_fmt(metrics[c]) for c in columns)
        )

    failed = [name for name, counts in results if counts.pages_failed]
    if failed:
        typer.echo(f"pages failed in {len(failed)} designs: {', '.join(failed)}", err=True)
    groups = [loaded.groups[name] for name, _ in results]
    typer.echo(f"{len(results)} designs in {len(set(groups))} groups")

    if json_out:
        report = {
            "corpus": corpus,
            "split": split,
            "folds": str(folds) if folds else None,
            "learned": str(learned) if learned else None,
            "total": summary([counts for _, counts in results]),
            "intervals": intervals([counts for _, counts in results], groups),
            "designs": {name: asdict(counts) for name, counts in results},
            "groups": dict(zip((name for name, _ in results), groups, strict=True)),
        }
        json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")


@app.command("bench-compare", hidden=True)
def bench_compare(before: Path, after: Path) -> None:
    """Compare two bench runs design by design. Fails when pin accuracy is surely lower
    or silent errors are higher."""
    from schem2net.bench import evaluate as evaluation

    out, err = evaluation.compare_reports(before, after)
    for line in out:
        typer.echo(line)
    for line in err:
        typer.echo(line, err=True)
    if err:
        raise typer.Exit(1)


@app.command("build-models", hidden=True)
def build_models(
    kinds: Annotated[
        list[str] | None, typer.Argument(help="roles, designators, groups, font; all if none.")
    ] = None,
    bench_dir: BenchDir = Path("bench"),
    out_dir: Annotated[
        Path, typer.Option("-o", "--out-dir", help="Directory for candidate model files.")
    ] = Path("bench/out/models"),
    folds: Annotated[
        bool, typer.Option(help="Learn each fold's models without its designs, into fold-K.")
    ] = False,
    workers: Annotated[int, typer.Option(help="designs read at once")] = 2,
) -> None:
    """Learn candidate models from each corpus's dev split into a separate directory.
    Needs scikit-learn (the dev dependencies)."""
    from schem2net.bench import learn

    unknown = sorted(set(kinds or ()) - learn.KINDS.keys())
    if unknown:
        raise typer.BadParameter(f"no such kind: {', '.join(unknown)}")
    for line in learn.learn(kinds or list(learn.KINDS), bench_dir, out_dir, workers, folds):
        typer.echo(line)


def _fmt(value: float | None) -> str:
    return f"{'-':>12}" if value is None else f"{value:>12.3f}"
