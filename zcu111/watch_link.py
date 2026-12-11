#!/usr/bin/env python3
"""Read-only watch of the 100G CMAC link status, once a second for N seconds.

  sudo env BOARD=ZCU111 XILINX_XRT=/usr /usr/local/share/pynq-venv/bin/python3 \
      zcu111/watch_link.py [seconds]

Run as root on the board, in its copy of this repository, after the link was
brought up (zcu111/loopback_test.sh does this for you). Reads the CMAC status
and clock registers only; refuses unless PYNQ says a <board>_v49_<N>ch_qsfp
build is loaded. Exit 0 = stable: the last 8 readings were all aligned."""
import logging
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "rfsoc", "server"))
logging.basicConfig(level=logging.ERROR)
from pynq import PL  # noqa: E402

bit = str(PL.bitfile_name or "")
if not re.search(r"_v49_[0-9]+ch_qsfp", bit):
    print("refusing: no v49 build loaded:", bit or "<none>")
    sys.exit(2)
import eth100g as E  # noqa: E402

eth = E.Eth100G(None)
secs = float(sys.argv[1]) if len(sys.argv) > 1 else 12.0
print(f"watching the link for {secs:g} s ({os.path.basename(bit)}, cmac ctl 0x{eth.cmac_ctl():08x})")
seen = []
t0 = time.monotonic()
while time.monotonic() - t0 < secs:
    al = bool(eth.cmac_aligned())
    seen.append(al)
    print(f"  t={time.monotonic() - t0:5.1f}s aligned={int(al)} usrclk={eth.usrclk_khz()} kHz "
          f"{E.format_cmac_status(eth.cmac_status())}", flush=True)
    time.sleep(1.0)
tail = seen[-8:]
stable = len(tail) == 8 and all(tail)
verdict = "STABLE" if stable else "NOT stable"
print(f"aligned in {sum(seen)}/{len(seen)} readings; last {len(tail)}: {verdict}")
sys.exit(0 if stable else 1)
