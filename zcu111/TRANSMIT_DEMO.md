# Transmit demo: uhd-rfsoc on the ZCU111, step by step

This guide runs a live transmit demo from start to finish: the cabling, every
command, what each one prints, and what to do when something is off. You need
a Windows laptop, the ZCU111 and a spectrum analyzer.

**What the audience sees.** The board sends a radio tone at 917 MHz, and it
appears on the spectrum analyzer. You switch it off and on, move it to
another frequency and turn it down, each with one command. Section 7 adds
more signals (pulses, a chirp, two tones, AM, BPSK and OFDM) for a scope or
an analyzer.

**What is going on underneath.** uhd-rfsoc normally gets its samples from a
PC over a 100 Gb/s link. This setup has no such link, so the board runs the
*replay* version of the uhd-rfsoc FPGA design. It is the normal design plus
a small memory that plays a waveform in a loop. The uhd-rfsoc service on the
board still sets the radio frequency, exactly as it would for a UHD program.

**Rehearse once before the real demo.** Step 6.1 reprograms the FPGA, and
the first run on a board is the one most likely to need attention.

It takes about 10 minutes, plus 2 minutes for the board to boot.

## 1. What you need

| Item | Notes |
|---|---|
| ZCU111 board, with its power supply | Its SD card already holds PYNQ, uhd-rfsoc and the replay files. If the card was rewritten, see section 11. |
| XM500 card, fitted on the ZCU111 | It carries the RF sockets and comes in the ZCU111 kit. |
| Windows laptop | It uses PowerShell and the SSH client built into Windows 10 and 11. Nothing to install. |
| Ethernet cable | It runs straight from the laptop to the board. No network settings change. |
| Spectrum analyzer covering 900–930 MHz | An SDR receiver with spectrum software also works. Section 7 uses 0–200 MHz. |
| Oscilloscope of 200 MHz or more (optional) | Only for section 7, which also works with the analyzer. |
| Two SMA DC blocks | They protect the analyzer (section 2). |
| A 1:1 SMA balun covering 917 MHz, **or** a 50 Ω SMA terminator | The board's transmit output is a pair of sockets, and the analyzer has one input. |
| SMA cables | |
| The board's `xilinx` password | SSH asks for it until section 10 is done. This board's `sudo` no longer asks (set up on 14 December 2026); on a board where it still does, the commands that change the board ask for it. |

## 2. Connect the hardware

Do this with the board switched off.

1. **XM500.** If it is not fitted yet, plug it onto the ZCU111's two RF
   connectors (J47 and J94) and tighten its jackscrews.
2. **Ethernet.** Connect the laptop's Ethernet port to the board's Ethernet
   (RJ45) port.
3. **RF.** uhd-rfsoc's transmit channel 0 comes out on the XM500 sockets
   **J26 and J27**. They are the two halves of a differential signal, with no
   balun on the card.

   With a balun (best: the full signal):

   ```
   XM500 J26 ──[DC block]──┐
                           ├── balun ──[SMA cable]──► analyzer RF input
   XM500 J27 ──[DC block]──┘
   ```

   Without a balun (simpler, about 3 dB weaker):

   ```
   XM500 J26 ──[DC block]──[SMA cable]──► analyzer RF input
   XM500 J27 ──[DC block]──[50 Ω terminator]
   ```

   Leave every other XM500 socket empty. It is not confirmed whether J26/J27
   carry a DC voltage, and some analyzer inputs are damaged by DC, so keep the
   DC blocks in.
4. **Power.** Switch the board on. PYNQ boots from the SD card by itself in
   about 2 minutes.

## 3. Set up the spectrum analyzer

| Setting | Value |
|---|---|
| Centre frequency | 915 MHz |
| Span | 30 MHz (shows 900–930 MHz) |
| Resolution bandwidth | 30 kHz |
| Reference level | 0 dBm |
| Input attenuation | Auto, or 10 dB |

Turn on a marker set to follow the peak, if the analyzer has one.

## 4. Find the board from the laptop

Open **Windows PowerShell** from the Start menu. Paste this block and press
Enter. It finds the board on the Ethernet cable and saves its address in `$B`:

```powershell
Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' -and $_.MediaType -eq '802.3' } | ForEach-Object { ping -n 1 -w 500 "ff02::1%$($_.InterfaceIndex)" > $null }
$n = Get-NetNeighbor -AddressFamily IPv6 | Where-Object { $_.LinkLayerAddress -like '00-0A-35-*' -and $_.IPAddress -like 'fe80*' -and $_.State -ne 'Unreachable' } | Select-Object -First 1
if (-not $n) { 'Board not found.' } else { $B = "xilinx@$($n.IPAddress)%$($n.InterfaceIndex)"; "Board: $B" }
```

It prints `Board: xilinx@fe80::...%5`, with the board's own address and the
laptop's Ethernet port number. `00-0A-35` is the start of every Xilinx
network address, which is how the block recognises the board.

If it prints `Board not found.`, wait a minute and run it again. The board may
still be booting. If it still fails, check the cable.

`$B` lasts only as long as this PowerShell window. In a new window, run the
block again.

Check that you can log in:

```powershell
ssh $B 'hostname; uptime'
```

It prints `pynq`, then how long the board has been up.

- If it asks `Are you sure you want to continue connecting (yes/no)?`, type
  `yes`. This happens once per laptop.
- If it asks for a password, type the board's `xilinx` password. That works
  for the whole demo, but it will ask more often. Section 10 stops it asking.

## 5. Log in to the board for the demo

From here on, the commands run in a shell on the board. This board's `sudo`
needs no password. On a board where it still asks, logging in once means you
type the password only once every 15 minutes, instead of for every command.

```powershell
ssh -t $B
```

The prompt changes to `xilinx@pynq:~$`. Now set up a short name for the
demo script. Type this on the board:

```bash
alias replay='sudo /usr/local/share/pynq-venv/bin/python /home/xilinx/replay/replay.py'
```

Check that the board has the replay files (no password):

```bash
sha1sum ~/replay/*.bit
```

It must print a line starting with `b5fa74ca56b8339f`. If the file is missing,
see section 11.

## 6. The demo

### 6.1 Load the replay version of uhd-rfsoc

```bash
cd ~/jupyter_notebooks/uhd-rfsoc && ./run_daemon.sh restart --clock-source internal --bitstream-dir /home/xilinx/replay
```

It prints `stopped` and
`starting (loads the bitstream and locks MTS; ~20 s)`, then takes about 20
seconds. (On a board whose `sudo` still needs a password, it asks for the
`xilinx` password first.) It works if it then prints:

```
uhd_rfsoc.daemon: serving zcu111 (zcu111_v49_1ch_qsfp_f2_fs4000) ...
```

followed by two lines of hints for a host PC (`on the PC: uhd_find_devices
...`), which you can ignore. The uhd-rfsoc service has now loaded the replay
bitstream onto the FPGA and is waiting for commands.

### 6.2 Transmit a tone at 917 MHz

```bash
replay tone 2 --tx-mhz 915
```

This tunes the transmitter to 915 MHz and plays a tone 2 MHz above it. It
prints:

```
set_tx_freq -> 915000000.0000062
TX: rate 2000 MS/s, frequency 915 MHz, gain 0 dB
loaded bitstream: /home/xilinx/replay/zcu111_v49_1ch_qsfp_f2_fs4000.bit
tone at +2.000000 MHz from the TX frequency, amplitude 0.5 of full scale
replaying 1000 samples (125 words) in a loop: playing=True tready=True underflow=False loop counter advancing=True
```

The `.0000062` is normal: the converter tunes in very fine steps, and this
is the nearest one to 915 MHz. The last line is the one that matters:
`playing=True` and `underflow=False`. The gain is always 0 dB on this board,
which has no transmit gain control; `--amp` below sets the level.

**On the analyzer:** one peak at **917.000 MHz**. My rough estimate of its
level is −5 to −15 dBm, depending on the balun and cables.

### 6.3 Switch it off and on

```bash
replay stop
```

It prints `stopped: the DAC is fed by udp_player again (zeros while idle)`.
**The peak disappears.**

```bash
replay tone 2 --tx-mhz 915
```

**The peak comes back.** Switching it on and off is the proof that the signal
comes from the board.

### 6.4 Move it to another frequency

```bash
replay tone 2 --tx-mhz 905
```

The first line now reads `set_tx_freq -> 905000000.00000119`.

**The peak moves to 907 MHz.** The tone always lands at `--tx-mhz` plus the
offset (here 905 + 2).

### 6.5 Turn it down and up

```bash
replay tone 2 --tx-mhz 915 --amp 0.1
```

**The peak returns to 917 MHz, about 14 dB lower.** `--amp` is the level as
a fraction of full scale: 0.1 is one fifth of the 0.5 used so far, and one
fifth is 14 dB. Back to the earlier level:

```bash
replay tone 2 --tx-mhz 915
```

### 6.6 Show the board's state

```bash
replay status
```

It prints something like:

```
replay: playing=True tready=True underflow=False passes=40353 (ID ok); DAC source: the replay (player CTRL 0x1)
```

`passes` counts completed loops, but it is a 16-bit counter. At 2 million
loops a second it wraps around about 30 times a second, so two readings
differ without climbing. What matters is `playing=True`, `underflow=False`
and `DAC source: the replay`.

### 6.7 Stop

```bash
replay stop
```

## 7. More transmit demos

The same sockets can send other signals: pulses, a chirp, two tones, AM,
BPSK and OFDM, plus steps in level, frequency and sample rate. Each signal is
a file made on the board and played with `replay play`, or a `replay tone`
command. A scope shows each signal's shape; a spectrum analyzer shows its
spectrum.

Start after step 6.1 (the replay version loaded), logged in to the board with
the `replay` alias from section 5. The demos are centred on 915 MHz, like
section 6. Any centre from about 60 to 1850 MHz works: change `--tx-mhz` in
the commands, or give it to `tx_demos.sh` as `TX_MHZ` (7.2).

Every demo was checked on this board on 14 December 2026, then at 100 MHz:
it loads, plays (`playing=True`, no underflow) and reads back from the
memory exactly as made. Moving to 915 MHz changes only the `--tx-mhz` each
one is played at. What the scope and analyzer show below is worked out from
the signals; it has not been confirmed on an instrument yet.

### 7.1 Connect a scope or an analyzer

For an analyzer, use section 2's cabling. For a scope:

```
XM500 J26 ──[DC block]──[SMA cable]──► scope input, set to 50 Ω
XM500 J27 ──[DC block]──[50 Ω terminator]
```

Without DC blocks, set the scope input to 1 MΩ with AC coupling instead.
The scope needs a bandwidth of 2 GHz or more for the 915 MHz signals.
Set its trigger to *normal* mode, so that it waits for the signal. In
normal mode the screen keeps the last capture after the signal stops (the
scope shows "Trig'd?"); switch to *auto* to see the live input.

**Make the record long enough.** The scope captures 10 divisions of time,
and its FFT cannot show detail finer than about 1.5 divided by that time
(the RBW it displays). At 2 ns/div the record is 20 ns and the RBW about
75 MHz, so every demo looks the same: a plain 915 MHz sine, and one hump in
the spectrum. Use these instead:

| To see | Time/div | Record | FFT |
|---|---|---|---|
| Every spectrum except the pulse lines | 2 µs/div | 20 µs | centre 915 MHz, span 50 MHz, RBW under 100 kHz |
| The pulse's lines 100 kHz apart | 20 µs/div | 200 µs | centre 915 MHz, span 10 MHz, RBW under 10 kHz |
| Each signal's shape in time | the "On a scope" column of 7.3 | | |

The sample rate must stay above about 4 GSa/s, or the 915 MHz carrier
aliases. At long time bases a scope may lower it to fit its memory; if so,
raise the memory depth.

On the Keysight UXR:

1. **Time base:** turn the large knob at the top right of the front panel
   (labelled "Push for Fine") until the box under the trace reads
   `2.00 µs/`. Or tap that box and type the value.
2. **FFT:** tap `Span` under the spectrum and enter 50 MHz; tap `CF` and
   enter 915 MHz. These have no knob.
3. **Check the top bar:** the sample rate (`128 GSa/s`) should not have
   dropped below 4 GSa/s, and the memory (`kpts`) should have grown to about
   2.56 Mpts at 2 µs/div. If not, tap the `kpts` box and set 2.56 M or
   more.

### 7.2 Run them all in one go

```bash
cd ~/replay && ./tx_demos.sh
```

It plays each demo for 10 seconds, with a line saying what to look for, and
checks each one. It takes about 4 minutes. It starts like this and ends with
`== transmitter stopped` and `== all demos played`:

```
== tone: a steady 915 MHz tone. Scope: a sine with a 1.09 ns period. Analyzer: a peak at 915 MHz, and a weaker copy at 3085 MHz
  on   tone at 915 MHz
== amp: 915 MHz at 0.1, 0.25, 0.5, 1.0 of full scale. Scope: the height in proportion. Analyzer: -14, -6, 0, +6 dB from 0.5
  on   amplitude 0.1
```

- `./tx_demos.sh 30` gives each demo 30 seconds.
- `TX_MHZ=100 ./tx_demos.sh` centres every demo on 100 MHz instead of 915.
  Any value from 60 to 1850 works.
- `./tx_demos.sh 10 pulse am` plays only those. The names are `tone amp freq
  pulse chirp twotone am bpsk ofdm rates`.
- Ctrl-C stops it and switches the transmitter off.
- A `FAIL` line shows `replay`'s own message. Section 9 covers the usual
  ones.

### 7.3 Run them one at a time

Make the files once. Each command prints what it made and what a scope and
an analyzer should show, and writes a `.json` with the settings beside the
`.npy`:

```bash
cd ~/replay
PY=/usr/local/share/pynq-venv/bin/python
$PY make_waves.py pulse
$PY make_waves.py chirp
$PY make_waves.py chirp --bw 100 -o chirp100.npy
$PY make_waves.py twotone
$PY make_waves.py am
$PY make_waves.py bpsk
$PY make_ofdm.py
```

Then play any of them. Each `replay` command replaces the signal before it:

| Signal | Command | On a scope | On an analyzer |
|---|---|---|---|
| Steady tone | `replay tone 0 --rate 2000 --tx-mhz 915` | 1 ns/div: a sine with a 1.09 ns period | Span 10 MHz: one peak at 915 MHz. Also a weaker copy at 3085 MHz (4000 − 915), which the converter always makes |
| Pulses | `replay play pulse.npy --rate 2000 --tx-mhz 915` | 2 µs/div: 1 µs bursts every 10 µs | Span 10 MHz, resolution bandwidth 10 kHz: lines 100 kHz apart under a hump, with nulls every 1 MHz from 915 MHz |
| Chirp, 8 MHz | `replay play chirp.npy --rate 2000 --tx-mhz 915` | A band of constant height | Span 20 MHz: a flat block from 911 to 919 MHz |
| Chirp, 100 MHz | `replay play chirp100.npy --rate 2000 --tx-mhz 915` | A band of constant height | Span 200 MHz: a flat block from 865 to 965 MHz |
| Two tones | `replay play twotone.npy --rate 2000 --tx-mhz 915` | 50 ns/div: the height swells and fades every 200 ns | Span 30 MHz: equal peaks at 912.5 and 917.5 MHz. Distortion shows as smaller peaks at 907.5 and 922.5 MHz |
| AM | `replay play am.npy --rate 2000 --tx-mhz 915` | 200 ns/div: an envelope repeating every 1 µs, its narrowest points a third of its widest | Span 5 MHz: the carrier at 915 MHz and sidebands at 914 and 916 MHz, 12 dB below it |
| BPSK | `replay play bpsk.npy --rate 2000 --tx-mhz 915` | 20 ns/div: the wave jumps by half a cycle where a bit changes, at most every 100 ns | Span 50 MHz: a hump at 915 MHz with nulls at 905 and 925 MHz |
| OFDM | `replay play ofdm.npy --rate 500 --tx-mhz 915` | 20 µs/div: noise-like, with a flat 2 µs gap once per 130 µs frame | Span 50 MHz: a flat block 20 MHz wide, from 905 to 925 MHz |

The analyzer settings are those of section 3, with the centre at 915 MHz
unless the table says otherwise. To watch the chirp sweep on a scope, play
`chirp.npy` at `--tx-mhz 5` instead (1 µs/div: the wave tightens from 1 to
9 MHz over 10 µs, then starts again).

### 7.4 Steps in level, frequency and rate

Each line plays four or three settings, 5 seconds each. There is a gap of
about a second at each step while `replay` reloads.

The level, at 0.1, 0.25, 0.5 and 1 of full scale:

```bash
for a in 0.1 0.25 0.5 1.0; do replay tone 0 --rate 2000 --tx-mhz 915 --amp $a; sleep 5; done
```

**On a scope:** the height grows in the same proportions. **On an
analyzer:** the peak at −14, −6, 0 and +6 dB, taking 0.5 as 0 dB.

The frequency, at 865, 915, 965 and 1015 MHz:

```bash
for f in 865 915 965 1015; do replay tone 0 --rate 2000 --tx-mhz $f; sleep 5; done
```

**On a scope:** a period of 1.16, 1.09, 1.04 and 0.99 ns. **On an analyzer**
(centre 940 MHz, span 200 MHz): the peak jumps along.

The sample rate, with the OFDM file from 7.3 played at 500, 1000 and 2000
MS/s:

```bash
for r in 500 1000 2000; do replay play ofdm.npy --rate $r --tx-mhz 915; sleep 5; done
```

**On an analyzer** (centre 915 MHz, span 100 MHz): the block is 20, then 40, then 80 MHz
wide. The samples are the same, but sent faster they take more bandwidth.

Stop with:

```bash
replay stop
```

### 7.5 Change the signals

Every setting has an option. `$PY make_waves.py pulse --help` (or `chirp`,
`twotone`, `am`, `bpsk`) lists them, and `$PY make_ofdm.py --help` does the
same for OFDM. For example:

```bash
$PY make_waves.py pulse --width-us 0.2 --period-us 5
$PY make_waves.py chirp --bw 40 --down
$PY make_waves.py twotone --sep 1
$PY make_waves.py am --depth 1
$PY make_waves.py bpsk --symbol-mhz 50
```

Three rules:

- **Play a file at the rate it was made for.** `make_waves.py` makes files
  for 2000 MS/s unless given `--rate`, and `make_ofdm.py` for 500. Its
  `.json` records the rate (`rate_hz`). At another rate, every frequency and
  time scales with it.
- **Keep `--tx-mhz` above half the signal's width.** Otherwise part of the
  signal folds back below 0 Hz. For example, `chirp --bw 100` needs
  `--tx-mhz` above 50.
- **A file holds at most 65,536 samples:** 32.8 µs at 2000 MS/s, 131 µs at
  500 MS/s. The scripts refuse settings that do not fit and say why.

## 8. Put the board back to normal

Still on the board, load the normal uhd-rfsoc bitstream again and log out:

```bash
cd ~/jupyter_notebooks/uhd-rfsoc && ./run_daemon.sh restart --clock-source internal
```

```bash
exit
```

The replay files stay on the board for next time. You can now disconnect the
RF cables. Nothing is transmitted while the normal bitstream runs without a
host PC.

To switch the board off, shut Linux down first. On the laptop:

```powershell
ssh -t $B 'sudo shutdown -h now'
```

Wait 30 seconds, then switch off the board's power.

## 9. If something goes wrong

| What you see | What to do |
|---|---|
| `Board not found.` in section 4 | Wait until the board has booted (2 minutes after power-on), check the Ethernet cable, run the block again. |
| Step 6.1 ends with an error or `not serving` | Run section 8's restart line to load the normal bitstream again, then look at the log: `tail -n 40 /tmp/uhd_daemon.log` |
| `replay` says `not a replay build` | The normal bitstream is loaded. Run step 6.1 again. |
| `replay` says `cannot set the frequency` | The uhd-rfsoc service is not running, or a UHD program holds it. Run step 6.1 again. |
| `replay: command not found` | The alias is gone (it lasts one login). Type the `alias` line from section 5 again. |
| `playing=True` but no peak on the analyzer | Check the cabling against section 2 and the analyzer settings against section 3. Then swap the roles of J26 and J27. If there is still nothing, J26/J27 may need a DC bias that the card does not provide; the tone is still being sent, but nothing reaches the analyzer. |
| `replay status` shows `playing=True` but `DAC source: udp_player` | Nothing is being sent. Something released a hold on the uhd-rfsoc service (a UHD program or `uhd_usrp_probe` ending, or a `replay tone` refused for its offset), and the service switched the transmitter back to its normal input. Run step 6.2 again. |
| `underflow=True` or `playing=False` | Run `replay stop`, then step 6.2 again. If it repeats, keep the output of `replay status` and `tail -n 40 /tmp/uhd_daemon.log`. |
| `make_waves.py` or `make_ofdm.py` stops with a message (section 7) | The setting does not fit the memory or the converter's band. The message gives the limit; choose a value inside it. |
| Section 7's frequencies or widths are 2 or 4 times off | The file was played at a different `--rate` from the one it was made for. Its `.json` gives the right one (`rate_hz`). |
| `tx_demos.sh` says `bad interpreter` or `$'\r': command not found` | The script has Windows line endings. Run the `sed` line in section 11, step 3. |
| A command hangs and Ctrl-C does not return | Close the window, open a new one and start again from section 4. If the board does not answer, switch it off and on, and wait 2 minutes. |

Rules that keep the demo safe:

- **Always give `--tx-mhz`.** Without it the tone goes out wherever the
  service was left, which is 600 MHz after a restart.
- **Use cables, not antennas, unless you have permission for the band.**
  Antennas also need a band-pass filter, because the board sends weaker
  copies of the tone at other frequencies (for 917 MHz, the strongest is at
  3083 MHz).
- **Run `replay` only on the replay bitstream.** The script checks this
  itself and refuses otherwise. The registers it uses do not exist in the
  normal bitstream, and touching them could hang the board.

## 10. One-time setup: log in without a password

The SSH client can log in with a key instead of the `xilinx` password. Do this
once per laptop, in PowerShell, after section 4.

Make a key. Press Enter at each question to accept the defaults:

```powershell
ssh-keygen -t ed25519
```

Copy it to the board. This asks for the `xilinx` password one last time:

```powershell
cmd /c "ssh $B ""mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"" < %USERPROFILE%\.ssh\id_ed25519.pub"
```

From then on, `ssh $B` logs in without asking. `sudo` on the board still
asks for the password: that is what keeps someone with the key from changing
the board.

## 11. If the board is missing the replay files

The board needs three files in `~/replay`: `replay.py`, and the replay
bitstream's `.bit` and `.hwh`. Section 7 needs three more: `make_waves.py`,
`make_ofdm.py` and `tx_demos.sh`.

1. **The bitstream** is built on a Windows PC with Vivado 2026.2, in about
   1.5 hours. See [replay/README.md](replay/README.md). The files land in
   `C:\uhb_replay\bitstreams`.
2. **Copy them to the board.** Open PowerShell in the folder that holds this
   repository and run section 4 first. Then make the folder:

   ```powershell
   ssh $B 'mkdir -p ~/replay'
   ```

   Then copy each file. These use `cmd` because PowerShell's own `<` cannot
   send a file into a program:

   ```powershell
   cmd /c "ssh $B ""cat > ~/replay/replay.py"" < zcu111\replay\replay.py"
   ```

   ```powershell
   cmd /c "ssh $B ""cat > ~/replay/zcu111_v49_1ch_qsfp_f2_fs4000.bit"" < C:\uhb_replay\bitstreams\zcu111_v49_1ch_qsfp_f2_fs4000.bit"
   ```

   ```powershell
   cmd /c "ssh $B ""cat > ~/replay/zcu111_v49_1ch_qsfp_f2_fs4000.hwh"" < C:\uhb_replay\bitstreams\zcu111_v49_1ch_qsfp_f2_fs4000.hwh"
   ```

3. **For section 7,** copy three more files the same way:

   ```powershell
   cmd /c "ssh $B ""cat > ~/replay/make_waves.py"" < zcu111\replay\make_waves.py"
   ```

   ```powershell
   cmd /c "ssh $B ""cat > ~/replay/make_ofdm.py"" < zcu111\replay\make_ofdm.py"
   ```

   ```powershell
   cmd /c "ssh $B ""cat > ~/replay/tx_demos.sh"" < zcu111\replay\tx_demos.sh"
   ```

   Then make the script runnable. Git on Windows may have given it Windows
   line endings, which stop it running on the board, so this also removes
   them:

   ```powershell
   cmd /c "ssh $B ""sed -i 's/\r$//' ~/replay/tx_demos.sh && chmod +x ~/replay/tx_demos.sh"""
   ```

4. **uhd-rfsoc itself** must also be on the board, in
   `~/jupyter_notebooks/uhd-rfsoc`. [SETUP_GUIDE.md](../SETUP_GUIDE.md)
   covers that.

## More detail

- [replay/README.md](replay/README.md): the replay build, how to rebuild it,
  and the register map.
- [replay/TX_PATH.md](replay/TX_PATH.md): how a sample travels from the
  memory to the socket, and which file decides the socket.
- `replay --help` on the board lists every option: your own waveform
  (`replay play file.npy`), other sample rates (`--rate`), and more.
