"""test_make_waves.py -- checks make_waves.py with no board: each waveform is
measured back from its .npy (widths, frequencies, sweep, envelope, bits),
checked to loop with no seam, and passed through replay.py's own file loader.
  python tb/test_make_waves.py          (needs numpy; prints PASS)
"""
import json
import os
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import make_waves as W  # noqa: E402
import replay as R  # noqa: E402

fails = []
tmp = tempfile.mkdtemp()


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)


def make(kind, *args):
    out = os.path.join(tmp, f"{kind}.npy")
    W.main([kind, "-o", out, *args])
    with open(out[:-4] + ".json") as f:
        return np.load(out).astype(complex), json.load(f), out


def refused(*argv):
    try:
        W.main(list(argv) + ["-o", os.path.join(tmp, "refused.npy")])
    except SystemExit as e:
        return e.code not in (None, 0)
    return False


def common(name, x, meta, path):
    n = len(x)
    check(n % 8 == 0 and 0 < n <= 65536, f"{name}: {n} samples, want a multiple of 8 up to 65536")
    check(meta["samples"] == n, f"{name}: json samples {meta['samples']} != {n}")
    iq = R.fit_loop(R.load_file(path, 0.5))            # what replay.py would load
    check(len(iq) == 2 * n, f"{name}: replay.py repeated it ({len(iq) // 2} samples from {n})")
    check(abs(np.max(np.abs(iq)) - round(0.5 * R.FULL)) <= 1, f"{name}: replay.py peak {np.max(np.abs(iq))}")


def spectrum(x):
    """-> power per loop bin, as a fraction of the total, keyed by frequency (Hz) at the given rate"""
    p = np.abs(np.fft.fft(x)) ** 2
    return p / p.sum()


def seam_ok(x, period):
    """the loop is whole periods: shifting by one period changes nothing (and so does wrapping)"""
    return np.allclose(np.roll(x, period), x, atol=1e-4)


rate = 2000e6

# ---- pulse -----------------------------------------------------------------
x, m, path = make("pulse")
common("pulse", x, m, path)
on = np.abs(x) > 0.5
p, w = m["period_samples"], m["width_samples"]
check((p, w) == (20000, 2000), f"pulse: period/width samples {p}/{w}, want 20000/2000")
check(abs(on.mean() - 0.1) < 1e-9, f"pulse: duty {on.mean()}, want 0.1")
edges = np.flatnonzero(np.diff(on.astype(int)))
check(list(edges[:2] + 1) == [2000, 20000] or list(edges[:1] + 1) == [2000],
      f"pulse: first burst edges {edges[:2] + 1}")
check(seam_ok(x, p), "pulse: not whole periods")
check(np.allclose(x[:w], 1), "pulse: offset 0 burst is not a constant carrier")

x, m, path = make("pulse", "--width-us", "0.5", "--period-us", "2", "--offset-mhz", "3", "--rate", "500")
common("pulse 500", x, m, path)
check((m["period_samples"], m["width_samples"]) == (1000, 250), f"pulse 500: {m['period_samples']}/{m['width_samples']}")
f_in = np.angle(np.sum(x[1:250] * np.conj(x[:249]))) * 500e6 / (2 * np.pi)
check(abs(f_in - 3e6) < 1e3, f"pulse 500: burst tone {f_in / 1e6:.4f} MHz, want 3")

x, m, path = make("pulse", "--period-us", "10.0005")         # 20001 samples: moved to a multiple of 8
common("pulse odd period", x, m, path)
check(m["period_samples"] % 8 == 0, f"pulse odd period: {m['period_samples']} not moved to a multiple of 8")

# ---- chirp -----------------------------------------------------------------
for args, bw, way in (((), 8e6, 1), (("--bw", "100"), 100e6, 1), (("--bw", "100", "--down"), 100e6, -1)):
    x, m, path = make("chirp", *args)
    name = "chirp " + " ".join(args)
    common(name, x, m, path)
    p = m["period_samples"]
    check(seam_ok(x, p), f"{name}: not whole periods")
    check(np.allclose(np.abs(x), 1), f"{name}: height not constant")
    f = np.angle(x[1:p] * np.conj(x[:p - 1])) * rate / (2 * np.pi)      # instantaneous frequency
    t = np.arange(p - 1)
    slope, start = np.polyfit(t, f, 1)
    fit = start + slope * t
    check(np.max(np.abs(f - fit)) < 1e3, f"{name}: sweep not straight (max error {np.max(np.abs(f - fit)):.0f} Hz)")
    check(abs(f[0] + way * bw / 2) < bw * 1e-3 and abs(f[-1] - way * bw / 2) < bw * 1e-3,
          f"{name}: sweeps {f[0] / 1e6:.3f} to {f[-1] / 1e6:.3f} MHz, want {-way * bw / 2e6:g} to {way * bw / 2e6:g}")
    sp = np.fft.fftshift(spectrum(x))
    fr = np.fft.fftshift(np.fft.fftfreq(len(x), 1 / rate))
    inside = sp[np.abs(fr) <= bw / 2 * 1.05].sum()
    check(inside > 0.95, f"{name}: only {inside:.3f} of the power within the sweep")

# ---- twotone ---------------------------------------------------------------
x, m, path = make("twotone")
common("twotone", x, m, path)
sp = spectrum(x)
k = np.argsort(sp)[-2:]
fr = sorted(np.fft.fftfreq(len(x), 1 / rate)[k])
check(np.allclose(fr, [-2.5e6, 2.5e6]), f"twotone: peaks at {fr}, want +-2.5 MHz")
check(sp[k].sum() > 0.9999 and abs(sp[k[0]] - sp[k[1]]) < 1e-6, f"twotone: peaks {sp[k]}")
check(len(x) == 800, f"twotone: loop {len(x)} samples, want the shortest (800)")

x, m, path = make("twotone", "--sep", "1.234567", "--offset-mhz", "0.0123")   # off the grid of short loops
common("twotone snapped", x, m, path)
sp = spectrum(x)
k = np.argsort(sp)[-2:]
check(sp[k].sum() > 0.9999 and k[0] != k[1], "twotone snapped: tones not on whole cycles")
check(m["exact"] or len(x) == 65536, f"twotone snapped: not exact, yet loop {len(x)} (want the longest, 65536)")
for want, got in zip((0.0123e6 - 0.6172835e6, 0.0123e6 + 0.6172835e6), m["tones_hz"]):
    check(abs(got - want) <= rate / len(x) / 2 + 1, f"twotone snapped: tone {got} for {want}")

# ---- am --------------------------------------------------------------------
x, m, path = make("am")
common("am", x, m, path)
sp = spectrum(x)
fr = np.fft.fftfreq(len(x), 1 / rate)
idx = {round(f / 1e5) / 10: s for f, s in zip(fr, sp) if s > 1e-9}
check(set(idx) == {-1.0, 0.0, 1.0}, f"am: lines at {sorted(idx)} MHz, want -1, 0, +1")
if set(idx) == {-1.0, 0.0, 1.0}:
    ratio = 10 * np.log10(idx[1.0] / idx[0.0])
    check(abs(ratio - 20 * np.log10(0.25)) < 0.01, f"am: sideband {ratio:.2f} dBc, want -12.04")
env = np.abs(x)
check(abs(env.min() / env.max() - 1 / 3) < 1e-3, f"am: envelope min/max {env.min() / env.max():.4f}, want 1/3")

x, m, path = make("am", "--depth", "1", "--mod-mhz", "0.5", "--offset-mhz", "2")
common("am full", x, m, path)
check(np.min(np.abs(x)) < 1e-6, "am full depth: envelope does not reach 0")

# ---- bpsk ------------------------------------------------------------------
x, m, path = make("bpsk")
common("bpsk", x, m, path)
sps = m["samples_per_symbol"]
check(sps == 200 and m["symbols"] == 327, f"bpsk: {sps} samples/symbol, {m['symbols']} symbols")
bits = np.unpackbits(np.frombuffer(bytes.fromhex(m["bits_hex"]), dtype=np.uint8))[:m["symbols"]]
got = (x[sps // 2::sps].real < 0).astype(np.uint8)
check(np.array_equal(got, bits), "bpsk: bits read back from the samples differ from the json")
check(np.allclose(x.imag, 0) and np.allclose(np.abs(x.real), 1), "bpsk: not +-1")
sp = spectrum(x)
fr = np.fft.fftfreq(len(x), 1 / rate)
null = sp[np.isclose(np.abs(fr), 10e6, atol=1)].sum()
check(null < 1e-12, f"bpsk: power at +-10 MHz {null:.2e}, want a null")

x, m, path = make("bpsk", "--symbol-mhz", "25", "--symbols", "64", "--rate", "1000")
common("bpsk 25", x, m, path)
check(len(x) == 40 * 64, f"bpsk 25: {len(x)} samples, want 2560")

# ---- refusals --------------------------------------------------------------
for argv, why in ((["pulse", "--width-us", "10"], "burst as long as the period"),
                  (["pulse", "--width-us", "0"], "zero-width burst"),
                  (["pulse", "--period-us", "40"], "period longer than the memory at 2000 MS/s"),
                  (["pulse", "--offset-mhz", "900"], "burst tone outside the band"),
                  (["chirp", "--bw", "1700"], "sweep over 80% of the rate"),
                  (["chirp", "--bw", "0"], "zero sweep"),
                  (["twotone", "--sep", "0"], "zero spacing"),
                  (["twotone", "--sep", "1700"], "tones outside the band"),
                  (["twotone", "--sep", "0.01"], "tones closer than the loop's frequency step"),
                  (["am", "--mod-mhz", "0.01"], "envelope slower than the loop's frequency step"),
                  (["am", "--depth", "1.5"], "depth over 1"),
                  (["am", "--mod-mhz", "0"], "zero envelope frequency"),
                  (["bpsk", "--symbol-mhz", "3"], "rate/symbol rate not whole"),
                  (["bpsk", "--symbol-mhz", "2000"], "1 sample per symbol"),
                  (["bpsk", "--symbol-mhz", "400", "--symbols", "7"], "symbols not a whole number of memory words"),
                  (["bpsk", "--symbols", "400"], "too many symbols"),
                  (["pulse", "--rate", "1500"], "a rate this build does not have")):
    check(refused(*argv), f"not refused: {why} ({' '.join(argv)})")

print("FAIL" if fails else "PASS", f"({len(fails)} failures)" if fails else "")
sys.exit(1 if fails else 0)
