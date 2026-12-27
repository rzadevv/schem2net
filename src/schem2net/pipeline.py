"""Run the extraction stages on one PDF."""

import gc
import hashlib
import math
import multiprocessing
import os
import statistics
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from operator import index
from pathlib import Path

from schem2net import (
    bookmarks,
    buses,
    fields,
    geometry,
    grid,
    ingest,
    library,
    palette,
    pdf,
    pinlabels,
    profile,
    roles,
    scene,
    strokes,
    symbols,
)
from schem2net import (
    ocr as ocr_reader,
)
from schem2net.ir import Design, Issue, Source, unnumbered
from schem2net.nets import Netlister, keep_blocks_apart
from schem2net.primitives import Document, Page
from schem2net.scene import Scene, name_key, recover_labels
from schem2net.symbols import Symbol

PROFILES = {"kicad", "altium", "eagle", "easyeda", "orcad"}
HALF_SCALE = math.sqrt(0.5)  # below this, twice the scale is nearer 1:1
BLACK, WHITE = (0, 0, 0), (255, 255, 255)
PAGE_SECONDS = pdf.PAGE_SECONDS
NETLIST_SECONDS = pdf.PAGE_SECONDS
# Pages read at once by the command line and the application; each holds a page in memory.
WORKERS = min(4, os.cpu_count() or 1)
# A page is hundreds of thousands of small objects and few cycles: look for those rarely.
GC_THRESHOLD = (200_000, 10, 10)


@dataclass
class PageResult:
    page: Page
    scene: Scene | None = None  # None for pages that were not read
    symbols: list[Symbol] = field(default_factory=list)


@dataclass
class Extraction:
    """The design, plus what each stage saw, for reports and debugging."""

    design: Design
    pages: list[PageResult]
    wire_nets: dict[tuple[int, int], str] = field(default_factory=dict)


@dataclass(frozen=True)
class Region:
    """Part of one page, in millimetres from its top-left corner."""

    page: int
    box: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        try:
            page = index(self.page)
        except TypeError:
            raise ValueError("pages must be integers starting from 1") from None
        if page < 1:
            raise ValueError("pages are numbered from 1")
        x0, y0, x1, y1 = self.box
        if not all(math.isfinite(value) for value in (x0, y0, x1, y1)):
            raise ValueError("region coordinates must be finite")
        if x0 == x1 or y0 == y1:
            raise ValueError("regions must have nonzero width and height")
        object.__setattr__(self, "page", page)
        object.__setattr__(self, "box", (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))

    @classmethod
    def parse(cls, text: str) -> "Region":
        """From "PAGE:X0,Y0,X1,Y1", for example "2:10,20,150,100"."""
        page, _, box = text.partition(":")
        return cls(int(page), tuple(float(v) for v in box.split(",")))

    def holds(self, box: tuple[float, float, float, float]) -> bool:
        return geometry.contains(self.box, box)


def extract(
    file: str | Path,
    embedded: bool = True,
    region: Region | None = None,
    library_dir: Path | None = None,
    ocr: bool = False,
    workers: int = 1,
) -> Design:
    return run(file, embedded, region, library_dir, ocr, workers).design


def _sha256(file: Path) -> str:
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _producer(doc) -> str:
    """What the PDF says made it, for a message: its creator or producer."""
    return " / ".join(v for k in ("Creator", "Producer") if (v := doc.metadata.get(k, "").strip()))


def _seq_coherent(sc: Scene, width: float, height: float) -> bool:
    """True when consecutive interior shapes in PDF drawing order sit near each other."""
    margin = 15.0
    if width > 2 * margin and height > 2 * margin:
        interior = [
            s
            for s in sc.shapes
            if s.bbox[0] > margin
            and s.bbox[2] < width - margin
            and s.bbox[1] > margin
            and s.bbox[3] < height - margin
        ]
    else:
        interior = sc.shapes
    if len(interior) < 20:
        return True
    ordered = sorted(interior, key=lambda s: s.seq)
    near = sum(
        geometry.bbox_gap(ordered[i].bbox, ordered[i + 1].bbox) <= 5.0
        for i in range(len(ordered) - 1)
    )
    return near / (len(ordered) - 1) >= 0.30


def _read(result: PageResult, rules: profile.Profile, pages: int) -> None:
    """The page's scene and symbols."""
    built = scene.build(result.page, rules)
    if rules.labels_show_sheet:
        scene.drop_sheet_references(built, pages)
    labels, names = pinlabels.read(result.page)
    labelled = labels and partial(pinlabels.apply, labels=labels, names=names, wires=built.wires)

    def read(by: profile.Profile) -> tuple[scene.Scene, list]:
        """The symbols, and the scene without the texts they took."""
        own = replace(built, labels=list(built.labels))
        return own, symbols.find(own, by, labelled)

    result.scene, result.symbols = read(rules)
    in_order = _seq_coherent(result.scene, result.page.width, result.page.height)
    if not in_order or (
        rules.fields_follow_symbol and scene.texts_last(result.scene.fields, result.scene.shapes)
    ):
        # Re-saved, or printed layer by layer: also try pure spatial geometry and keep
        # the reading that joins more pins cleanly.
        spatial_rules = replace(
            rules,
            fields_follow_symbol=False,
            drawn_by_part=False,
            pins_after_fields=False,
            labels_follow_flags=False,
            designator_first=False,
            value_before_designator=False,
            names_by_layer=False,
        )

        def _score(own, syms):
            nl = Netlister(not_nets=rules.not_power_nets)
            nl.add_page(own, syms)
            res = nl.result()
            return _reading_score(res.nets, res.components, res.issues)

        spatial = read(spatial_rules)
        if _score(*spatial) > _score(result.scene, result.symbols):
            result.scene, result.symbols = spatial


def run(
    file: str | Path,
    embedded: bool = True,
    region: Region | None = None,
    library_dir: Path | None = None,
    ocr: bool = False,
    workers: int = 1,
) -> Extraction:
    """Extract a design. With `embedded`, a netlist carried in the file is used as is, and
    where it only names the pins, those names are.

    With a region, only what lies wholly inside it is read, from the drawing. Part
    libraries are read from `library_dir`, a folder made by index-library, if given.
    With `ocr`, system tesseract recovers text on raster and outlined-font pages.
    With `workers`, the pages of a longer document are read side by side, that many at once.
    """
    read = partial(_run, Path(file), embedded and region is None, region, library_dir, ocr)
    workers = min(workers, pdf.page_count(file)) if workers > 1 else 1
    if workers > 1:
        # Forking is unsafe on macOS, and Windows cannot.
        context = multiprocessing.get_context("forkserver" if sys.platform == "linux" else "spawn")
        if sys.platform == "linux":
            context.set_forkserver_preload([__name__])
        # No pool where processes cannot be started or one is killed, most likely for its
        # memory: one page at a time needs less. An error of the file's is raised again.
        with (
            suppress(BrokenProcessPool, OSError),
            ProcessPoolExecutor(
                workers, context, initializer=_start_worker, initargs=gc.get_threshold()
            ) as pool,
        ):
            return read(pool.map)
    return read(map)


def _start_worker(*gc_threshold: int) -> None:
    """Collect as the process that started the worker does, and let none outlive it."""
    gc.set_threshold(*gc_threshold)

    def wait() -> None:
        multiprocessing.parent_process().join()
        os._exit(1)

    threading.Thread(target=wait, daemon=True).start()


def _run(
    file: Path,
    embedded: bool,
    region: Region | None,
    library_dir: Path | None,
    ocr: bool,
    each: Callable,
) -> Extraction:
    """run() with `each`, map() or a pool's, to go over the pages."""
    doc = pdf.read(file, page_seconds=PAGE_SECONDS, each=each)
    if not embedded:
        for page in doc.pages:
            if pinlabels.read(page)[0]:
                page.texts = [t for t in page.texts if t.visible]
    lettered = False  # its text is bare strokes, in KiCad's own font
    if ingest.signed_by(doc) in (None, "kicad") and not any(page.texts for page in doc.pages):
        spelt = [_lettered(page) for page in doc.pages]
        lettered = any(spelt)
        doc.pages = [
            replace(new or page, lettered=new is not None)
            for new, page in zip(spelt, doc.pages, strict=True)
        ]
    if region:
        if region.page > len(doc.pages):
            raise pdf.InputError(f"{file}: no page {region.page}; it has {len(doc.pages)}")
        page = doc.pages[region.page - 1]
        page.paths = [p for p in page.paths if region.holds(p.bbox)]
        page.texts = [t for t in page.texts if region.holds(t.bbox)]
        doc.pages = [page]
    generator = "kicad" if lettered else ingest.detect_generator(doc)
    # Through a browser or a PDF printer, which do not say who drew it.
    printed = lettered and not ingest.signed_by(doc)
    unsure = False
    if generator not in PROFILES:
        profiles = {name: profile.load(name) for name in PROFILES}
        guessed = ingest.named_by_file(doc, profiles) or ingest.guess_by_colour(doc, profiles)
        if not guessed:
            guessed = ingest.unshifted(doc, profiles)
            unsure = guessed is not None
        if not guessed and ingest.has_sheet_line(doc):  # in black, or colours of its own
            guessed = "eagle"
        if not guessed and not any(page.texts for page in doc.pages):
            guessed = "eagle" if any(map(_in_eagles_font, doc.pages)) else None
        if not guessed:
            guessed = ingest.guess_by_colour(doc, profiles, converted=True)
        if not guessed:  # nor its colours, in a theme of the designer's own: what follows what
            for name, rules in profiles.items():
                pages = palette.recolour_by_order(doc.pages, rules) if rules.inks_by_order else None
                if pages:
                    guessed, doc.pages, unsure = name, pages, True
        if guessed:
            generator, printed = guessed, True
    design = Design(
        source=Source(
            file=file.name,
            sha256=_sha256(file),
            generator=generator,
            pages=len(doc.pages),
        )
    )
    carried = bookmarks.read(file, design.source) if embedded else None
    if generator in ("kicad", "eagle") and ingest.from_quartz(doc):
        rules = profile.load(generator)
        shifted = not any(_in_colour(page, rules, "wire") for page in doc.pages)
        if shifted and generator == "kicad":
            ingest.unshift_apart(doc, rules)
        elif shifted:
            doc.pages = [ingest.snap_colours(p, rules, ingest.QUARTZ_SHIFT) for p in doc.pages]
    if embedded and generator == "kicad":
        for i, marks in bookmarks.marks(file, [p.to_mm for p in doc.pages]).items():
            doc.pages[i].marks = marks
    if embedded and generator == "orcad":
        for i, block in bookmarks.blocks(file).items():
            doc.pages[i].block = block
    if carried:
        design = carried
    elif generator in PROFILES:
        if unsure:
            design.issues.append(Issue(kind="generator_guessed", detail=generator))
        return _extract(doc, design, generator, printed, region, library_dir, file, ocr, each)
    else:
        read = _read_as_any(doc, design, region, library_dir, file, ocr, each)
        if read:
            return read
        # No profile can recover a page ingestion already refused. Keep the cause
        # when there is no winning trial to carry its page_failed issues back.
        design.issues.extend(
            Issue(
                kind="page_failed",
                severity="error",
                page=page.number,
                detail=page.read_error
                or f"ValueError: more than {pdf.MAX_OBJECTS} drawing objects",
            )
            for page in doc.pages
            if page.read_error or page.too_large
        )
        made = generator if generator != "unknown" else _producer(doc) or "an unknown tool"
        design.issues.append(Issue(kind="no_profile", severity="error", detail=made))
    return Extraction(design, [PageResult(page) for page in doc.pages])


def _read_as_any(
    doc,
    design: Design,
    region: Region | None,
    library_dir: Path | None = None,
    pdf_file: Path | None = None,
    ocr: bool = False,
    each: Callable = map,
) -> Extraction | None:
    """A PDF that says nothing of what drew it, in colours no profile knows, such as one
    printed in black: its ink taken as black, read as each generator whose roles were
    learned, keeping the reading that joins the most pins. None if none joins any."""
    black = Document(pages=[_in_black(page) for page in doc.pages], metadata=doc.metadata)
    best, most = None, 0
    for generator in sorted(PROFILES):
        if not roles.learned(generator):
            continue
        own = design.model_copy(deep=True)
        trial = _extract(black, own, generator, True, region, library_dir, pdf_file, ocr, each)
        d = trial.design
        joined = _reading_score(d.nets, d.components, d.issues)
        if joined > most:
            best, most = trial, joined
    if best:
        best.design.issues.append(
            Issue(kind="generator_guessed", detail=best.design.source.generator)
        )
    return best


def _reading_score(nets, components, issues) -> float:
    """How much a reading joins, to choose between readings: pins known by their numbers
    on nets of two or more, less the pins of the parts whose designators it left without
    a part. A wrong reading finds few parts, fewer connections, and leaves designators."""
    known = [[p for p in net.pins if not unnumbered(p[1])] for net in nets]
    joined = sum(len(pins) for pins in known if len(pins) >= 2)
    # The usual part's: one large connector says nothing of those left out.
    per_part = statistics.median([len(c.pins) for c in components] or [0])
    lost = sum(i.kind == "designator_without_part" for i in issues)
    return joined - per_part * lost


def _lettered(page: Page) -> Page | None:
    """The page with the texts its strokes spell in KiCad's font, if they do so in time."""
    try:
        with pdf.time_limit(PAGE_SECONDS):
            return strokes.printed(page)
    except TimeoutError:
        return None


def _in_eagles_font(page: Page) -> bool:
    try:
        with pdf.time_limit(PAGE_SECONDS):
            return strokes.in_eagles_font(page)
    except TimeoutError:
        return False


def _in_colour(page: Page, rules: profile.Profile, role: str) -> bool:
    """Whether any line of the page is in the role's colour. The outline of a junction dot
    is none: a designer who changes the wires' colour may leave the dots theirs."""
    return any(
        rules.is_(role, path.stroke) and not (path.subpaths and scene.is_dot_or_ring(path))
        for path in page.paths
        if path.stroke
    )


def _in_black(page: Page) -> Page:
    """The page with every ink but white made black, as a printer without colour would."""

    def ink(colour):
        return colour if colour in (None, WHITE) else BLACK

    paths = [replace(p, stroke=ink(p.stroke), fill=ink(p.fill)) for p in page.paths]
    texts = [replace(t, color=ink(t.color)) for t in page.texts]
    return replace(page, paths=paths, texts=texts)


def _extract(
    doc,
    design: Design,
    generator: str,
    printed: bool,
    region: Region | None,
    library_dir: Path | None = None,
    pdf_file: Path | None = None,
    ocr: bool = False,
    each: Callable = map,
) -> Extraction:
    """Read every page with the generator's profile."""
    design.source.generator = generator
    rules = profile.load(generator)
    if ocr and not ocr_reader.available():
        design.issues.append(
            Issue(kind="ocr_unavailable", severity="warn", detail="tesseract not found on PATH")
        )
        ocr = False
    netlister = Netlister(
        rules.labels_span_pages,
        rules.colors.get("designator", frozenset()),
        rules.names_case_blind,
        rules.not_power_nets,
        rules.one_name_per_net,
        rules.ports_apart,
        rules.diode_ends_vary,
    )
    one = partial(
        _try_page, design.source.file, rules, printed, region, len(doc.pages), pdf_file, ocr
    )
    pages = []
    for result, issues in each(one, doc.pages):
        pages.append(result)
        design.issues += issues

    read = [result for result in pages if result.scene is not None]
    try:
        with pdf.time_limit(NETLIST_SECONDS):
            _name_sheets([result.scene for result in read])
            drawn = [result.symbols for result in read]
            # Of a region or with a page unread, a name used once may be used elsewhere too.
            whole = len(read) == len(pages) and region is None
            if rules.power_pins_without_length and whole:
                fields.name_test_points([(result.scene, result.symbols) for result in read])
            if rules.labels_in_outlines and rules.labels_on_wires and len(read) > 1:
                names = {
                    name_key(b.text) for r in read for b in r.scene.labels if "?" not in b.text
                }
                for r in read:  # a name known as a net's on one page is so on them all
                    bodies = [geometry.grown(s.bbox, symbols.TOUCH) for s in r.symbols]
                    recover_labels(r.scene, bodies, rules, names)
            fields.whole_names(drawn, rules.dotted_units, rules.names_by_layer)
            if rules.pin_library:
                parts, fingerprint = library.read(library_dir, rules.pin_library)
                design.source.library = fingerprint
                for result in read:
                    by_name = rules.pin_library in library.BY_NAME
                    library.resolve(result.symbols, parts, by_name, result.scene.fields)
                library.recognise([(result.scene, result.symbols) for result in read], parts)
            every = [symbol for symbols in drawn for symbol in symbols]
            fields.names_apart(every, rules.role_pads)
            if len(read) == len(pages):  # a name on a page left unread may join the blocks
                keep_blocks_apart(
                    [(r.page.block, r.scene, r.symbols) for r in read], rules.names_case_blind
                )
            for result in read:
                try:
                    netlister.add_page(result.scene, result.symbols)
                except buses.LimitError as e:
                    raise pdf.InputError(
                        f"{design.source.file}: page {result.page.number}: {e}"
                    ) from None
            found = netlister.result()
    except TimeoutError as e:
        raise pdf.InputError(
            f"{design.source.file}: netlist construction timed out ({e})"
        ) from None
    design.components = found.components
    design.nets = found.nets
    design.issues += found.issues
    return Extraction(design, pages, found.wire_nets)


def _try_page(
    name: str,
    rules: profile.Profile,
    printed: bool,
    region: Region | None,
    pages: int,
    pdf_file: Path | None,
    ocr: bool,
    page: Page,
) -> tuple[PageResult, list[Issue]]:
    """One page read, or why it could not be. `name` is the file's, for messages."""
    result, issues = PageResult(page), []
    failed = partial(Issue, kind="page_failed", severity="error", page=page.number)
    if page.read_error:
        return result, [failed(detail=page.read_error)]
    strokes.forget()  # a page reads the same whichever were read before it
    try:
        if page.too_large:
            raise ValueError(f"more than {pdf.MAX_OBJECTS} drawing objects")
        with pdf.time_limit(PAGE_SECONDS):
            _read_page(result, issues, rules, printed, region, pages, pdf_file, ocr)
    except buses.LimitError as e:
        raise pdf.InputError(f"{name}: page {page.number}: {e}") from None
    except Exception as e:  # one page the reader trips on: the others are still read
        result.scene, result.symbols = None, []
        issues.append(failed(detail=f"{type(e).__name__}: {e}"))
    return result, issues


def _read_page(
    result: PageResult,
    issues: list[Issue],
    rules: profile.Profile,
    printed: bool,
    region: Region | None,
    pages: int,
    pdf_file: Path | None = None,
    ocr: bool = False,
) -> None:
    """One page's scene and symbols, read with the generator's profile."""
    if printed or not _in_colour(result.page, rules, "wire"):
        result.page = ingest.snap_colours(result.page, rules)
    if rules.text_font:
        result.page = strokes.lines_apart(result.page)
    result.page = strokes.traced(result.page)
    if (
        ocr
        and pdf_file is not None
        and not rules.text_font
        and len(result.page.paths) >= 20
        and sum(t.visible for t in result.page.texts) < 20
    ):
        text_colors = set().union(
            *(
                rules.colors.get(k, ())
                for k in (
                    "field",
                    "pin_number",
                    "local_label",
                    "global_label",
                    "hier_label",
                    "note",
                )
            )
        )
        skip_colors = frozenset(
            (rules.colors.get("wire", frozenset()) | rules.colors.get("bus", frozenset()))
            - text_colors
        )
        symbol_colors = frozenset(rules.colors.get("symbol", frozenset()))
        recovered, consumed = ocr_reader.read_outlined(
            result.page, skip_colors=skip_colors, symbol_colors=symbol_colors
        )
        if recovered:
            kept_paths = [p for p in result.page.paths if p.id not in consumed]
            result.page = replace(
                result.page, paths=kept_paths, texts=[*result.page.texts, *recovered]
            )
            issues.append(
                Issue(
                    kind="ocr_page",
                    severity="info",
                    page=result.page.number,
                    detail=f"recovered {len(recovered)} outlined texts",
                )
            )
    # Text drawn as strokes leaves a page with almost no text objects, like a board.
    kind = ingest.page_kind(result.page, text_as_strokes=bool(region or rules.text_font))
    if kind == "board" and (
        ingest.has_wires(result.page, rules)
        or (result.page.lettered and _in_colour(result.page, rules, "wire"))
    ):
        kind = "vector"  # a dense schematic, with few texts for its drawing
    # Another tool's schematic may show the path of its board; one of unknown origin may not.
    if (printed or rules.name == "eagle") and ingest.is_board_print(result.page):
        kind = "board"
    if kind == "raster" and ocr and pdf_file is not None:
        recovered = ocr_reader.read_page_text(pdf_file, result.page)
        if recovered:
            result.page = replace(result.page, texts=[*result.page.texts, *recovered])
            issues.append(
                Issue(
                    kind="ocr_page",
                    severity="info",
                    page=result.page.number,
                    detail=f"recovered {len(recovered)} raster texts",
                )
            )
            if len(result.page.paths) >= 20:
                kind = "vector"
    if kind != "vector":
        issues.append(Issue(kind=f"{kind}_page", page=result.page.number))
        return
    if roles.colourless(result.page):
        result.page = palette.ungreyed(result.page, rules) or result.page
    # A drawing with not one line in the generator's wire colour may be in a theme of the
    # designer's own, wires blue say, or have no wires at all: it is read both as it is
    # and as a page in black, roles from shapes, and the reading that joins more is kept.
    if not _in_colour(result.page, rules, "wire") and roles.learned(rules.name):
        black = _in_black(result.page)
        candidates = [result.page] if black == result.page else [result.page, black]
        mapped = palette.recolour_by_channels(result.page, rules)
        if mapped is not None:
            candidates.append(mapped)
        readings = []
        for page in candidates:
            for times in (1, 2):
                trial = PageResult(page)
                factor = _read_drawing(trial, rules, printed, pages, times)
                netlister = Netlister(not_nets=rules.not_power_nets)
                netlister.add_page(trial.scene, trial.symbols)
                found = netlister.result()
                score = _reading_score(found.nets, found.components, found.issues)
                readings.append((score, trial))
                # A grid fits at half the true scale too: try both where twice is nearer 1:1.
                if factor >= HALF_SCALE or not rules.black_to_scale:
                    break
        best = max(readings, key=lambda r: r[0])[1]
        result.page, result.scene, result.symbols = best.page, best.scene, best.symbols
        return
    _read_drawing(result, rules, printed, pages)


def _read_drawing(
    result: PageResult, rules: profile.Profile, printed: bool, pages: int, times: int = 1
) -> float:
    """The page's scene and symbols, roles taken from its colours, or from its shapes
    where it is in black, at `times` the scale its grid gives. Returns that scale."""
    page_rules = rules
    black = result.page if roles.colourless(result.page) else None
    if black:  # printed in black: roles from shapes
        # Black, a label's colour in KiCad's classic theme, is here that of texts of no role.
        labels = rules.colors.get("local_label", frozenset()) - {BLACK}
        rules = replace(rules, colors={**rules.colors, "local_label": labels})
        result.page = roles.recolour(result.page, rules)
        # Designators and the texts beside them are told apart by colour no more.
        page_rules = replace(
            rules, colors={**rules.colors, "designator": frozenset()}, pin_names_first=False
        )
    elif rules.texts_by_shape:  # texts in colours of the designer's own: from what they sit on
        result.page = roles.name_unknown_texts(result.page, rules)
    if rules.lines_in_pieces:  # once roles are known, as the models see lines apart
        result.page = ingest.joined_lines(result.page, rules)
    factor = grid.scale(result.page, rules, exported=not printed) * times
    if factor != 1.0:  # printed to fit the paper: read it at the size it was drawn
        result.page = grid.rescale(result.page, 1 / factor)
        if (
            black and factor < 1 and rules.black_to_scale
        ):  # shrunk: the models know sizes as the generator exports them
            result.page = roles.recolour(grid.rescale(black, 1 / factor), rules)
            if rules.lines_in_pieces:
                result.page = ingest.joined_lines(result.page, rules)
    _read(result, page_rules, pages)
    sizes = [t.size for t in result.page.texts if t.visible]
    pitch = grid.pitch_factor(result.symbols, statistics.median(sizes) if sizes else math.inf)
    if (printed or factor != 1.0) and pitch != 1.0 or (factor == 1.0 and pitch == 0.5):
        # A wire grid fits at half the true scale too; the pins' pitch tells which.
        result.page = grid.rescale(result.page, 1 / pitch)
        _read(result, page_rules, pages)
    return factor


def _name_sheets(scenes: list[Scene]) -> None:
    """Name each sheet whose name is not printed after the child page it stands for:
    of the pages one level below its own, the one whose hierarchical labels share most
    names with its pins. For non-KiCad hierarchical schematics without printed Sheet:
    paths, assign root and child paths from sheet names or port-label overlap."""
    if any(sheet.pins for page in scenes for sheet in page.sheets) and all(
        page.path is None for page in scenes
    ):
        roots = [page for page in scenes if page.sheets]
        unclaimed = [page for page in scenes if not page.sheets]
        for root in roots:
            root.path = "/"
            for sheet in root.sheets:
                if not sheet.name:
                    continue
                target_key = name_key(sheet.name)
                pins = {name_key(pin.name) for pin in sheet.pins}
                # Prefer a child page whose fields/title block name this sheet.
                by_title = [
                    page
                    for page in unclaimed
                    if any(name_key(t.text) == target_key for t in page.fields)
                ]
                if len(by_title) == 1:
                    child = by_title[0]
                elif pins:
                    scored = [
                        (
                            len(pins & {name_key(lb.text) for lb in page.labels}),
                            page,
                        )
                        for page in unclaimed
                    ]
                    best = max((n for n, _ in scored), default=0)
                    matches = [p for n, p in scored if n == best]
                    child = matches[0] if best and len(matches) == 1 else None
                else:
                    child = None
                if child is None:
                    continue
                child.path = f"/{target_key}/"
                unclaimed.remove(child)
                # Upgrade matching port/local labels on the child page so Netlister
                # links them to the parent sheet pins while keeping other labels local. Where
                # a port has the name, a label of that name is not the sheet's way out.
                if pins:
                    ports = {name_key(lb.text) for lb in child.labels if lb.kind == "global"}
                    child.labels = [
                        replace(lb, kind="hier")
                        if name_key(lb.text) in pins
                        and (
                            lb.kind == "global"
                            or (lb.kind == "local" and name_key(lb.text) not in ports)
                        )
                        else lb
                        for lb in child.labels
                    ]
    labels = {
        page.path: {name_key(lb.text) for lb in page.labels if lb.kind == "hier"}
        for page in scenes
        if page.path
    }
    for page in scenes:
        named = {name_key(sheet.name) for sheet in page.sheets if sheet.name}
        for sheet in page.sheets:
            if sheet.name or not page.path:
                continue
            pins = {name_key(pin.name) for pin in sheet.pins}
            children = [
                (len(pins & names), path[len(page.path) : -1])
                for path, names in labels.items()
                if path.startswith(page.path) and path.count("/") == page.path.count("/") + 1
            ]
            best = max((shared for shared, _ in children), default=0)
            # Repeated sheets share their pins: of the best matches, the one child no
            # other sheet names; with several left, which is which is not drawn.
            free = [c for shared, c in children if shared == best and name_key(c) not in named]
            if best and len(free) == 1:
                sheet.name = free[0]
                named.add(name_key(free[0]))
