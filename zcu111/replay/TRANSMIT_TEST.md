# Transmission test: uhd-rfsoc on the ZCU111, no 100G link

This test makes uhd-rfsoc transmit a tone and shows it on a spectrum
analyzer. The tone comes from the replay bitstream: the normal uhd-rfsoc
design plus a small memory that plays a waveform in a loop. The uhd-rfsoc
service still sets the frequency, exactly as it would for UHD. The tone
switches on and off on command, which proves it is yours.

It takes about 15 minutes once the hardware is in place. Every command runs
in PowerShell on the laptop. The ones marked **password** use `sudo`. This
board's `sudo` no longer asks for a password (set up on 14 December 2026); on
a board where it still asks, type the `xilinx` password.

## 1. What you need

| Item | Why |
|---|---|
| The XM500 card, fitted on the ZCU111 | It carries the RF sockets. It comes in the ZCU111 kit. |
| A spectrum analyzer that covers 917 MHz | To see the tone. An SDR receiver also works. |
| Two SMA DC blocks | To protect the analyzer (see section 2). |
| A 1:1 RF balun with SMA connectors that covers 917 MHz, **or** a 50 Ω SMA terminator | The transmitter's output is a differential pair of sockets, and the analyzer has one input. |
| SMA cables | |

Over the air also needs an antenna, a band-pass filter and permission for
the band (section 6).

**If the XM500 is not on the board yet,** switch the board off before
fitting it. First shut Linux down (**password**):

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'sudo shutdown -h now'
```

Then switch off the board's power, fit the XM500 onto the ZCU111's two RF
connectors (J47 and J94) and tighten its jackscrews. Switch the power back
on. PYNQ boots by itself from the SD card in 1–2 minutes. The files for this
test are on the SD card, so they survive the restart.

## 2. Where everything goes

uhd-rfsoc's transmit channel 0 is the DAC228 channel 0 converter. On the
XM500 that converter comes out on a pair of sockets, **J26 and J27**: the two
halves of a differential signal, with no balun and no filter on the card.

With a balun (best: full signal, cleanest):

```
XM500 J26 ──[DC block]──┐
                        ├── balun ──[SMA cable]──► analyzer RF input
XM500 J27 ──[DC block]──┘
   (balun: J26/J27 to its two balanced ports, analyzer to its single port)
```

Without a balun (simpler, about 3 dB weaker):

```
XM500 J26 ──[DC block]──[SMA cable]──► analyzer RF input
XM500 J27 ──[DC block]──[50 Ω terminator]
```

Either socket of the pair works as the signal side. Leave every other socket
on the XM500 empty. The other transmit sockets (J5–J8, J20–J25) carry nothing
in this test.

**Why the DC blocks:** AMD's board guide (UG1271, Appendix D) lists J26/J27
as direct connections to the converter, but I could not confirm whether they
also carry a DC voltage. Some analyzer inputs are damaged by DC, and a DC
block costs nothing in this test.

**Analyzer settings:** centre 917 MHz, span 10 MHz, resolution bandwidth
10 kHz, reference level 0 dBm.

## 3. Check the board (no password)

```powershell
ssh 'xilinx@fe80::20a:35ff:fe07:9567%5' 'sha1sum ~/replay/*.bit; ~/jupyter_notebooks/uhd-rfsoc/run_daemon.sh status | head -n 1'
```

The first line must start with `b5fa74ca56b8339f`. The second says whether
the uhd-rfsoc service is running; either answer is fine.

## 4. Load the replay bitstream (password)

This restarts the uhd-rfsoc service on the replay bitstream. It takes about
20 seconds.

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'cd ~/jupyter_notebooks/uhd-rfsoc && ./run_daemon.sh restart --clock-source internal --bitstream-dir /home/xilinx/replay'
```

It works if it ends with a line like
`uhd_rfsoc.daemon: serving zcu111 (zcu111_v49_1ch_qsfp_f2_fs4000) ...`.

This is the first bitstream from this Vivado version on this board. If the
command fails instead, go to section 7 to put the normal one back.

## 5. Transmit (password)

Send a tone 2 MHz above 915 MHz, so at 917 MHz:

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'sudo /usr/local/share/pynq-venv/bin/python ~/replay/replay.py tone 2 --tx-mhz 915'
```

The last line must say
`playing=True tready=True underflow=False loop counter advancing=True`.
The analyzer should show a single tone at 917.000 MHz. My rough estimate of
its level is −5 to −15 dBm, depending on the balun and cables.

Stop it:

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'sudo /usr/local/share/pynq-venv/bin/python ~/replay/replay.py stop'
```

The tone must disappear. Run the transmit command again and it comes back.
Seeing it switch on and off is the proof that it is your signal.

Check the state at any time:

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'sudo /usr/local/share/pynq-venv/bin/python ~/replay/replay.py status'
```

### Other tones and frequencies

The tone lands at the TX frequency plus the offset. For example,
`tone 10 --tx-mhz 1500` gives 1510 MHz. The options:

- `--tx-mhz`: the TX frequency, 0–4000 MHz. Above 2000 MHz the converter also
  sends strong copies at other frequencies, so it needs a filter for that
  band. **Always give `--tx-mhz`:** without it the tone goes out at
  whatever frequency the service was left on (600 MHz after a restart).
- `--amp`: the level, as a fraction of full scale, from just above 0 to 1.
  The default is 0.5. The ZCU111 has no TX gain control: `--gain` does
  nothing on this board.
- `--rate`: the sample rate, 2000, 1000 or 500 MS/s. The default is 2000.
  The offset must stay within half the rate.

### Your own waveform

Up to 65,536 samples, played in a loop: 33 µs at 2000 MS/s and 131 µs at
500 MS/s. The file is either a `.npy` of complex numbers, which is scaled to
`--amp`, or a `.iq` file of 16-bit integers (I, Q, I, Q, ... little-endian),
sent as it is. Copy the file to the board, run from the folder that holds it:

```powershell
cmd /c "ssh xilinx@fe80::20a:35ff:fe07:9567%5 ""cat > ~/replay/wave.npy"" < wave.npy"
```

Then play it (**password**):

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'sudo /usr/local/share/pynq-venv/bin/python ~/replay/replay.py play ~/replay/wave.npy --tx-mhz 915'
```

## 6. Over the air

Only after the cabled test works. Between the analyzer setup and an antenna,
three things change:

- **A band-pass filter for your band** goes between the balun output and the
  antenna. Without it the converter's copies also go out on the antenna. For
  917 MHz the strongest copy is at 3083 MHz (4000 minus 917).
- **An antenna made for the band.**
- **Permission for the band, bandwidth and power you use.** In the US,
  902–928 MHz is licence-free within power and emission limits, and the
  917 MHz tone above sits inside it. Other bands need a licence. 600 MHz,
  where the service starts, is a licensed mobile band.

uhd-rfsoc's own receivers cannot stream samples without the 100G link. To
see the signal over the air, use a separate receiver: the spectrum analyzer
with its own antenna, or an SDR.

## 7. Finish: back to normal uhd-rfsoc (password)

```powershell
ssh -t 'xilinx@fe80::20a:35ff:fe07:9567%5' 'cd ~/jupyter_notebooks/uhd-rfsoc && ./run_daemon.sh restart --clock-source internal'
```

This loads the normal bitstream again. The replay files stay in `~/replay`
for next time. Disconnect the RF hardware whenever you like; nothing is sent
while the normal bitstream runs without a host.

## If something goes wrong

| What you see | What to do |
|---|---|
| Section 4 ends with an error or "not serving" | Run section 7, then show me the log: `ssh 'xilinx@fe80::20a:35ff:fe07:9567%5' 'tail -n 40 /tmp/uhd_daemon.log'` |
| `replay.py` says "not a replay build" | The normal bitstream is loaded. Run section 4 again. |
| `replay.py` says "cannot set the frequency" | The service is not running or is busy with UHD. Run section 4 again. |
| `playing=True` but no tone on the analyzer | Check the cabling against section 2 and the analyzer settings. Then try the other socket of the pair (J27 as signal, J26 terminated). If there is still nothing, stop and tell me: those sockets may need something the card does not provide. |
| `underflow=True` or `playing=False` | Run `status` and send me what it prints. |
