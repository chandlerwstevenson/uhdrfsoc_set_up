#!/usr/bin/env python3
"""replay.py -- transmit a repeating waveform through uhd-rfsoc on the ZCU111,
with no 100G link: the samples come from the replay memory of the replay
bitstream (zcu111/replay), and the uhd-rfsoc daemon still sets the frequency,
gain and rate (from UHD, or from this script with --tx-mhz / --gain / --rate).

Run on the board, as root, with the replay bitstream loaded by the daemon:

  sudo /usr/local/share/pynq-venv/bin/python replay.py status
  sudo ... replay.py tone 2                 # a tone 2 MHz above the TX frequency
  sudo ... replay.py tone 2 --tx-mhz 915 --gain 0
  sudo ... replay.py play wave.iq           # int16 I,Q interleaved (or a .npy, complex)
  sudo ... replay.py stop                   # back to the normal player (DAC gets zeros)

tone and play load the memory, then switch udp_player's DAC source to the
replay (its CTRL dac_src = 0). The daemon switches it back to the player, which
stops the transmission, whenever a claim on it is released: when a UHD program
or uhd_usrp_probe ends, and during this script's own tone / play, which then
switch it back to the replay. So a tone or play that is refused after it has
asked the daemon leaves the transmitter stopped. A play checks its file before
it asks the daemon, so a bad file changes nothing. The daemon also switches
the DAC back, and clears the memory, when it reloads the FPGA (set_channels, a
restart). A rate change on this build is a run-time retune of the converters
(about 1 s), not a reload; tone / play set the rate before they load the
memory.

Memory: up to 65536 complex samples (8192 words of 8), played in a loop with
no gaps at the DAC rate (2000, 1000 or 500 MS/s for this build). The script
refuses to touch the replay registers unless PYNQ's record of the loaded
bitstream names a file whose .hwh has the replay and whose SHA-1 matches the
record: an access to an address the loaded design does not have can hang the
board.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import socket
import sys
import time
from fractions import Fraction

import numpy as np

STATE_FILE = "/home/xilinx/pynq/pl_server/global_pl_state_.json"
REPLAY_CTL = 0x80300000         # AXI GPIO: ch1 data (0x0) = ctrl, ch2 data (0x8) = status
REPLAY_MEM = 0x80400000         # AXI BRAM controller, 256 KiB
MEM_BYTES = 0x40000
PLAYER = 0x80030000             # udp_player
PLY_CTRL = 0x04
PLY_CTRL_ENABLE = 1 << 0
PLY_CTRL_DAC_SRC = 1 << 1       # 1 = the player (the daemon's setting), 0 = s_axis_dma = the replay
GPIO_DATA1, GPIO_DATA2 = 0x0, 0x8
S = 8                           # samples per memory word
MAX_SAMPLES = MEM_BYTES // 4    # 65536
MAX_RATE_MSPS = 2000            # this build's fastest TX rate
STATUS_ID = 0x52
DAEMON = ("127.0.0.1", 49710)
FULL = 32767


# ---------------------------------------------------------------------------
# the loaded bitstream
# ---------------------------------------------------------------------------
def check_bitstream(state_file: str = STATE_FILE) -> str:
    """-> the loaded bitstream's path, if it is a replay build; else exits."""
    try:
        with open(state_file) as f:
            st = json.load(f)
    except (OSError, ValueError) as e:
        sys.exit(f"cannot read PYNQ's loaded-bitstream record {state_file}: {e}")
    bit = st.get("bitfile_name", "")
    hwh = os.path.splitext(bit)[0] + ".hwh"
    try:
        with open(hwh, errors="replace") as f:
            text = f.read()
    except OSError:
        sys.exit(f"loaded bitstream {bit}: no readable {hwh}")
    if "replay_ctl" not in text or "replay_mem" not in text:
        sys.exit(f"the loaded bitstream {bit} is not a replay build (its .hwh has no "
                 "replay_ctl / replay_mem). Start the daemon with the replay folder:\n"
                 "  sudo ./run_daemon.sh start --clock-source internal "
                 "--bitstream-dir <replay folder>")
    h = hashlib.sha1()
    with open(bit, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != st.get("bitfile_hash"):
        sys.exit(f"{bit} changed since it was loaded (SHA-1 differs from PYNQ's record): "
                 "restart the daemon so it loads the file again")
    return bit


def open_mmio():
    # PYNQ finds the FPGA through XRT, and only with XILINX_XRT set. A login
    # shell sets it (/etc/profile.d/xrt_setup.sh), but plain `sudo` drops it,
    # and PYNQ then fails with "No Devices Found" (run_daemon.sh passes it
    # with `sudo env`).
    os.environ.setdefault("XILINX_XRT", "/usr")
    from pynq import MMIO
    return MMIO(REPLAY_CTL, 0x10000), MMIO(REPLAY_MEM, MEM_BYTES), MMIO(PLAYER, 0x10000)


# ---------------------------------------------------------------------------
# the daemon (the same control protocol UHD uses)
# ---------------------------------------------------------------------------
class Daemon:
    def __init__(self, addr=None, timeout=30.0):
        self.s = socket.create_connection(addr or DAEMON, timeout=timeout)
        self.buf = b""

    def cmd(self, line: str) -> str:
        self.s.sendall(line.encode() + b"\n")
        while b"\n" not in self.buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ConnectionError("daemon closed the connection")
            self.buf += chunk
        reply, self.buf = self.buf.split(b"\n", 1)
        return reply.decode()

    def ok(self, line: str) -> str:
        r = self.cmd(line)
        if not r.startswith("OK"):
            raise RuntimeError(f"daemon: '{line}' -> {r}")
        return r[2:].strip()

    def close(self):
        try:
            self.cmd("unclaim")
        finally:
            self.s.close()


def daemon_setup(args) -> float:
    """Applies --rate / --tx-mhz / --gain through the daemon and returns the TX
    rate in S/s (--rate if the daemon cannot be asked)."""
    want = args.rate is not None or args.tx_mhz is not None or args.gain is not None
    try:
        d = Daemon()
        d.ok("claim")
    except (OSError, RuntimeError) as e:
        if want and (args.tx_mhz is not None or args.gain is not None):
            sys.exit(f"cannot set the frequency / gain: daemon at {DAEMON[0]}:{DAEMON[1]}: {e} "
                     "(if UHD is connected, set them from UHD instead)")
        if args.rate is None:
            sys.exit(f"cannot ask the daemon for the TX rate ({e}); give it with --rate <MS/s>")
        print(f"daemon not asked ({e}); using --rate {args.rate} MS/s")
        return args.rate * 1e6
    try:
        if args.rate is not None:
            print(f"set_tx_rate -> {d.ok(f'set_tx_rate 0 {args.rate * 1e6:.0f}')} "
                  "(the daemon retunes the converters)")
        rate = float(d.ok("get_tx_rate 0").split()[0])
        if args.tx_mhz is not None:
            print(f"set_tx_freq -> {d.ok(f'set_tx_freq 0 {args.tx_mhz * 1e6:.0f}')}")
        if args.gain is not None:
            print(f"set_tx_gain -> {d.ok(f'set_tx_gain 0 {args.gain:g}')}")
        print(f"TX: rate {rate / 1e6:g} MS/s, frequency {float(d.ok('get_tx_freq 0').split()[0]) / 1e6:g} MHz, "
              f"gain {d.ok('get_tx_gain 0')} dB")
    finally:
        d.close()
    return rate


# ---------------------------------------------------------------------------
# waveforms
# ---------------------------------------------------------------------------
def tone(offset_hz: float, rate: float, amp: float):
    """-> (int16 I,Q interleaved, actual offset): a loop of whole cycles."""
    if abs(offset_hz) >= rate / 2:
        sys.exit(f"offset {offset_hz / 1e6:g} MHz is outside +-{rate / 2e6:g} MHz (rate {rate / 1e6:g} MS/s); "
                 "the transmitter is now stopped")
    r = Fraction(offset_hz / rate).limit_denominator(MAX_SAMPLES)
    n = r.denominator * S // math.gcd(r.denominator, S)       # lcm(q, 8)
    if n <= MAX_SAMPLES and abs(float(r) * rate - offset_hz) < 1.0:
        k = r.numerator * (n // r.denominator)
    else:                                                       # nearest frequency on the longest loop
        n = MAX_SAMPLES
        k = round(offset_hz / rate * n)
    ph = 2 * np.pi * k * np.arange(n) / n
    x = amp * FULL * np.exp(1j * ph)
    return interleave(x), k * rate / n


def interleave(x: np.ndarray) -> np.ndarray:
    iq = np.empty(2 * len(x), dtype=np.int16)
    iq[0::2] = np.clip(np.round(x.real), -32768, 32767)
    iq[1::2] = np.clip(np.round(x.imag), -32768, 32767)
    return iq


def load_file(path: str, amp: float) -> np.ndarray:
    try:
        if path.endswith(".npy"):
            x = np.load(path).astype(np.complex128).ravel()
        else:
            iq = np.fromfile(path, dtype="<i2")
    except (OSError, ValueError, TypeError) as e:
        sys.exit(f"{path}: cannot read it ({e})")
    if path.endswith(".npy"):
        peak = np.max(np.abs(np.concatenate([x.real, x.imag]))) if len(x) else 0
        if peak == 0:
            sys.exit(f"{path}: all zeros")
        return interleave(x / peak * amp * FULL)
    if len(iq) % 2:
        sys.exit(f"{path}: odd number of int16 values (want I,Q pairs)")
    return iq


def fit_loop(iq: np.ndarray) -> np.ndarray:
    """Repeats the waveform until it fills whole memory words (8 samples)."""
    n = len(iq) // 2
    if n == 0:
        sys.exit("empty waveform")
    reps = S // math.gcd(n, S)
    if n * reps > MAX_SAMPLES:
        sys.exit(f"{n} samples: too long (the memory holds {MAX_SAMPLES}, in whole words of {S})")
    if reps > 1:
        print(f"{n} samples is not a multiple of {S}: repeated {reps} times ({n * reps} samples)")
    return np.tile(iq, reps)


# ---------------------------------------------------------------------------
# the replay
# ---------------------------------------------------------------------------
def status_word(ctl):
    v = ctl.read(GPIO_DATA2)
    return {"id_ok": (v >> 8) & 0xFF == STATUS_ID, "playing": bool(v & 1),
            "tready": bool(v & 2), "underflow": bool(v & 4), "passes": v >> 16}


def play(ctl, mem, ply, iq: np.ndarray) -> None:
    words = np.ascontiguousarray(iq.astype("<i2")).view("<u4")   # one 32-bit word per sample
    nwords = len(words) // S
    st = status_word(ctl)
    if not st["id_ok"]:
        sys.exit("replay status has no ID 0x52: not a replay build?")
    ctl.write(GPIO_DATA1, 0)                       # stop the replay (it outputs zeros)
    mem.array[:len(words)] = words
    if not np.array_equal(np.asarray(mem.array[:len(words)]), words):
        print("bulk write did not read back; writing word by word")
        for i, w in enumerate(words):
            mem.write(4 * i, int(w))
        if not np.array_equal(np.asarray(mem.array[:len(words)]), words):
            sys.exit("replay memory does not read back what was written")
    ctl.write(GPIO_DATA1, nwords << 16)
    ctl.write(GPIO_DATA1, (nwords << 16) | 1)      # start, at word 0
    ply.write(PLY_CTRL, PLY_CTRL_ENABLE)           # DAC source = the replay
    time.sleep(0.05)
    a = status_word(ctl)
    time.sleep(0.05)
    b = status_word(ctl)
    print(f"replaying {len(words)} samples ({nwords} words) in a loop: playing={b['playing']} "
          f"tready={b['tready']} underflow={b['underflow']} "
          f"loop counter advancing={b['passes'] != a['passes']}")
    if not b["playing"]:
        sys.exit("the replay is not playing: is the converter clock running? (daemon log)")


def stop(ctl, ply) -> None:
    ply.write(PLY_CTRL, PLY_CTRL_ENABLE | PLY_CTRL_DAC_SRC)   # the daemon's setting
    ctl.write(GPIO_DATA1, 0)
    print("stopped: the DAC is fed by udp_player again (zeros while idle)")


def show(ctl, ply) -> None:
    st = status_word(ctl)
    c = ply.read(PLY_CTRL)
    src = "udp_player" if c & PLY_CTRL_DAC_SRC else "the replay"
    print(f"replay: playing={st['playing']} tready={st['tready']} underflow={st['underflow']} "
          f"passes={st['passes']} (ID {'ok' if st['id_ok'] else 'MISSING'}); "
          f"DAC source: {src} (player CTRL 0x{c:x})")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="replay state and DAC source")
    sub.add_parser("stop", help="DAC source back to udp_player; replay off")
    for name, hlp in (("tone", "a complex tone, offset_mhz from the TX frequency"),
                      ("play", "a waveform file: .iq (int16 I,Q) or .npy (complex)")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("offset_mhz" if name == "tone" else "file",
                       type=float if name == "tone" else str)
        p.add_argument("--amp", type=float, default=0.5,
                       help="amplitude, fraction of full scale (tone, .npy) [%(default)s]")
        p.add_argument("--rate", type=float, default=None,
                       help="set the TX rate first (MS/s: 2000, 1000 or 500); also the rate "
                            "assumed if the daemon cannot be asked")
        p.add_argument("--tx-mhz", type=float, default=None, help="set the TX frequency (MHz)")
        p.add_argument("--gain", type=float, default=None, help="set the TX gain (dB)")
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        sys.exit("run as root: sudo /usr/local/share/pynq-venv/bin/python replay.py ...")
    if a.cmd in ("tone", "play") and not 0 < a.amp <= 1:
        sys.exit("--amp must be in (0, 1]")
    # Check what can be checked before asking the daemon: releasing its claim
    # switches the DAC back to the player, which would stop a running replay.
    if a.cmd == "play":
        iq = fit_loop(load_file(a.file, a.amp))
    elif a.cmd == "tone" and abs(a.offset_mhz) >= (a.rate or MAX_RATE_MSPS) / 2:
        sys.exit(f"offset {a.offset_mhz:g} MHz is outside +-{(a.rate or MAX_RATE_MSPS) / 2:g} MHz")

    rate = daemon_setup(a) if a.cmd in ("tone", "play") else None
    bit = check_bitstream()        # after any rate change: the daemon may have reloaded
    print(f"loaded bitstream: {bit}")
    ctl, mem, ply = open_mmio()
    if a.cmd == "status":
        show(ctl, ply)
    elif a.cmd == "stop":
        stop(ctl, ply)
    else:
        if a.cmd == "tone":
            iq, f = tone(a.offset_mhz * 1e6, rate, a.amp)
            print(f"tone at {f / 1e6:+.6f} MHz from the TX frequency, amplitude {a.amp:g} of full scale")
            iq = fit_loop(iq)
        play(ctl, mem, ply, iq)


if __name__ == "__main__":
    main()
