# Transmit demo: uhd-rfsoc on the ZCU111, step by step

This guide runs a live transmit demo from start to finish: the cabling, every
command, what each one prints, and what to do when something is off. You need
a Windows laptop, the ZCU111 and a spectrum analyzer.

**What the audience sees.** The board sends a radio tone at 917 MHz, and it
appears on the spectrum analyzer. You switch it off and on, move it to
another frequency and turn it down, each with one command.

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
| ZCU111 board, with its power supply | Its SD card already holds PYNQ, uhd-rfsoc and the replay files. If the card was rewritten, see section 10. |
| XM500 card, fitted on the ZCU111 | It carries the RF sockets and comes in the ZCU111 kit. |
| Windows laptop | It uses PowerShell and the SSH client built into Windows 10 and 11. Nothing to install. |
| Ethernet cable | It runs straight from the laptop to the board. No network settings change. |
| Spectrum analyzer covering 900–930 MHz | An SDR receiver with spectrum software also works. |
| Two SMA DC blocks | They protect the analyzer (section 2). |
| A 1:1 SMA balun covering 917 MHz, **or** a 50 Ω SMA terminator | The board's transmit output is a pair of sockets, and the analyzer has one input. |
| SMA cables | |
| The board's `xilinx` password | The commands that change the board ask for it. |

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
  for the whole demo, but it will ask more often. Section 9 stops it asking.

## 5. Log in to the board for the demo

From here on, the commands run in a shell on the board. Logging in once means
you type the password for `sudo` only once every 15 minutes, instead of for
every command.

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
see section 10.

## 6. The demo

### 6.1 Load the replay version of uhd-rfsoc

```bash
cd ~/jupyter_notebooks/uhd-rfsoc && ./run_daemon.sh restart --clock-source internal --bitstream-dir /home/xilinx/replay
```

It asks for the `xilinx` password, prints `stopped` and
`starting (loads the bitstream and locks MTS; ~20 s)`, then takes about 20
seconds. It works if it then prints:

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

`passes` counts how many times the waveform has looped. Run it twice and the
number keeps climbing.

### 6.7 Stop

```bash
replay stop
```

## 7. Put the board back to normal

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

## 8. If something goes wrong

| What you see | What to do |
|---|---|
| `Board not found.` in section 4 | Wait until the board has booted (2 minutes after power-on), check the Ethernet cable, run the block again. |
| Step 6.1 ends with an error or `not serving` | Run section 7's restart line to load the normal bitstream again, then look at the log: `tail -n 40 /tmp/uhd_daemon.log` |
| `replay` says `not a replay build` | The normal bitstream is loaded. Run step 6.1 again. |
| `replay` says `cannot set the frequency` | The uhd-rfsoc service is not running, or a UHD program holds it. Run step 6.1 again. |
| `replay: command not found` | The alias is gone (it lasts one login). Type the `alias` line from section 5 again. |
| `playing=True` but no peak on the analyzer | Check the cabling against section 2 and the analyzer settings against section 3. Then swap the roles of J26 and J27. If there is still nothing, J26/J27 may need a DC bias that the card does not provide; the tone is still being sent, but nothing reaches the analyzer. |
| `underflow=True` or `playing=False` | Run `replay stop`, then step 6.2 again. If it repeats, keep the output of `replay status` and `tail -n 40 /tmp/uhd_daemon.log`. |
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

## 9. One-time setup: log in without a password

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

## 10. If the board is missing the replay files

The board needs three files in `~/replay`: `replay.py`, and the replay
bitstream's `.bit` and `.hwh`.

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

3. **uhd-rfsoc itself** must also be on the board, in
   `~/jupyter_notebooks/uhd-rfsoc`. [SETUP_GUIDE.md](../SETUP_GUIDE.md)
   covers that.

## More detail

- [replay/README.md](replay/README.md): the replay build, how to rebuild it,
  and the register map.
- [replay/TX_PATH.md](replay/TX_PATH.md): how a sample travels from the
  memory to the socket, and which file decides the socket.
- `replay --help` on the board lists every option: your own waveform
  (`replay play file.npy`), other sample rates (`--rate`), and more.
