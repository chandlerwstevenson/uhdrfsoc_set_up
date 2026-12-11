"""Copy one file off the board's SD card to the laptop, read-only, without network.

U-Boot (stopped at its prompt on COM8) loads the file into DDR with fatload; xsdb reads that
DDR range out over JTAG; U-Boot's crc32 checks the copy. JTAG reads are occasionally corrupt,
so any 1 MiB block whose CRC differs from U-Boot's is read again (up to 3 tries).

  python -I backup_card_file.py <path on card> <local out file> [--port COM8] [--log FILE]

xsdb is taken from the XSDB environment variable (default: Vivado 2026.2's xsdb.bat
under C:\\AMDDesignTools); hw_server must already be running on tcp:127.0.0.1:3121.
"""
import argparse
import os
import re
import subprocess
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import uart  # noqa: E402

XSDB = os.environ.get("XSDB", r"C:\AMDDesignTools\2026.2\Vivado\bin\xsdb.bat")
DUMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dump_ram.tcl")
ADDR = 0x10000000
MIB = 1 << 20


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def uboot_crc(p, addr, n):
    out = uart.run_cmd(p, f"crc32 {addr:x} {n:x}")
    m = re.search(r"==> ([0-9a-f]{8})", out)
    if not m:
        raise RuntimeError(f"crc32 gave: {out!r}")
    return int(m.group(1), 16)


def jtag_read(addr, n, path):
    r = subprocess.run(["cmd", "/c", XSDB, DUMP, f"0x{addr:x}", str(n), path.replace("\\", "/")],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(path):
        raise RuntimeError(f"xsdb failed: {r.stdout[-500:]} {r.stderr[-500:]}")
    with open(path, "rb") as f:
        data = f.read()[:n]
    os.remove(path)
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("card_path")
    ap.add_argument("out")
    ap.add_argument("--port", default="COM8")
    ap.add_argument("--log")
    a = ap.parse_args()
    p = uart.Port(a.port, log=a.log)
    try:
        p.write(b"\x03")
        p.write(b"\r")
        p.read_until(uart.UBOOT_PROMPT, 5)
        out = uart.run_cmd(p, f"fatload mmc 0:1 {ADDR:x} {a.card_path}", timeout=60)
        m = re.search(r"(\d+) bytes read", out)
        if not m:
            raise RuntimeError(f"fatload gave: {out!r}")
        size = int(m.group(1))
        want = uboot_crc(p, ADDR, size)
        print(f"{a.card_path}: {size} bytes, U-Boot crc32 {want:08x}", flush=True)
        data = bytearray(jtag_read(ADDR, size, a.out + ".raw"))
        for attempt in range(3):
            if crc(data) == want:
                break
            bad = [i for i in range(0, size, MIB)
                   if crc(data[i:i + MIB]) != uboot_crc(p, ADDR + i, min(MIB, size - i))]
            print(f"  whole-file CRC differs; re-reading {len(bad)} block(s): "
                  + " ".join(f"{ADDR + i:x}" for i in bad), flush=True)
            for i in bad:
                n = min(MIB, size - i)
                data[i:i + n] = jtag_read(ADDR + i, n, a.out + ".raw")
        got = crc(data)
        if got != want:
            print(f"  FAILED: copy crc32 {got:08x} != {want:08x}; nothing saved")
            return 1
        with open(a.out, "wb") as f:
            f.write(data)
        print(f"  saved {a.out} (crc32 {got:08x}, verified)")
        return 0
    finally:
        p.close()


if __name__ == "__main__":
    sys.exit(main())
