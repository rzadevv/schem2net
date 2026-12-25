# Independent evaluation, 25 December 2026

The first and only reading of corpus J, run as [the protocol](evaluation-protocol.md) and
[the freeze record](evaluation-freeze-j.json) fix it. Results are reported whatever they
show. Nothing here redistributes a design of the panel; designs are named by reference in
`bench/corpus_j.toml`.

In short: the candidate read more pins right than the main branch before it (68.5% against
65.7%), but left more pins wrong without a warning (0.97% against 0.79%). The protocol's
first condition failed, so **no claim of better accuracy is made over that version**. Most
of the gain is on KiCad sheets.

## What was read

- Panel: 54 designs in 52 source groups: Eagle 19, KiCad 16, Altium 15, EasyEDA 4. No
  OrCAD design, so nothing is said of OrCAD.
- Its owners were set aside, by a hash of their names, before any design was read, from the
  searches registered in `bench/discovery_j.json`. The other owners form corpus K, on which
  the reader was developed. The two share where they were found, not owners or designs.
- Three of the 57 designs built are copies of corpus K designs and were kept out before the
  reading.
- Candidate and runner: `793e628`. Comparator: `f70be25`, the main branch before this work.
  The November 5 extractor `5d2417c` was read beside them, described and not tested.
- Environment: two images built alike, Python 3.13.15, linux/amd64, no fonts, no network, 2
  designs at once, 2 CPUs, 8 GiB and 1800 s per design. The result holds for these images
  only.
- Drawing only, shipped models, no part library. Each extractor read each design once,
  between 14:58 and 15:03 UTC. No design and no page failed.
- Seven of the 54 PDFs are no schematics: board layouts, copper prints and a front panel
  drawing. They were named, by looking at the rendered pages, after the candidate was pushed
  and before any reading. They count in the primary result, as the protocol says, and hold
  1,016 pins of which the candidate read 2.

## Primary result

Strict scoring (every pin of the truth), 8,909 pins:

| | Comparator `f70be25` | Candidate `793e628` | Change, 95% interval |
|---|---|---|---|
| Pin accuracy | 0.6573 | 0.6854 | +0.0281 [+0.0106, +0.0561] |
| Silent error rate | 0.0079 | 0.0097 | +0.0018 [+0.0003, +0.0046] |
| Correct / missed / wrong / extra pins | 5,856 / 2,668 / 385 / 124 | 6,106 / 2,396 / 407 / 124 | |
| Silent wrong pins | 70 | 86 | |

Pin accuracy, candidate, with a group-bootstrap interval: 0.685 [0.552, 0.793].

The prespecified outcomes, tested in order (2,000 paired draws over source groups, seed 0,
95% percentile intervals):

1. Silent errors no worse (upper bound ≤ +0.001): **not shown** (upper bound +0.0046). The
   whole interval lies above zero: silent errors rose.
2. Pin accuracy no worse: **not tested**, since the first failed.
3. Pin accuracy higher: **not tested**.

The interval of the change in pin accuracy lies above zero. It is given as a description;
the protocol does not let it stand as a result.

Of the 16 more silent wrong pins, 10 are in one Eagle design, `drtrigon-eagle`, where two
nets with different names were read as one and nothing flagged it.

Without the seven that are no schematics (47 designs, 7,893 pins): pin accuracy 0.742 to
0.773 [+0.012, +0.067], silent error rate 0.0089 to 0.0109 [+0.0003, +0.0049].

## Beside other programs (descriptive)

Three open programs that turn schematic PDFs into netlists on the machine itself read the
same 54 PDFs once, with no network, one CPU, 2 GB and 180 s per design, and were scored by
the same scorer. Where their output was ambiguous it was read in their favour, as the freeze
record lists. schem2net's authors wrote the scorer and the adapters.

| Program | Pin accuracy | Nets exact | Connection precision | Connection recall | F1 | Parts found | Failed |
|---|---|---|---|---|---|---|---|
| schem2net `793e628` | 0.685 | 0.535 | 0.837 | 0.545 | 0.660 | 0.788 | 0 |
| SchematicNetlist `1608393` | 0.422 | 0.231 | 0.650 | 0.278 | 0.390 | 0.574 | 1 |
| net-tracer `60aa9f8` | 0.055 | 0.009 | 0.162 | 0.006 | 0.012 | 0.576 | 0 |
| schematic-pdf-to-json `369ac27` | 0.036 | 0.006 | 0.945 | 0.012 | 0.023 | 0.272 | 1 |

Without the seven that are no schematics, pin accuracy is 0.773, 0.475, 0.062 and 0.040 in
the same order. Commercial and hosted tools were not measured.

## Secondary figures (descriptive)

Candidate (comparator):

- Exact nets 0.535 (0.510). Connections: precision 0.837 (0.861), recall 0.545 (0.505), F1
  0.660 (0.637).
- Components: precision 0.982 (0.979), recall 0.788 (0.766).
- Flags: recall 0.604 (0.630), precision 0.894 (0.899). Review items per 100 pins 13.6
  (13.5), of which 51% (52%) are right.
- Time: 88 s (115 s) for all 54 designs, the slowest 12 s (16 s). Largest memory 141 MB.
- The November 5 extractor: pin accuracy 0.616, silent error rate 0.0122. The candidate is
  7.0 points [+3.1, +12.3] higher in pin accuracy.

By generator. The intervals are wide and the generators are not ranked against each other.

| Generator | Designs | Groups | Pins | Pin accuracy | Comparator | Silent error rate | Comparator |
|---|---|---|---|---|---|---|---|
| Altium | 15 | 14 | 3,773 | 0.736 [0.497, 0.851] | 0.731 | 0.0106 | 0.0095 |
| Eagle | 19 | 18 | 2,549 | 0.489 [0.268, 0.689] | 0.452 | 0.0110 | 0.0063 |
| EasyEDA | 4 | 4 | 492 | 0.276 [0.098, 0.498] | 0.276 | 0.0203 | 0.0203 |
| KiCad | 16 | 16 | 2,095 | 0.928 [0.862, 0.968] | 0.864 | 0.0038 | 0.0038 |

By evidence:

| Evidence | Designs | Pins | Pin accuracy | Comparator |
|---|---|---|---|---|
| KiCad export | 11 | 1,601 | 0.971 [0.936, 0.991] | 0.971 |
| Carried netlist | 11 | 3,332 | 0.821 [0.646, 0.905] | 0.815 |
| Printed text | 11 | 1,148 | 0.524 [0.306, 0.730] | 0.517 |
| Revision only | 21 | 2,828 | 0.429 [0.212, 0.613] | 0.350 |

## Where the errors are

- Ten designs hold 61% of the 2,803 pins not read right. Of all those pins, 58% belong to
  parts not found, 15% to pins whose number was not read and 7% to pins given another pin's
  number.
- Eight designs have fewer than 30% of their parts found: the seven that are no schematics,
  and `triple-bypass-kicad`.
- One design lost pins against the comparator, `esphome-powmr-hybrid-inverter`, 2 pins.
  Nineteen gained, between 1 and 88.
- Of the 86 silent wrong pins, 24 are in `hc32f448-dataterminal`, 13 in `drtrigon-eagle`,
  10 in `liam-esp` and 9 in `note-hardware`.

## Limitations

- One panel of 54 public designs, mostly hobby and small-team boards. 11 of them are PDFs
  this project exported from KiCad sources itself, the kind it reads best.
- Silent wrong pins are few, 70 against 86, and one design holds most of the difference.
- Truth comes from each source's own netlist or board, checked against the printed PDF; it
  can be wrong as a prediction can.
- Any change made because of this panel cannot claim an independent result on it. One has
  been made: after the reading, `drtrigon-eagle` led to flagging an Eagle net that carries
  two names. Corpus J cannot test it.

## Reproducibility

`bench/results_j.json` holds these figures and every design's counts. The readings, their
run manifests and a checksum list are kept locally (archive `f071ec1e…`), with both images
(archives `50fdd56f…` and `3abb2b2a…`).
