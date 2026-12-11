"""Read-only TFTP server (stdlib only) that serves an SD image to U-Boot in chunks.

  python -I tftp_chunks.py --img IMG --chunk-mib 256 [--bind 192.168.1.1] [--allow 192.168.1.10]
                           [--dir DIR] [--port 69]

Serves, read-only (write requests are refused):
  chunk_NNN.bin  bytes [NNN*chunk, (NNN+1)*chunk) of IMG (last one shorter)
  <name>         a plain file directly inside --dir (no subpaths), if --dir is given
Only answers --allow (the board) and only listens on --bind (the wired adapter).
Supports the blksize, tsize, timeout and windowsize options (RFC 2347/2348/2349/7440),
and block-number rollover past 65535.
"""
import argparse
import os
import re
import socket
import struct
import sys
import threading
import time

RRQ, WRQ, DATA, ACK, ERROR, OACK = 1, 2, 3, 4, 5, 6


def err(sock, addr, code, msg):
    sock.sendto(struct.pack("!HH", ERROR, code) + msg.encode() + b"\0", addr)


class Source:
    def __init__(self, a):
        self.img, self.chunk, self.dir = a.img, a.chunk_mib * 2**20, a.dir
        self.size = os.path.getsize(self.img)
        self.count = (self.size + self.chunk - 1) // self.chunk

    def open(self, name):
        """Return (path, offset, length) or None."""
        m = re.fullmatch(r"chunk_(\d{3})\.bin", name)
        if m:
            i = int(m.group(1))
            if i >= self.count:
                return None
            off = i * self.chunk
            return self.img, off, min(self.chunk, self.size - off)
        if self.dir and re.fullmatch(r"[A-Za-z0-9._-]+", name):
            p = os.path.join(self.dir, name)
            if os.path.isfile(p):
                return p, 0, os.path.getsize(p)
        return None


def serve(src, req, addr, bind_ip):
    parts = req[2:].split(b"\0")
    name = parts[0].decode("ascii", "replace")
    opts = {}
    for k, v in zip(parts[2::2], parts[3::2]):
        if k:
            opts[k.decode().lower()] = v.decode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((bind_ip, 0))
    found = src.open(name)
    if not found:
        err(s, addr, 1, "file not found")
        print(f"[{addr[0]}] RRQ {name}: not found", flush=True)
        return
    path, off, length = found
    blksize, timeout, window, oack = 512, 1.0, 1, {}
    if "blksize" in opts:
        blksize = max(8, min(int(opts["blksize"]), 65464))
        oack["blksize"] = str(blksize)
    if "timeout" in opts:
        timeout = max(1, min(int(opts["timeout"]), 255))
        oack["timeout"] = str(timeout)
    if "tsize" in opts:
        oack["tsize"] = str(length)
    if "windowsize" in opts:
        window = max(1, min(int(opts["windowsize"]), 64))
        oack["windowsize"] = str(window)
    s.settimeout(timeout)
    nblocks = length // blksize + 1  # a short (possibly empty) final block ends the transfer
    f = open(path, "rb")

    def block(i):  # i: 1-based absolute block index
        f.seek(off + (i - 1) * blksize)
        n = min(blksize, length - (i - 1) * blksize)
        return struct.pack("!HH", DATA, i & 0xFFFF) + (f.read(n) if n > 0 else b"")

    t0 = time.time()
    try:
        if oack:
            pkt = struct.pack("!H", OACK) + b"".join(k.encode() + b"\0" + v.encode() + b"\0" for k, v in oack.items())
            for _ in range(10):
                s.sendto(pkt, addr)
                try:
                    d, a2 = s.recvfrom(1024)
                except (socket.timeout, ConnectionResetError):  # Windows reports ICMP unreachable as a reset
                    continue
                if a2 == addr and d[:4] == struct.pack("!HH", ACK, 0):
                    break
                if a2 == addr and struct.unpack("!H", d[:2])[0] == ERROR:
                    print(f"[{addr[0]}] {name}: client refused OACK", flush=True)
                    return
            else:
                print(f"[{addr[0]}] {name}: no ACK for OACK", flush=True)
                return
        acked, sent, retries = 0, 0, 0
        while acked < nblocks:
            while sent < min(acked + window, nblocks):  # fill the window with new blocks only
                sent += 1
                s.sendto(block(sent), addr)
            try:
                d, a2 = s.recvfrom(1024)
            except (socket.timeout, ConnectionResetError):  # Windows reports ICMP unreachable as a reset
                retries += 1
                if retries > 10:
                    print(f"[{addr[0]}] {name}: timed out at block {acked + 1}/{nblocks}", flush=True)
                    return
                sent = acked  # resend the window after the last acknowledged block
                continue
            if a2 != addr or len(d) < 4:
                continue
            op, num = struct.unpack("!HH", d[:4])
            if op == ERROR:
                msg = d[4:].rstrip(b"\x00")
                print(f"[{addr[0]}] {name}: client error {msg!r}", flush=True)
                return
            if op != ACK:
                continue
            # map the 16-bit ACK onto blocks in flight; stale/duplicate ACKs are ignored
            # (no resend on them, which avoids the Sorcerer's Apprentice problem)
            for i in range(sent, acked, -1):
                if i & 0xFFFF == num:
                    acked, retries = i, 0
                    if acked < sent:  # client acked part of the window: it lost what followed
                        sent = acked
                    break
        dt = time.time() - t0
        print(f"[{addr[0]}] {name}: {length:,} B in {dt:.1f} s ({length / dt / 1e6:.1f} MB/s, "
              f"blksize {blksize}, window {window})", flush=True)
    finally:
        f.close()
        s.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--img", required=True)
    ap.add_argument("--chunk-mib", type=int, default=256)
    ap.add_argument("--dir")
    ap.add_argument("--bind", default="192.168.1.1")
    ap.add_argument("--allow", default="192.168.1.10")
    ap.add_argument("--port", type=int, default=69)
    a = ap.parse_args()
    src = Source(a)
    ls = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ls.bind((a.bind, a.port))
    print(f"TFTP on {a.bind}:{a.port} for {a.allow}: {src.count} chunks of {a.chunk_mib} MiB "
          f"from {a.img} ({src.size:,} B)" + (f", files from {a.dir}" if a.dir else ""), flush=True)
    while True:
        req, addr = ls.recvfrom(2048)
        if addr[0] != a.allow or len(req) < 4:
            continue
        op = struct.unpack("!H", req[:2])[0]
        if op == WRQ:
            err(ls, addr, 2, "read-only server")
            continue
        if op == RRQ:
            threading.Thread(target=serve, args=(src, req, addr, a.bind), daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
