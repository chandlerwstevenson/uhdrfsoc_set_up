# Replay: transmit through uhd-rfsoc without a 100G link

In the normal uhd-rfsoc design, the DAC only gets samples from 100G packets
sent by a host. A laptop cannot send those. This folder builds a variant
bitstream that adds a 256 KiB on-chip memory. The board's processor fills the
memory, and the FPGA plays it in a loop into the DAC. The uhd-rfsoc daemon
still sets the frequency, gain and rate, so UHD (or `replay.py`) controls the
radio as usual.

The variant leaves out the 100G block, so it builds without the CMAC licence.
Everything else in the design is unchanged.

To show it working, follow [../TRANSMIT_DEMO.md](../TRANSMIT_DEMO.md): a
step-by-step transmit demo with the cabling and every command. How a sample
gets from the memory to the RF socket is in [TX_PATH.md](TX_PATH.md).

## Files

| File | What it is |
|---|---|
| `replay_src.v` | The replay block: the memory, the loop reader, and its control and status |
| `bd_replay.tcl` | Adds the replay block to the block design and wires it to the player's spare `s_axis_dma` input |
| `gen_top_nocmac.tcl` | Builds the RTL top without the 100G block |
| `versions_2026.txt` | IP versions for Vivado 2026.2 |
| `build_replay.ps1` | Builds the bitstream on Windows |
| `replay.py` | Board script: loads a waveform and starts or stops the replay |
| `tb/` | Simulation of `replay_src.v` (`run_sim.cmd`) and a test of `replay.py` |

## Build (Windows, Vivado 2026.2)

```powershell
powershell -ExecutionPolicy Bypass -File .\build_replay.ps1 -Out C:\uhb_replay
```

The build takes about 1 h 45 min and needs up to about 14 GB of memory. The
output is `C:\uhb_replay\bitstreams\zcu111_v49_1ch_qsfp_f2_fs4000.bit` and its
`.hwh`. The file name matches the official build, so keep it in its own
folder. If a build stops or crashes, add `-Resume`. The build then continues
in the same project and reruns only the parts that did not finish.

It builds the 1-channel template at 2000 MS/s. The daemon can retune it to
1000 or 500 MS/s.

## Use on the board

1. Copy the `.bit`, the `.hwh` and `replay.py` into a folder of their own on
   the board, such as `~/replay`.
2. In the uhd-rfsoc checkout, restart the daemon with that folder:
   `./run_daemon.sh restart --clock-source internal --bitstream-dir ~/replay`.
3. Set the rate, frequency and gain. Then load a waveform:
   `sudo /usr/local/share/pynq-venv/bin/python ~/replay/replay.py tone 2 --tx-mhz 915`.
   This plays a tone 2 MHz above 915 MHz on channel 0 (DAC tile 228,
   channel 0).
4. To stop, run `replay.py stop`. To go back to the normal design, restart
   the daemon without `--bitstream-dir`.

The commands that load waveforms are `tone <offset MHz>` and `play <file>`.
`play` takes a `.iq` file (int16 I, Q interleaved) or a `.npy` file
(complex). `status` reports the replay and the DAC source.

Three rules matter:

- **Rate first.** A rate change makes the daemon reload the FPGA. The reload
  clears the memory and switches the DAC back to the player. Run `tone` or
  `play` again after any rate change or daemon restart.
- **With UHD, don't create a TX streamer.** Set the rate, frequency and gain
  on channel 0 only. A TX streamer switches the DAC back to the player, which
  then waits for 100G packets. While UHD holds the daemon, `replay.py`
  cannot set anything itself, so pass it `--rate <MS/s>`.
- **The loop length matters.** The memory holds up to 65,536 samples (32.8 µs
  at 2000 MS/s), played without gaps. A waveform that is not periodic over
  its length jumps at the wrap. `tone` always uses whole cycles.

`replay.py` touches the replay addresses only after it confirms that the
loaded bitstream is a replay build. It reads PYNQ's record of the loaded
file, checks that file's `.hwh` for the replay, and checks its SHA-1. An
access to an address the loaded design does not have can hang the board.

## Registers

| Address | Register |
|---|---|
| `0x8030_0000` | Control: bit 0 enable (a rise restarts at word 0); bits 31:16 loop length in words of 8 samples (1 to 8192) |
| `0x8030_0008` | Status: bit 0 playing, bit 1 DAC ready, bit 2 underflow, bits 15:8 `0x52`, bits 31:16 loops completed |
| `0x8040_0000` | Memory, 256 KiB: sample *n* is at byte 4*n* as int16 I, then Q |
| `0x8003_0004` | Player CTRL: the daemon writes `0x3` (DAC from the player); `replay.py` writes `0x1` (DAC from the replay) |
