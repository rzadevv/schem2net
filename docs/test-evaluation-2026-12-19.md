# Paired Test-Split Evaluation (`5d2417c` → `a521583`)

Date: 2026-12-19

Paired comparison of the frozen baseline extractor `5d2417c` against HEAD `a521583` on all 99 built `test`-split designs (25,651 pins) across corpora `a`–`f`. Both revisions were run from isolated `PYTHONPATH` snapshots with `--workers 2` and no part library (`--drawing-only` on corpus `b`).

> **Scope note:** This compares against the existing `test` splits declared in `bench/corpus_{a..f}.toml`. It is **not** a fresh independent panel like the [November 11 evaluation](independent-evaluation-2026-11-11.md). `SCHEM2NET_HOLDOUT` was not read.

## Pooled Totals (99 Designs, 25,651 Pins)

| Metric | `5d2417c` | `a521583` | Delta |
|---|---:|---:|---:|
| `pin_accuracy` | `0.9083` | `0.9108` | `+0.0025` (`+63` pins) |
| `signal_pin_accuracy` | `0.9045` | `0.9060` | `+0.0015` |
| `net_exact` | `0.7741` | `0.7765` | `+0.0024` (`+14` nets) |
| `silent_error_rate` | `0.0040` | `0.0038` | `-0.0002` (`-6` silent) |
| `perfect_designs` | `12` | `12` | `+0` |
| `designs_without_silent_errors` | `87` | `89` | `+2` |

## Per-Corpus Breakdown

| Corpus | Designs | Pins | `pin_accuracy` | `net_exact` | `connection_f1` | `silent_error_rate` | `review_precision` | `no_silent` |
|---|---:|---:|---|---|---|---|---|---|
| KiCad (`a`) | 6 | 1,154 | `0.9350 → 0.9402` (`+0.0052`) | `0.8481 → 0.8630` (`+0.0148`) | `0.9033 → 0.9116` (`+0.0083`) | `0.0000 → 0.0000` (`+0.0000`) | `0.6016 → 0.5840` (`-0.0176`) | `1.0000 → 1.0000` |
| Altium (`b`, `--drawing-only`) | 12 | 3,887 | `0.8595 → 0.8675` (`+0.0080`) | `0.6409 → 0.6477` (`+0.0068`) | `0.9065 → 0.9105` (`+0.0039`) | `0.0211 → 0.0198` (`-0.0013`) | `0.6913 → 0.6633` (`-0.0280`) | `0.7500 → 0.8333` |
| Eagle (`c`) | 39 | 2,824 | `0.8159 → 0.8201` (`+0.0042`) | `0.5475 → 0.5589` (`+0.0114`) | `0.7679 → 0.7755` (`+0.0077`) | `0.0014 → 0.0007` (`-0.0007`) | `0.3850 → 0.3980` (`+0.0130`) | `0.9487 → 0.9744` |
| KiCad / Olimex (`d`) | 20 | 6,057 | `0.9221 → 0.9231` (`+0.0010`) | `0.7941 → 0.7913` (`-0.0028`) | `0.9047 → 0.9084` (`+0.0036`) | `0.0002 → 0.0000` (`-0.0002`) | `0.4471 → 0.4655` (`+0.0183`) | `0.9500 → 1.0000` |
| EasyEDA (`e`) | 14 | 1,027 | `0.6524 → 0.6573` (`+0.0049`) | `0.5261 → 0.5341` (`+0.0080`) | `0.5106 → 0.5114` (`+0.0007`) | `0.0029 → 0.0029` (`+0.0000`) | `0.4865 → 0.5596` (`+0.0731`) | `0.8571 → 0.8571` |
| OrCAD (`f`) | 8 | 10,702 | `0.9643 → 0.9646` (`+0.0003`) | `0.9043 → 0.9034` (`-0.0009`) | `0.9781 → 0.9781` (`+0.0000`) | `0.0012 → 0.0014` (`+0.0002`) | `0.5164 → 0.5107` (`-0.0057`) | `0.5000 → 0.3750` |

## Per-Design Differences

| Design | `pins_correct` | `nets_exact` | `silent_wrong` |
|---|---|---|---|
| `a/demo-tinytapeout-demo` | `504 → 510` (`+6`) | `+4` | `+0` |
| `b/marsrover-jetson-agx-xavier-carrier-board` | `1629 → 1629` (`+0`) | `+0` | `-2` |
| `b/uwarg-rpi-interface-rev-b` | `239 → 270` (`+31`) | `+5` | `-3` |
| `c/sparkfun-ftdi_basic_breakout-5v` | `31 → 35` (`+4`) | `+4` | `+0` |
| `c/sparkfun-rs-485_breakout` | `35 → 37` (`+2`) | `+2` | `+0` |
| `c/sparkfun-vernier_interface_shield` | `124 → 126` (`+2`) | `+2` | `+0` |
| `c/sparkfun-wireless_motor_driver_shield` | `188 → 192` (`+4`) | `+1` | `-2` |
| `d/olimex-esp32-p4-devkit-hardware_esp32_p4_devkit_rev_d1_esp32_p4_devkit_rev_d1` | `532 → 531` (`-1`) | `-1` | `+0` |
| `d/olimex-gatematea1-evb-hardware_gatematea1_evb_rev_c_gatematea1_evb_rev_c` | `1079 → 1089` (`+10`) | `+5` | `+0` |
| `d/olimex-neo6502kbd-hardware_neo6502kbd_rev_a_neo6502kbd_rev_a` | `424 → 418` (`-6`) | `-2` | `+0` |
| `d/olimex-neo6502pc-hardware_neo6502pc_cpu_rev_b_neo6502pc_cpu_rev_b` | `467 → 466` (`-1`) | `-3` | `+0` |
| `d/olimex-neo6502pc-hardware_neo6502pc_pwr_rev_b_neo6502pc_pwr_rev_b` | `177 → 182` (`+5`) | `+1` | `-1` |
| `d/olimex-olimexino-85-hardware_fosdem_85_fosdem_85_rev_a` | `29 → 33` (`+4`) | `+2` | `+0` |
| `d/olimex-olimexino-85-hardware_olimexino_85bc_olimexino_85bc_rev_a` | `56 → 60` (`+4`) | `+2` | `+0` |
| `d/olimex-pico-evb-hardware_pico_evb_rev_a_pico_evb_rev_a` | `265 → 261` (`-4`) | `-4` | `+0` |
| `d/olimex-rp2350-pico2-xxl-hardware_rp2350_pico2_xxl_rev_c_rp2350_pico2_xxl_rev_c` | `328 → 323` (`-5`) | `-4` | `+0` |
| `e/easy-sdr-schematic-lna-bias-tee-powered-smd-enclosure-2020-09-29-10-55` | `4 → 5` (`+1`) | `+0` | `+0` |
| `e/pcb-design-easyeda-schematic-circular-led-2022-01-28` | `66 → 68` (`+2`) | `+2` | `+0` |
| `e/pcb-design-easyeda-schematic-flip-flop-smdtest-2022-01-28` | `37 → 39` (`+2`) | `+0` | `+0` |
| `f/beaglebone-ai` | `2724 → 2725` (`+1`) | `-1` | `+1` |
| `f/beaglebone-ai-64` | `3934 → 3935` (`+1`) | `+0` | `+0` |
| `f/beaglebone-ai-reva2` | `2809 → 2810` (`+1`) | `-1` | `+1` |
