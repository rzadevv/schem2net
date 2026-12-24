# Independent evaluation, 24 December 2026

The first and only reading of corpus I, run as [the protocol](evaluation-protocol.md) and
[the freeze record](evaluation-freeze-i.json) fix it. Results are reported whatever they
show. Nothing here redistributes a design of the panel; designs are named by reference in
`bench/corpus_i.toml`.

In short: the drawing-habit rules halved the silent errors but **were not shown to raise
pin accuracy**. The gain is 0.7 points here, against 6.3 points on corpus W, the designs
the rules were written on. Most of that larger gain does not carry over to new schematics.

## What was read

- Panel: 63 designs in 61 source groups: KiCad 22, EasyEDA 15, Eagle 14, Altium 12. No
  OrCAD design, so nothing is said of OrCAD.
- Its owners were set aside, by a hash of their names, when corpus W was drawn up from the
  same candidates: repositories that corpus H's registered searches returned and no corpus
  had used. The two sets share where they were found, not owners or designs. No separate
  search was registered, which makes this panel less strictly independent than corpus H.
- Candidate: `053b2b3`. Comparator: `325eda3`, the main branch before this work. The
  November 5 extractor `5d2417c` was read beside them, described and not tested. All were
  read and scored by the runner at `17f192b`.
- Environment: two images built alike, Python 3.13.15, linux/amd64, no fonts, no network, 2
  designs at once, 4 GiB and 1800 s per design. The result holds for these images only.
- Drawing only, shipped models, no part library. Each extractor read each design once,
  between 12:29 and 12:47 UTC. No design and no page failed.
- Four of the 63 PDFs are no schematics: a hand-drawn sketch, two copper prints and board
  artwork. They were named, by looking at the rendered pages, after the candidate was
  pushed and before any reading. They count in the primary result, as the protocol says,
  and hold 509 pins that no reading can get right.

## Primary result

Strict scoring (every pin of the truth), 16,348 pins:

| | Comparator `325eda3` | Candidate `053b2b3` | Change, 95% interval |
|---|---|---|---|
| Pin accuracy | 0.7441 | 0.7515 | +0.0073 [−0.0014, +0.0174] |
| Silent error rate | 0.0110 | 0.0056 | −0.0054 [−0.0145, −0.0003] |
| Correct / missed / wrong / extra pins | 12,165 / 3,465 / 718 / 73 | 12,285 / 3,342 / 721 / 73 | |
| Silent wrong pins | 180 | 91 | |

Pin accuracy, candidate, with a group-bootstrap interval: 0.751 [0.643, 0.846].

The prespecified outcomes, tested in order (2,000 paired draws over source groups, seed 0,
95% percentile intervals):

1. Silent errors no worse (upper bound ≤ +0.001): **shown** (upper bound −0.0003).
2. Pin accuracy no worse (lower bound > −0.002): **shown** (lower bound −0.0014).
3. Pin accuracy higher (lower bound > 0): **not shown** (lower bound −0.0014).

"Not shown" is inconclusive, not evidence that the two are alike. Of the 89 silent wrong
pins fewer, 76 are in one Altium design, `roro`.

Without the four that are no schematics (59 designs, 15,839 pins): pin accuracy 0.768 to
0.776, silent error rate 0.0114 to 0.0057.

## Beside other programs (descriptive)

Three open programs that turn schematic PDFs into netlists on the machine itself read the
same 63 PDFs once, with no network, one CPU, 2 GB and 180 s per design, and were scored
by the same scorer. Where their output was ambiguous it was read in their favour, as the
freeze record lists. schem2net's authors wrote the scorer and the adapters.

| Program | Pin accuracy | Nets exact | Connection precision | Connection recall | F1 | Parts found | Failed |
|---|---|---|---|---|---|---|---|
| schem2net `053b2b3` | 0.751 | 0.635 | 0.990 | 0.847 | 0.913 | 0.852 | 0 |
| SchematicNetlist `1608393` | 0.447 | 0.188 | 0.328 | 0.177 | 0.230 | 0.718 | 1 |
| net-tracer `60aa9f8` | 0.112 | 0.010 | 0.649 | 0.020 | 0.040 | 0.797 | 0 |
| schematic-pdf-to-json `369ac27` | 0.013 | 0.002 | 0.835 | 0.003 | 0.006 | 0.094 | 3 |

Commercial and hosted tools were not measured.

## Secondary figures (descriptive)

Candidate (comparator):

- Exact nets 0.635 (0.626). Connections: precision 0.990 (0.993), recall 0.847 (0.842), F1
  0.913 (0.911).
- Components: precision 0.986 (0.987), recall 0.852 (0.851).
- Flags: recall 0.761 (0.750), precision 0.938 (0.937). Review items per 100 pins 16.5
  (14.8), of which 54% (52%) are right: there is more to review.
- Time: 315 s (463 s) for all 63 designs, the slowest 248 s (393 s). Largest memory 241 MB.
- The November 5 extractor: pin accuracy 0.737, silent error rate 0.0106. The candidate is
  1.4 points [+0.3, +2.9] higher.

By generator. The intervals are wide and the generators are not ranked against each other.

| Generator | Designs | Groups | Pins | Pin accuracy | Comparator | Silent error rate |
|---|---|---|---|---|---|---|
| Altium | 12 | 12 | 4,092 | 0.561 [0.422, 0.676] | 0.554 | 0.015 |
| Eagle | 14 | 13 | 1,018 | 0.345 [0.143, 0.652] | 0.351 | 0.008 |
| EasyEDA | 15 | 14 | 2,291 | 0.775 [0.666, 0.837] | 0.751 | 0.008 |
| KiCad | 22 | 22 | 8,947 | 0.879 [0.744, 0.963] | 0.874 | 0.001 |

By evidence:

| Evidence | Designs | Pins | Pin accuracy | Comparator |
|---|---|---|---|---|
| KiCad export | 19 | 8,418 | 0.918 [0.809, 0.978] | 0.915 |
| Carried netlist | 9 | 2,392 | 0.594 [0.375, 0.731] | 0.582 |
| Printed text | 21 | 4,259 | 0.693 [0.597, 0.831] | 0.677 |
| Revision only | 14 | 1,279 | 0.142 [0.044, 0.365] | 0.147 |

## Where the errors are

- Ten designs hold 70% of the 4,063 pins not read right. Of all those pins, 44% belong to
  parts not found and 21% to pins whose number was not read.
- Eight designs have fewer than 30% of their parts found: the four that are no schematics,
  and `a0`, `yr-pcb-v0-4`, `simple-add-ons-sao` and `tp3`.
- Four designs lost pins to the new rules: `zhangmeng5337-hardware` 35, `a600kb` 20,
  `rj45-led-breakout` 7 and `20m-ssb-trx-prototype-oe3sde` 1. Sixteen gained, between 1 and 38.
- Eagle got slightly worse (0.351 to 0.345), though many of the new rules are for Eagle.

## Limitations

- One panel of 63 public designs, mostly hobby and small-team boards. 19 of them are PDFs
  this project exported from KiCad sources itself, the kind it reads best.
- Truth comes from each source's own netlist or board, checked against the printed PDF; it
  can be wrong as a prediction can.
- Any change made because of this panel cannot claim an independent result on it.

## Reproducibility

`bench/results_i.json` holds these figures and every design's counts. The readings, their
run manifests and a checksum list are kept locally (archive `166b4d73…`), with both images
(archives `8bfc5844…` and `80b20991…`).
