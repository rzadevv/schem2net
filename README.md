<p align="center"><img src="schem2net.png" alt="schem2net: schematic PDF to netlist" width="640"></p>

<p align="center"><a href="https://github.com/rzadevv/schem2net/actions/workflows/ci.yml"><img src="https://github.com/rzadevv/schem2net/actions/workflows/ci.yml/badge.svg" alt="CI status"></a></p>

schem2net reads a vector schematic PDF and gives back the circuit: the parts, their pins
and the nets that join them. It works from what the PDF draws (paths, text and drawing
order), so it needs none of the original design files. It writes JSON, a KiCad netlist and
an HTML report that lays every result over the page and marks what it is unsure of.

Recognising symbols is only part of the problem. Crossing wires may or may not connect,
labels join distant sheets, and a number beside a pin may name another pad.

It is experimental. Check an extracted netlist against the drawing before you design or
build hardware from it.

## How well it reads

The latest test: 54 PDFs from repositories never used to build the reader, each read once
after the code was frozen ([report](docs/independent-evaluation-2026-12-25.md)). Three open
programs that do the same job read the same PDFs and were scored by the same scorer. All of
it is from the drawing alone, with no part library and no netlist a PDF may carry.

| Program | Pins read right | Nets exactly right |
|---|---:|---:|
| schem2net `793e628` | **68.5%** | **53.5%** |
| [SchematicNetlist](https://github.com/sphrd/SchematicNetlist) `1608393` | 42.2% | 23.1% |
| [net-tracer](https://github.com/duntik/net-tracer) `60aa9f8` | 5.5% | 0.9% |
| [schematic-pdf-to-json](https://github.com/ght123247/schematic-pdf-to-json) `369ac27` | 3.6% | 0.6% |

What to read beside that table:

- Seven of the PDFs turned out to be board drawings with no schematic on them. Without
  them, schem2net reads 77.3% of pins and SchematicNetlist 47.5%.
- The tool that drew the sheet matters: KiCad 92.8%, Altium 73.6%, Eagle 48.9%, EasyEDA
  27.6% (4 designs only). The panel had no OrCAD sheet.
- Of all pins, 27% are missing from the netlist and 4.6% are on a wrong net. About 1 pin in
  100 is on a wrong net with nothing to warn you.
- The scorer and the adapters for the other programs were written by this project.
  Commercial and hosted tools were not measured.

## Demo

![Selecting a net and inspecting a guessed-pad warning in the HTML report](docs/media/demo.gif)

The report highlights an extracted net, then zooms to a guessed-pad warning in the
[nsumo controller by Artful Bytes](https://github.com/artfulbytes/nsumo_hardware/tree/4ed17819480d61c4b71980c695a0770774c9d91b)
([MIT notice](docs/media/NOTICE)).

## Install and run

Requires Python 3.11 or later. Install from the repository with
[uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/rzadevv/schem2net
```

Download the [nsumo schematic](https://raw.githubusercontent.com/artfulbytes/nsumo_hardware/4ed17819480d61c4b71980c695a0770774c9d91b/imgs/schematic.pdf)
as `nsumo.pdf`, then run:

```sh
schem2net extract nsumo.pdf -o nsumo.ir.json
schem2net export nsumo.ir.json -o nsumo.net
schem2net report nsumo.pdf -o nsumo.html
```

It finds 77 components and 57 nets, and lists 13 issues to check: the pad numbers of the
LEDs and mounting holes, which the sheet does not print and which it had to guess.
`extract` says so on the terminal.

The [usage guide](docs/usage.md) covers regions, OCR for scanned pages, part libraries
that recover unprinted pin numbers, exports, the Python interface and the desktop
application (`schem2net-gui`, in the `gui` extra).

## How it works

```mermaid
flowchart LR
    pdf[PDF paths<br>and text] --> tool[Which tool<br>drew it]
    tool --> norm[Scale, stroked text,<br>colourless sheets]
    norm --> scene[Wires, junctions,<br>labels, bodies]
    scene --> parts[Parts, pins,<br>designators, values]
    parts --> nets[Nets across labels,<br>buses and sheets]
    nets --> out[JSON, KiCad netlist,<br>HTML report]
```

- One profile for each generator (KiCad, Altium, Eagle, EasyEDA, OrCAD) describes its
  colours, drawing order and label rules. Where a rule cannot tell, for instance what a
  black line is on a sheet printed without colours, small learned classifiers decide.
- Every net carries the evidence that made it and a confidence. Checks that fail (two
  supplies on one net, one designator on two parts, a wire ending on nothing) are reported
  as issues against the page.
- An Altium Smart PDF may carry its own netlist; that is read directly.

[Architecture](docs/pipeline.md) describes each stage and its modules.

## Supported inputs

| Generator | Reading |
|---|---|
| KiCad | Vector exports, hierarchical sheets, buses and multi-unit parts. |
| Altium | Carried Smart PDF netlists when present; otherwise drawing reconstruction. |
| Eagle | Stroke-font and outlined text, including print-to-fit exports. |
| EasyEDA | Std and Pro PDF exports; support is uneven. |
| OrCAD Capture | Vector PDFs made through a PDF printer, in colour or black. |

Scanned pages are skipped unless you pass `--ocr` with `tesseract` installed. Custom fonts,
hidden pins, unusual pad numbering and fragmented symbols remain difficult. An export style
it does not know is read with a guessed profile and flagged.

Confidence is a weight of evidence, not a probability of being right: a confident net can
still hold a wrong pad. Read the issues too.

## Evaluation

Four evaluations on designs held out from development, each with its code and panel frozen
before the reading:

| Report | Panel | Pins right | Wrong without warning |
|---|---|---:|---:|
| [25 December](docs/independent-evaluation-2026-12-25.md) | 54 designs, four generators | 68.5% | 0.97% |
| [24 December](docs/independent-evaluation-2026-12-24.md) | 63 designs, four generators | 75.2% | 0.56% |
| [11 November](docs/independent-evaluation-2026-11-11.md) | 59 designs, five generators | 68.9% | 1.33% |
| [5 November](docs/release-2026-11-05.md) | 63 designs, mostly KiCad | 91.0% | 1.10% |

The panels differ, so the rows are not a trend. Each report compares two versions on one
panel, with confidence intervals and the conditions set in advance, and says when one
failed: the 5 November release criteria were not met, and neither December report shows a
gain in pin accuracy that its protocol accepts. [Benchmark](docs/benchmark.md) explains the
development sets, which are not evidence of accuracy.

## Development

```sh
git clone https://github.com/rzadevv/schem2net.git
cd schem2net
make install
make test
make lint
make package-check
```

CI runs lint, the tests against the built wheel on Python 3.11 and 3.14, the desktop
tests, and two development benchmarks that fail on a regression. See
[development](docs/development.md) for reproducing the benchmarks. The runtime needs NumPy,
SciPy, PDFium, Pydantic and Typer; scikit-learn is needed only to train the models.

## License and distribution status

Project source is under [Apache-2.0](LICENSE). Four bundled files are learned from public
schematics; two more are tables of letter shapes built from openly licensed fonts. The
training provenance and source notices of the learned ones still need review; see the
[asset inventory](docs/learned-assets.md). This repository is not an approved production
release. Package publication is disabled pending that review.
