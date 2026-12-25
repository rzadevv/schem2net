<p align="center"><img src="schem2net.png" alt="schem2net: schematic PDF to netlist" width="640"></p>

Recover electrical connectivity from vector schematic PDFs. schem2net reads PDF
paths, text and drawing order to reconstruct components, physical pins and nets.
It writes JSON, KiCad netlists and an HTML review report.

The problem is more than recognizing symbols: crossing wires may not connect,
labels can join distant sheets, and a nearby number may identify the wrong pad.
The extractor combines geometry, generator conventions and learned classifiers;
an opt-in `--ocr` flag uses system `tesseract` for raster and outlined-font pages.

This is experimental software. Check the drawing and reported issues before
using an extracted netlist to design or build hardware.

## Demo

![Selecting a net and inspecting a guessed-pad warning in the HTML report](docs/media/demo.gif)

The report highlights an extracted net, then zooms to a guessed-pad warning in the
[nsumo controller by Artful Bytes](https://github.com/artfulbytes/nsumo_hardware/tree/4ed17819480d61c4b71980c695a0770774c9d91b)
([MIT notice](docs/media/NOTICE)). [Run the same example locally](#install-and-run).
Verify extracted connections and pad numbers against the PDF.

## Install and run

Requires Python 3.11 or later. Install from the repository with
[uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/rzadevv/schem2net
```

Download the pinned [nsumo controller schematic by Artful Bytes](https://raw.githubusercontent.com/artfulbytes/nsumo_hardware/4ed17819480d61c4b71980c695a0770774c9d91b/imgs/schematic.pdf)
as `nsumo.pdf`, then run:

```sh
schem2net extract nsumo.pdf -o nsumo.ir.json
schem2net export nsumo.ir.json -o nsumo.net
schem2net report nsumo.pdf -o nsumo.html
```

These commands were checked against that PDF: extraction finds 77 components
and 57 nets, with 13 issues to review. This is a usage example, not an additional
accuracy benchmark. The JSON preserves pin provenance, net confidence and issues;
the HTML report places them over the original drawing. Footprints must be assigned
before PCB work. Unresolved numbered identities require particular care.

## Supported inputs and workflows

| Generator | Reading |
|---|---|
| KiCad | Vector exports, hierarchical sheets, buses and multi-unit parts. |
| Altium | Carried Smart PDF netlists when present; otherwise drawing reconstruction. |
| Eagle | Stroke-font and outlined text, including print-to-fit exports. |
| EasyEDA | Std and Pro PDF exports; support remains uneven. |
| OrCAD Capture | Vector PDFs produced through a PDF printer, in colour or black. |

Scanned pages are skipped by default; pass `--ocr` with system `tesseract`
installed to recover text on raster pages and outlined-font (filled or stroked)
vector text via batched contact-sheet OCR. Zero-alpha ink and objects outside
active PDF clip paths are ignored; diagonal pins protruding from a body to a
wire are supported; numbered pins keep recovered pin names (`pinfunction`) in
JSON and KiCad netlist exports. Custom themes, non-sequential drawing order,
BGA row progressions, and standard JEDEC SOT-23 transistor pinouts (outside
Altium, which often names pads `G`/`S`/`D`) are handled automatically. Custom
fonts, hidden pins, nonstandard pad numbering, fragmented symbols and references
confused with values remain difficult. Unknown export styles may be read using
a guessed profile and flagged for review.

Net confidence is an evidence weight, not a probability of correctness. A
high-confidence net may still have a wrong pad; inspect pin-level issues too.
Files over 1,000 pages are refused. Object and page-time guards are cooperative,
not hard process isolation; see [usage and limits](docs/usage.md).

`index-library` provides optional pin recovery. The [usage guide](docs/usage.md) covers
exports, regions, libraries and Python access.

An optional desktop application, `schem2net-gui`, opens a PDF, runs extraction
and shows the report beside lists of nets, components and issues. Install it with
the `gui` extra; see [Desktop application](docs/usage.md#desktop-application).

## Evaluation

Four frozen independent evaluations are available:

| Report | Panel | Reported pin accuracy | Silent error rate |
|---|---|---:|---:|
| [25 December, four generators](docs/independent-evaluation-2026-12-25.md) | 54 designs, 52 source groups | 68.54% | 0.97% |
| [24 December, four generators](docs/independent-evaluation-2026-12-24.md) | 63 designs, 61 source groups | 75.15% | 0.56% |
| [11 November, five generators](docs/independent-evaluation-2026-11-11.md) | 59 designs, 59 source groups | 68.90% | 1.33% |
| [5 November, mostly KiCad](docs/release-2026-11-05.md) | 63 designs, 40 source groups | 91.02% | 1.10% |

These panels use different designs, extractor commits and protocols; the rows are
not an improvement trend. The November 5 release criteria were not met. The
November 11 report shows a small paired gain over its comparator, with substantial
remaining errors. The December 24 report shows half the silent errors of its comparator
and no proven gain in pin accuracy. The December 25 report shows more pins read right
than its comparator and more silent errors, so it claims no gain; its panel is mostly
Eagle and Altium sheets and seven of its 54 PDFs are no schematics. The last two set
three other open programs beside schem2net. All reports include intervals, protocols and
limitations.
[Benchmark methodology](docs/benchmark.md) separates independent panels from the
repeatedly optimized development corpus and previously observed test/holdout data.

## Development

```sh
git clone https://github.com/rzadevv/schem2net.git
cd schem2net
make install
make test
make lint
make package-check
```

See [architecture](docs/pipeline.md) for the extraction stages and algorithms, and
[development](docs/development.md) for tests, benchmark reproduction and the
archived engineering comparisons. The runtime dependencies are NumPy, SciPy,
PDFium, Pydantic and Typer. Scikit-learn is needed for model training, not inference.

## License and distribution status

Project source is under [Apache-2.0](LICENSE). Four bundled files are learned
from public schematics; two more are tables of letter shapes built from openly licensed
fonts. The training provenance and source notices of the learned ones still need review;
see the [asset inventory](docs/learned-assets.md). This repository is not an approved
production release. Package publication is disabled pending that review.
