# How the transmit path works, and where it lives

Two things decide what comes out of an RF socket on the ZCU111:

- **The FPGA wiring** decides which converter (DAC) gets the samples.
- **The board service** (the uhd-rfsoc daemon) decides which converter it
  tunes to the frequency you asked for.

Both follow one rule: **channel c uses DAC tile c / 4, converter c % 4.** The
rule is written down twice, once in the FPGA design and once in the service,
and the two copies must agree. The replay build has one channel, channel 0,
so it always transmits on DAC228 converter 0, which comes out on the XM500
card's sockets J26 and J27.

Line numbers below are from today's code. If they drift, search for the
names in bold, which stay the same.

## The samples

```
replay.py  writes a waveform into the replay memory
   │
   ▼
replay memory, playing in a loop
   │                    joined to the player's spare input   bd_replay.tcl:37
   ▼
udp_player             replay.py switches its DAC source     replay.py:234
   │                   to the replay (stop switches back)    replay.py:247
   ▼
channel 0's DAC stream, wired to the converter               zcu111_uhd_v49_320m.tcl:1110
   │                   chosen by the channel rule            zcu111_uhd_v49_320m.tcl:540
   ▼
RF data converter, DAC228 converter 0 (input s00_axis)
   │
   ▼
XM500 sockets J26 / J27
```

## The frequency

```
replay.py --tx-mhz 915
   │  sends "set_tx_freq 0 915000000" to the service (TCP port 49710)
   ▼
protocol.py:150        the command table entry for set_tx_freq
   ▼
hw_backend.py:1582     set_tx_freq
   ▼
hw_backend.py:1514     _program_nco: writes the frequency to one DAC
   ▼
hw_backend.py:1354     _dac_block: which DAC, from tx_chans
   ▼
hw_backend.py:830      tx_chans, built by stream_slices (hw_backend.py:324)
   ▼
boards.py:119          dac_slice: the service's copy of the channel rule
```

The `0` in `set_tx_freq 0` is the channel number. replay.py always sends
channel 0 (replay.py:147).

## Which channel comes out where

The socket names are from AMD's ZCU111 user guide, UG1271, Appendix D
(Table D-1).

| Channel | DAC | XM500 socket | What is on the card |
|---|---|---|---|
| 0 | DAC228 converter 0 | J26 / J27 | a differential pair, no balun |
| 1 | DAC228 converter 1 | J20 / J21 | a differential pair, no balun |
| 2 | DAC228 converter 2 | J22 / J23 | a differential pair, no balun |
| 3 | DAC228 converter 3 | J24 / J25 | a differential pair, no balun |
| 4 | DAC229 converter 0 | J7 | one socket, 1–4 GHz balun |
| 5 | DAC229 converter 1 | J8 | one socket, 1–4 GHz balun |
| 6 | DAC229 converter 2 | J5 | one socket, 0–1 GHz balun |
| 7 | DAC229 converter 3 | J6 | one socket, 0–1 GHz balun |

In the FPGA design, DAC tile 0 is DAC228 and tile 1 is DAC229. The
converter's input is named `s<tile><converter>_axis`: channel 0 is
`s00_axis` and J5 would be `s12_axis`.

## Where each piece lives

| File | What it does | Change it to move the port? |
|---|---|---|
| [`fpga/.../zcu111_uhd_v49_320m.tcl`](../../fpga/boards/zcu111/block_designs/zcu111_uhd_v49_320m/zcu111_uhd_v49_320m.tcl#L540), line 540, **`v49_channel_slices`** | The FPGA's copy of the channel rule. Line 1110 uses it to wire channel 0's stream in a 1-channel build. Line 613 uses it to check the finished design. | Yes |
| [`fpga/.../zcu111_uhd_v49_122m88.tcl`](../../fpga/boards/zcu111/block_designs/zcu111_uhd_v49_122m88/zcu111_uhd_v49_122m88.tcl#L536), line 536, **`v49_channel_slices`** | The same rule for the other ZCU111 design, the one built for 122.88 MHz-based sample rates. The replay does not use it. | Only if you build that design |
| [`rfsoc/server/boards.py`](../../rfsoc/server/boards.py#L119), line 119, **`dac_slice`** | The service's copy of the rule: which DAC it tunes for each channel. The ZCU111 entry at line 176 could override it with `dac_blocks=`, but for every ZCU111 bitstream at once. | Yes |
| [`rfsoc/server/hw_backend.py`](../../rfsoc/server/hw_backend.py#L1514), line 1514, **`_program_nco`** | Writes the frequency to the DAC that `dac_slice` names. | No |
| [`zcu111/replay/bd_replay.tcl`](bd_replay.tcl#L37), line 37 | Joins the replay memory to the player's spare input, so the replay rides on channel 0's path. | No |
| [`zcu111/replay/replay.py`](replay.py#L234), lines 147, 234, 247 | Asks the service for the frequency on channel 0, then switches the player's source to the replay and back. | No |

## Moving the transmitter to another socket

1. **Change both copies of the rule the same way.** The FPGA copy says where
   the samples go and the service copy says which DAC gets tuned. If only the
   FPGA changes, the samples leave on the new socket while the old socket's
   DAC gets the frequency, and the new socket puts out an untuned signal.
2. **Keep the change to the replay build.** Both copies are shared by every
   ZCU111 bitstream, including the official ones on the board. Edited in
   place, they would move the port for all of them. The replay build would
   instead replace the FPGA rule inside its own build, and the service would
   read the map from the loaded bitstream instead of from `boards.py`.
3. **Rebuild the FPGA**, about 1.5 hours on the laptop
   (`build_replay.ps1`, see [README.md](README.md)).

The best target is **J5** (channel 6's converter, DAC229 converter 2). It is
one socket through the card's own 0–1 GHz balun, so a plain SMA cable goes
straight to the analyzer, with no external balun or terminator.

## Finding things yourself

In VS Code, press Ctrl+Shift+F and search for one of these names:

| Search for | Finds |
|---|---|
| `v49_channel_slices` | the FPGA rule and everything that uses it |
| `dac_slice` | the service's rule |
| `_program_nco` | where a frequency is written to a converter |
| `s_axis_dma` | where the replay joins the transmit path |
| `PLY_CTRL` | where replay.py switches the player's source |
