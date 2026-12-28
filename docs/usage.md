# Usage

Install from Git as shown in the [README](../README.md). The CLI accepts a vector
schematic PDF; `export` also accepts JSON saved by `extract`.
Run `schem2net COMMAND --help` for all options.

Output paths must differ from the input file, including symlink and hard-link
aliases. The CLI and desktop exports refuse to replace the source. JSON, netlist,
HTML and SVG outputs use unique temporary files and atomic replacement; failed
writes preserve an existing output.

Loading JSON checks the schema version, confidence range, unique component and
net identifiers, and links from nets and issues. Every pin referenced by a net
must appear in that component's pin list, including placeholders such as `?1`.
Invalid input exits with code 1 and leaves an existing output unchanged. These
checks establish structural consistency; electrical connections and physical pin
identities still need review.

## Extraction and review

```sh
schem2net extract board.pdf -o board.ir.json
schem2net report board.pdf -o board.html
schem2net report board.pdf --no-pdf -o board-small.html
schem2net extract board.pdf --region 2:10,20,150,100
schem2net extract scanned.pdf --ocr -o scanned.ir.json
```

Regions use `PAGE:X0,Y0,X1,Y1` in millimetres from the displayed page's top-left
corner. Page numbers start at 1. Coordinates must be finite, with nonzero width
and height; opposite corners may be given in either order. The Python `Region`
constructor applies the same checks. A region always reads the drawing rather
than a carried netlist. Cropping requires a PDF input; crop the PDF before saving
JSON. Empty or malformed `--region` values are refused with exit code 2.
`--no-pdf` omits background page images from the HTML report. `--ocr` runs system
`tesseract` on raster pages and on batched contact sheets of rasterized
outlined-font (filled or stroked) glyph clusters when available (emitting an
`ocr_unavailable` warning if `tesseract` is missing). Generators with their own
native stroke-font decoder (Eagle) keep using that decoder instead of OCR. KiCad sheets
printed to PDF, which keep only the strokes of their letters, are read without OCR.

JSON uses schema `schem2net/ir@0.1`: source information, components, pins, nets,
connection evidence and issues. A pin with an unread number keeps a placeholder
such as `?1`; a known name can be retained separately. Confidence below 0.8 marks
weak net evidence. Confidence at or above 0.8 does not certify the net's physical
pin identities. The report lists guessed numbers, missing connections and other
issues separately, with links to their positions on the drawing. It also counts what the reading
lacks or is unsure of. No count covers what the sheet itself leaves out, such as connected
pins that a symbol hides. Exported netlists give guessed pad numbers as real pads; the
command line names them when it writes one.

## Exports

```sh
schem2net export board.ir.json -o board.net
```

The KiCad netlist contains numbered terminals (with `pinfunction` when a pin name was
recovered); placeholders do not become physical pads. A pin on more than one net, as where
a number is read twice in one part or one designator is on two parts, is left off and
named. Assign footprints in KiCad.

## Comparing with a board, netlist or revision

```sh
schem2net compare board.pdf board.kicad_pcb
```

This lists where the drawing as read and a KiCad board, a KiCad netlist, JSON written by
`extract`, or another PDF of the schematic disagree: pins on another net, pins connected on
one side only, pins with another number, components on one side only, and other values where
both give one. Nets are told by the pins they share, whatever they are called, and
components by their references; of two with one reference, only one is compared. Of a board,
the nets its pads are assigned to are read, not its copper, and parts KiCad marks as not in
the schematic are left out. The exit code is 0 where nothing differs and 4 where something
does. A difference may be a mistake in the reading or a real one; the list does not say
which. Between two PDFs, either reading may be the mistaken one, and a net that was only
renamed is no difference.

## Optional part libraries

```sh
schem2net index-library /usr/share/kicad/symbols -o parts
schem2net extract board.pdf --library parts
```

KiCad `.kicad_sym`/`.kicad_symdir` libraries and Eagle `.lbr` libraries can be
indexed. `SCHEM2NET_LIBRARY` supplies the CLI default. Without an index, no part
library is read. The source record includes the index fingerprint when used.
Index files are replaced atomically, so a failed rebuild preserves the previous
index. Python callers refresh cached pins and fingerprints when an index changes.
Extraction reads pins and their recorded fingerprint from the same file snapshot,
so replacing an index during a reading cannot misidentify the library used.
Malformed indexes, including invalid pin records or nonfinite coordinates, are
refused with an input error before any export is written. Rebuild a damaged index
with `index-library`.

KiCad library fits can recover hidden or stacked numbers when visible geometry
and known pins agree. Eagle library lookup supplies names, not package-dependent
pad numbers. Standalone hidden power pins and custom library variants remain
limitations. Review the [upstream library terms](learned-assets.md#external-library-indexes)
before redistributing an index.

## Python interface

```python
from schem2net.pipeline import extract

design = extract("board.pdf", embedded=False)
design.save("board.ir.json")
print([(part.ref, part.value) for part in design.components])
```

By default, `extract` uses what the file carries beside the drawing: an Altium Smart
PDF's netlist, or else the hidden labels that name its pins, and the list of symbols in
a KiCad PDF's bookmarks, which names the parts. `embedded=False` forces geometry-based
reconstruction, as the drawing-only benchmark does.
`pipeline.run` additionally returns per-page scenes for rendering. The HTML renderer
supports custom net identifiers with spaces or punctuation and keeps the existing
colours for extracted `n1`, `n2` identifiers.

PDF processing should run in separate processes, not concurrent PDFium
threads. `profile.use_learned(None)` restores shipped models; it does not disable
them. Overrides are intended for benchmark training/evaluation processes.

## Desktop application

An optional Qt application shows a PDF, runs the same extraction, and lets you
review the result beside the drawing. Install it with the `gui` extra, which adds
PySide6 (about 700 MB with Qt WebEngine); the CLI does not need it.

```sh
uv tool install 'schem2net[gui] @ git+https://github.com/rzadevv/schem2net'
schem2net-gui board.pdf
```

From a checkout, `uv sync --extra gui` then `uv run schem2net-gui`.

- **Original** shows the PDF with zoom (Ctrl+Plus/Minus, Ctrl+wheel), fit
  (Ctrl+0) and page keys (Page Up/Down). Files can also be dropped on the window.
- A PDF is extracted as soon as it is opened, in a separate process. Stop ends that
  process and keeps nothing; no design file is written until you export. **Extract
  Again** (Ctrl+E) starts anew. **File › Open Recent** lists the last eight files.
- **Extracted Nets** is the HTML report, drawn sharp at any zoom. Selecting a net,
  component or issue in the side panels highlights it and zooms to it there, and a click on
  a wire or part selects it in the panels; Esc clears the selection. Drag the sheet to move
  it, double-click to correct what is there, right-click for more. **Help › Mouse and
  Keyboard** (F1) lists the controls.
- **Find** (Ctrl+F) looks through all nets, components and pins by name or value: `VCC`,
  `U3`, `U3.5`. **Back** and **Forward** (Alt+Left, Alt+Right) return to what was selected
  before. The box in the toolbar goes to a page by its name. **View › Hide What Was Read**
  (Ctrl+U) shows the sheet alone, in the same place, to check it against what was read.
  Properties lists each pin's number source: printed, part library, inferred,
  guessed or not shown. With nothing selected, it describes the document and how
  it was read.
- **Next Issue** (F8, Shift+F8 back) goes through the issues; **Checked, Next Issue**
  (Ctrl+Return) ticks one off and goes on.
- **Correct** (F2 or a double-click) changes a component's reference, value and pins, or
  a net's name and pins. For a component, give each pin's net by name, by a new name, or
  by a pin such as `R5.1` to join what that is on. For a net, untick pins to split them
  off, add others, or give the name of another net to join the two. **Edit** also adds
  and removes components. Wires are drawn on the net they were read on, or on the one it
  was joined to: which of them belong to a pin split off is not known.
- Ctrl+Z takes corrections back one by one, Ctrl+Shift+Z makes them again, **Discard All
  Corrections** takes back all at once. Every export holds them; a corrected number or net is recorded as `corrected`.
- Corrections and ticks are saved as you make them, in the `corrections` folder of the
  application's data (`~/.local/share/schem2net` on Linux), and are there when the same
  file is opened again. They belong to one reading: another part library, or a version
  that reads the file differently, starts without them.
- In Properties, a double-click on a pin goes to its net, or from a net to the component;
  on a page of a net, to where the net is on it.
- **Edit › Note** (Ctrl+Shift+N) keeps a note on the net, component or issue selected, shown in
  Properties and saved and undone like a correction. A note goes when what it is on does.
- **File › Compare with a Board, Netlist or PDF** lists where the drawing and a KiCad board,
  a netlist or another revision's PDF disagree, as `schem2net compare` does. Your
  corrections count on the open drawing only. Selecting a difference shows the pin, and the
  list follows the corrections made.
- **File › Part Library** chooses an index made by `index-library`, as `--library`
  does, and reads the open file again with it. The choice is kept;
  `SCHEM2NET_LIBRARY` is the default until one is made.
- **File › Export** writes the KiCad netlist (Ctrl+S), JSON and the HTML report, as the CLI
  does, the report then also listing the issues ticked off, your notes and each correction,
  and two CSV files: the parts by value with their quantities, and every pin with its
  net and where its number is from, guessed ones named as such. A PDF shows no footprints, so
  parts of one value may still differ. A text that a spreadsheet would run as a formula gets
  an apostrophe before it.

Nets carried in an Altium PDF are listed but cannot be shown on the drawing, since
the drawing is not read. A component on several units is shown at its first. An exported
report draws over a raster image of each page, which softens at high zoom. The extractor
reports no progress, so only a busy indicator is shown. PyPI's Qt cannot load distribution theme plugins such as
KDE's; the application then follows the desktop's light or dark setting through
the XDG portal. Qt WebEngine needs NSS, ALSA, EGL and xkbcommon, which desktop
Linux installations provide.

## Failures and resource limits

| Exit | Meaning |
|---|---|
| 1 | Unreadable, missing, malformed or over-limit input. |
| 2 | Invalid command options, or no supported generator/profile could read the input. |
| 3 | No parts were found; with `--strict`, also when any page failed. |

`extract`, `export` and `report` accept `--strict`. Refusal leaves an
existing output unchanged. Partial readings otherwise retain failed-page issues;
board drawings, tables and raster pages are reported as skipped.

The reader refuses more than 1,000 pages and stops pages exceeding 1.5 million
visited drawing objects or 32 nested forms. Ingestion and analysis each have a
1,200-second page budget on POSIX main threads. After page analysis, library
matching and final netlist construction share a separate 1,200-second budget
across all pages. Expiry refuses the input with code 1 and preserves existing
output, including without `--strict`.
Nested budgets preserve the earliest deadline. A caller's existing POSIX alarm
and periodic interval remain in effect, with elapsed time deducted on return.
Drawing reconstruction refuses
vector bus ranges exceeding 10,000 members before expansion, including reversed
ranges and hierarchical sheet pins. This exits with code 1 and preserves existing
output, including without `--strict`; no partial design is returned for that input.
Native PDFium calls can delay
signal handling. Threads and platforms without interval timers have no such
budget. The command line and Python interface set no memory ceiling: use an
outer subprocess limit for untrusted or unusually large documents. On Linux the
desktop application holds each of its reading processes to a share of the
machine's memory, at least 2 GiB above what it starts with; past that a page
is reported unread or the file is refused. macOS and Windows have no such cap.
Native Windows/macOS resource behaviour has not been validated by the recorded
Linux release evaluation.
