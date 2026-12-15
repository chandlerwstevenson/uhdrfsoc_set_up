# Replay: transmit through uhd-rfsoc without a 100G link

In the normal uhd-rfsoc design, the DAC only gets samples from 100G packets
sent by a host. A laptop cannot send those. This folder builds a variant
bitstream that adds a 256 KiB on-chip memory. The board's processor fills the
memory, and the FPGA plays it in a loop into the DAC. The uhd-rfsoc daemon
still sets the frequency, gain and rate, so UHD (or `replay.py`) controls the
radio as usual.

The variant leaves out the 100G block, so it builds without the CMAC licence.
Everything else in the design is unchanged. Every change from the original
design is listed in [DESIGN_CHANGES.md](DESIGN_CHANGES.md).

To show it working, follow [../TRANSMIT_DEMO.md](../TRANSMIT_DEMO.md): a
step-by-step transmit demo with the cabling and every command. How a sample
gets from the memory to the RF socket is in [TX_PATH.md](TX_PATH.md).

## Files

| File | What it is |
|---|---|
| `DESIGN_CHANGES.md` | What the replay design changes from uhd-rfsoc's ZCU111 design |
| `replay_src.v` | The replay block: the memory, the loop reader, and its control and status |
| `bd_replay.tcl` | Adds the replay block to the block design and wires it to the player's spare `s_axis_dma` input |
| `gen_top_nocmac.tcl` | Builds the RTL top without the 100G block |
| `versions_2026.txt` | IP versions for Vivado 2026.2 |
| `build_replay.ps1` | Builds the bitstream on Windows |
| `replay.py` | Board script: loads a waveform and starts or stops the replay |
| `make_ofdm.py` | Makes an OFDM frame (`.npy` plus a `.json` with its settings and bits) for `replay.py play` |
| `make_waves.py` | Makes test waveforms for `replay.py play`: pulses, a chirp, two tones, AM, BPSK |
| `tx_demos.sh` | Board script: plays every transmit demo in turn and checks each one ([TRANSMIT_DEMO.md](../TRANSMIT_DEMO.md) section 7) |
| `tb/` | Simulation of `replay_src.v` (`run_sim.cmd`), and tests of `replay.py` and `make_waves.py` |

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

To send OFDM, make a frame and play it at the same rate. On the board:

```sh
cd ~/replay
/usr/local/share/pynq-venv/bin/python make_ofdm.py --bw 20 --subcarriers 64 --mod qpsk --message "hello"
sudo /usr/local/share/pynq-venv/bin/python replay.py play ofdm.npy --rate 500 --tx-mhz 915
```

`--bw` and `--subcarriers` set the bandwidth and the number of subcarriers.
`python make_ofdm.py --help` lists the other settings.

`make_waves.py` makes the other test signals the same way (`pulse`, `chirp`,
`twotone`, `am`, `bpsk`), and `tx_demos.sh` plays them all in turn.
[TRANSMIT_DEMO.md](../TRANSMIT_DEMO.md) section 7 has every command and what
a scope or analyzer shows for each.

Four rules matter:

- **Rate first.** Set the rate before `tone` or `play` loads the memory;
  their `--rate` does. On this build a rate change is a run-time retune of
  the converters (about 1 s), not an FPGA reload. A daemon restart does
  reload the FPGA, which clears the memory: run `tone` or `play` again after
  one.
- **Releasing the daemon stops the replay.** Whenever a claim on the daemon
  is released, the daemon switches the DAC back to the player and the
  transmission stops. That happens when a UHD program or `uhd_usrp_probe`
  exits, and inside `tone` and `play` themselves, which then switch the DAC
  back to the replay. So a `tone` that is refused after it has asked the
  daemon (an offset beyond the current rate) leaves the transmitter
  stopped. `play` checks its file first, so a bad file changes nothing.
  `status` shows it: `playing=True` with `DAC source: udp_player` means the
  loop runs but nothing is sent.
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
