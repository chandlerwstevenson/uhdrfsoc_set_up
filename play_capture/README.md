# ZCU111 play-and-capture from a laptop

This folder lets an ordinary laptop, with a normal 1 Gb/s Ethernet port,
send a waveform out of the ZCU111's RF transmitters and get back what its
receiver picked up. No 100 Gb/s network card is needed.

It works in short bursts, not as a continuous stream. The FPGA plays the
waveform from its on-chip memory and, at the same instant, records the
receiver into a second on-chip memory. The board's processor then sends
the recording to the laptop over SSH. One burst lasts up to 512 µs:
262,144 samples at 512 million samples per second. The laptop has it
about a second later.

[HOW_IT_WAS_BUILT.md](HOW_IT_WAS_BUILT.md) tells how it was designed,
built and tested.

```
 laptop                          ZCU111
 pc_client.py ──SSH tunnel──►  pc_server.py (board processor)
                                  ├─► transmit memory ─► DAC229 channels 0–3
                                  └─◄ receive memory  ◄─ ADC224 channel 0
```

The transmitters and the receiver are tuned to 1000 MHz to start with. The
laptop can retune them anywhere up to 2048 MHz. Because playing and
recording start on the same clock tick, the delay from transmitter to
receiver is the same on every run.

What is in the folder:

- `fpga/`: the FPGA design (`pc_core.v`), the script that builds it
  (`build.tcl`), and its simulation test (`tb/`)
- `board/`: the program that runs on the board (`pc_server.py`), the
  script that starts it (`start.sh`), and a simulated board for testing
  without hardware (`mock_board.py`)
- `laptop/`: the laptop client (`pc_client.py`), which needs only Python 3
  and `ssh`, with no extra packages
- `notebooks/`: a Jupyter notebook for transmitting through antennas,
  with checks that keep the signal inside an allowed band (step 5)

## 1. Build the bitstream

The bitstream is the FPGA's configuration file. Build it once, on a PC
with AMD Vivado (version 2026.2 was used). Keep the project folder name
short, because Vivado on Windows fails on long paths:

```powershell
vivado -mode batch -source play_capture/fpga/build.tcl -tclargs C:/pcb bd
vivado -mode batch -source play_capture/fpga/build.tcl -tclargs C:/pcb bit
```

The first command takes a few minutes and the second about an hour. Together
they write `pc.bit` and `pc.hwh` into `fpga/out/`; these are not kept in git.

## 2. Copy the files to the board

The board needs four files in one folder: `pc.bit`, `pc.hwh`,
`pc_server.py` and `start.sh`. Below, `<board>` is the board's address. If
it is an IPv6 link-local address, `scp` needs it in brackets:
`xilinx@[fe80::…%N]:`.

```bash
ssh xilinx@<board> 'mkdir -p ~/play_capture'
scp play_capture/fpga/out/pc.bit play_capture/fpga/out/pc.hwh \
    play_capture/board/pc_server.py play_capture/board/start.sh xilinx@<board>:play_capture/
ssh xilinx@<board> 'chmod +x ~/play_capture/start.sh'
```

## 3. Start the board program

This one command logs in to the board, opens the SSH tunnel the laptop
client uses, and starts the program. `sudo` asks for the board's password.
Leave this terminal open: it shows the program's log, and Ctrl-C stops it.

```bash
ssh -t -L 127.0.0.1:49800:127.0.0.1:49800 xilinx@<board> 'cd ~/play_capture && sudo ./start.sh'
```

Loading the design replaces uhd-rfsoc's, so the script stops uhd-rfsoc's
background service first. When the board is ready it prints a line
starting `ready:`, then `listening on 127.0.0.1:49800`. The program only
accepts connections from inside the board, which the tunnel provides.

## 4. Use it from the laptop

In a second terminal on the laptop, start with the smoke test. It checks
the whole chain in a few seconds and ends with `SMOKE TEST: PASS` or
`FAIL`:

```bash
python play_capture/laptop/pc_client.py smoke
```

With nothing plugged into the board's RF connectors, the check "tone comes
back" only warns: an earlier test found no measurable leakage from the
transmitters to the receiver across the board. To get a real signal,
connect a DAC229 output to the ADC224 channel 0 input (socket J4 on the
XM500 card) through a 20–30 dB attenuator. For antennas, use the notebook
in step 5 instead.

The other commands:

```bash
python play_capture/laptop/pc_client.py info                       # state and settings
python play_capture/laptop/pc_client.py tone --offset-mhz 10       # play a tone, record, report its level
python play_capture/laptop/pc_client.py config --tx-mhz 1500 --rx-mhz 1500 --dac-mask 0x1
python play_capture/laptop/pc_client.py run --tx my_wave.iq --loop --rx 262144 --out capture
```

`--dac-mask` picks which of the four transmitters play (0x1 = channel 0
only, 0xF = all four). `--loop` repeats the waveform for as long as the
recording runs.

Waveforms and recordings are `.iq` files: complex 16-bit integers, I then
Q, little-endian, at 512 million samples per second. Each recording also
gets a `.json` file with the settings used and the run's status. To load
a recording in numpy:

```python
import numpy as np
d = np.fromfile("capture.iq", "<i2").reshape(-1, 2)
x = d[:, 0] + 1j * d[:, 1]
```

## 5. Over the air, from a notebook

`notebooks/wireless_tx.ipynb` sends a waveform through antennas and records
what comes back. Before sending, it checks that the whole transmission stays
inside a band you are allowed to use and under a level cap, and it switches
off every transmitter except the one with the antenna. It runs in the
board's own Jupyter and talks to the board program the same way the laptop
does, so start the board program first (step 3).

Put the notebook and the client side by side in the board's notebook folder:

```bash
ssh xilinx@<board> 'mkdir -p ~/jupyter_notebooks/play_capture'
scp play_capture/notebooks/wireless_tx.ipynb play_capture/laptop/pc_client.py xilinx@<board>:jupyter_notebooks/play_capture/
```

Then open a tunnel to the board's Jupyter, browse to
`http://localhost:9090/notebooks/play_capture/wireless_tx.ipynb`, and log in
with the Jupyter password:

```bash
ssh -N -L 127.0.0.1:9090:127.0.0.1:9090 xilinx@<board>
```

With `TRANSMIT = False`, the default, the notebook only listens. The
checklist at its top says what must be in place before setting it to
`True`: antennas on J5 or J6 (transmit) and J4 (receive), a band-pass
filter, and permission for the band. It starts on 902–928 MHz, the US
licence-free band.

Once antennas are fitted, take care with the commands in step 4. The board
program starts tuned to 1000 MHz, which is in a band used by aircraft
navigation, and the smoke test and `tone` transmit there unless you retune
first.

## 6. Go back to uhd-rfsoc

Stop the board program with Ctrl-C, then restart uhd-rfsoc's service:

```bash
ssh -t xilinx@<board> 'cd ~/jupyter_notebooks/uhd-rfsoc && sudo ./run_daemon.sh start --clock-source internal'
```

## Testing without the hardware

`board/mock_board.py` runs the real board program with the hardware
replaced by a model. It needs no password and loads nothing onto the
FPGA, so it is a safe way to check the laptop-to-board link:

```bash
scp play_capture/board/pc_server.py play_capture/board/mock_board.py xilinx@<board>:/tmp/
ssh -L 127.0.0.1:49801:127.0.0.1:49801 xilinx@<board> '/usr/local/share/pynq-venv/bin/python /tmp/mock_board.py'
python play_capture/laptop/pc_client.py --port 49801 smoke       # in a second terminal
```
