# Write PYNQ to the ZCU111's SD card without touching the board

Use this when the board can't be reached by hand: no taking the card out, no
changing the SW6 boot switch, no power cycle, no new cables. Everything goes
over the two cables that are usually already there:

- the **J83 USB** cable (an FTDI FT4232H: channel A is JTAG, channels B/C/D
  show up as three COM ports; the first of them is the PS UART, where U-Boot
  and Linux print), and
- the **Ethernet** cable between the board and the PC.

If you can reach the board, don't use this: write the card in a card reader
with balenaEtcher instead ([SETUP_GUIDE.md](../../SETUP_GUIDE.md), step 3a).
This route takes hours and needs care.

How it works: JTAG loads PYNQ's own boot pieces (PMU firmware, FSBL, ATF,
device tree, U-Boot) into RAM and starts U-Boot, without reading the card.
U-Boot then fetches the PYNQ image from the PC over TFTP in 256 MiB chunks and
writes each chunk to the card, checking a CRC32 of every chunk before and
after the write. Finally the board is reset into SD boot once, over JTAG.

Tested on 2026-12-02 on one ZCU111: PYNQ v3.1.1 (9.65 GB image) written and
verified chunk by chunk; the board then booted PYNQ Linux 6.6 from the card.

## What you need on the PC (Windows)

- **AMD `xsdb` and `hw_server`**, from Vivado/Vitis (2026.2 was used). Start
  `hw_server -s tcp:127.0.0.1:3121` first, bound to loopback so Windows
  doesn't prompt for a firewall rule for it. The on-board FTDI JTAG works with
  the driver Vivado installs.
- **Python 3** (standard library only). The serial-port code in `uart.py` uses
  Win32 calls through ctypes, so it runs on Windows only.
- **The PYNQ image** for the ZCU111, e.g.
  `https://download.amd.com/opendownload/pynq/zcu111_v3.1.1.zip` (2.2 GB zip,
  9.65 GB image).
- **A static address on the PC's wired adapter** on a subnet U-Boot can use,
  e.g. PC 192.168.1.1 and board 192.168.1.10 (the defaults below), and an
  inbound Windows Firewall rule allowing UDP port 69 from the board's address
  to the PC's (TFTP). Remove the rule when you're done.
- An SD card that is at least as large as the image (`mmc info` in step 3
  shows its size).

## Steps

Run from this folder. `COM8` is the PS UART on the PC used here: use yours
(`--port`).

| step | command | what it touches |
|---|---|---|
| 0. split the image | `python -I tools\extract_boot.py zcu111_v3.1.1.zip boot zcu111_v3.1.1.img` | nothing on the board; writes `boot\`, the `.img` and `.img.chunks.txt` |
| 1. read the boot switch | `xsdb tools\read_bootmode.tcl` | nothing (reads registers) |
| 2. catch U-Boot | `python -I tools\uart.py catch --log uboot.log` (leave it running) | nothing |
| 3. JTAG-boot U-Boot | `xsdb tools\jtag_boot_uboot.tcl boot` | **resets the board**; RAM only |
| 4. look at the card | `python -I tools\uart.py cmd "mmc list" "mmc dev 0" "mmc info" "mmc part"` | nothing |
| 5. serve the image | `python -I tools\tftp_chunks.py --img zcu111_v3.1.1.img --chunk-mib 256` (leave it running) | nothing on the board |
| 6. U-Boot network | `python -I tools\uart.py cmd "setenv ipaddr 192.168.1.10" "setenv serverip 192.168.1.1" "setenv netmask 255.255.255.0" "setenv tftpblocksize 1468" "setenv tftpwindowsize 16"` | U-Boot's RAM environment |
| 7. write the card | `python -I tools\sd_write.py --chunks zcu111_v3.1.1.img.chunks.txt` (`--start N` resumes at chunk N) | **overwrites the whole SD card** |
| 8. boot PYNQ | `xsdb tools\boot_from_sd_once.tcl` | resets the board into SD boot, this once |

Step 1 tells you whether the board will boot the card on its own later. SW6
set to SD reads as boot mode `SD1-LS` (1110). If SW6 is still on the factory
QSPI setting, the board goes back to its old firmware after every power loss.
Then rerun step 8 (no rewrite needed), or have someone set SW6 to SD:
SW6[4:1] = OFF, OFF, OFF, ON.

Optional: save files from the old card first with
`python -I tools\backup_card_file.py <file on card> <local copy>` (U-Boot
`fatload` plus a JTAG memory read, CRC-checked; set `XSDB` to your xsdb.bat).
It runs between steps 4 and 7.

## Lessons from the run

- **U-Boot's SD driver gives each transfer about 10 s.** Large `mmc write`s
  time out, so `sd_write.py` writes each chunk in 8 MiB pieces.
- **JTAG memory reads are occasionally corrupt.** `backup_card_file.py`
  re-reads any 1 MiB block whose CRC doesn't match U-Boot's.
- **The CPU stays caught after the reset in step 8.** With hw_server
  attached, `rst -system` leaves Cortex-A53 #0 in "Reset Catch". The script
  resumes it; `xsdb tools\boot_status.tcl` (read-only) shows the target
  states and the boot ROM's error registers, and `tools\resume_a53.tcl`
  resumes the CPU by hand.
- **Interrupt autoboot.** Start `uart.py catch` before step 3, so it can stop
  U-Boot's autoboot; otherwise U-Boot boots the old card contents.
- **Pick the right SD boot mode.** The ZynqMP has several (SD0, SD1, SD1
  with level shifter). On the ZCU111 the card slot (J100) is SD1 with a level
  shifter, boot mode 1110, and `boot_from_sd_once.tcl` selects exactly that.
  In U-Boot the slot was `mmc dev 0` (controller mmc@ff170000).

## The tools

| file | what it does |
|---|---|
| `tools/extract_boot.py` | splits PYNQ's BOOT.BIN into raw load images (with load addresses and CRCs) and writes the `.img` plus per-chunk CRC32s |
| `tools/read_bootmode.tcl` | read-only: JTAG targets and the boot-mode registers |
| `tools/jtag_boot_uboot.tcl` | loads PMU firmware, FSBL, ATF, DTB and U-Boot into RAM and runs them (AMD's JTAG boot flow) |
| `tools/uart.py` | serial console driver: `catch` (stop autoboot), `cmd` (run U-Boot commands), `listen` |
| `tools/tftp_chunks.py` | read-only TFTP server for the image chunks; answers only the board's address, on the wired adapter |
| `tools/sd_write.py` | per chunk: tftpboot, CRC check, mmc write, read back, CRC check again |
| `tools/boot_from_sd_once.tcl` | sets the one-time boot mode to SD and resets |
| `tools/boot_status.tcl`, `tools/resume_a53.tcl` | read-only status, and resume after a reset catch |
| `tools/dump_ram.tcl`, `tools/backup_card_file.py` | copy a file off the card over JTAG |

Read each script before you run it. The ones marked "resets" or "overwrites"
in the table above do exactly that.
