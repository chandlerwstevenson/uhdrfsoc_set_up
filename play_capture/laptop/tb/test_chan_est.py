"""test_chan_est.py -- checks chan_est.py with no board.

Channels are built here with numpy, independently of chan_est.py: the looped
probe is convolved with an FIR of windowed-sinc fractional delays from the
first sample (so the start-up is real), then noise, a frequency offset or a
spur is added. The true H is the FIR's own spectrum. Last, `measure` runs
end to end against the real pc_server.py serving mock_board.py over TCP,
with the hardware modules replaced by empty stand-ins.
  python tb/test_chan_est.py          (needs numpy; prints PASS)
"""
import json
import math
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
LAPTOP = os.path.join(HERE, "..")
BOARD = os.path.join(HERE, "..", "..", "board")
sys.path.insert(0, LAPTOP)
import chan_est as C  # noqa: E402

fails = []
tmp = tempfile.mkdtemp()
rng = np.random.default_rng(7)
FS = C.RATE_MSPS * 1e6


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)


def fir(paths, half=64):
    """Windowed-sinc FIR for paths [(delay samples, gain, phase deg)]."""
    t = np.arange(int(np.ceil(max(d for d, _, _ in paths))) + half + 1)
    h = np.zeros(len(t), complex)
    for d, g, ph in paths:
        u = t - d
        w = np.where(np.abs(u) < half, 0.5 + 0.5 * np.cos(np.pi * u / half), 0.0)
        h += g * np.exp(1j * np.deg2rad(ph)) * np.sinc(u) * w
    return h


def channel(x, h, m, noise=0.0, cfo=0.0, spur=None, seed=0):
    """Record m samples of x looped from t = 0 through FIR h, plus complex
    noise (RMS per component), a frequency offset (Hz) and a spur
    (offset MHz, amplitude)."""
    r = np.random.default_rng(seed)
    xs = np.tile(np.asarray(x), -(-m // len(x)))[:m]
    y = np.convolve(xs, h)[:m] if h is not None else np.zeros(m, complex)
    t = np.arange(m)
    y = y * np.exp(2j * np.pi * cfo * t / FS)
    if spur:
        y = y + spur[1] * np.exp(2j * np.pi * spur[0] * 1e6 * t / FS + 1j * r.uniform(0, 6.28))
    y = y + noise * (r.normal(size=m) + 1j * r.normal(size=m))
    return y


def true_h(h, n):
    """H at the n bins: the FIR folded onto one period (the input is periodic)."""
    return np.fft.fft(np.pad(h, (0, -len(h) % n)).reshape(-1, n).sum(axis=0))


def true_snr(x, h, noise, res):
    """Per-period in-band SNR from the truth, over the bins the estimate used."""
    n = len(x)
    X = np.fft.fft(np.asarray(x))
    H = true_h(h, n)
    use = [b["bin"] % n for b in res["bins"] if b["flag"] == "ok"]
    return 10 * np.log10(np.sum(np.abs(H[use] * X[use]) ** 2) / (len(use) * n * 2 * noise ** 2))


def est(x, y, **kw):
    t0 = time.time()
    r = C.estimate(list(x), np.asarray(y).tolist(), **kw)
    r["_seconds"] = time.time() - t0
    return r


def wrapd(a, b):
    return abs((a - b + 180) % 360 - 180)


# ---- 1. the FFT against numpy
for n in [1, 2, 4, 8, 64, 1024, 4096]:
    a = rng.normal(size=n) + 1j * rng.normal(size=n)
    check(np.allclose(C.fft(a.tolist()), np.fft.fft(a), atol=1e-9 * n), f"fft n={n}")
    check(np.allclose(C.fft(a.tolist(), inverse=True), np.fft.ifft(a), atol=1e-9), f"ifft n={n}")
try:
    C.fft([0j] * 12)
    check(False, "fft accepted length 12")
except ValueError:
    pass

# ---- 2. the probe
for n, bw, amp in [(4096, 400, 0.5), (1024, 100, 0.9), (256, 300, 0.3)]:
    x = np.array(C.make_probe(n, bw, amp))
    X = np.fft.fft(x)
    s = np.fft.fftfreq(n, 1 / n).astype(int)
    half = int(bw / 2 / C.RATE_MSPS * n + 1e-9)
    inb = (np.abs(s) <= half) & (s != 0)
    db = 20 * np.log10(np.abs(X) / np.abs(X[inb]).max() + 1e-30)
    check(len(x) == n and np.all(x.real == np.round(x.real)), f"probe {n}: length or not integer")
    check(db[inb].min() > -0.5, f"probe {n}/{bw}: in-band dip {db[inb].min():.2f} dB")
    check(db[~inb].max() < -40, f"probe {n}/{bw}: out of band / DC at {db[~inb].max():.1f} dB")
    check(abs(np.abs(x).max() - amp * 32767) <= 1.5, f"probe {n}: peak {np.abs(x).max():.1f}")
    check(C.papr_db(x.tolist()) < 4.0, f"probe {n}/{bw}: peak-to-average {C.papr_db(x.tolist()):.2f} dB")
for bad in [dict(n=1000), dict(n=4096, bw_mhz=512), dict(n=4096, bw_mhz=0.01), dict(amp=1.5)]:
    try:
        C.make_probe(**bad)
        check(False, f"make_probe accepted {bad}")
    except ValueError:
        pass

N, M = 4096, C.MAX_SAMPLES
x = C.make_probe(N, 400, 0.5)

# ---- 3. one path, like the mock board: 37 samples, -40 dB
h_a = fir([(37, 0.01, 0.0)])
y_a = channel(x, h_a, M, noise=20, seed=1)
ra = est(x, y_a)
print(f"one path: {ra['_seconds']:.1f} s for {M} samples")
check(ra["signal_found"] and len(ra["paths"]) == 1, f"one path: {ra['paths']}")
if ra["paths"]:
    q = ra["paths"][0]
    check(abs(q["delay_samples"] - 37) < 0.01, f"one path delay {q['delay_samples']}")
    check(abs(q["gain_db"] + 40) < 0.1, f"one path gain {q['gain_db']}")
    check(wrapd(q["phase_deg"], 0) < 1, f"one path phase {q['phase_deg']}")
check(abs(ra["gain_db"] + 40) < 0.1, f"one path band gain {ra['gain_db']}")
ts = true_snr(x, h_a, 20, ra)
check(abs(ra["snr_db_per_period"] - ts) < 0.5, f"one path SNR {ra['snr_db_per_period']} vs true {ts:.2f}")
check(ra["averaged_periods"] == 63, f"periods {ra['averaged_periods']}")
check(abs(ra["freq_offset_hz"]) < 4 * ra["freq_offset_noise_hz"] + 1, f"offset {ra['freq_offset_hz']} Hz")
check(not ra["freq_offset_corrected"] and not ra["warnings"], f"one path: {ra['warnings']}")
check(ra["ripple_db"] < 0.3, f"one path ripple {ra['ripple_db']}")

# ---- 4. three paths, fractional delays: paths and H against the truth
paths_b = [(100.25, 0.02, 0.0), (112.6, 0.01, 120.0), (140.0, 0.005, -45.0)]
h_b = fir(paths_b)
rb = est(x, channel(x, h_b, M, noise=20, seed=2))
check(len(rb["paths"]) == 3, f"three paths: found {len(rb['paths'])}: {rb['paths']}")
for (d, g, ph), q in zip(paths_b, rb["paths"]):
    check(abs(q["delay_samples"] - d) < 0.03, f"path {d}: delay {q['delay_samples']}")
    check(abs(q["gain_db"] - 20 * math.log10(g)) < 0.3, f"path {d}: gain {q['gain_db']}")
    check(wrapd(q["phase_deg"], ph) < 3, f"path {d}: phase {q['phase_deg']}")
check([q["strongest"] for q in rb["paths"]] == [True, False, False], "three paths: strongest flag")
pw = np.array([g * g for _, g, _ in paths_b])
dl = np.array([d for d, _, _ in paths_b]) / C.RATE_MSPS * 1e3
spread = math.sqrt(np.sum(pw * (dl - np.sum(pw * dl) / pw.sum()) ** 2) / pw.sum())
check(abs(rb["rms_delay_spread_ns"] - spread) < 0.1, f"delay spread {rb['rms_delay_spread_ns']} vs {spread:.3f}")
Ht = true_h(h_b, N)
ok = [b for b in rb["bins"] if b["flag"] == "ok"]
err = sum(abs(b["h"] - Ht[b["bin"] % N]) ** 2 for b in ok) / sum(abs(Ht[b["bin"] % N]) ** 2 for b in ok)
check(10 * math.log10(err) < -25, f"three paths: H error {10 * math.log10(err):.1f} dB")
print(f"three paths: H error {10 * math.log10(err):.1f} dB against the true FIR response")

# ---- 5. a frequency offset of 2 kHz: removed, and without removal a warning
y_c = channel(x, h_a, M, noise=20, cfo=2000.0, seed=3)
rc = est(x, y_c)
check(rc["freq_offset_corrected"] and abs(rc["freq_offset_hz"] - 2000) < 4 * rc["freq_offset_noise_hz"] + 1,
      f"offset: {rc['freq_offset_hz']} Hz, corrected {rc['freq_offset_corrected']}")
check(rc["paths"] and abs(rc["paths"][0]["gain_db"] + 40) < 0.1, f"offset: gain {rc['paths']}")
rc2 = est(x, y_c, cfo_correct=False)
check(any("drifts" in w for w in rc2["warnings"]) or not rc2["signal_found"], f"no correction: {rc2['warnings']}")

# ---- 6. a spur at +60 MHz that is there with the transmitter off too
sp = (60.0, 40.0)
rd = est(x, channel(x, h_a, M, noise=20, spur=sp, seed=4), bg=channel(x, None, M, noise=20, spur=sp, seed=5).tolist())
check(rd["spur_mhz"] == [60.0], f"spur: {rd['spur_mhz']}")
check([b["flag"] for b in rd["bins"] if b["bin"] == 480] == ["spur"], "spur bin flag")
check(rd["paths"] and abs(rd["paths"][0]["delay_samples"] - 37) < 0.01 and len(rd["paths"]) == 1,
      f"spur: paths {rd['paths']}")
re_ = est(x, channel(x, h_a, M, noise=20, seed=6), bg=channel(x, None, M, noise=20, seed=7).tolist())
# a spur and a frequency offset together: the spur must not pull the offset towards zero
rs = est(x, channel(x, h_a, M, noise=20, cfo=2000.0, spur=sp, seed=20),
         bg=channel(x, None, M, noise=20, spur=sp, seed=21).tolist())
check(abs(rs["freq_offset_hz"] - 2000) < 4 * rs["freq_offset_noise_hz"] + 1,
      f"spur and offset: offset {rs['freq_offset_hz']} Hz (noise {rs['freq_offset_noise_hz']})")
check(rs["paths"] and abs(rs["paths"][0]["gain_db"] + 40) < 0.1 and wrapd(rs["paths"][0]["phase_deg"], 0) < 2,
      f"spur and offset: {rs['paths']}")
check(re_["spur_mhz"] == [], f"no spur but found {re_['spur_mhz']}")

# ---- 7. noise alone: no signal, no paths
for seed in (8, 9, 10):
    rn = est(x, channel(x, None, M, noise=20, seed=seed))
    check(not rn["signal_found"] and rn["paths"] == [], f"noise alone reported a signal (seed {seed})")

# ---- 8. a weak signal: SNR estimate still right
h_w = fir([(37, 0.001, 50.0)])
rw = est(x, channel(x, h_w, M, noise=20, seed=11))
tw = true_snr(x, h_w, 20, rw)
check(rw["signal_found"] and abs(rw["snr_db_per_period"] - tw) < 1.0,
      f"weak: SNR {rw['snr_db_per_period']} vs true {tw:.2f}, found {rw['signal_found']}")
check(rw["paths"] and abs(rw["paths"][0]["delay_samples"] - 37) < 0.1, f"weak: {rw['paths']}")

# ---- 9. someone else's probe: QPSK on +-150 MHz with DC +-2 and 20 more bins left empty
s = np.fft.fftfreq(N, 1 / N).astype(int)
spec = np.exp(1j * np.pi / 2 * rng.integers(0, 4, N)) * (np.abs(s) <= 1200)
spec[np.abs(s) <= 2] = 0
spec[(s >= 500) & (s < 520)] = 0
xq = np.fft.ifft(spec)
xq = np.round(xq / np.abs(xq).max() * 16000)
rq = est(xq.tolist(), channel(xq, h_b, M, noise=20, seed=12))
gaps = sum(b["flag"] == "gap" for b in rq["bins"])
check(gaps == 24, f"own probe: {gaps} gap bins, expected 24")
check(len(rq["paths"]) == 3 and all(abs(q["delay_samples"] - d) < 0.05 for (d, _, _), q in zip(paths_b, rq["paths"])),
      f"own probe: {rq['paths']}")

# ---- 10. a path just before the period wraps (skip 2 periods), and clipping
rr = est(x, channel(x, fir([(N - 2.3, 0.01, 10.0)]), M, noise=20, seed=13), skip_periods=2)
check(rr["paths"] and abs(rr["paths"][0]["delay_samples"] - (N - 2.3)) < 0.03, f"wrap: {rr['paths']}")
yc = channel(x, fir([(37, 3.0, 0.0)]), M, noise=20, seed=14)
yc = np.clip(yc.real, -32768, 32767) + 1j * np.clip(yc.imag, -32768, 32767)
check(any("clipped" in w for w in est(x, yc)["warnings"]), "clipping not reported")

# ---- 11. bad inputs
for args, what in [((x[:1000], y_a), "probe of 1000"), ((x, y_a[:2 * N]), "short recording")]:
    try:
        C.estimate(list(args[0]), np.asarray(args[1]).tolist())
        check(False, f"estimate accepted a {what}")
    except ValueError:
        pass

# ---- 12. command line: probe, then estimate from files with the .json beside the recording
os.chdir(tmp)
check(C.main(["probe", "--n", "1024", "--out", "p"]) == 0, "cli probe")
xp = C.read_iq("p.iq")
check(xp == C.make_probe(1024), "cli probe file differs from make_probe")
yp = channel(xp, h_b, 64 * 1024, noise=20, seed=15)
C.write_iq("cap.iq", yp.tolist())
C.write_iq("bg.iq", channel(xp, None, 64 * 1024, noise=20, seed=16).tolist())
with open("cap.json", "w") as f:
    json.dump({"tx_mhz": 915.0, "rx_mhz": 915.0}, f)
code = C.main(["estimate", "--tx", "p.iq", "--rx", "cap.iq", "--bg", "bg.iq", "--out", "e"])
check(code == 0, f"cli estimate exit {code}")
with open("e_freq.csv") as f:
    rows = f.read().splitlines()
check(rows[0] == "bin,offset_mhz,rf_mhz,h_re,h_im,mag_db,phase_deg,phase_minus_delay_deg,snr_db,flag",
      f"freq.csv header {rows[0]}")
mid = [r.split(",") for r in rows[1:] if r.split(",")[0] == "10"]
check(mid and abs(float(mid[0][2]) - (915 + 10 * 0.5)) < 1e-6, f"rf_mhz column {mid}")
with open("e_impulse.csv") as f:
    check(len(f.read().splitlines()) == 1025, "impulse.csv rows")
with open("e.json") as f:
    js = json.load(f)
check(js["center_mhz"] == 915.0 and len(js["paths"]) == 3 and "bins" not in js, f"e.json {list(js)}")
C.write_iq("quiet.iq", channel(xp, None, 64 * 1024, noise=20, seed=17).tolist())
check(C.main(["estimate", "--tx", "p.iq", "--rx", "quiet.iq", "--out", "q"]) == 2, "cli: noise alone must exit 2")
check(C.main(["estimate", "--tx", "p.iq", "--rx", "p.iq", "--out", "s"]) == 1, "cli: too short must exit 1")
# simulate -> estimate, and the truth comparison
lines = []
check(C.main(["simulate", "--n", "1024", "--rx", "65536", "--paths", "100.25:-34:0,112.6:-40:120",
              "--spur-mhz", "60", "--cfo-hz", "1500", "--out", "sim"]) == 0, "cli simulate")
with open("sim_rx.json") as f:
    truth = json.load(f)["truth"]
check([q["delay_samples"] for q in truth["paths"]] == [100.25, 112.6] and truth["cfo_hz"] == 1500, f"truth {truth}")
check(C.main(["estimate", "--tx", "sim_probe.iq", "--rx", "sim_rx.iq", "--bg", "sim_bg.iq", "--out", "sim"]) == 0,
      "cli estimate of the simulation")
with open("sim.json") as f:
    js = json.load(f)
check(len(js["paths"]) == 2 and all(abs(q["delay_samples"] - t["delay_samples"]) < 0.05
                                    and abs(q["gain_db"] - t["gain_db"]) < 0.5
                                    for q, t in zip(js["paths"], truth["paths"])), f"simulation paths {js['paths']}")
check(js["spur_mhz"] == [60.0] and abs(js["freq_offset_hz"] - 1500) < 4 * js["freq_offset_noise_hz"] + 1,
      f"simulation spur/offset {js['spur_mhz']} {js['freq_offset_hz']}")
res_sim = C.estimate(C.read_iq("sim_probe.iq"), C.read_iq("sim_rx.iq"), C.read_iq("sim_bg.iq"))
C.compare_truth(res_sim, truth, log=lines.append)
check(sum("found, off by" in ln for ln in lines) == 2 and any("left out, as it should be" in ln for ln in lines),
      f"compare_truth: {lines}")
check(C.main(["simulate", "--n", "1024", "--rx", "65536", "--paths", "", "--out", "none"]) == 0, "simulate noise")
check(C.main(["estimate", "--tx", "none_probe.iq", "--rx", "none_rx.iq", "--out", "none"]) == 2, "noise sim must exit 2")
for bad in (["--paths", "37:-40"], ["--paths", "5000:-40:0"], ["--rx", "0"]):
    check(C.main(["simulate", "--out", "bad"] + bad) == 1, f"simulate accepted {bad}")

# ---- 13. end to end: measure() -> TCP -> the real pc_server.py serving mock_board.py
for name in ("pynq", "xrfclk", "xrfdc"):      # never touch the real hardware modules
    sys.modules[name] = types.ModuleType(name)
sys.path.insert(0, BOARD)
import mock_board  # noqa: E402
import pc_server  # noqa: E402

with socket.socket() as so:
    so.bind(("127.0.0.1", 0))
    port = so.getsockname()[1]
th = threading.Thread(target=pc_server.serve, args=(mock_board.MockBoard(), port), daemon=True)
th.start()
for _ in range(100):
    try:
        socket.create_connection(("127.0.0.1", port), 0.2).close()
        break
    except OSError:
        time.sleep(0.05)
cl = C.Client("127.0.0.1", port)
t0 = time.time()
rm = C.measure(cl, mhz=915.0, out=os.path.join(tmp, "m"), log=lambda s: None)
print(f"mock board end to end: {time.time() - t0:.1f} s")
check(rm["mock"] and rm["center_mhz"] == 915.0, "mock: retune to 915")
check(rm["signal_found"] and len(rm["paths"]) == 1, f"mock: paths {rm['paths']}")
if rm["paths"]:
    check(abs(rm["paths"][0]["delay_samples"] - 37) < 0.01, f"mock delay {rm['paths'][0]['delay_samples']}")
    check(abs(rm["paths"][0]["gain_db"] + 40) < 0.1, f"mock gain {rm['paths'][0]['gain_db']}")
tm = true_snr(x, np.array([0] * 37 + [0.01]), 20, rm)
check(abs(rm["snr_db_per_period"] - tm) < 0.5, f"mock SNR {rm['snr_db_per_period']} vs {tm:.2f}")
check(rm["spur_mhz"] == [] and not rm["warnings"], f"mock: {rm['spur_mhz']} {rm['warnings']}")
for f in ("m_probe.iq", "m_rx.iq", "m_rx.json", "m_bg.iq", "m_bg.json"):
    check(os.path.exists(os.path.join(tmp, f)), f"mock: {f} not written")
check(C.read_iq(os.path.join(tmp, "m_probe.iq")) == x, "mock: saved probe differs")
cl.request({"cmd": "config", "tx_mhz": 915.0, "rx_mhz": 920.0})
try:
    C.measure(cl, log=lambda s: None)
    check(False, "measure accepted different DAC and ADC frequencies")
except ValueError:
    pass
cl.request({"cmd": "quit"})
th.join(5)
check(not th.is_alive(), "mock server did not stop")

os.chdir(HERE)
shutil.rmtree(tmp, ignore_errors=True)
print("FAIL" if fails else "PASS", f"({len(fails)} failures)" if fails else "")
sys.exit(1 if fails else 0)
