<p align="center"><img src="schem2net.png" alt="schem2net" width="640"></p>

<p align="center"><b>Turn a schematic PDF back into a netlist.</b><br>
Which parts are on the sheet, and which of their pins are wired together.</p>

<p align="center">
<a href="https://github.com/rzadevv/schem2net/actions/workflows/ci.yml"><img src="https://github.com/rzadevv/schem2net/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
<img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11 or later">
<a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-green" alt="Apache 2.0"></a>
</p>

<p align="center">
<a href="#quick-start">Quick start</a> ·
<a href="#desktop-app">Desktop app</a> ·
<a href="#results">Results</a> ·
<a href="#how-it-works">How it works</a> ·
<a href="docs/usage.md">Usage guide</a>
</p>

![Nets light up on a schematic as they are listed beside it, then one net is followed into the KiCad netlist](docs/media/demo.gif)

Hardware is often documented only as a PDF. schem2net reads the lines and text in that file
and rebuilds the circuit, so you can search it, compare it with a board, or open it in KiCad.

- **Five schematic editors:** KiCad, Altium, Eagle, EasyEDA and OrCAD
- **Three ways to use it:** command line, Python library and desktop app
- **Runs locally:** your files are not uploaded anywhere
- **Says when it is unsure:** guesses and contradictions are listed as issues

> [!IMPORTANT]
> It makes mistakes, and it does not catch all of them. Check the result against the drawing
> before you build anything from it. It needs a vector PDF exported by the editor, not a
> photo or a scan.

## Quick start

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install git+https://github.com/rzadevv/schem2net

# the schematic in the demo
curl -Lo nsumo.pdf https://raw.githubusercontent.com/artfulbytes/nsumo_hardware/4ed17819480d61c4b71980c695a0770774c9d91b/imgs/schematic.pdf

schem2net extract nsumo.pdf -o nsumo.ir.json   # parts, pins, nets and issues, as JSON
schem2net export nsumo.ir.json -o nsumo.net    # KiCad netlist
schem2net report nsumo.pdf -o nsumo.html       # the result drawn over the page
```

This sheet gives 77 parts, 57 nets and 13 issues. All 13 are about LEDs, diodes and mounting
holes whose pad numbers are not printed, so schem2net had to guess them.

From Python:

```python
from schem2net.pipeline import extract

design = extract("nsumo.pdf")
for net in design.nets:
    print(net.name or net.id, net.pins)
```

## Desktop app

```sh
uv tool install 'schem2net[gui] @ git+https://github.com/rzadevv/schem2net'
schem2net-gui nsumo.pdf
```

![The app with the net SDA selected: its eight pins are marked on the sheet and listed beside it](docs/media/app.png)

Follow a net across the sheet, step through the issues, correct names, pins and connections,
then export. It can also compare the result with a KiCad board or netlist and list where the
two disagree.

## Results

<p align="center"><img src="docs/media/comparison.svg" alt="Pins read right: schem2net 85.7%, SchematicNetlist 46.2%, net-tracer 13.6%, schematic-pdf-to-json 0.5%" width="720"></p>

These come from the [last independent test](docs/independent-evaluation-2026-12-27.md), run
with the code frozen at `cc06453`. A pin counts as right only when its part, number and net
are all right.

| Drawn with | Schematics | Pins right | Nets exactly right |
|---|---:|---:|---:|
| KiCad | 35 | 88.7% | 84.7% |
| EasyEDA | 30 | 85.5% | 70.7% |
| Altium | 19 | 80.8% | 54.3% |
| Eagle | 9 | 67.7% | 49.5% |
| **All** | **93** | **85.7%** | **74.0%** |

Read these with their limits:

- About 1 pin in 150 is wrong with no warning.
- The set also held 9 PDFs that were board drawings. Counted as failures, the total is 83.4%
  (95% interval 78% to 88%).
- There was no OrCAD schematic, and nine sheets are too few to judge Eagle by.
- Accuracy rose from 83.2% two days earlier, but wrong pins with no warning went from 152 to
  171, so the test plan did not allow a claim of improvement.
- We wrote the scorer and the adapters for the other programs, so the comparison is not
  neutral. No commercial tool was tested.
- If schem2net fails on your file, try
  [SchematicNetlist](https://github.com/sphrd/SchematicNetlist). It was ahead on the 13
  Altium files that carry their own netlist, which this test told schem2net to ignore.

## How it works

```mermaid
flowchart LR
    A[Vector PDF] --> B[Identify the<br>editor]
    B --> C[Sort wires<br>from symbols]
    C --> D[Find parts<br>and pins]
    D --> E[Trace nets]
    E --> F[Netlist<br>and issues]
```

Each editor has its own colours, drawing order and label rules, so the first step is to work
out which one made the file. Nets are then followed through junctions, labels, buses and
sheets. Small trained classifiers decide where the rules cannot, such as on sheets printed
in black. [The pipeline](docs/pipeline.md) is described stage by stage.

## Engineering

- **Tested on unseen data.** Test sets are collected by search rules committed beforehand,
  and read once with the code frozen ([protocol](docs/evaluation-protocol.md)).
- **Regressions are gated.** CI runs the tests and the app tests on Python 3.11 and 3.14,
  and fails if accuracy drops on two benchmark sets.
- **Negative results are reported.** Where a test did not support a claim, the reports say
  so: [5 November](docs/release-2026-11-05.md),
  [11 November](docs/independent-evaluation-2026-11-11.md),
  [24 December](docs/independent-evaluation-2026-12-24.md),
  [27 December](docs/independent-evaluation-2026-12-27.md).

## Getting a good result

- Export the PDF from the schematic editor. "Microsoft Print to PDF" and similar drivers turn
  text into loose strokes, which read much worse.
- Altium can hide the netlist inside the PDF. schem2net uses it when it is there, so those
  files should do better than the table shows.
- Read the issues, not only the confidence. A confident net can still have a wrong pad number.
- Expect trouble with custom fonts, hidden pins and symbols drawn in several pieces.

## Development

```sh
git clone https://github.com/rzadevv/schem2net.git
cd schem2net
make install
make test
make lint
```

See [development](docs/development.md) for the benchmarks.

## License

[Apache-2.0](LICENSE). Some bundled model files were trained on public schematics whose
licences are still under review, so there is no PyPI package or release yet. The
[asset list](docs/learned-assets.md) has the details.

The demo uses the [nsumo robot by Artful Bytes](https://github.com/artfulbytes/nsumo_hardware/tree/4ed17819480d61c4b71980c695a0770774c9d91b)
([MIT](docs/media/NOTICE)).
