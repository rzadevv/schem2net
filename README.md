<p align="center"><img src="schem2net.png" alt="schem2net" width="560"></p>

schem2net reads a schematic PDF and writes the netlist: which parts are on the sheet, and
which of their pins are wired together. Use it when the PDF is all you have.

![Nets light up on a schematic as they are listed beside it, then one net is followed into the KiCad netlist](docs/media/demo.gif)

It works from the lines and text in the PDF, so the file has to be a vector export from
KiCad, Altium, Eagle, EasyEDA or OrCAD, not a photo or a scan. It runs on your own machine.

**It makes mistakes.** Check the result against the drawing before you build anything from
it. The report shows you where to look first, but it does not catch every error.

[![CI](https://github.com/rzadevv/schem2net/actions/workflows/ci.yml/badge.svg)](https://github.com/rzadevv/schem2net/actions/workflows/ci.yml)

## Try it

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
holes whose pad numbers are not printed on the sheet, so schem2net had to guess them.

Or from Python:

```python
from schem2net.pipeline import extract

design = extract("nsumo.pdf")
for net in design.nets:
    print(net.name or net.id, net.pins)
```

### Checking the result in a window

```sh
uv tool install 'schem2net[gui] @ git+https://github.com/rzadevv/schem2net'
schem2net-gui nsumo.pdf
```

![The app with the net SDA selected: its eight pins are marked on the sheet and listed beside it](docs/media/app.png)

The desktop app shows the nets over the sheet. You can go through the issues one by one,
follow a net, and correct names, pins and connections before you export. It can also compare
the result with a KiCad board or netlist and list where the two disagree.

The [usage guide](docs/usage.md) covers the app, reading part of a page, OCR, and part
libraries that fill in pin numbers the sheet does not print.

## Accuracy

It depends mostly on the program that drew the sheet. This is the
[last independent test](docs/independent-evaluation-2026-12-27.md): 93 schematics from
repositories that were never used in development, read once with the code frozen.

| Drawn with | Schematics | Pins right | Nets exactly right |
|---|---:|---:|---:|
| KiCad | 35 | 88.7% | 84.7% |
| EasyEDA | 30 | 85.5% | 70.7% |
| Altium | 19 | 80.8% | 54.3% |
| Eagle | 9 | 67.7% | 49.5% |
| **All** | **93** | **85.7%** | **74.0%** |

A pin counts as right when its part, its number and its net are all right. Of the rest, most
are missing from the netlist. About 1 pin in 150 is wrong with no warning.

The test set also held 9 PDFs that turned out to be board drawings. Counting those as
failures, as the test plan required, the total is 83.4% (95% interval 78% to 88%). There was
no OrCAD schematic in the set, and nine Eagle sheets are too few to judge Eagle by.

The version tested two days earlier read the same files too: 83.2% of the pins right against
85.7%, with 152 wrong pins that had no warning against 171. The test plan asked for proof that
such pins had not become more common before claiming better accuracy, and there was none.

### Compared with other programs

The same PDFs, read by the other open source programs we could run and scored the same way:

| Program | Pins right, 93 schematics | All 102 PDFs |
|---|---:|---:|
| schem2net `cc06453` | 85.7% | 83.4% |
| [SchematicNetlist](https://github.com/sphrd/SchematicNetlist) `1608393` | 46.2% | 45.0% |
| [net-tracer](https://github.com/duntik/net-tracer) `60aa9f8` | 13.6% | 13.3% |
| [schematic-pdf-to-json](https://github.com/ght123247/schematic-pdf-to-json) `369ac27` | 0.5% | 0.5% |

SchematicNetlist is the one to try if schem2net fails on your file. On the Altium sheets it
got 72.8% to our 80.8%, on EasyEDA 43.0%, on KiCad 37.8% and on Eagle 15.1%. It ran out of its
180 seconds on six files, which count as failures here; without them it got 48.7% to our 88.1%.
It also reads the netlist hidden in some Altium PDFs, which schem2net was made to ignore in
this test. On the 13 files that have one, SchematicNetlist was ahead, 82.6% to 80.5%.

We wrote the scorer and the adapters for the other programs, so this is not a neutral
comparison. No commercial or hosted tool was tested.

## Getting a good result

- **Export the PDF from the schematic editor.** Printing through macOS, "Microsoft Print to
  PDF" or a similar driver turns the text into loose strokes, and those files read much
  worse.
- **Altium PDFs may already contain the netlist.** Altium can hide it in the file, and
  schem2net uses it when it is there. The table above ignores it, so such files should do
  better than shown.
- **Read the issues, not only the confidence.** A net with high confidence can still have a
  wrong pad number.
- **Expect trouble** with custom fonts, hidden pins and symbols drawn in several pieces.

## How it works

It works out which program drew the PDF, since each has its own colours, drawing order and
label rules. From those it tells wires from symbols, finds the parts and their pins, and
follows each net through junctions, labels, buses and sheets. Small trained classifiers
decide where the rules cannot, for example on sheets printed in black. Contradictions, such
as two supplies on one net, are reported as issues.

[docs/pipeline.md](docs/pipeline.md) goes through it stage by stage.
[docs/benchmark.md](docs/benchmark.md) explains the measurements, and the earlier independent
tests are here: [5 November](docs/release-2026-11-05.md),
[11 November](docs/independent-evaluation-2026-11-11.md),
[24 December](docs/independent-evaluation-2026-12-24.md).

## Development

```sh
git clone https://github.com/rzadevv/schem2net.git
cd schem2net
make install
make test
make lint
```

See [docs/development.md](docs/development.md) for the benchmarks.

## License

[Apache-2.0](LICENSE). Some bundled model files were trained on public schematics, and their
source licences are still under review, so there is no PyPI package or release yet. The
[asset list](docs/learned-assets.md) has the details.

The demo uses the [nsumo robot by Artful Bytes](https://github.com/artfulbytes/nsumo_hardware/tree/4ed17819480d61c4b71980c695a0770774c9d91b)
([MIT](docs/media/NOTICE)).
