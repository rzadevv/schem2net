# Architecture

The input is a vector drawing, not a raster image. PDF paths, text objects,
colours and drawing order provide evidence about symbols and connectivity.
`pipeline.extract` returns a `Design`; `pipeline.run` also retains per-page scenes.

## Data flow

| Stage | Responsibility | Modules |
|---|---|---|
| Read | Walk PDF objects and nested forms; transform paths and text into millimetres. | `pdf`, `primitives` |
| Identify | Detect EDA conventions from metadata or colour; distinguish schematics from other pages. | `ingest`, `profile` |
| Normalize | Recover print scale from the wire grid, join split text and lines, read vector glyphs (and optional OCR), infer roles in black/custom themes. | `grid`, `strokes`, `fills`, `ocr`, `roles` |
| Build scenes | Separate wires, junctions, symbol graphics, labels, sheet boxes and fields. | `scene` |
| Reconstruct parts | Find physical pin ends, group body graphics, assign references, values and numbers. | `symbols`, `fields`, `designators` |
| Resolve identities | Reconcile units and optionally match indexed library pins. | `fields`, `library` |
| Connect | Join wire endpoints, contacts, labels, buses and hierarchical ports; retain evidence and issues. | `nets`, `buses` |
| Output | Save the IR, export netlists or draw reports. | `ir`, `export`, `report` |

An Altium Smart PDF may carry its own netlist in bookmarks. `bookmarks.read`
provides that direct path. Where the bookmarks are missing, `pinlabels` uses the hidden
texts such a PDF lays over each pin, which name its part and number, unless they do not
sit where the parts are drawn. KiCad's PDF lists each symbol in a bookmark that leads
to its box; `bookmarks.marks` reads that list, and its names replace those read from the
drawing where most are printed inside their boxes, at whatever scale the boxes are
given. Drawing-only evaluation explicitly disables all three.
Otherwise the drawing goes through the stages above. Pages that fail are retained
as issues, while other pages continue. The broad exception boundary in
`pipeline._extract` is deliberate page isolation, not silent success.

## Geometry and drawing conventions

Coordinates use millimetres from the displayed page's top-left. PDF rotation and
nested affine transforms are resolved before connectivity work. Zero-alpha ink and
objects completely outside active PDF clip paths are dropped. Cubic Bézier paths are
flattened adaptively to bound chord deviation; line widths, fill colours, object order
and native text bounds remain available. Resource guards are described in
[usage](usage.md#failures-and-resource-limits).

`geometry.GridIndex` restricts nearby-object searches to occupied grid cells.
Distance-to-segment, polygon, bounding-box and orientation helpers support later
stages. Wire geometry is not interchangeable with symbol geometry: a capacitor
plate, section border or diode lead can look like a wire but has a different role.

`profile` loads declarative conventions for KiCad, Altium, Eagle, EasyEDA and
OrCAD. Profiles describe colours, order, label scope, scaling and pin placement;
unknown keys fail validation. Where designers recolour nets and bodies (Altium, EasyEDA),
the page's own colours are learned from the lines that meet pins. Export/print styles
may lose colour or generator metadata. A greyscale print still tells the generator's
colours apart, each by the grey it prints as, and they are worked out from that. An OrCAD
sheet in colours of the designer's own is told by its drawing order: each part is drawn
whole, so the ink before a designator is an outline's and the one after a pin number the
pins', and the long lines that meet pins are wires. For a sheet in black alone `roles`
infers those roles from each line's and text's shape, contacts and drawing order, with
learned models. Unknown profiles are tried as alternatives and the selected guess is
reported. This is a heuristic choice, not an accuracy certificate.

## Text and identity recovery

Native PDF text is preferred. Eagle exports may encode letters as strokes or
filled outlines. Stroked text is first spelt: read as a chain of known letters in
drawing order, of one size on one baseline, a letter's gap or a space apart. What does
not spell, and filled text, is grouped into glyphs whose normalized shapes are matched
against bundled tables, splitting neighbouring part values and repeated identical
supply labels drawn in one stroke run. KiCad draws its text in a stroke font too, and lays
an invisible copy over it, which a PDF printer drops. A document without any text whose
strokes spell enough of KiCad's letters is taken for KiCad's, with the texts they spell:
its letters stand edge to edge, so each says where the next one starts, and a number alone
counts where it has the size of the page's other texts. When `--ocr` is
passed and system `tesseract` is installed, `ocr` recovers text from raster pages
(capped at 3200 px) and from outlined-font PDFs (both filled outlines and stroked
vector text) by rasterizing glyph clusters directly in pure NumPy, batching them
onto contact sheets, preserving original ink colours and drawing sequence numbers,
and skipping generators that already have a native stroke-font decoder (Eagle).

A symbol's pin joins its body at one end and the electrical network at the other.
Diagonal pins are accepted when their inner end attaches to body graphics and
their outer tip meets a wire with no other symbol contacts. A lead whose tip sits
straight on another pin's tip is a pin too, where it goes on from its own part's
graphics; a tip that a line of the drawing also meets is not. Where a part's pins are
all drawn inside its box, each from its name to the edge, they connect at the edge.
Touching free ends must not merge two component bodies. Dashed outlines, floating
body pieces, stacked alternatives and pins continued into wires require separate
handling. Generator drawing order helps where distance alone is ambiguous; when a
PDF's drawing order is non-sequential, or all its texts come after the graphics, a
pure-spatial reading is also tried and
scored against the sequential reading. A page printed in black is read at twice the
scale its grid gives too, where that is nearer true size, and the better reading kept.

`fields` assigns references and values using geometry, order and learned
designator likelihoods, then numbers terminals from nearby text, repeated rows
(including BGA/alphanumeric progressions such as `A1, A2, ..., An`) or limited
shape/position rules. Pins are drawn in the order the library lists them: KiCad's in
the order of their numbers, so the hidden numbers of a whole, unnamed part follow from
it; elsewhere it tells the ends of the two-pin parts each profile lists. In KiCad an
outline on a drawn pin whose name nothing else has is a test point. Standard JEDEC SOT-23 transistor pinouts map role-labelled
pins (`G`/`S`/`D`, `B`/`E`/`C`) to pad numbers once component values are assigned
(excluding Altium, which frequently names SOT-23 pads directly by role). In Eagle, any
other three-pin transistor that shows no numbers gets the usual pads for its roles,
reported as guessed. Printed numbers take precedence over inferred
names. Complete `1..N` labels inside connector outlines are read when each aligns
with a unique pin; existing external pad numbers retain priority.
Where a generator draws layer by layer, as Eagle does, the layer a text is drawn in tells
its role: a word among values is a value, one among net names on wires is a net name, and
the word drawn right before or after a part's pin texts names the part. Where each part is
drawn in turn with its designator, as EasyEDA does, the page shows which comes first.
Functional names such as G/S/D can identify a terminal without establishing
a package pad; unresolved numbers stay `?N`. Guessed numbers produce review issues.

Some functions in `fields`, `symbols` and `nets` remain long because they implement
ordered decisions with shared geometry and evidence. Reordering fallbacks or
splitting that state across helpers can change behaviour. Their regression tests
and frozen comparisons are more useful than a purely structural rewrite.

## Connectivity and confidence

`nets.Netlister` records joins in a union-find graph. Nodes include wire points,
component pins, local/global names and sheet ports. Join edges retain evidence
kinds, so final nets can report why terminals were connected.

Shared endpoints, T contacts and explicit junction dots connect; a plain interior
crossing does not. A bare label can attach directly to a perpendicular pin tip at
one end of its baseline. Existing parallel matches take precedence; ambiguous pin
tips remain unattached. Local labels are scoped to their sheet. Global and power names
connect according to the generator profile. Hierarchical ports match parent and
child paths. Global vector buses give their declared scalar members global scope
on pages carrying the declaration. Reversed ranges keep the same ascending member
order. Vector buses map by member position across hierarchical ports; group buses map
by member name. Bus labels must not attach to nearby scalar wires merely because
the text lies close to them.

Confidence is derived from the weakest joining evidence and consistency checks.
It is **not a calibrated probability**. Conflicting power names (including prefixed
and suffixed rails such as `VCC_3V3` and `VCC_5V`), duplicated pins,
missing numbers, unconnected pins and parts left out for want of a name are separate
issues; a high-confidence net
may still contain a wrong reference or pad. Keep pin-level issues when reviewing
or transforming the IR.

## Libraries and learned data

Library indexes are optional inputs, not implicit system dependencies. KiCad
fits compare visible pin positions, known numbers/names, unit and orientation;
stacked pins may be recovered where those constraints agree. Eagle indexes supply
pin names without guessing package-specific numbers. An ambiguous fit is left
unresolved. The IR records the index fingerprint.
A KiCad part whose printed names and numbers are all a library part's is taken for it
without a fit, and its unseen pins go under the one seen pin of their name.

Runtime inference uses NumPy arrays and flattened decision trees, plus measured
glyph tables; it does not import scikit-learn. Model generation is in
`schem2net.bench`, which selects development groups and supports out-of-fold
models. `profile.use_learned(None)` selects the shipped assets; caches are keyed by
asset path. The [asset inventory](learned-assets.md) records the unresolved
training-source and distribution questions.

## Interfaces and evaluation

`ir.Design` holds source metadata, components, pins (including names on numbered
pins when recovered), nets, evidence and issues.
`PinRef` is `(reference, physical_pad_number)`. JSON writes are atomic and use
explicit UTF-8 encoding. Exporters consume the IR rather than running a separate
electrical reconstruction. HTML reports combine saved geometry with escaped text.

The KiCad, Eagle and EasyEDA CAD readers support benchmark truth construction;
they are not extra PDF extraction engines. `bench.score` aligns predicted and
true nets one-to-one with a Hungarian assignment on Jaccard overlap. Its pin-name
aliases and allowed passive-end swaps are scoring conventions, not corrections
to the raw prediction. Power-net exclusions from pair F1, singleton handling and
review metrics are defined in [benchmark methodology](benchmark.md#metrics).

The [November 5](release-2026-11-05.md),
[November 11](independent-evaluation-2026-11-11.md) and
[December 24](independent-evaluation-2026-12-24.md) evaluations are frozen. Future
functional changes need development regression checks and a fresh independent
panel for a new independent-release claim.
