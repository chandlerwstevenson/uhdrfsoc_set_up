"""test_replay_py.py -- checks replay.py with no board: fake registers and
memory, a fake PYNQ bitstream record, and a fake daemon on a free local port.
  python tb/test_replay_py.py          (needs numpy; prints PASS)
"""
import hashlib
import json
import os
import socket
import sys
import tempfile
import threading

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import replay as R  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)


# ---- fakes ----------------------------------------------------------------
class FakeMMIO:
    def __init__(self, nbytes):
        self.array = np.zeros(nbytes // 4, dtype=np.uint32)
        self.writes = []

    def write(self, off, v):
        self.writes.append((off, v))
        self.array[off // 4] = v

    def read(self, off):
        return int(self.array[off // 4])


class FakeCtl(FakeMMIO):
    """the replay GPIO: status follows ctrl[0]; passes advance on each read"""
    def __init__(self):
        super().__init__(0x10000)
        self.passes = 0

    def read(self, off):
        if off == R.GPIO_DATA2:
            on = self.array[0] & 1
            self.passes = (self.passes + 7) % 65536 if on else 0
            return (self.passes << 16) | (R.STATUS_ID << 8) | (2 if on else 0) | int(on)
        return super().read(off)


class FakeDaemon(threading.Thread):
    def __init__(self, claimed=False):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.addr = self.srv.getsockname()
        self.claimed = claimed
        self.log = []
        self.rate, self.freq, self.gain = 2e9, 1e9, 0.0

    def reply(self, line):
        t = line.split()
        self.log.append(line)
        if t[0] == "claim":
            return "ERR claimed" if self.claimed else "OK"
        if t[0] == "unclaim":
            return "OK"
        if t[0] == "set_tx_rate":
            self.rate = float(t[2]); return f"OK {self.rate:.0f} {self.rate:.0f}"
        if t[0] == "set_tx_freq":
            self.freq = float(t[2]); return f"OK {self.freq:.0f}"
        if t[0] == "set_tx_gain":
            self.gain = float(t[2]); return f"OK {self.gain:g}"
        if t[0] == "get_tx_rate":
            return f"OK {self.rate:.0f}"
        if t[0] == "get_tx_freq":
            return f"OK {self.freq:.0f}"
        if t[0] == "get_tx_gain":
            return f"OK {self.gain:g}"
        return "ERR unknown"

    def run(self):
        c, _ = self.srv.accept()
        buf = b""
        while True:
            d = c.recv(4096)
            if not d:
                break
            buf += d
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                c.sendall(self.reply(line.decode()).encode() + b"\n")
        c.close()


class Args:
    def __init__(self, **kw):
        self.rate = self.tx_mhz = self.gain = None
        self.__dict__.update(kw)


def bitstream_record(tmp, replay=True, tamper=False):
    bit = os.path.join(tmp, "zcu111_v49_1ch_qsfp_f2_fs4000.bit")
    with open(bit, "wb") as f:
        f.write(os.urandom(1000))
    with open(bit[:-4] + ".hwh", "w") as f:
        f.write("<MODULE INSTANCE=\"eth100g_replay_ctl\"/> replay_mem" if replay else "<MODULE/>")
    h = hashlib.sha1(open(bit, "rb").read()).hexdigest()
    st = os.path.join(tmp, "state.json")
    with open(st, "w") as f:
        json.dump({"bitfile_name": bit, "bitfile_hash": "0" * 40 if tamper else h}, f)
    return st


def exits(fn, *a):
    try:
        fn(*a)
    except SystemExit:
        return True
    return False


# ---- tone math --------------------------------------------------------------
for off, rate in ((2e6, 2e9), (-2e6, 2e9), (0.0, 2e9), (123.456789e6, 2e9), (1e6, 5e8), (249e6, 5e8)):
    iq, f = R.tone(off, rate, 0.5)
    n = len(iq) // 2
    x = iq[0::2].astype(float) + 1j * iq[1::2]
    check(n % 8 == 0 and 8 <= n <= R.MAX_SAMPLES, f"tone {off}: length {n}")
    check(abs(f - off) <= rate / R.MAX_SAMPLES / 2 + 1, f"tone {off}: actual {f}")
    # whole cycles: the sample after the last one is the first one again
    step = np.exp(2j * np.pi * f / rate)
    check(abs(x[-1] * step - x[0]) < 3, f"tone {off}: loop not continuous")
    check(abs(np.max(np.abs(x)) - 0.5 * R.FULL) < 2, f"tone {off}: amplitude")
    if off == 2e6 and rate == 2e9:
        check(n == 1000 and f == 2e6, f"2 MHz at 2 GS/s: n {n}, f {f}")
check(exits(R.tone, 1.1e9, 2e9, 0.5), "tone above Nyquist accepted")

# ---- fit_loop -------------------------------------------------------------------
check(len(R.fit_loop(np.zeros(2 * 1001, np.int16))) == 2 * 8008, "fit_loop 1001")
check(len(R.fit_loop(np.zeros(2 * 64, np.int16))) == 2 * 64, "fit_loop 64")
check(exits(R.fit_loop, np.zeros(2 * 65537, np.int16)), "fit_loop too long accepted")
check(exits(R.fit_loop, np.zeros(2 * 65535, np.int16)), "fit_loop 65535 (x8 too long) accepted")

# ---- play / stop / status ---------------------------------------------------------
ctl, mem, ply = FakeCtl(), FakeMMIO(R.MEM_BYTES), FakeMMIO(0x10000)
ply.array[1] = R.PLY_CTRL_ENABLE | R.PLY_CTRL_DAC_SRC
iq, _ = R.tone(2e6, 2e9, 0.5)
R.play(ctl, mem, ply, R.fit_loop(iq))
words = iq.view("<u4")
check(np.array_equal(mem.array[:1000], words), "memory content")
check(int(words[1]) & 0xFFFF == int(iq[2]) & 0xFFFF and int(words[1]) >> 16 == int(iq[3]) & 0xFFFF,
      "sample 1 as {Q, I}")
check([v for o, v in ctl.writes] == [0, 125 << 16, (125 << 16) | 1], f"ctrl writes {ctl.writes}")
check(ply.read(R.PLY_CTRL) == R.PLY_CTRL_ENABLE, "player DAC source not the replay")
R.show(ctl, ply)
R.stop(ctl, ply)
check(ply.read(R.PLY_CTRL) == R.PLY_CTRL_ENABLE | R.PLY_CTRL_DAC_SRC, "stop: player CTRL")
check(ctl.array[0] == 0, "stop: replay ctrl")

# a .iq file and a .npy file
with tempfile.TemporaryDirectory() as tmp:
    p = os.path.join(tmp, "w.iq")
    np.arange(2 * 24, dtype="<i2").tofile(p)
    check(np.array_equal(R.load_file(p, 0.5), np.arange(48)), ".iq load")
    p2 = os.path.join(tmp, "w.npy")
    np.save(p2, np.array([1 + 0j, 0 - 2j]))
    v = R.load_file(p2, 0.5)
    check(list(v) == [8192, 0, 0, -16384], f".npy load {list(v)}")

    # ---- bitstream record ----------------------------------------------------------
    check(R.check_bitstream(bitstream_record(tmp)).endswith(".bit"), "good record refused")
    check(exits(R.check_bitstream, bitstream_record(tmp, replay=False)), "non-replay build accepted")
    check(exits(R.check_bitstream, bitstream_record(tmp, tamper=True)), "hash mismatch accepted")
    check(exits(R.check_bitstream, os.path.join(tmp, "missing.json")), "missing record accepted")

# ---- daemon -----------------------------------------------------------------------
d = FakeDaemon(); d.start(); R.DAEMON = d.addr
rate = R.daemon_setup(Args(rate=1000, tx_mhz=915, gain=-3))
check(rate == 1e9, f"rate {rate}")
check(d.log[:4] == ["claim", "set_tx_rate 0 1000000000", "get_tx_rate 0", "set_tx_freq 0 915000000"],
      f"daemon log {d.log}")
check("set_tx_gain 0 -3" in d.log and d.log[-1] == "unclaim", f"daemon log {d.log}")
d = FakeDaemon(claimed=True); d.start(); R.DAEMON = d.addr
check(R.daemon_setup(Args(rate=500)) == 5e8, "claimed daemon: --rate fallback")
d = FakeDaemon(claimed=True); d.start(); R.DAEMON = d.addr
check(exits(R.daemon_setup, Args(tx_mhz=915)), "claimed daemon: freq set silently skipped")
s = socket.socket(); s.bind(("127.0.0.1", 0)); R.DAEMON = s.getsockname(); s.close()
check(exits(R.daemon_setup, Args()), "no daemon and no --rate accepted")

# ---- refusals that must not reach the daemon ----------------------------------------
# releasing a daemon claim switches the DAC back to the player, which would stop
# a running replay: a bad file or an impossible offset is refused first
geteuid = getattr(R.os, "geteuid", None)
R.os.geteuid = lambda: 0
try:
    with tempfile.TemporaryDirectory() as tmp:
        too_long = os.path.join(tmp, "long.npy")
        np.save(too_long, np.ones(70000, complex))
        zeros = os.path.join(tmp, "zeros.npy")
        np.save(zeros, np.zeros(64, complex))
        for argv in (["play", too_long], ["play", zeros], ["play", os.path.join(tmp, "missing.iq")],
                     ["tone", "1500"], ["tone", "300", "--rate", "500"]):
            d = FakeDaemon(); d.start(); R.DAEMON = d.addr
            check(exits(R.main, argv), f"{argv[0]} {argv[1:]} accepted")
            check(d.log == [], f"{argv[0]} {argv[1:]}: daemon asked before the refusal: {d.log}")
finally:
    if geteuid is None:
        del R.os.geteuid
    else:
        R.os.geteuid = geteuid

print("PASS: replay.py" if not fails else f"FAILED: {len(fails)}")
sys.exit(1 if fails else 0)
