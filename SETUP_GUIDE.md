# Setting up uhd-rfsoc on a ZCU111

This repository is a fork of [functions-lab/uhd-rfsoc](https://github.com/functions-lab/uhd-rfsoc)
at v1.1 (commit `919fa70`). It adds this guide and a few scripts in
[`zcu111/`](zcu111/), written while bringing up one AMD ZCU111 in December
2026. The upstream code is unchanged.

Upstream's [README.md](README.md) explains the project, and its
[QUICK_START.md](QUICK_START.md) is the short setup. That quick start assumes
the board has internet access, the PC runs Linux and the 100G hardware is
already in place. This guide covers the rest:

- a ZCU111 (upstream supports it since v1.1; the paper only tested the ZCU216
  and RFSoC 4x2),
- a board **without internet access**, set up from a **Windows PC**,
- checking the board **before you have a host PC** or 100G hardware,
- **choosing and buying** the host hardware, and
- writing the SD card **without touching the board** (JTAG), if you have to.

What was tested on this board is listed in [section 9](#9-what-was-tested).

## Contents

1. [How it fits together](#1-how-it-fits-together)
2. [What you need](#2-what-you-need)
3. [PYNQ on the SD card](#3-pynq-on-the-sd-card)
4. [Reach the board](#4-reach-the-board)
5. [Install uhd-rfsoc on the board](#5-install-uhd-rfsoc-on-the-board)
6. [Check the board without a host PC](#6-check-the-board-without-a-host-pc)
7. [Set up the host PC](#7-set-up-the-host-pc)
8. [Troubleshooting](#8-troubleshooting)
9. [What was tested](#9-what-was-tested)
10. [References](#10-references)

## 1. How it fits together

uhd-rfsoc makes an RFSoC board look like a USRP to standard UHD applications
(`uhd_usrp_probe`, `benchmark_rate`, GNU Radio). It has three parts:

- **The FPGA bitstream** on the board streams I/Q samples as UDP packets over
  **100 Gigabit Ethernet**. On the ZCU111 that link leaves through the four
  SFP28 cages (SFP0 to SFP3), one 25 Gb/s lane each.
- **The daemon** (`rfsoc/server/uhd_rfsoc_daemon.py`) runs on the board's
  PYNQ Linux. It loads bitstreams, sets up the clocks and converters, and
  takes control commands over the board's normal **1 Gb/s Ethernet** (TCP
  port 49710, discovery on UDP port 49700).
- **The UHD module** (`host/`) runs on a **Linux PC with an NVIDIA ConnectX
  100G card**. It uses DPDK to receive and send the samples at line rate.

```
                      1 GbE control network
   +------------+      +-------------+      +--------------------------+
   |   laptop   |------|   switch    |------|      Linux host PC        |
   | (SSH only, |      +-------------+      | ConnectX-5 100G card      |
   |  any OS)   |             |             | UHD 4.6 + DPDK 23.11      |
   +------------+             |             +--------------------------+
                              | eth0                      | QSFP28 port
                     +------------------+                 |
                     |  ZCU111 (PYNQ)   |  4 x SFP28      |
                     |  daemon + FPGA   |<----------------+
                     |  SFP0..SFP3      |  breakout cable, 100 GbE samples
                     +------------------+
```

You can do sections 3 to 6 with only the board and a laptop. Streaming
(section 7) needs the host PC and the 100G hardware.

## 2. What you need

### For the board (sections 3 to 6)

- **A ZCU111** (XCZU28DR, a Gen1 RFSoC: 8 ADCs, 8 DACs).
- **A microSD card of 16 GB or more**, with a PYNQ image for the ZCU111.
  uhd-rfsoc supports PYNQ 2.7, 3.0 and 3.1; this guide used **PYNQ v3.1.1**:
  `https://download.amd.com/opendownload/pynq/zcu111_v3.1.1.zip`
  (2.2 GB zip, 9.65 GB image). pynq.io's newest ZCU111 image (v4.0) is not
  supported by uhd-rfsoc.
- **An Ethernet cable** from the board to your PC or LAN, and the **J83 USB
  cable** (serial console; also JTAG).
- **A PC with an SSH client and bash.** On Windows, Git for Windows provides
  Git Bash; its `ssh`, `tar` and `git` are all the scripts here need.

### For streaming (section 7)

The host must run Linux and needs a ConnectX card in a PCIe slot. The
cheapest setup found (December 2026, used prices):

| part | what to get | rough price |
|---|---|---|
| host PC | used desktop or workstation with a free PCIe x16 slot (wired x16), 4+ cores, 16 GB RAM; Ubuntu 24.04 | $200 to $365 refurbished, or $0 if you can borrow one |
| 100G card | NVIDIA/Mellanox **ConnectX-5 MCX516A-CCAT** (dual-port 100GbE QSFP28) | $240 to $400 on eBay |
| cable | **QSFP28 to 4 x SFP28 passive copper (DAC) breakout**, 1 to 3 m, coded for Mellanox/NVIDIA | $40 to $90 (third-party brands) |
| switch | small unmanaged gigabit switch | about $20 |

Notes:

- **Get a 100G card.** ConnectX-5 cards ending in "CCAT" are 100G; the
  25G models ("ACAT") won't do. uhd-rfsoc supports ConnectX-5, -6 and -7
  only. The paper's host used a dual-port ConnectX-5 in a PCIe 3.0 x16 slot.
- **The processor matters at high rates.** The host module converts samples
  with AVX-512 when the CPU has it and falls back to plain loops otherwise.
  The paper's host was a Lenovo P5 with a 6-core Xeon w3-2423 and a single
  32 GB DIMM. A 4-core i7-6700 (for example in a Dell Precision T3620) has no
  AVX-512: it should do for first tests at lower rates but may struggle at
  full rate. Used Xeon W-2100/W-2200 workstations (Dell Precision 5820, HP Z4
  G4, Lenovo P520) have AVX-512 and x16 slots.
- **Passive copper avoids one question.** The ZCU111's SFP transmit-disable
  lines are set by jumpers (UG1271 Table 3-21). That can matter for optical
  modules, not for passive copper.
- **The switch** lets the laptop, the board and the host PC share the 1 GbE
  control network. The host must reach the board there, too.
- **Someone has to plug the cable in.** The breakout's four SFP28 ends go
  into SFP0 to SFP3, legs 1 to 4 in order. The host must sit within cable
  reach of the board.

What does **not** work as the host:

- **A Windows PC, including WSL.** The host module needs Linux, DPDK and the
  ConnectX driver (`mlx5`). WSL can't give Linux direct use of a PCIe card,
  and DPDK needs exactly that.
- **A PC whose only network port is 1, 2.5 or 10 Gb/s.** The board's data
  port runs only at 100 Gb/s, and the lightest stream is about 8 Gb/s
  (1 channel at 491.52 MS/s, 8-bit samples).
- **Apple-silicon Macs.** DPDK doesn't run on macOS, and Linux on these Macs
  (Asahi) had no Thunderbolt PCIe support as of November 2026.

A **laptop with Thunderbolt 3/4/5 or a PCIe-capable USB4 port**, running
Linux natively, could work at reduced rates with the ConnectX card in a
powered external PCIe enclosure (an eGPU-style box). This is untested:

| connection | roughly usable | what fits (one channel) |
|---|---|---|
| Thunderbolt 3 / 4 | 20 to 30 Gb/s | 491.52 MS/s in any format; 983.04 MS/s in 8-bit |
| Thunderbolt 5 | about twice that | about 1000 MS/s in 16-bit, or 2000 MS/s in 8-bit |
| desktop PCIe 3.0 x16 slot | about 100 Gb/s | everything the 100G link allows |

## 3. PYNQ on the SD card

Skip this if the board already boots PYNQ 2.7, 3.0 or 3.1.

### 3a. The usual way: card in a card reader

1. Download and unzip the image (see [section 2](#for-the-board-sections-3-to-6)).
2. Write the `.img` to the card with [balenaEtcher](https://etcher.balena.io/)
   (PYNQ's instructions:
   [Writing an SD Card Image](https://pynq.readthedocs.io/en/latest/appendix/sdcard.html)).
3. Put the card in the ZCU111's microSD slot, **J100**.
4. Set the boot-mode switch **SW6 to SD**: SW6[4:1] = **OFF, OFF, OFF, ON**
   (mode 1110, UG1271 Table 2-4). The factory setting is QSPI32:
   ON, ON, OFF, ON.
5. Connect Ethernet and power the board on. PYNQ boots in about a minute.

### 3b. Without touching the board

If nobody can get to the board, PYNQ can be written to the card that's
already in J100 over the J83 USB cable (JTAG) and Ethernet. It needs AMD's
`xsdb` (Vivado/Vitis) and takes hours. The procedure and its scripts are in
[`zcu111/pynq-sd-over-jtag/`](zcu111/pynq-sd-over-jtag/README.md).

## 4. Reach the board

### Serial console

The J83 USB connector is an FTDI chip with four channels: JTAG plus three
serial ports. On Windows they appear as three COM ports; **the first is the
PS UART** (boot messages and a Linux console, 115200 baud). PYNQ logs in
automatically as `xilinx` there.

### Network

PYNQ's `eth0` asks for a DHCP address and also has the fixed address
**192.168.2.99**. If your PC isn't on a 192.168.2.x network and you don't want
to change its settings, use the board's **IPv6 link-local address**. It needs
no configuration on either side. Find it on the serial console:

```sh
ip -6 addr show eth0          # inet6 fe80::20a:35ff:feXX:XXXX/64 scope link
```

It's built from the board's MAC address (00:0a:35:XX:XX:XX gives
fe80::20a:35ff:feXX:XXXX). Then from the PC (PowerShell or Git Bash), with
`%` followed by the PC's interface: the index on Windows (`Get-NetAdapter`
lists it), the name on Linux (`%eth0`):

```sh
ssh 'xilinx@fe80::20a:35ff:feXX:XXXX%5'
```

The password is `xilinx`; change it with `passwd`. To log in without a
password from Windows, where `ssh-copy-id` doesn't exist:

```powershell
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh 'xilinx@<board>' "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
```

Jupyter is at `http://localhost:9090` through an SSH tunnel:
`ssh -L 9090:localhost:9090 'xilinx@<board>'`.

Below, `<board>` stands for whichever address works for you.

## 5. Install uhd-rfsoc on the board

### 5.1 Copy the code

**Board with internet:** follow upstream's QUICK_START step 2 (`git clone` on
the board into `~/jupyter_notebooks/uhd-rfsoc`), but clone this fork if you
want the `zcu111/` scripts.

**Board without internet** (the usual case on a direct cable): clone this
repository on the PC and copy it over SSH, in bash (Git Bash on Windows):

```sh
git clone https://github.com/chandlerwstevenson/uhdrfsoc_set_up.git
cd uhdrfsoc_set_up
zcu111/deploy_to_board.sh 'xilinx@<board>'
```

[`deploy_to_board.sh`](zcu111/deploy_to_board.sh) copies `run_daemon.sh`,
`rfsoc/` and `zcu111/` into `~/jupyter_notebooks/uhd-rfsoc` on the board and
records the commit in `DEPLOYED_VERSION` there. It fixes two problems with
copying by hand:

- **Windows line endings.** Git for Windows checks files out with CRLF line
  endings, and bash scripts with CRLF fail on the board
  (`/usr/bin/env: 'bash\r'`). The script copies what git stores, with LF.
- **The board's clock.** Without internet PYNQ has no NTP, so its clock can
  be far off, and `tar` warns about timestamps in the future. The script
  uses `tar -m`.

Run it again after every `git pull`. It leaves the bitstreams and
`uhd_rfsoc.conf` on the board alone.

### 5.2 One-time board setup

On the board (asks for the sudo password):

```sh
cd ~/jupyter_notebooks/uhd-rfsoc
sudo rfsoc/setup_board.sh
```

It patches PYNQ's `xrfdc` library with the multi-tile sync (MTS) calls the
daemon needs, keeping the originals as `*.stock`, and creates
`rfsoc/server/uhd_rfsoc.conf`. Running it again is harmless.

### 5.3 Bitstreams

The prebuilt bitstreams are in the
[v1.1 release of uhd-rfsoc-bitstream](https://github.com/functions-lab/uhd-rfsoc-bitstream/releases).
For PYNQ 3.1 download `uhd-rfsoc-bitstreams-zcu111-pynq3.1.zip` (18 MB) and
`RELEASE_SHA256SUMS` on the PC. Pick the zip for your PYNQ version: there
are 2.7, 3.0 and 3.1 sets. Then check, unpack and copy:

```sh
sha256sum --ignore-missing -c RELEASE_SHA256SUMS       # the zip: OK
unzip uhd-rfsoc-bitstreams-zcu111-pynq3.1.zip -d zcu111-bits
(cd zcu111-bits && sha256sum -c SHA256SUMS)            # every file: OK
(cd zcu111-bits && tar -cf - *.bit *.hwh) \
    | ssh 'xilinx@<board>' 'tar -xmf - -C ~/jupyter_notebooks/uhd-rfsoc/rfsoc/server'
```

That's eight builds, 1, 2, 4 or 8 channels at a converter rate of 4000 or
3932.16 MS/s:

```
zcu111_v49_1ch_qsfp_f2_fs4000   zcu111_v49_1ch_qsfp_f2_fs3932p16
zcu111_v49_2ch_qsfp_f2_fs4000   zcu111_v49_2ch_qsfp_f2_fs3932p16
zcu111_v49_4ch_qsfp_f4_fs4000   zcu111_v49_4ch_qsfp_f4_fs3932p16
zcu111_v49_8ch_qsfp_f8_fs4000   zcu111_v49_8ch_qsfp_f8_fs3932p16
```

Upstream has two scripts for this: `rfsoc/get_bitstreams.sh` (downloads the
right set and copies it; written for a Linux PC) and
`rfsoc/push_bitstreams.sh` (copies a directory of them). The manual commands
above are what was used here.

### 5.4 Configure

Two settings in `rfsoc/server/uhd_rfsoc.conf` on the board:

```sh
cd ~/jupyter_notebooks/uhd-rfsoc
sed -i 's/^data_ip *=.*/data_ip  = 10.0.100.2/' rfsoc/server/uhd_rfsoc.conf
echo 'clock_source = internal' >> rfsoc/server/uhd_rfsoc.conf
```

- **`data_ip`** is the FPGA's address on the 100G link, on the same subnet
  as the host's 100G port (here 10.0.100.0/24, with the host at 10.0.100.1).
  Set it even before you have a host: the daemon refuses to start with the
  placeholder (`bad IPv4 address '<fpga-data-ip>'`).
- **`clock_source = internal`**: the ZCU111's clock chip (LMK04208) has no
  plan for an external reference yet, so it must use the board's own
  oscillator (see `uhd_rfsoc.conf.example`). Without this line, pass
  `--clock-source internal` to `run_daemon.sh`.

### 5.5 Start the daemon

On the board, in an interactive terminal: from the PC use `ssh -t`, so sudo
can ask for the password.

```sh
cd ~/jupyter_notebooks/uhd-rfsoc
./run_daemon.sh start          # returns once it serves (about 20 s)
./run_daemon.sh status         # running, and its last log lines
./run_daemon.sh log            # follow /tmp/uhd_daemon.log
./run_daemon.sh stop
```

When it's up, the log ends with a line like:

```
uhd_rfsoc.daemon: serving zcu111 (zcu111_v49_1ch_qsfp_f2_fs4000) serial=ZCU111-XXXXXX:
  control tcp/49710, discovery udp/49700, 1 channel(s) of {1,2,4,8}, tick_rate 2000000000 ...
```

Expected warnings on the ZCU111, because it is a Gen1 RFSoC: no clock
distribution readback (`GetClkDistribution`), no digital step attenuator
(the RX gain is fixed at 0), and no converter temperature readings (`n/a`).

The daemon doesn't start by itself after a reboot; run `./run_daemon.sh`
again.

## 6. Check the board without a host PC

### 6.1 Ask the daemon

[`zcu111/board_status.py`](zcu111/board_status.py) asks the running daemon
for its status and every sensor, over the control port. Run it on the board:

```sh
python3 ~/jupyter_notebooks/uhd-rfsoc/zcu111/board_status.py
```

A healthy board with no 100G link:

```
ping: OK pong
info:
    type=rfsoc
    product=zcu111
    fpga=zcu111_v49_1ch_qsfp_f2_fs4000
    rx_rates=2000000000,1966080000,1000000000,983040000,500000000,491520000
    channel_counts=1,2,4,8
    ...
sensors:
    cmac_aligned     false unaligned      <- no 100G link: expected
    adc_pll_locked   true locked
    dac_pll_locked   true locked
    ref_locked       true locked
    temp             n/a                  <- Gen1: expected
    pl_temp          n/a
    streaming        false idle
    refclk_khz       156254 kHz           <- 100G reference clock (Si570), want 156250
    usrclk_khz       322274 kHz           <- 100G MAC clock, want 322266
    pps_present      false absent
    mts_locked       true locked          <- multi-tile sync
```

The `*_locked` sensors must all be `true`.

### 6.2 Test the 100G link in loopback

The transceivers can loop their own output back into their input, inside
the chip. [`zcu111/loopback_test.sh`](zcu111/loopback_test.sh) uses that to
check the 100G MAC, its error correction and its clocks with no cable and no
host PC. On the board (sudo password once, about a minute):

```sh
~/jupyter_notebooks/uhd-rfsoc/zcu111/loopback_test.sh
```

It stops the daemon and runs upstream's
`rfsoc/server/bringup.py --link-only --loopback --no-refclk`. It then waits
3 s and watches the link for 12 s with
[`zcu111/watch_link.py`](zcu111/watch_link.py), which only reads registers.
Finally it restarts the daemon, which turns loopback off again. A pass looks
like this:

```
== link watch (read-only, 12 s)
watching the link for 12 s (zcu111_v49_1ch_qsfp_f2_fs4000.bit, cmac ctl 0x0001f002)
  t=  0.0s aligned=1 usrclk=322274 kHz 0x0807ffff rx_aligned=1 ... tx_enabled=1 rsfec_am_lock[0..3]=1111 ...
  ...
  t= 11.0s aligned=1 usrclk=322275 kHz 0x0807ffff rx_aligned=1 ... tx_enabled=1 rsfec_am_lock[0..3]=1111 ...
aligned in 12/12 readings; last 8: STABLE
== watch result: rc=0 (0 = stable)
```

Two things to know:

- **Ignore the bring-up's own last snapshot.** `bringup.py` reports
  `rx aligned: YES`, but its final status block may show `rx_aligned=0`
  with `usr_rx_reset=1` and a low user clock. That reading is taken while
  the link is still resetting. The watch after 3 s is the real result.
- **`--no-refclk` is required on the ZCU111.** Without it, `bringup.py`
  tries to program an 8A34001 clock chip, which the ZCU111 doesn't have
  (its 100G reference is the Si570, already at 156.25 MHz at power-up).
  `bringup.py --status` reads that chip too, so on the ZCU111 use
  `board_status.py` and `watch_link.py` instead.

A pass shows the FPGA side of the link works. It doesn't test the SFP28
cages, the cable or a host card, and no packets are sent.

## 7. Set up the host PC

When you have the hardware from [section 2](#for-streaming-section-7):

1. **Cables.** The breakout's QSFP28 end goes into a ConnectX port. Its four
   SFP28 ends go into the ZCU111's SFP0 to SFP3, legs 1 to 4 in order. Then
   connect the host's normal Ethernet port, the board's Ethernet and your
   laptop to the switch.
2. **Addresses.** Give the host's 1 GbE port an address next to the board's,
   for example `192.168.2.10/24`, unless your LAN's DHCP serves both. The
   100G port gets `10.0.100.1/24` in the next step. The board's `data_ip`
   is `10.0.100.2`.
3. **Software** (upstream QUICK_START step 3, on Ubuntu 24.04):

   ```sh
   git clone https://github.com/chandlerwstevenson/uhdrfsoc_set_up.git && cd uhdrfsoc_set_up
   sudo apt install libuhd-dev uhd-host python3-uhd libboost-dev gnuradio \
       dpdk libdpdk-dev rdma-core ibverbs-providers cmake g++ pkg-config
   sudo host/setup_cx5.sh <100g-iface> 10.0.100.1/24   # 100G, RS-FEC, MTU 9000, address
   sudo host/setup_dpdk.sh <100g-iface> --install      # hugepages, driver checks
   sudo nmcli device set <100g-iface> managed no       # keep NetworkManager off the port
   cmake -S host -B host/build -DCMAKE_BUILD_TYPE=Release
   cmake --build host/build -j && sudo cmake --install host/build
   ```

   `<100g-iface>` is the ConnectX port's name in `ip link`.

4. **First run**, with the daemon serving on the board:

   ```sh
   uhd_find_devices --args type=rfsoc                                   # no root needed
   uhd-rfsoc uhd_usrp_probe --args type=rfsoc,addr=192.168.2.99,channels=1
   uhd-rfsoc benchmark_rate --args type=rfsoc,addr=192.168.2.99,channels=1 --rx_rate 500e6 --tx_rate 500e6
   ```

   The `uhd-rfsoc` wrapper runs UHD programs with sudo, because DPDK needs
   root. Start at a low rate and work up.

Rates on the ZCU111: each converter rate gives three per-channel rates
(decimation 2, 4 or 8), so 2000, 1000 and 500 MS/s at 4000 MS/s, and 1966.08,
983.04 and 491.52 MS/s at 3932.16 MS/s. The 100G link carries
*channels x rate x bits per sample*, at most 100 Gb/s. One channel at 2000 MS/s
in 16-bit `sc16` is 64 Gb/s and fits. Eight channels at 500 MS/s is 128 Gb/s
in `sc16`, which doesn't fit, but 64 Gb/s in 8-bit `otw=sc8`, which does.
The daemon refuses combinations that don't fit. More in upstream's
[README](README.md#sampling-rate-options) and [host/README.md](host/README.md).

## 8. Troubleshooting

| symptom | cause | fix |
|---|---|---|
| `/usr/bin/env: 'bash\r': No such file or directory` on the board | scripts copied with Windows (CRLF) line endings | copy with `zcu111/deploy_to_board.sh`, or `git -c core.autocrlf=false archive` |
| `tar: ... time stamp ... in the future` | the board's clock is wrong (no NTP) | `tar -m` (the scripts here do this) |
| daemon exits: `bad IPv4 address '<fpga-data-ip>'` | `data_ip` still the placeholder | [section 5.4](#54-configure) |
| sudo password prompt is skipped or the command is cut off | no terminal for sudo | run over `ssh -t`, or in an interactive login |
| PYNQ's clock library complains about the board type | `BOARD` isn't set in non-interactive SSH sessions | run in a login shell, or prefix `BOARD=ZCU111` (the scripts here do) |
| loopback: `rx aligned: YES`, then an unaligned final status | the final status is read mid-reset | read the watch result ([section 6.2](#62-test-the-100g-link-in-loopback)) |
| `refusing: no v49 build loaded` from `watch_link.py` | no uhd-rfsoc bitstream loaded | start the daemon once, which loads one, then rerun |
| `claim: ERR claimed` from `board_status.py` | a UHD application holds the board | close it, or wait |
| Gen1 warnings at daemon start (clock distribution, no DSA, temperatures `n/a`) | the ZCU111 lacks those features | nothing; expected |

## 9. What was tested

On one ZCU111 with PYNQ v3.1.1, uhd-rfsoc v1.1 (`919fa70`) and the v1.1
bitstreams for PYNQ 3.1, 6 to 7 December 2026, without a host PC:

| check | result |
|---|---|
| clocks | LMK04208 (320 MHz plan) and LMX2594s (4000 MHz) programmed and locked |
| converters | all 6 tiles up (state 15); decimation/interpolation 2 read back |
| multi-tile sync | locked on the first attempt (DAC tiles 0b0011, ADC tiles 0b1111) |
| 100G clocks | GT reference (Si570) 156.254 MHz; MAC user clock 322.275 MHz |
| daemon | serves the 1-channel 4000 MS/s build; every `*_locked` sensor true |
| 100G loopback | aligned in 12 of 12 readings, all 4 error-correction lanes locked, no faults |

Not tested yet: streaming to a host (no 100G card or cable yet), the other
seven builds, RF performance, and the SFP28 cages with a real cable.

Upstream reports the ZCU111 "tested on a board" at 4000 and 3932.16 MS/s
with 1, 2, 4 and 8 channels over the 100G link
([fpga/boards/zcu111/AGENTS.md](fpga/boards/zcu111/AGENTS.md)).

## 10. References

- uhd-rfsoc: <https://github.com/functions-lab/uhd-rfsoc>, and its paper,
  "uhd-rfsoc: Bringing Off-the-Shelf RFSoC Boards to Unmodified UHD
  Applications", [arXiv:2611.17723](https://arxiv.org/abs/2611.17723)
  (test setup in its Section 4)
- prebuilt bitstreams: <https://github.com/functions-lab/uhd-rfsoc-bitstream>
- ZCU111 user guide: AMD UG1271 (boot modes Table 2-4; SFP28 cages and
  jumpers in Chapter 3)
- PYNQ: <https://www.pynq.io>; SD card images:
  <https://pynq.readthedocs.io/en/latest/appendix/sdcard.html>

The code in this repository is under upstream's license (GPL-3.0-or-later,
[LICENSE](LICENSE)), including the scripts in `zcu111/`.
