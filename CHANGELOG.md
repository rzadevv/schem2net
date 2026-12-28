# Changelog

## Unreleased

- Desktop application: extract a PDF when it is opened, go through the issues with F8 and
  tick them off, select a net or part by clicking on the drawing, zoom to a net, and keep
  recent files and the part library.
- Desktop application: correct names, values, pin numbers and connections with undo, add and
  remove components and pins, split and join nets. Corrections and ticks are kept for the next
  time the file is opened, and shown on the drawing and in every export.
- Desktop application: move the sheet by dragging it, all over a page after a selection too,
  and draw it sharp at any zoom; find nets, components and pins from one box; go back and
  forward through what was selected; correct from the drawing by double-click or its menu, and
  a weakly joined net from its issue; tick an issue off and go on with Ctrl+Return; make a
  correction taken back again; go to a page by name; export the parts and the pins as CSV.
- Desktop application: show the sheet alone, without what was read over it; keep notes on
  nets, components and issues; export a report of what was ticked off, noted and corrected.
- Say in the report and the desktop application what a reading lacks or is unsure of.
- List where a schematic and a KiCad board, netlist or another PDF of it disagree:
  `schem2net compare`, and in the desktop application, where the list follows the
  corrections made.
- Quit the desktop application on Ctrl+C in the terminal.
- Leave a pin that is on more than one net, as where its number is read twice, off the
  KiCad netlist and name it, rather than write it on each.
- Cap the memory of the application's reading processes on Linux, so a page that needs
  more is reported unread or the file refused, and stop storing the page pictures twice.
- Show corrections on the drawing after the report view crashes, or after extracting again,
  where it sometimes showed the sheets uncorrected.
- Redraw only the sheets a correction changes, which on a board of 15 sheets halves the
  wait after most corrections.
- Refuse a folder given where a file is wanted with a message, not a traceback.
- Fix the desktop application freezing at some window sizes while showing a whole page.
- Read KiCad sheets printed through a driver that leaves points out of the letters or, on
  macOS, shifts the colours, and no longer take such a print for a board.
- Add the hidden pins of KiCad parts whose printed pinout is that of a library part, with
  no value shown or a symbol of the designer's own.
- Read parts drawn in a colour of their own, as those not fitted, OrCAD pins with a circle or
  set straight on a ground sign, and EasyEDA pins beside a no-connect cross.
- Read OrCAD sheets in colours of the designer's own, single wires included, by the order
  things are drawn in.
- Read EasyEDA net labels set at the end of a wire on a sheet drawn large, and those set
  straight on a pin.
- Read Eagle's analog ground, two bars across a stem, and supply signs whose name is
  turned or set to one side.
- Join Eagle's cross-reference labels to the wire they stand at by either end, also where
  they are drawn a little short of it.
- Set back every colour macOS shifted in an Eagle sheet, also where the wires barely moved.
- Split Eagle parts set side by side, such as a row of pull-ups, by their names, and read a
  net name that overhangs its wire or stands a step past it where another sheet shows it too.
- Know an Eagle sheet printed in black on macOS by the font its letters are drawn in, and
  read words that macOS joins into one path.
- Read black Eagle prints shrunk to fit the paper at their true size, and take no line of
  another width than the wires' for a wire or a pin.
- Number Eagle connectors whose wires are drawn over their pins, and transistors marked G, D
  and S.
- Read Eagle's gates called by words, such as U9_MCU_PWR, as units of their part, and its
  cross-reference boxes set straight on a pin as labels.
- Find the scale of a black print whose letters are drawn as strokes; no longer lose a page
  with a drawing made of pins alone.
- Number the hidden pins of KiCad parts, and the ends of resistors, capacitors and
  inductors elsewhere, by the order they are drawn in.
- Read Altium drawings in colours of the designer's own with all their texts in one ink.
- Tell the generator from a sheet file named in the title block, such as ADAPTER.SchDoc.
- Read KiCad test points called after a supply or a signal, such as +5V1, as parts.
- Read black Eagle prints with a model learned from more makers' drawings than SparkFun's.
- Read a black print at twice the scale its grid gives too, where that is nearer true size.
- Read numbers such as 10 and 16 whole where a PDF places each digit by itself.
- Number a polarised part whose pin numbers are hidden from the + drawn by its pin 1.
- Leave an upright supply name to its sign where another net's wire runs beside it.
- Attach a known net name that reaches past the end of its wire.
- Join an EasyEDA ground sign whose stem is printed in the wires' colour.
- Read #, $, @ and square brackets in Eagle's vector font.
- Read EasyEDA net labels given a colour of their own, by the dot in that colour.
- Leave the name of an EasyEDA supply sign to it where another net's wire runs below it.
- Attach a known net name to a wire that others meet beneath it.
- Keep a net name that two hierarchical blocks of an OrCAD design use apart, where the
  PDF's bookmarks give the design hierarchy.
- Name in the warning about a guessed EasyEDA diode end the pin that end alone connects to.
- Keep the net label of a pin when a part library adds the hidden pins stacked under it.
  With libraries on, a label set straight on such a pin was left unattached.
- Leave out Eagle's references to other sheets, as in 3V3/5.2B, from boxed net names too.
- Keep the pin of an Eagle part, such as a capacitor, that a ground or supply sign is set
  straight on, where the pin goes on from a stub of the part's own drawing.
- Keep a small EasyEDA part's pin when a net flag as large as the part is set straight on
  it, with no wire between. The pin and its connection were lost.
- Find a KiCad part in the indexed libraries by a name its value extends, such as an order
  code, or that extends its value, where that symbol lies over the drawn one.
- Number the ends of Eagle's three-way solder jumpers, whose pads turn about pad 2 alike in
  most libraries, and mark them as inferred. They were left without numbers.
- Name the pads of Eagle's polarised capacitors + and -, as its libraries do, where a + is
  printed by one pin.
- Read the supply pins that EasyEDA draws in red on its chips. They were left out, with
  their connections.
- Read Eagle connectors drawn contact by contact, each labelled SV5-1, SV5-2. The contacts
  were taken for supply signs, which lost the connector and named nets after them.
- Name a large part by a designator set far from it, where no other part takes it. The
  part was left out.
- Number a connector by the names that count its pins even where one of them is not read.
  All its pins were left as `?1`, `?2`.
- Name KiCad parts by the list of symbols their PDF carries in its bookmarks, where most
  listed names are printed inside their boxes. Designators set far from their parts were
  missed. `--drawing-only` leaves the list out.
- Leave out a part an Altium PDF lists without a designator. The file written could not be
  loaded again.
- Read the pages of a document side by side in the command line and the application.
- Keep an Altium port and a net label of the same name apart, as Altium does. They were
  joined, which could short the part between them.
- Keep an Altium ground sign or supply bar set straight on a pin apart from the part drawn
  next, which lost that pin or its connection.
- Number Eagle transistors that show no pad numbers by their usual pads, base or gate 1,
  emitter or source 2, collector or drain 3, and report them as guessed. They were read as
  potentiometers, all three pads wrong.
- Read EasyEDA parts converted from KiCad and Eagle libraries, whose pin numbers, lines and
  designators keep colours of their own. Their pins were left without numbers.
- Take the halves of a capacitor plate drawn as two lines for no pins.
- Read an Eagle supply arrow set straight on a pin. The pin was lost, with those beside it.
- Know more Eagle sheets printed on macOS or in black, by their grey names or the line
  Eagle prints below a sheet.
- Read black sheets with much joined line work in seconds rather than minutes.
- Score `net_precision` and `net_jaccard` in the bench, as published systems do.
- Read long pad numbers over short pins, such as Eagle's P$AD22 and EasyEDA's J2-10, and
  the numbers of parts with a mark drawn on an open pin.
- Name no chip in a grid array after one of its ball numbers, such as D2.
- Take no transistor wired at two of its leads for a ground sign, which joined its nets.
- Tell parts an Altium or EasyEDA designer drew in a colour of their own from wires.
- Skip a printed Eagle board, known by the path below it, and say so.
- Read Eagle sheets in the teal and orange of Autodesk Fusion.
- Read test points (TP1) drawn as a ring or diamond on a wire, whose one pin has no length.
- Read Altium parts that keep the colours of EasyEDA's library, from which they came.
- Prefer U9 to DS3231 as a part's designator: the only number so long on a page is a part
  number.
- Report a net that holds both ends of a resistor, capacitor, inductor, fuse, ferrite or
  diode: two nets were wrongly joined there.
- Read pages with many shapes much faster. The output is the same.
- A file's reading no longer depends on the files read before it in the same process:
  stroked letters remembered from one file could change how another's were read.
- Find the pin names inside Altium parts where Altium sets them, 1.7 to 2.0 mm from the
  pin: names of two characters on headers were missed.
- Number the pins of a part whose names count them from 1, as on many Altium and EasyEDA
  headers that show no numbers, and flag them as guessed. They were left as `?1`, `?2`.
- Read a sheet whose wires are in a colour of the designer's own when only the junction
  dots keep the generator's: the dots no longer pass for wires.
- Read an Altium sheet printed to fit the paper at its drawn size, found from its wire
  grid, and take a pin number that lies just past the tip of a short pin.
- Report a net that carries two names in an Eagle drawing, where a net has only one: a
  text was taken for a label there, or two nets were wrongly joined.
- Read sheets printed in black better. KiCad's, Altium's and EasyEDA's role models now see
  what is drawn before and after each line and text, and KiCad's and Altium's learned from
  more designs: on development designs they never saw, pins read right in black rise from
  62% to 82% (KiCad) and from 52% to 74% (Altium).
- Read KiCad sheets printed through a PDF printer or a browser, which keep no text, only
  the strokes its letters are drawn with. The strokes are spelt from the font itself
  (NewStroke, CC0), so names, values, pin numbers and labels come out as text.
- Read KiCad's classic colour theme, and pin numbers drawn in the colour of parts or fields.
- Use the hidden pin labels of an Altium Smart PDF: where its bookmarks hold no netlist, the
  labels still say which pin of which part is where. `embedded=False` ignores them.
- Read Altium's off-sheet connectors: double chevrons beside a name join that net on every
  sheet.
- Read Eagle's outlined letters from a table measured on open fonts (Liberation Sans, TeX
  Gyre Heros) instead of on schematics; letters whose holes are drawn first are read whole.
- Eagle: texts in any layer colour are read; numbers of one digit turned a quarter are read;
  only lines of the page's usual pin width are pins; `P$1` is a pin's name, never a part's.
- Tell a diode's cathode by the way its triangle points, wherever its leads stop. A pair
  that points both ways has none: its pins count in the order they are drawn, or in
  Altium's drawings by their places.
- Read the small "+" of EasyEDA's older exports as the place where a net label meets its
  net, and no longer as part of the symbol it touches.
- Join a net label with a port or power sign of its name on another sheet, in the
  generators whose labels span sheets.
- Drop lines drawn inside a part that were taken for pins, such as a transistor's arrow or
  the hooks of a Schottky diode's bar.
- `X7R`, `X5R` and other dielectrics name neither a part nor a net.
- Read the name of a KiCad sheet symbol whose file name is hidden, so that its pins join the
  page it stands for.
- Give up spelling a page's strokes after the time a page may take, and read it as drawn.
- Try the purely spatial reading also where all texts are drawn after the graphics, as
  KiCad prints them. The two readings of a page no longer share its labels, which one could
  take from the other.
- Read a sheet of few wires, where its texts show that it is a schematic.
- Read text in Eagle's stroke font as a chain of known letters in the order they are
  drawn. Names that touch or overlap are read apart (`LED11` and `LED12`, not
  `LED1?ED12`), letters over 3 mm keep their long strokes (`GND` on enlarged sheets),
  and letters keep their case.
- Name a part left without a designator by the word beside it (`HV+_CON`, `ANT`) in every
  generator's drawings, not only Eagle's.
- Read EasyEDA parts drawn wholly in a colour their library gave them.
- Read greyscale prints in the colours they were drawn in: each generator's colours print as
  greys of their own, so the greys tell them apart.
- Read Altium sheets whose designators are black like their pin texts, as Texas Instruments
  draws them.
- Keep a one-pin part named in the designators' colour (EasyEDA, OrCAD) from being taken for a
  power sign, unless its name is a supply's.
- Read more of the drawing habits found in schematics published outside the tuned
  corpora:
  - Eagle: hatched areas are filled outlines; a word drawn among net names is a net
    name even where it looks like a designator (`D4`); a value is never a net name; the
    word drawn beside a part's pin texts is its name whatever its form (`ATMEGA32U4`);
    gates with names of their own (`IC1PORTA`) belong to one part; signs set straight
    on a pin's tip are joined; colours converted by macOS printing are recognised.
  - Altium: parts a variant leaves out, drawn dimmed, are read; two power signs side by
    side stay apart; a thick line that ends on a pin is a wire, not a bus; `T2.1` is a
    name, not a unit.
  - EasyEDA: wires and bodies in colours of the designer's own are learned from what
    meets the pins; a line twice as thick is a bus; a port flag may sit on a pin's tip;
    the dark theme is recognised; where designators are drawn in turn with their parts,
    the order names the part, whichever way round the export draws them.
  - KiCad: a pin's name is written right before its number; a name under a bar is
    another net than the bare name, and is written as KiCad does (`~{RESET}`); the line
    through a fuse from tip to tip joins nothing; a name set on a hierarchical port with
    no wire between joins it.
  - All: a net name at the open end of a wire or ahead of it, and one at a sheet pin with
    no wire between, name the net; `+5` and `-12` name a supply; pages at any whole
    share of their true scale are recognised; two parts set lead to lead with no wire
    between stay two; a supply's name drawn twice (`GNDGND`) names two signs; pins drawn
    inside their part's box, each from its name to the edge, are that part's pins.
- Report a part or sign left out because no name was found for it (`unnamed_part`), with
  the pins of the nets it touches: such a net is nearly always wrong.
- Read crowded Eagle sheets faster: shapes are grouped, no-connect crosses matched and
  hatching found through indexes. The four slowest SparkFun sheets measured take 7 to 12
  times less processor time; ordinary designs take the same, EasyEDA ones about 4% more.

- Add a pure-NumPy vector-glyph rasterizer and contact-sheet batched `tesseract`
  OCR reader for outlined-font PDFs (both filled outlines and stroked vector text),
  with glyph-size-proportional kerning, single-glyph upright preservation, and
  original ink colour and drawing-order recovery (skipping generators that already
  have a native stroke-font decoder such as Eagle).
- Extend row numbering to BGA/alphanumeric progressions (`A1, A2, ..., An`) with
  relaxed uniform-pitch tolerance, and add standard JEDEC SOT-23 `[pins.roles]`
  mappings to `kicad`, `eagle`, `easyeda`, and `orcad` profiles (with
  `_apply_pin_roles` running after `_assign_values`).
- Add spatial reading fallback with tie-breaking when a PDF's drawing order is
  non-sequential, and broaden ground-symbol detection and inline ground naming for
  profiles whose power names use net-label colours.
- Widen scale-first grid pitch recovery (`0.15..2.5` with polyline wire endpoints)
  and add unsupervised colour-channel mapping for custom schematic themes.
- Allow diagonal/non-axis-aligned pins that attach to a symbol body at their inner
  end and protrude to a wire at their outer tip with no other symbol contacts at
  that tip (rejecting arrow legs and off-page chevrons).
- Fix the `roles.npz` and `designators.npz` training pipeline: include OrCAD (`f`)
  in `designators.npz`, trace and recover Eagle vector/filled texts in `bench/roles.py`,
  and preserve `field` (class 4) over `pin_number` (class 3) when a profile's field
  colours are a subset of its pin-number colours (Eagle). Shipped `.npz` files are
  unchanged.
- Support suffix-matched hierarchical sheet symbols (`.SchDoc`, `.esch`) with edge
  pin detection when a profile has no dedicated `sheet_pin` colour, assigning root
  and child paths only when sheet pins are present so pinless overview blocks keep
  flat `span_pages = true` scoping intact.
- Add an opt-in `--ocr` flag (and `ocr=True` in `pipeline.extract` / `pipeline.run`)
  backed by system `tesseract` via subprocess, with capped greyscale rendering for
  raster pages and contact-sheet OCR for outlined-font text.
- Add `schem2net bench --learned DIR`, diagnostic breakdowns (`bench/diagnose.py`),
  and domain-shift stress evaluation (`bench/stress.py`).
- Preserve pin names on numbered pins in the IR and emit KiCad `(pinfunction ...)`
  entries when exporting netlists.
- Drop zero-alpha PDF ink and objects completely outside active PDF clip paths, and
  flatten cubic Bézier curves adaptively by chord deviation instead of a fixed
  eight-segment split.
- Isolate stacked `_drawn_over` symbol copies by pin instance so shared `Pin.shape`
  IDs cannot short unconnected alternatives.
- Detect voltage conflicts in prefixed and suffixed supply rail names (such as
  `VCC_3V3` merged with `VCC_5V`), while ignoring multi-voltage transition names
  (such as `5V_TO_3V3`).
- Recognize stemless shrinking-bar ground signs whose widest bar was read as a pin
  and connect them only where a wire lands near that bar's midpoint.
- Detect diode and LED triangles whose base is drawn as two collinear half-segments
  meeting at its midpoint, reject rated and DNP-wrapped part values (`10uF/6.3V`,
  `10k/1%`, `NA(2.2uF)`) as global power names, and split repeated identical supply
  names (`GNDGND`, `VCCIO VCCIO`) in stroked vector text.
- Skip only pin-exclusive colours when locating inner pin ends, stop pin chains from
  crossing interior body shapes, distinguish compact connectors by extra attached
  contacts, drop floating switch-actuator stems, record `"row"` provenance on
  `_fill_row` overwrites, and add EasyEDA's missing red symbol/pin-number tones.
- Use explicit UTF-8 encoding for all text file reads and writes across `schem2net`.

- Handle empty wires, missing pin text fields, truncated net labels, and multi-unit
  component values in EasyEDA Std and Pro schematics, and look up role-numbered
  package mappings across all units of a multi-unit symbol.
- Validate nonempty pin numbers when loading IR files, and wrap `OSError` in
  `library.fingerprint()` as `library.InputError` consistently with `library.read()`.
- Index individual `.kicad_sym` and `.lbr` library files in `index-library`, handle
  unusual sub-symbol unit names and blank Eagle pads without failing, and report a
  missing library input path plainly.

- Validate `--page` before reading a PDF in `draw`, refuse failed or over-limit
  pages without overwriting existing SVG output, and keep library provenance and
  multi-unit component values in netlist IR output.

- Hide invisible PDF search-layer text and anchor rotated text (preserving
  fractional angles) correctly in `--no-pdf` HTML reports, and prevent a
  page-status crash if the desktop report view restarts.

- Look up Altium bookmark pins by reference prefix instead of scanning every
  component for each pin, retaining hyphenated references and pad names.

- Resolve equally strong generator colour matches in a stable order across Python
  processes, so an ambiguous PDF does not change profiles between runs.

- Report file access and write failures without tracebacks, naming the requested
  output rather than an internal temporary file.

- Keep connected pins without function names when importing KiCad netlists, so
  their saved JSON can be loaded again.

- Group KiCad netlist nodes by component while reading, avoiding a full scan of
  connected pins for every component on large boards.

- Remove editable KiCad project generation and its roundtrip command.

- Remove BOM and SPICE exports, revision comparison and MCP support.
  `export` now writes a KiCad netlist directly, without `--to`.

- Allocate repeated net-name suffixes without rescanning earlier suffixes, retaining
  the exact names and connections written to KiCad netlists.

- Add an optional desktop application, `schem2net-gui`, installed with the `gui` extra.

- Consolidate usage, architecture and development documentation while preserving
  frozen evaluation records and historical comparisons.
- Test the installed wheel in CI.
- Keep untracked files and local tool settings out of source distributions.
- Disable automatic package publication pending learned-asset clearance.

- Nearby component references stay with bodies whose device values had displaced them.
- Glyph matching reuses scaled queries and computes endpoint distances with a compiled kernel.
- Bus labels follow bus geometry independently of their printed label colour.
- KiCad's additional gray palette restores visible unpopulated parts. Capacitor plates
  touching a separate closed body remain body graphics.

- Weak glyph reads consider matching outlines with different curve decompositions.
- Numbered pins reserve their printed names from unnumbered neighbours. Independent
  bodies retain their references during overlaid-part recovery.
- Connector references can replace weak part values without shifting neighbouring
  reference assignments.
- Repeated net names can label short wires outside component and pin bounds.

- Complete stacks of related connector names recover the separate overlaid parts.
- Matching dashed body borders reunite connector sections under their external
  reference and restore their printed pin numbers.

- Separate bodies meeting through pin tips no longer borrow each other's reference.

- A pinless power port takes the name lying along its wire, not a nearer net label
  of the neighbouring pin's wire.
- The command line names the pad numbers it guessed, which exported netlists give as
  real pads.
- Low-confidence review entries link to the first located pin, even when earlier
  pins have no drawn position.
- An unnamed copy of a repeated sheet is named after the one child left over.
- An upright Eagle label hanging from its wire by the tops of its letters names that wire.
- A label names the wire laid along it, not a bus entry ending beside it.
- A label on the bus to a sheet pin names the group bus members the sheet receives.
- Slanted bus entries meeting at one point on a bus join the bus, not each other.

- Numbered pin fragments can follow an unbranched path to a wire and stay together
  through symbol splitting.
- A wire split at a plain crossing no longer shorts to the wire passing through it;
  T contacts, junction dots and shared endpoints keep their connections.
- Section borders containing independent parts are removed before symbol grouping,
  so their drawing order cannot pull nearby component marks into one large part.
- Conflicting voltage labels, including labels without power symbols, are reported
  with their net and affected pins; equivalent voltage spellings remain aliases.
- Library pin names stay names, and numbered or missing units no longer borrow an
  ambiguous pinout from another unit.
- PDF ingestion has its own page time budget, checks object counts before reading
  text, counts nested and discarded objects, and reports excessive form nesting.
- Clip-only PDF text is marked invisible, so it cannot become a schematic label;
  text modes that both paint and clip remain visible.
- Schematic wire-label placement uses spatial searches instead of all wire pairs.
- Benchmark issues follow the same pin-name and symmetric-end alignment as nets;
  historical confidence and review metrics need rescoring. Comparisons reject
  runs with different design sets.
- Benchmark comparisons also reject changed per-design truth totals, so a missing
  accuracy denominator cannot silently pass the regression gate.
- A file of more than 1,000 pages is refused, and a page past 1.5 million drawing
  objects or twenty minutes of reading is reported as failed; dense pages read faster.
- A profile with a section, key or colour role it does not know is an error.
- An Eagle part named by what it does, such as HDMI, keeps that name over its part
  number printed nearer, where the designator model finds the name likelier.
- EasyEDA net labels marked by a dot are paired with their dots as a whole, so rows of
  labels set close together no longer shift by one onto their neighbours' wires.
- A net label joins the power symbol or global label of its name on its page.
- In Eagle and EasyEDA, a ground's or flag's name printed over a wire passing beyond it
  names the sign instead of labelling that wire.
- Texts in a theme colour no profile knows are judged together, one kind of text to a
  colour, so a theme's net labels are no longer read in part as fields.
- OrCAD off-page connectors take the name drawn right after them, though it sits
  farther off than a name found by distance alone.
- KiCad hierarchical labels connect on their flag's centre line, which the text's box
  can miss by a fraction of a millimetre.
- A wire ending on KiCad's PWR_FLAG is no dangling wire.
- The benchmark forgives swapped ends of a resistor or capacitor whose neighbours are
  swapped too, as in a chain of them, as its rules say.

- Benchmark comparisons reject changed source-group membership rather than silently
  using the candidate's grouping; equivalent group renames remain comparable.

## 0.2.0

- Part libraries are read only from a folder given with `--library` or
  `SCHEM2NET_LIBRARY`; `index-library` writes to a folder named with `-o`.
- A run that finds no part exits with 3 and writes nothing; `--strict` does the
  same when a page cannot be read.
- A pin known only by a name drawn beside it, or by a transistor's role, is kept
  unnumbered with that name, so the KiCad netlist no longer gives it a pad such as G.
- Eagle buses are read, so wires ending on them are no longer reported dangling.
- Text turned upside down is read; dashed lines are never wires.
- Pin numbers are paired with pins as a whole, and rows filled from how they count.
- Eagle and EasyEDA parts drawn touching, such as a supply sign on a pin, are told
  apart by a learned model.
- A part drawn over itself with a name for each copy, as alternatives for one place,
  is read as one part per name.
- A list of sheets written after a net name without brackets is no part of the name.
- Test results in the README are on new splits that keep revisions of a board
  together, with 95% intervals.

## 0.1.0

First release. Reads KiCad, Altium, Eagle, EasyEDA and OrCAD Capture schematic
PDFs, including pages printed in black, into a netlist with a confidence for every
net and a list of things to check. Writes JSON, a KiCad netlist or project, a bill
of materials, SPICE, an HTML report, and serves a design over MCP. Results on six
benchmark corpora are in the README.
