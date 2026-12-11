"""Write the SD image to the card from U-Boot, chunk by chunk, verifying every chunk twice.

  python -I sd_write.py --chunks IMG.chunks.txt [--port COM8] [--log FILE] [--start N] [--dry-run]

Prerequisites (done by hand, once, at the U-Boot prompt):
  - tftp_chunks.py running on the laptop, serving the same image and chunk size
  - setenv ipaddr/serverip/netmask, and `mmc dev <n>` selecting the SD card
For each chunk: tftpboot -> CRC32 must match the laptop's -> mmc write ->
mmc read back -> CRC32 must match again. Stops at the first mismatch or error;
rerun with --start N to resume from chunk N.
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # uart.py sits next to this file (python -I drops it)
import uart  # noqa: E402

LOAD, CHECK = 0x10000000, 0x20000000  # 256 MiB each, well below U-Boot's relocated copy
# U-Boot's SDHCI driver gives each transfer (up to 65535 blocks) only ~10 s; one 32 MiB write
# stalled past that on the first try, so card I/O goes in 8 MiB pieces, each retried after a rescan.
PIECE = 0x4000  # blocks (8 MiB)
TRIES = 3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", required=True)
    ap.add_argument("--port", default="COM8")
    ap.add_argument("--log")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    chunk_bytes, rows = None, []
    for line in open(a.chunks):
        if line.startswith("# chunk_bytes="):
            chunk_bytes = int(line.split()[1].split("=")[1])
        elif line.strip() and not line.startswith("#"):
            i, off, ln, crc = line.split()
            rows.append((int(i), int(off), int(ln), crc.lower()))
    assert chunk_bytes and chunk_bytes <= CHECK - LOAD, "chunk too large for the load window"
    assert all(off % 512 == 0 and ln % 512 == 0 for _, off, ln, _ in rows), "chunks must be 512-byte aligned"

    p = None if a.dry_run else uart.Port(a.port, log=a.log)

    def run(cmd, timeout=30):
        if a.dry_run:
            print(f"  {cmd}")
            return ""
        return uart.run_cmd(p, cmd, timeout=timeout)

    def crc_of(addr, ln):
        out = run(f"crc32 {addr:x} {ln:x}", timeout=120)
        m = re.search(r"==>\s*([0-9a-fA-F]{8})", out)
        return m.group(1).lower() if m else None

    def mmc(op, addr, blk, cnt):
        """mmc write/read in PIECE-block pieces; a failed piece is retried after `mmc rescan`."""
        ok = "written: OK" if op == "write" else "read: OK"
        for k in range(0, cnt, PIECE):
            n = min(PIECE, cnt - k)
            cmd = f"mmc {op} {addr + k * 512:x} {blk + k:x} {n:x}"
            for t in range(TRIES):
                out = run(cmd, timeout=120)
                if a.dry_run or ok in out:
                    break
                print(f"  try {t + 1}/{TRIES} of '{cmd}' failed: {out.strip().splitlines()[-1:]}", flush=True)
                run("mmc rescan")
                run("mmc dev 0")
            else:
                sys.exit(f"  mmc {op} failed {TRIES} times:\n{out}")

    try:
        if p:
            p.write(b"\r")
            p.read_until(uart.UBOOT_PROMPT, 5)
        t_all = time.time()
        for i, off, ln, crc in rows[a.start:]:
            t0 = time.time()
            blk, cnt = off // 512, ln // 512
            print(f"chunk {i:03d}/{len(rows) - 1}: {ln / 2**20:.0f} MiB -> card blocks 0x{blk:x}+0x{cnt:x}", flush=True)
            out = run(f"tftpboot {LOAD:x} chunk_{i:03d}.bin", timeout=600)
            m = re.search(r"Bytes transferred = (\d+)", out)
            if not a.dry_run and (not m or int(m.group(1)) != ln):
                sys.exit(f"  tftpboot failed:\n{out}")
            got = crc_of(LOAD, ln)
            if not a.dry_run and got != crc:
                sys.exit(f"  received data CRC {got} != expected {crc}; nothing written for this chunk")
            mmc("write", LOAD, blk, cnt)
            mmc("read", CHECK, blk, cnt)
            got = crc_of(CHECK, ln)
            if not a.dry_run and got != crc:
                sys.exit(f"  READ-BACK CRC {got} != expected {crc}: the card did not store chunk {i} correctly")
            if not a.dry_run:
                print(f"  ok, crc {crc}, {time.time() - t0:.0f} s", flush=True)
        if not a.dry_run:
            print(f"all chunks written and verified in {(time.time() - t_all) / 60:.1f} min")
    finally:
        if p:
            p.close()


if __name__ == "__main__":
    main()
