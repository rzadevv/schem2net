"""Domain-shift stress suite: perturb dev PDFs across 5 wild-world failure modes.

Modes:
  S1_theme    Invert/rotate RGB inks (simulates dark-mode or custom colour themes).
  S2_mono     Convert all non-white inks to pure black (simulates B&W printouts).
  S3_outlined Outline all PDF fonts via Ghostscript `-dNoOutputFonts`.
  S4_scaled   Rescale coordinates by 0.5x with deterministic +/-0.02 mm jitter.
  S5_shuffled Deterministically shuffle path/text `seq` order and split 50% of wires.
"""

import argparse
import random
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from schem2net import grid, kicad, pdf, pipeline, profile
from schem2net.bench import corpus as corpora
from schem2net.bench.score import Counts, score
from schem2net.primitives import Color, Document, Page
from schem2net.primitives import Path as ShapePath

WHITE: Color = (255, 255, 255)
BLACK: Color = (0, 0, 0)
MODES = ("clean", "S1_theme", "S2_mono", "S3_outlined", "S4_scaled", "S5_shuffled")


def _rotate_theme(color: Color | None) -> Color | None:
    if color is None or color == WHITE:
        return color
    r, g, b = color
    return (255 - g, 255 - b, 255 - r)


def _mono(color: Color | None) -> Color | None:
    if color is None or color == WHITE:
        return color
    return BLACK


def transform_page(page: Page, mode: str, seed: int = 0) -> Page:
    """Apply a deterministic in-memory perturbation to one parsed PDF page."""
    if mode == "clean":
        return page
    if mode == "S1_theme":
        return replace(
            page,
            paths=[
                replace(p, stroke=_rotate_theme(p.stroke), fill=_rotate_theme(p.fill))
                for p in page.paths
            ],
            texts=[replace(t, color=_rotate_theme(t.color) or BLACK) for t in page.texts],
        )
    if mode == "S2_mono":
        return replace(
            page,
            paths=[replace(p, stroke=_mono(p.stroke), fill=_mono(p.fill)) for p in page.paths],
            texts=[replace(t, color=_mono(t.color) or BLACK) for t in page.texts],
        )
    if mode == "S4_scaled":
        rng = random.Random(seed + page.number)
        scaled = grid.rescale(page, 0.5)

        def jit(v: float) -> float:
            return v + rng.uniform(-0.02, 0.02)

        paths = [
            replace(
                p,
                subpaths=[[(jit(x), jit(y)) for x, y in sub] for sub in p.subpaths],
            )
            for p in scaled.paths
        ]
        texts = [
            replace(t, bbox=(jit(t.bbox[0]), jit(t.bbox[1]), jit(t.bbox[2]), jit(t.bbox[3])))
            for t in scaled.texts
        ]
        return replace(scaled, paths=paths, texts=texts)
    if mode == "S5_shuffled":
        rng = random.Random(seed + page.number)
        new_paths: list[ShapePath] = []
        next_id = max((p.id for p in page.paths), default=0) + 1
        for p in page.paths:
            if (
                not p.fill
                and len(p.subpaths) == 1
                and len(p.subpaths[0]) == 2
                and rng.random() < 0.5
            ):
                (x0, y0), (x1, y1) = p.subpaths[0]
                mid = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
                new_paths.append(replace(p, subpaths=[[(x0, y0), mid]]))
                new_paths.append(replace(p, id=next_id, subpaths=[[mid, (x1, y1)]]))
                next_id += 1
            else:
                new_paths.append(p)
        p_seqs = list(range(1, len(new_paths) + 1))
        rng.shuffle(p_seqs)
        t_seqs = list(range(len(new_paths) + 1, len(new_paths) + len(page.texts) + 1))
        rng.shuffle(t_seqs)
        return replace(
            page,
            paths=[replace(p, seq=s) for p, s in zip(new_paths, p_seqs, strict=True)],
            texts=[replace(t, seq=s) for t, s in zip(page.texts, t_seqs, strict=True)],
        )
    raise ValueError(f"unknown stress mode: {mode}")


def _outline_pdf(src: Path, dst: Path) -> bool:
    gs = shutil.which("gs")
    if gs is None:
        return False
    proc = subprocess.run(
        [
            gs,
            "-q",
            "-dNOPAUSE",
            "-dBATCH",
            "-sDEVICE=pdfwrite",
            "-dNoOutputFonts",
            f"-sOutputFile={dst}",
            str(src),
        ],
        capture_output=True,
        check=False,
        timeout=60,
    )
    return proc.returncode == 0 and dst.exists() and dst.stat().st_size > 0


def _extract_stressed(
    pdf_file: Path,
    mode: str,
    *,
    embedded: bool,
    learned_dir: Path | None,
    ocr: bool = False,
) -> pipeline.Design:
    profile.use_learned(learned_dir)
    if mode == "S3_outlined":
        with tempfile.TemporaryDirectory(prefix="s2n_s3_") as tmp:
            outlined = Path(tmp) / "outlined.pdf"
            if not _outline_pdf(pdf_file, outlined):
                raise RuntimeError("ghostscript unavailable or failed to outline PDF")
            return pipeline.extract(outlined, embedded=embedded, ocr=ocr)
    orig_read = pdf.read

    def patched_read(file, *, page_seconds=pdf.PAGE_SECONDS) -> Document:
        doc = orig_read(file, page_seconds=page_seconds)
        return replace(doc, pages=[transform_page(pg, mode) for pg in doc.pages])

    pdf.read = patched_read
    try:
        return pipeline.extract(pdf_file, embedded=embedded, ocr=ocr)
    finally:
        pdf.read = orig_read


def run_stress(
    corpus_names: list[str],
    modes: list[str],
    *,
    bench_dir: Path = Path("bench"),
    sample: int = 3,
    learned_dir: Path | None = None,
    extractor: Callable | None = None,
    seed: int = 0,
    ocr: bool = False,
    on_row: Callable[[str, str, Counts, int], None] | None = None,
) -> list[tuple[str, str, Counts, int]]:
    """Run selected stress modes on a fixed dev sample of each corpus."""
    rows: list[tuple[str, str, Counts, int]] = []
    fn = extractor or _extract_stressed
    for name in corpus_names:
        loaded = corpora.load(name, bench_dir)
        dev = sorted(
            [p for p in loaded.projects if loaded.in_split(p, "dev")], key=lambda p: p.name
        )
        picked = random.Random(seed).sample(dev, min(sample, len(dev)))
        embedded = name != "b"
        for mode in modes:
            total = Counts()
            skipped = 0
            for project in picked:
                folder = loaded.build_dir(project)
                try:
                    pred = fn(
                        folder / "schematic.pdf",
                        mode,
                        embedded=embedded,
                        learned_dir=learned_dir,
                        ocr=ocr,
                    )
                except RuntimeError:
                    skipped += 1
                    continue
                truth = kicad.read_netlist(folder / "truth.net")
                total = total + score(pred, truth)
            rows.append((name, mode, total, skipped))
            if on_row is not None:
                on_row(name, mode, total, skipped)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run domain-shift stress suite on dev samples.")
    parser.add_argument("--corpora", nargs="+", default=["a", "b", "c", "e", "f"])
    parser.add_argument("--modes", nargs="+", default=list(MODES))
    parser.add_argument("--sample", type=int, default=3)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ocr", action="store_true")
    parser.add_argument("--learned", type=Path, default=None)
    parser.add_argument("--bench-dir", type=Path, default=Path("bench"))
    args = parser.parse_args(argv)
    print(
        f"{'corpus':6} {'mode':12} {'pins':>6} {'pin_acc':>8} "
        f"{'ref_rec':>8} {'silent':>8} {'skip':>4}",
        flush=True,
    )

    def _show(name: str, mode: str, total: Counts, skipped: int) -> None:
        m = total.metrics()
        pin = f"{m['pin_accuracy']:8.4f}" if m["pin_accuracy"] is not None else "     n/a"
        ref = f"{m['component_recall']:8.4f}" if m["component_recall"] is not None else "     n/a"
        sil = f"{m['silent_error_rate']:8.4f}" if m["silent_error_rate"] is not None else "     n/a"
        print(f"{name:6} {mode:12} {total.pins:6d} {pin} {ref} {sil} {skipped:4d}", flush=True)

    run_stress(
        args.corpora,
        args.modes,
        bench_dir=args.bench_dir,
        sample=args.sample,
        learned_dir=args.learned,
        seed=args.seed,
        ocr=args.ocr,
        on_row=_show,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
