# Independent evaluation, 27 December 2026

The first and only reading of corpora M and N, read together, run as
[the protocol](evaluation-protocol.md) and [the freeze record](evaluation-freeze-mn.json) fix
it. Results are reported whatever they show. Nothing here redistributes a design of the
panel; designs are named by reference in `bench/corpus_m.toml` and `bench/corpus_n.toml`.

In short: the candidate read more pins right than the version of the last evaluation (83.4%
against 81.0%), but could not be shown to leave no more pins wrong without a warning (0.65%
against 0.58%). The protocol's first condition failed, so **no claim of better accuracy is
made over that version**.

## What was read

- Panel: 102 designs in 97 source groups: KiCad 35, EasyEDA 30, Altium 20, Eagle 17. No
  OrCAD design, so nothing is said of OrCAD.
- Its owners were set aside, by a hash of their names, before any design was read, from the
  searches registered in `bench/discovery_l.json` and `bench/discovery_n.json`. The other
  owners form corpus L, on which the reader was developed, and corpus O, of which only totals
  were read. They share where they were found, not owners.
- Five of the 107 designs built are copies of corpus L designs and were kept out before the
  reading.
- Candidate and runner: `cc06453`. Comparator: `793e628`, the candidate of the
  [evaluation of 25 December](independent-evaluation-2026-12-25.md). The November 5 extractor
  `5d2417c` was read beside them, described and not tested.
- Environment: two images built alike, Python 3.13.15, linux/amd64, no fonts, no network, 2
  designs at once, 2 CPUs, 8 GiB and 1800 s per design. The result holds for these images
  only.
- Drawing only, shipped models, no part library. Each extractor read each design once,
  between 12:30 and 12:36 UTC. No design and no page failed.
- Nine of the 102 PDFs are no schematics but board layouts and copper prints: eight of the 17
  Eagle files and one Altium file. They were named, by looking at the rendered pages, after
  the candidate was pushed and before any reading. They count in the primary result, as the
  protocol says, and hold 689 pins of which the candidate read none.

## Primary result

Strict scoring (every pin of the truth), 26,178 pins:

| | Comparator `793e628` | Candidate `cc06453` | Change, 95% interval |
|---|---|---|---|
| Pin accuracy | 0.8104 | 0.8344 | +0.0241 [+0.0143, +0.0356] |
| Silent error rate | 0.0058 | 0.0065 | +0.0007 [−0.0006, +0.0029] |
| Correct / missed / wrong / extra pins | 21,214 / 4,204 / 760 / 95 | 21,844 / 3,482 / 852 / 84 | |
| Silent wrong pins | 152 | 171 | |

Pin accuracy, candidate, with a group-bootstrap interval: 0.834 [0.780, 0.877].

The prespecified outcomes, tested in order (2,000 paired draws over source groups, seed 0,
95% percentile intervals):

1. Silent errors no worse (upper bound ≤ +0.001): **not shown** (upper bound +0.0029).
2. Pin accuracy no worse: **not tested**, since the first was not shown.
3. Pin accuracy higher: **not tested**.

The interval of the change in pin accuracy lies above zero. It is given as a description;
the protocol does not let it stand as a result.

One EasyEDA design, `2013-2015-honda-civic-automatic-climate`, went from 2 silent wrong pins
to 24, more than the whole rise of 19. Over the others, silent errors rose in nine designs
and fell in ten.

Without the nine that are no schematics (93 designs, 25,489 pins): pin accuracy 0.832 to
0.857 [+0.015, +0.037], silent error rate 0.0060 to 0.0067 [−0.0006, +0.0031].

## Beside other programs (descriptive)

Three open programs that turn schematic PDFs into netlists on the machine itself read the
same 102 PDFs once, with no network, one CPU, 2 GB and 180 s per design, and were scored by
the same scorer. Where their output was ambiguous it was read in their favour, as the freeze
record lists. schem2net's authors wrote the scorer and the adapters.

| Program | Pin accuracy | Nets exact | Mean net Jaccard | Connection precision | Connection recall | F1 | Parts found | Failed |
|---|---|---|---|---|---|---|---|---|
| schem2net `cc06453` | 0.834 | 0.717 | 0.542 | 0.979 | 0.894 | 0.934 | 0.911 | 0 |
| SchematicNetlist `1608393` | 0.450 | 0.221 | 0.123 | 0.706 | 0.192 | 0.302 | 0.778 | 6 |
| net-tracer `60aa9f8` | 0.133 | 0.025 | 0.014 | 0.409 | 0.033 | 0.061 | 0.803 | 0 |
| schematic-pdf-to-json `369ac27` | 0.005 | 0.000 | 0.000 | 0.481 | 0.000 | 0.001 | 0.102 | 2 |

Without the nine that are no schematics, pin accuracy is 0.857, 0.462, 0.136 and 0.005 in the
same order.

- SchematicNetlist ran into the 180 s limit on six designs, which hold 1,333 pins. On the
  other 87 schematics it read 0.487 of the pins right, the candidate 0.881.
- On the 13 Altium PDFs that carry their own netlist SchematicNetlist was ahead, 0.826 to
  0.805. It can read that netlist; the candidate was made to ignore it.
- Commercial and hosted tools were not measured.

## Secondary figures (descriptive)

Candidate (comparator):

- Exact nets 0.717 (0.671). Connections: precision 0.979 (0.981), recall 0.894 (0.830), F1
  0.934 (0.899).
- Net Jaccard, all nets together 0.614 (0.559), mean over designs 0.542 (0.486).
- Components: precision 0.991 (0.991), recall 0.911 (0.909).
- Flags: recall 0.638 (0.619), precision 0.885 (0.876). Review items per 100 pins 9.5 (10.4),
  of which 53% (53%) are right.
- Time: 106 s (152 s) for all 102 designs, the slowest 13 s (17 s). One run, so not a
  benchmark. Largest memory 395 MB (362 MB).
- The November 5 extractor: pin accuracy 0.694, silent error rate 0.0073. The candidate is
  14.1 points [+7.4, +21.6] higher in pin accuracy.

By generator. The intervals are wide and the generators are not ranked against each other.

| Generator | Designs | Groups | Pins | Pin accuracy | Comparator | Silent error rate | Comparator |
|---|---|---|---|---|---|---|---|
| Altium | 20 | 18 | 5,961 | 0.806 [0.754, 0.834] | 0.768 | 0.0070 | 0.0059 |
| Eagle | 17 | 17 | 1,417 | 0.355 [0.155, 0.554] | 0.312 | 0.0127 | 0.0134 |
| EasyEDA | 30 | 28 | 4,464 | 0.855 [0.784, 0.911] | 0.801 | 0.0141 | 0.0099 |
| KiCad | 35 | 34 | 14,336 | 0.887 [0.804, 0.943] | 0.880 | 0.0033 | 0.0038 |

The nine Eagle files that are schematics hold 743 pins, too few to judge: 0.677 (0.595).

By evidence:

| Evidence | Designs | Pins | Pin accuracy | Comparator |
|---|---|---|---|---|
| KiCad export | 21 | 8,394 | 0.934 [0.879, 0.965] | 0.924 |
| Carried netlist | 13 | 3,939 | 0.805 [0.725, 0.843] | 0.775 |
| Printed text | 50 | 11,735 | 0.870 [0.833, 0.902] | 0.839 |
| Revision only | 18 | 2,110 | 0.299 [0.093, 0.531] | 0.262 |

## Where the errors are

- Ten designs hold 47% of the 4,334 pins not read right. Of all those pins, 40% belong to
  parts not found, 15% to pins not found on a part that was, 12% to pins whose number was not
  read and 6% to pins given another pin's number.
- `isacard`, a KiCad sheet printed in black, was not read at all: 456 pins, 28% of what was
  lost on KiCad sheets.
- Two more schematics have fewer than 30% of their parts found: `grabert-hardware` and
  `hardware-addon-modules`.
- Five designs lost pins against the comparator: `us-based-odometry` 18, `mit-pico-grid` 6,
  and three others 1 or 2. Fifty gained, between 1 and 74.
- Of the 171 silent wrong pins, 31 are in `molunsmarthome-tuya`, 24 in
  `2013-2015-honda-civic-automatic-climate`, 21 in `mit-pico-grid` and 18 in `openht-hw`.

## After the reading

Added after the results were known. It changes no figure and no outcome above.

Following the silent errors of `2013-2015-honda-civic-automatic-climate` back to its sheet
showed that the sheet was read as printed and that its source had been edited since: it wires
other pins together. Every EasyEDA source of the panel was then laid over its PDF without the
extractor. In 27 of the 30, 99% or more of the source's wire ends are drawn on the PDF. In
three they are not: that design (86%), `stm32-charging-pile` (37%) and `molunsmarthome-tuya`
(24%). In the last two the parts' names stand in other places as well.

- These three hold 383 pins, 36 of the comparator's silent wrong pins and 55 of the
  candidate's. On the other 99 designs both left 116, a change in silent error rate of 0.0000
  [−0.0006, +0.0006], and pin accuracy went from 0.813 to 0.837 [+0.014, +0.036].
- This is no result. The look began at the design that hurt the candidate most, and only
  EasyEDA sources were checked; the other programs' may hold errors that count for or against
  either version.
- `verify-corpus` now keeps out an EasyEDA (Std) design with under 95% of its wire ends drawn,
  so that the next panel is checked before it is read. The shares above come from the first
  form of that check, since refined on development designs only.

## Limitations

- One panel of 102 public designs, mostly hobby and small-team boards. 21 of them are PDFs
  this project exported from KiCad sources itself, the kind it reads best.
- KiCad designs hold 55% of the pins, so the pooled figures lean on them. The mean over
  designs is lower: 0.757, or 0.831 without the nine that are no schematics.
- The panel is not that of 25 December, and its figures cannot be set beside those. Only the
  two versions read here can be compared.
- Truth comes from each source's own netlist or board, checked against the printed PDF; it
  can be wrong as a prediction can.
- The rule that keeps out a PDF without readable text signed by another program was added on
  the day of the reading, before it, after watched designs showed the gap. It kept no design
  of this panel out.
- Any change made because of this panel cannot claim an independent result on it.

## Reproducibility

`bench/results_mn.json` holds these figures and every design's counts. The readings, their
run manifests and a checksum list are kept locally (archive `11ae6134…`), with both images
(archives `2f3415ec…` and `ee0d8a92…`).
