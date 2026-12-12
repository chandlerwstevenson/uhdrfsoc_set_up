#!/usr/bin/env python3
"""pc_client.py -- laptop side of the ZCU111 play-and-capture setup.

Standard library only (no numpy needed). Talks to pc_server.py on the board
through an SSH tunnel, 127.0.0.1:49800 by default:

    ssh -N -L 127.0.0.1:49800:127.0.0.1:49800 xilinx@<board>

Commands:
    python pc_client.py info
    python pc_client.py config --tx-mhz 1000 --rx-mhz 1000 [--dac-mask 0xF]
    python pc_client.py tone [--offset-mhz 10] [--amp 0.5] [--rx 65536] [--out tone]
    python pc_client.py run --tx wave.iq [--loop] [--rx 65536] [--out capture]
    python pc_client.py smoke        # quick end-to-end check, PASS/FAIL
    python pc_client.py quit

Sample files (.iq): complex int16, interleaved I, Q, little-endian, at
512 MS/s; at most 262144 samples each way. In numpy:
    d = np.fromfile("capture.iq", "<i2").reshape(-1, 2); x = d[:, 0] + 1j * d[:, 1]
Every capture also writes a .json next to it with the settings and status.
"""
import argparse
import array
import cmath
import json
import math
import socket
import struct
import sys

RATE_MSPS = 512.0
MAX_SAMPLES = 262144


class Client:
    def __init__(self, host, port, timeout=30.0):
        try:
            self.sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            sys.exit(f"cannot connect to {host}:{port} ({e}). Is the SSH tunnel open "
                     "and pc_server.py running on the board?")
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(min(n - len(buf), 1 << 20))
            if not chunk:
                raise ConnectionError("server closed the connection")
            buf += chunk
        return bytes(buf)

    def request(self, hdr, payload=b""):
        body = json.dumps(dict(hdr, nbytes=len(payload))).encode()
        self.sock.sendall(struct.pack(">I", len(body)) + body + payload)
        (n,) = struct.unpack(">I", self._recv_exact(4))
        reply = json.loads(self._recv_exact(n))
        data = self._recv_exact(reply.get("nbytes", 0)) if reply.get("nbytes") else b""
        if not reply.get("ok"):
            sys.exit(f"server error: {reply.get('error')}")
        return reply, data


def tone_waveform(offset_mhz, amp, n):
    """A complex tone of n samples that wraps seamlessly (whole cycles)."""
    k = round(offset_mhz * n / RATE_MSPS)
    f = k * RATE_MSPS / n
    a = int(amp * 32767)
    w = array.array("h")
    for i in range(n):
        ph = 2 * math.pi * k * i / n
        w.append(int(round(a * math.cos(ph))))
        w.append(int(round(a * math.sin(ph))))
    if sys.byteorder != "little":
        w.byteswap()
    return w.tobytes(), f


def to_complex(data):
    s = array.array("h")
    s.frombytes(data)
    if sys.byteorder != "little":
        s.byteswap()
    return s


def dft_bin(s, f_mhz):
    """Complex amplitude of the component at f_mhz in a capture, relative
    to a full-scale complex tone (single DFT bin, no window)."""
    n = len(s) // 2
    rot = cmath.exp(-2j * math.pi * f_mhz / RATE_MSPS)
    p, acc = 1 + 0j, 0j
    for i in range(n):
        acc += complex(s[2 * i], s[2 * i + 1]) * p
        p *= rot
    return acc / n / 32768.0


def db(amplitude):
    return 20 * math.log10(abs(amplitude)) if abs(amplitude) > 0 else -300.0


def bin_dbfs(s, f_mhz):
    return db(dft_bin(s, f_mhz))


def floor_dbfs(s, avoid_mhz, nbins=40):
    """Median single-bin level away from the given frequencies and DC."""
    offs = [RATE_MSPS * (j + 0.5) / nbins - RATE_MSPS / 2 for j in range(nbins)]
    offs = [o for o in offs if min(abs(o - a) for a in list(avoid_mhz) + [0.0]) > 2.0]
    return sorted(bin_dbfs(s, o) for o in offs)[len(offs) // 2], len(offs)


def save(prefix, data, meta):
    with open(prefix + ".iq", "wb") as f:
        f.write(data)
    with open(prefix + ".json", "w") as f:
        json.dump(meta, f, indent=1)
    print(f"wrote {prefix}.iq ({len(data) // 4} samples) and {prefix}.json")


def print_status(reply):
    st = reply["status"]
    flags = [k for k in ("dac_stall", "adc_gap", "tx_len_clamped", "rx_len_clamped") if st.get(k)]
    print(f"run {st['runs']}: {reply['rx_samples']} samples captured, {reply['tx_samples']} played"
          f"{' (looped)' if reply['loop'] else ''}; MMCM locked {st['mmcm_locked']}, "
          f"ADC valid {st['adc_valid']}, DAC ready {st['dac_ready']}"
          + (f"; FLAGS {flags}" if flags else ""))


def smoke(cl, offset_mhz=10.0, rx=32768):
    """Quick end-to-end check of the board, the design and the link.
    Returns True when nothing failed (warnings allowed)."""
    tally = {"PASS": 0, "WARN": 0, "FAIL": 0}

    def check(name, ok, detail="", warn_only=False):
        tag = "PASS" if ok else ("WARN" if warn_only else "FAIL")
        tally[tag] += 1
        print(f"[{tag}] {name}" + (f": {detail}" if detail else ""))
        return ok

    info, _ = cl.request({"cmd": "info"})
    mock = bool(info.get("mock"))
    st = info["status"]
    check("server answers", True, f"{'MOCK board (no hardware)' if mock else 'hardware'}, "
          f"{info['rate_msps']:g} MS/s, up to {info['max_samples']} samples, "
          f"DAC NCO {info['tx_mhz']:g} MHz, ADC NCO {info['rx_mhz']:g} MHz")
    if not mock:
        t = info["tiles"]
        check("converter tiles powered up", t["adc_tile"]["power_up"] == 1 and t["dac_tile"]["power_up"] == 1,
              f"ADC tile {t['adc_tile']}, DAC tile {t['dac_tile']}")
    check("fabric clock locked", st["mmcm_locked"])
    check("ADC is streaming", st["adc_valid"])
    check("DAC is taking data", st["dac_ready"])

    # 1. record only: is the ADC alive and not clipping?
    r, d = cl.request({"cmd": "run", "rx_samples": 4096})
    s = to_complex(d)
    check("record-only run returns the right length", r["rx_samples"] == 4096 and len(d) == 4096 * 4,
          f"{len(d) // 4} samples")
    distinct = len(set(s))
    peak = max(abs(v) for v in s)
    rms = math.sqrt(sum(v * v for v in s) / len(s))
    check("ADC data changes (not stuck)", distinct > 16, f"{distinct} distinct values, RMS {rms:.1f} counts")
    check("ADC not clipping", peak < 32000, f"peak {peak} of 32767")

    # 2. play a looped tone and record, twice (second time: reuse the memory)
    wave, f = tone_waveform(offset_mhz, 0.5, 4096)
    runs = []
    for i in range(2):
        hdr = {"cmd": "run", "rx_samples": rx, "loop": True, "reuse_tx": i == 1}
        r, d = cl.request(hdr, wave if i == 0 else b"")
        runs.append((r, to_complex(d)))
    (r1, s1), (r2, s2) = runs
    for n, (r, _) in enumerate(runs, 1):
        st = r["status"]
        check(f"tone run {n}: finished cleanly", not (st["dac_stall"] or st["adc_gap"] or st["tx_len_clamped"]
              or st["rx_len_clamped"]), f"{r['tx_samples']} samples played (looped), {r['rx_samples']} recorded")
    check("run counter steps by one", (r2["status"]["runs"] - r1["status"]["runs"]) % 256 == 1,
          f"{r1['status']['runs']} -> {r2['status']['runs']}")
    gap_us = (r2["start_cycle"] - r1["start_cycle"]) / r1["fabric_mhz"]
    check("start timestamps increase", r2["start_cycle"] > r1["start_cycle"], f"{gap_us / 1e3:.1f} ms apart")

    expect = r1["tx_mhz"] + f - r1["rx_mhz"]
    a1, a2 = dft_bin(s1, expect), dft_bin(s2, expect)
    mirror = bin_dbfs(s1, -expect)
    floor, _ = floor_dbfs(s1, (expect, -expect), 20)
    snr = db(a1) - floor
    check("tone comes back", snr > 10, f"{db(a1):.1f} dBFS at {expect:+g} MHz, {snr:.1f} dB above the floor "
          f"({floor:.1f} dBFS/bin){'' if snr > 10 else ' -- nothing connected? only board leakage'}",
          warn_only=not mock)
    if snr > 10:
        check("tone not on its mirror (NCO signs right)", db(a1) - mirror > 10,
              f"mirror {-expect:+g} MHz at {mirror:.1f} dBFS")
    if snr > 20 and db(a2) - floor > 20:
        dphi = math.degrees(abs(cmath.phase(a2 / a1)))
        check("same TX-to-RX delay on both runs", dphi < 5.0, f"tone phase differs by {dphi:.2f} deg")
    else:
        print("[SKIP] same TX-to-RX delay on both runs: tone too weak to compare phases")

    ok = tally["FAIL"] == 0
    print(f"SMOKE TEST: {'PASS' if ok else 'FAIL'} ({tally['PASS']} passed, {tally['WARN']} warnings, "
          f"{tally['FAIL']} failed)")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=49800)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    c = sub.add_parser("config")
    c.add_argument("--tx-mhz", type=float)
    c.add_argument("--rx-mhz", type=float)
    c.add_argument("--dac-mask", type=lambda s: int(s, 0))
    t = sub.add_parser("tone", help="play a tone, capture, report its level")
    t.add_argument("--offset-mhz", type=float, default=10.0, help="tone offset from the DAC NCO")
    t.add_argument("--amp", type=float, default=0.5, help="amplitude, fraction of full scale")
    t.add_argument("--tx-len", type=int, default=4096, help="tone buffer length (looped)")
    t.add_argument("--rx", type=int, default=65536, help="samples to capture")
    t.add_argument("--out", default="tone")
    r = sub.add_parser("run", help="play a .iq file and capture")
    r.add_argument("--tx", help=".iq file to play (omit: replay what is loaded, see --reuse)")
    r.add_argument("--reuse", action="store_true", help="play the waveform already in memory")
    r.add_argument("--loop", action="store_true", help="repeat the waveform until the capture ends")
    r.add_argument("--rx", type=int, default=65536)
    r.add_argument("--out", default="capture")
    sm = sub.add_parser("smoke", help="quick end-to-end check (exit code 0 = pass)")
    sm.add_argument("--offset-mhz", type=float, default=10.0)
    sub.add_parser("quit", help="stop the board server")
    a = ap.parse_args()

    cl = Client(a.host, a.port)
    if a.cmd in ("info", "config"):
        hdr = {"cmd": a.cmd}
        if a.cmd == "config":
            for k in ("tx_mhz", "rx_mhz", "dac_mask"):
                if getattr(a, k) is not None:
                    hdr[k] = getattr(a, k)
        reply, _ = cl.request(hdr)
        print(json.dumps(reply, indent=1))
    elif a.cmd == "tone":
        if not 0 < a.amp <= 1:
            sys.exit("--amp must be in (0, 1]")
        if not 0 < a.rx <= MAX_SAMPLES:
            sys.exit(f"--rx must be 1..{MAX_SAMPLES}")
        wave, f = tone_waveform(a.offset_mhz, a.amp, a.tx_len)
        reply, data = cl.request({"cmd": "run", "rx_samples": a.rx, "loop": True}, wave)
        print_status(reply)
        s = to_complex(data)
        rf = reply["tx_mhz"] + f
        expect = rf - reply["rx_mhz"]
        print(f"tone: {f:g} MHz offset -> {rf:g} MHz RF -> expected at {expect:+g} MHz in the capture")
        lv_pos = bin_dbfs(s, expect)
        lv_neg = bin_dbfs(s, -expect)
        floor, nb = floor_dbfs(s, (expect, -expect))
        print(f"  at {expect:+g} MHz: {lv_pos:.1f} dBFS   mirror {-expect:+g} MHz: {lv_neg:.1f} dBFS   "
              f"floor (median of {nb} bins): {floor:.1f} dBFS")
        print(f"  tone stands {lv_pos - floor:.1f} dB above the floor (single bin, {RATE_MSPS * 1e3 / (len(s) // 2):.2f} kHz)")
        save(a.out, data, dict(reply, tone_offset_mhz=f, tone_amp=a.amp, tone_dbfs=lv_pos,
                               mirror_dbfs=lv_neg, floor_dbfs=floor, format="complex int16 I,Q little-endian"))
    elif a.cmd == "run":
        payload = b""
        if a.tx:
            with open(a.tx, "rb") as fh:
                payload = fh.read()
            if len(payload) % 4 or not 0 < len(payload) // 4 <= MAX_SAMPLES:
                sys.exit(f"{a.tx}: must hold 1..{MAX_SAMPLES} complex int16 samples")
        reply, data = cl.request({"cmd": "run", "rx_samples": a.rx, "loop": a.loop,
                                  "reuse_tx": a.reuse}, payload)
        print_status(reply)
        save(a.out, data, dict(reply, tx_file=a.tx, format="complex int16 I,Q little-endian"))
    elif a.cmd == "smoke":
        sys.exit(0 if smoke(cl, a.offset_mhz) else 1)
    elif a.cmd == "quit":
        cl.request({"cmd": "quit"})
        print("server stopped")


if __name__ == "__main__":
    main()
