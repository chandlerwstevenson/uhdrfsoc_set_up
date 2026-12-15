# The replay design: what changed from uhd-rfsoc's ZCU111 design

The replay design is uhd-rfsoc's own ZCU111 FPGA design with two changes:

- a memory that plays samples into the DAC in a loop was **added**;
- the 100G network block was **removed**.

Everything else is the original design. It is built by uhd-rfsoc's own flow
(`fpga/flow/build.tcl`) for the 1-channel template:
`zcu111_v49_1ch_qsfp_f2_fs4000`. Its converters run at 4000 MS/s and its
channel at 2000 MS/s, which the daemon can retune to 1000 or 500 MS/s.
[`build_replay.ps1`](build_replay.ps1) copies `build.tcl` and edits the copy,
so no upstream file is modified.

## Added: the replay memory

| What | Details | File |
|---|---|---|
| Replay block | 256 KiB of block RAM: 65,536 samples of 16-bit I and Q, 8 samples per 256-bit word. A reader loops 1 to 8192 words with no gaps, on the converter clock. | [`replay_src.v`](replay_src.v) |
| Its connection | The block drives the player's spare `s_axis_dma` input. The original design ties that input off (a constant called `dma_tvalid_zero`), and the replay design removes the tie-off. | [`bd_replay.tcl`](bd_replay.tcl) |
| Choosing the DAC's source | No new switch was added. The player already has one: bit 1 (`dac_src`) of its CTRL register at `0x8003_0004`. The original always leaves it at 1 (the player). Writing 0 selects the replay. | — |
| Control and status | An AXI GPIO, `replay_ctl`, at `0x8030_0000` | [`bd_replay.tcl`](bd_replay.tcl) |
| Sample memory | An AXI BRAM controller, `replay_mem`, at `0x8040_0000` | [`bd_replay.tcl`](bd_replay.tcl) |
| Bus | The processor's AXI interconnect (`axi_interconnect_pl`) gets two more ports, one for each of the above | [`bd_replay.tcl`](bd_replay.tcl) |

`bd_replay.tcl` works only on the 1-channel build. It refuses any other
channel count and any DAC beat other than 256 bits.

## Removed: the 100G block

- **What's gone:** the 100G Ethernet core (`cmac_100g`, AMD's CMAC
  UltraScale+) and its QSFP28 transceivers. The build therefore needs no
  CMAC licence.
- **What replaces it:** the wires that went to the core are closed inside the
  FPGA:
  - the core's user clock becomes its 100 MHz init clock (`pl_clk0`)
  - its reset is never asserted
  - its link status reads 0
  - transmit is looped back to receive through one register

  So the logic that builds and reads the 100G packets stays in the design,
  unchanged. File: [`gen_top_nocmac.tcl`](gen_top_nocmac.tcl), which
  replaces `build.tcl`'s `v49_gen_top`. `create_cmac_ip.tcl` is not run.
- **What you lose:** all 100G streaming. With this bitstream:
  - the QSFP28 port does nothing
  - the sensor `cmac_aligned` is always false
  - UHD can set the frequency, rate and gain, but can't stream samples in
    either direction

  Load the official bitstream for streaming.

## Unchanged

- **The rest of the FPGA:**
  - the RF data converter settings
  - the clocks, multi-tile sync and NCO tuning
  - the timekeeper
  - the receive path from the ADC (with no 100G link, its packets have nowhere to go)
  - every other register
- **The software:** the uhd-rfsoc daemon is the stock one. It loads this
  bitstream like any other, from the folder given with `--bitstream-dir`.

With `dac_src` = 1, which the daemon always sets, the DAC is fed exactly as in
the original design.

## Build differences (tools only)

These change how the bitstream is built, not what it does.

| | Original | Replay build |
|---|---|---|
| Vivado | 2024.1, for PYNQ 3.1 | 2026.2 |
| IP versions | `fpga/flow/versions.txt` | [`versions_2026.txt`](versions_2026.txt): the same versions as 2024.1 (RF data converter 2.6, Zynq processor 3.5) |
| RF data converter synthesis | default settings | no flattening, `RuntimeOptimized`. With the default settings, Vivado 2026.2 crashed twice (`nloptAssert`). The core only wraps the hard converter blocks, so nothing is lost. |
| Implementation strategy | Vivado's default | `Performance_ExtraTimingOpt` |
| Restarting a failed build | — | `-Resume` reruns only the synthesis runs that didn't finish |

The bitstream has the same file name as the official one, so keep it in a
folder of its own (`~/replay` on the board).

## Result

- **Timing:** met. Worst setup slack is +0.280 ns; worst hold slack is
  +0.012 ns.
- **Memory used:** block RAM 615.5 of 1080, UltraRAM 64 of 80.
- **Bitstream SHA-1:** `b5fa74ca56b8339fe290a68bbe31eeca3990b82a`
- **On the board (2026-12-14):**
  - the loop plays, the converter accepts the samples, and nothing underflows
  - `tone`, `play`, `stop` and rate changes work
  - the RF output has not been checked on an instrument yet

## Software that goes with it (no FPGA changes)

- [`replay.py`](replay.py) fills the memory and switches the DAC's source.
- [`make_ofdm.py`](make_ofdm.py) makes OFDM frames for it, and
  [`make_waves.py`](make_waves.py) makes pulses, chirps, two tones, AM and
  BPSK. [`tx_demos.sh`](tx_demos.sh) plays them all in turn.
- How a sample travels from the memory to the RF socket:
  [TX_PATH.md](TX_PATH.md).
