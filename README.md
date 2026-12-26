<p align="center"><img src="schem2net.png" alt="schem2net: schematic PDF to netlist" width="640"></p>

<p align="center"><a href="https://github.com/rzadevv/schem2net/actions/workflows/ci.yml"><img src="https://github.com/rzadevv/schem2net/actions/workflows/ci.yml/badge.svg" alt="CI status"></a></p>

**Turn a schematic PDF back into a netlist.** schem2net reads the lines and text of a vector
PDF drawn by KiCad, Altium, Eagle, EasyEDA or OrCAD, and gives back the parts, their pins
and the nets that join them. It needs none of the original design files, and it runs on your
own machine.

![A schematic PDF read by schem2net: nets highlighted over the drawing, a guessed pad to check, and the KiCad netlist](docs/media/demo.gif)

It writes:

- a **KiCad netlist**, to start a board or compare with one;
- **JSON** with every part, pin and net, the evidence for each net and a list of issues;
- an **HTML report** that draws the result over the page and marks what it is unsure of.

> [!WARNING]
> It is experimental and makes mistakes. Check the netlist against the drawing before you
> design or build hardware from it. [How accurate it is](#how-accurate-it-is) depends mostly
> on the tool that drew the sheet.

## Quick start

It needs Python 3.11 or later. Install it with [uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/rzadevv/schem2net
```

Then try it on the schematic in the picture above:

```sh
curl -Lo nsumo.pdf https://raw.githubusercontent.com/artfulbytes/nsumo_hardware/4ed17819480d61c4b71980c695a0770774c9d91b/imgs/schematic.pdf

schem2net report nsumo.pdf -o nsumo.html       # see the result over the drawing
schem2net extract nsumo.pdf -o nsumo.ir.json   # save it as JSON
schem2net export nsumo.ir.json -o nsumo.net    # write a KiCad netlist
```

It finds 77 parts and 57 nets, and lists 13 issues to check: the pad numbers of the LEDs and
mounting holes, which the sheet does not print and which it had to guess. One net of the JSON,
shortened:

```json
{
  "name": "IR_RECEIVER",
  "pins": [["D5", "1"], ["U1", "1"], ["U4", "10"]],
  "confidence": 0.95
}
```

From Python:

```python
from schem2net.pipeline import extract

design = extract("nsumo.pdf")
for net in design.nets:
    print(net.name or net.id, net.pins)
```

The [usage guide](docs/usage.md) covers reading part of a page, OCR for scanned pages, part
libraries that recover pin numbers the sheet does not print, and the desktop application.

## How accurate it is

From the drawing alone, it reads about 9 pins in 10 on KiCad sheets. On Altium and Eagle
sheets it misses enough that you should expect to finish the work by hand, and on EasyEDA
sheets it is not good yet.

These figures come from the [latest independent test](docs/independent-evaluation-2026-12-25.md):
54 PDFs from repositories never used to build the reader, read once each after the code was
frozen at `793e628`. Seven of them turned out to be board drawings with no schematic on them,
so there was no circuit to read. The table leaves those out, except in its last row:

| Drawn with | Designs | Pins read right | Nets exactly right |
|---|---:|---:|---:|
| KiCad | 16 | 92.8% | 88.0% |
| Altium | 12 | 80.6% | 61.6% |
| Eagle | 15 | 67.0% | 44.3% |
| EasyEDA | 4 | 27.6% | 13.1% |
| **All schematics** | **47** | **77.3%** | **61.2%** |
| All 54 PDFs, the main result set in advance | 54 | 68.5% | 53.5% |

A pin is right when its part, its number and its net all are. A net is right only when it
holds every pin it should and no other.

- **What goes wrong:** on the 47 schematics, 17.5% of pins are missing from the netlist and
  5.1% are on a wrong net. About 1 pin in 100 is on a wrong net with nothing to warn you.
- **Altium is often better than the table:** a PDF exported by Altium can carry its own
  netlist, hidden in the file, and a normal run reads it. The test ignores it on purpose. Of
  the 70 Altium PDFs used in development 62 carry such data, and with it 96% of pins agree
  with the board file, against 85% from the drawing alone. Those PDFs helped to build the
  reader, and many were picked because their hidden data matched the board, so expect less
  on yours.
- **How sure the figures are:** the panel is small. The 95% interval of the main result runs
  from 55% to 79%. No OrCAD sheet was in it.
- **Which version:** the code has changed since. The figures stand for `793e628` until a new
  test on designs not seen before.

Three other open programs read the same 54 PDFs and were scored in the same way:

| Program | Pins right, 47 schematics | Pins right, all 54 |
|---|---:|---:|
| schem2net `793e628` | **77.3%** | **68.5%** |
| [SchematicNetlist](https://github.com/sphrd/SchematicNetlist) `1608393` | 47.5% | 42.2% |
| [net-tracer](https://github.com/duntik/net-tracer) `60aa9f8` | 6.2% | 5.5% |
| [schematic-pdf-to-json](https://github.com/ght123247/schematic-pdf-to-json) `369ac27` | 4.0% | 3.6% |

This project wrote the scorer and the adapters for the other programs. Commercial and hosted
tools were not measured. All figures are from the drawing alone, with no part library and
without the netlist some Altium PDFs carry.

Research papers report figures too, but on other drawings, mostly images, and by other
measures, so they cannot be put in this table:
[what they measure](docs/benchmark.md#beside-published-figures).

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

- Crossing wires may or may not connect, labels join distant sheets, and a number beside a
  pin may name another pad. One profile for each generator describes its colours, drawing
  order and label rules, and small learned classifiers decide where a rule cannot, for
  instance what a black line is on a sheet printed without colours.
- Every net carries the evidence that made it and a confidence. Checks that fail (two
  supplies on one net, one designator on two parts, a wire ending on nothing) are reported
  as issues against the page.
- When an Altium PDF carries its own netlist, that is read instead of the drawing.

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
panel and says when a condition set in advance failed: the 5 November release criteria were
not met, and neither December report shows a gain in pin accuracy that its protocol accepts.
[Benchmark](docs/benchmark.md) explains the development sets, which are not evidence of
accuracy.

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

The demo and the example use the [nsumo controller by Artful Bytes](https://github.com/artfulbytes/nsumo_hardware/tree/4ed17819480d61c4b71980c695a0770774c9d91b)
([MIT notice](docs/media/NOTICE)).
