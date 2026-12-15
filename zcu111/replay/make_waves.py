#!/usr/bin/env python3
"""make_waves.py -- test waveforms for `replay.py play`: pulses, a chirp, two
tones, AM and BPSK.

  python make_waves.py pulse            # 1 us bursts every 10 us
  python make_waves.py chirp            # sweeps 8 MHz, up, every 10 us
  python make_waves.py twotone          # two tones 5 MHz apart
  python make_waves.py am               # 1 MHz envelope, depth 0.5
  python make_waves.py bpsk             # random bits at 10 Msymbol/s
  sudo ... replay.py play pulse.npy --rate 2000 --tx-mhz 100

Each writes <kind>.npy (complex baseband samples at --rate, centred on the TX
frequency) and <kind>.json (the settings, and what a scope and an analyzer
should show). Give replay.py the same --rate: the samples only mean the
frequencies and times printed here at that rate.

Every file holds whole periods of its signal in a multiple of 8 samples, so
replay.py plays it as it is and the loop has no seam. replay.py scales the
file's peak to its --amp.

Needs only numpy; runs on the laptop or on the board.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from fractions import Fraction

import numpy as np

S = 8                       # replay memory word: 8 samples
RATES = (500.0, 1000.0, 2000.0)
REPLAY = "sudo /usr/local/share/pynq-venv/bin/python /home/xilinx/replay/replay.py"


def lcm(a: int, b: int) -> int:
    return a * b // math.gcd(a, b)


def period_samples(name: str, us: float, rate: float, limit: int) -> tuple[int, str]:
    """-> (samples in one period, note): a period whose loop fits the memory.
    If whole periods in a multiple of 8 samples would not fit, the period is
    moved to the nearest multiple of 8 samples."""
    p = round(us * 1e-6 * rate)
    if p < 2:
        sys.exit(f"--{name} {us:g} us is under 2 samples at {rate / 1e6:g} MS/s")
    if lcm(p, S) <= limit:
        return p, ""
    q = S * max(1, round(p / S))
    if q > limit:
        sys.exit(f"--{name} {us:g} us is {p} samples; the memory holds {limit} "
                 f"({limit / rate * 1e6:.3f} us at {rate / 1e6:g} MS/s)")
    return q, f" (moved from {us:g} us to {q / rate * 1e6:g} us: {q} samples, a whole number of memory words)"


def tone_loop(freqs: list[float], rate: float, limit: int) -> tuple[int, list[int], bool]:
    """-> (n, cycles per loop for each frequency, exact): the shortest loop
    (a multiple of 8, at most limit) holding whole cycles of every frequency.
    If there is none, the longest loop, with each frequency moved to the
    nearest whole number of cycles (exact False)."""
    n = S
    for f in freqs:
        n = lcm(n, Fraction(f / rate).limit_denominator(limit).denominator)
    if n > limit or any(abs(round(f / rate * n) * rate / n - f) >= 1.0 for f in freqs):
        n = limit - limit % S
        return n, [round(f / rate * n) for f in freqs], False
    return n, [round(f / rate * n) for f in freqs], True


def cis(k: int, n: int) -> np.ndarray:
    """k whole cycles across n samples."""
    return np.exp(2j * np.pi * k * np.arange(n) / n)


def check_band(what: str, f_hz: float, rate: float) -> None:
    if abs(f_hz) > 0.4 * rate:
        sys.exit(f"{what} at {f_hz / 1e6:+g} MHz is outside +-{0.4 * rate / 1e6:g} MHz "
                 f"(80% of the {rate / 1e6:g} MS/s band, where the DAC's filters still pass it)")


# ---------------------------------------------------------------------------
# the waveforms: each returns (samples, summary, scope, analyzer, extra json)
# ---------------------------------------------------------------------------
def pulse(a, rate):
    p, note = period_samples("period-us", a.period_us, rate, a.max_samples)
    w = round(a.width_us * 1e-6 * rate)
    if not 0 < w < p:
        sys.exit(f"--width-us {a.width_us:g} must be above 0 and under the period ({p / rate * 1e6:g} us)")
    off = a.offset_mhz * 1e6
    check_band("the burst's tone", off, rate)
    one = np.zeros(p, dtype=complex)
    one[:w] = np.exp(2j * np.pi * off * np.arange(w) / rate)
    x = np.tile(one, lcm(p, S) // p)
    wu, pu = w / rate * 1e6, p / rate * 1e6
    return (x, f"{wu:g} us bursts every {pu:g} us (duty {w / p:.1%}){note}",
            f"bursts of the tone, {wu:g} us long, every {pu:g} us; a flat line between them",
            f"lines every {rate / p / 1e3:g} kHz under a sinc-shaped hump centred on the TX frequency "
            f"{a.offset_mhz:+g} MHz, with nulls every {rate / w / 1e6:g} MHz",
            {"width_samples": w, "period_samples": p, "offset_hz": off})


def chirp(a, rate):
    bw = a.bw * 1e6
    if not 0 < bw <= 0.8 * rate:
        sys.exit(f"--bw {a.bw:g} MHz must be above 0 and at most {0.8 * rate / 1e6:g} MHz "
                 f"(80% of the rate)")
    p, note = period_samples("period-us", a.period_us, rate, a.max_samples)
    t = np.arange(p) / rate
    T = p / rate
    sweep = -bw if a.down else bw                  # start at -sweep/2, end at +sweep/2
    one = np.exp(2j * np.pi * (-sweep / 2 * t + sweep / (2 * T) * t * t))   # phase is 0 again at t = T
    x = np.tile(one, lcm(p, S) // p)
    way = "down" if a.down else "up"
    pu = p / rate * 1e6
    return (x, f"{a.bw:g} MHz sweep {way}, every {pu:g} us{note}",
            f"the cycles {'spread out' if a.down else 'bunch up'} across each {pu:g} us sweep, then reset; "
            f"constant height",
            f"a flat block {a.bw:g} MHz wide, from TX - {a.bw / 2:g} to TX + {a.bw / 2:g} MHz",
            {"bandwidth_hz": bw, "period_samples": p, "direction": way})


def twotone(a, rate):
    off, sep = a.offset_mhz * 1e6, a.sep * 1e6
    if sep <= 0:
        sys.exit("--sep must be above 0")
    f = [off - sep / 2, off + sep / 2]
    for fi in f:
        check_band("a tone", fi, rate)
    n, k, exact = tone_loop(f, rate, a.max_samples)
    if k[0] == k[1]:
        sys.exit(f"--sep {a.sep:g} MHz is finer than the loop can hold ({rate / n / 1e3:.3f} kHz steps)")
    x = 0.5 * (cis(k[0], n) + cis(k[1], n))
    fr = [ki * rate / n for ki in k]
    gap = fr[1] - fr[0]
    note = "" if exact else " (moved to the nearest whole number of cycles in the loop)"
    return (x, f"tones at TX {fr[0] / 1e6:+g} and {fr[1] / 1e6:+g} MHz{note}",
            f"the height swells and fades every {1e9 / gap:g} ns",
            f"two equal peaks at TX {fr[0] / 1e6:+g} and {fr[1] / 1e6:+g} MHz; any distortion shows as "
            f"smaller peaks a further {gap / 1e6:g} MHz out on each side "
            f"(TX {(2 * fr[0] - fr[1]) / 1e6:+g} and {(2 * fr[1] - fr[0]) / 1e6:+g} MHz)",
            {"tones_hz": fr, "loop_cycles": k, "exact": exact})


def am(a, rate):
    off, fm = a.offset_mhz * 1e6, a.mod_mhz * 1e6
    if not 0 < a.depth <= 1:
        sys.exit("--depth must be above 0 and at most 1")
    if fm <= 0:
        sys.exit("--mod-mhz must be above 0")
    for fi in (off - fm, off + fm):
        check_band("a sideband", fi, rate)
    n, (kc, km), exact = tone_loop([off, fm], rate, a.max_samples)
    if km == 0:
        sys.exit(f"--mod-mhz {a.mod_mhz:g} is finer than the loop can hold ({rate / n / 1e3:.3f} kHz steps)")
    env =1 + a.depth * np.cos(2 * np.pi * km * np.arange(n) / n)
    x = env * cis(kc, n)
    fc, fmr = kc * rate / n, km * rate / n
    note = "" if exact else " (moved to the nearest whole number of cycles in the loop)"
    side = 20 * np.log10(a.depth / 2)
    lo = (1 - a.depth) / (1 + a.depth)
    return (x, f"carrier at TX {fc / 1e6:+g} MHz, {fmr / 1e6:g} MHz envelope, depth {a.depth:g}{note}",
            f"an envelope repeating every {1e9 / fmr:g} ns, its narrowest point {lo:.0%} of its widest",
            f"the carrier at TX {fc / 1e6:+g} MHz with a sideband {fmr / 1e6:g} MHz each side, "
            f"{side:.1f} dB below it",
            {"carrier_hz": fc, "mod_hz": fmr, "depth": a.depth, "exact": exact})


def bpsk(a, rate):
    rs = a.symbol_mhz * 1e6
    sps_f = rate / rs if rs > 0 else 0
    sps = round(sps_f)
    if sps < 2 or abs(sps_f - sps) > 1e-9:
        sys.exit(f"--symbol-mhz {a.symbol_mhz:g}: the rate ({rate / 1e6:g} MS/s) must hold a whole number "
                 f"of samples per symbol, at least 2 (e.g. {rate / 1e6 / 200:g}, {rate / 1e6 / 100:g}, "
                 f"{rate / 1e6 / 20:g} MHz)")
    step = S // math.gcd(sps, S)                    # symbols per whole number of memory words
    if a.symbols:
        nsym = a.symbols
        if nsym * sps > a.max_samples or nsym % step:
            sys.exit(f"--symbols {nsym}: needs a multiple of {step} symbols, at most "
                     f"{a.max_samples // sps // step * step} at {sps} samples per symbol")
    else:
        nsym = a.max_samples // sps // step * step
    if nsym == 0:
        sys.exit(f"{sps} samples per symbol: not even {step} symbols fit")
    bits = np.random.default_rng(a.seed).integers(0, 2, nsym)
    x = np.repeat(1.0 - 2.0 * bits, sps).astype(complex)
    ns = 1e9 / rs
    return (x, f"{nsym} random bits at {rs / 1e6:g} Msymbol/s ({sps} samples each), seed {a.seed}",
            f"the carrier's phase flips by half a cycle where the bit changes, on a {ns:g} ns grid",
            f"a hump centred on the TX frequency, its first nulls at TX +-{rs / 1e6:g} MHz",
            {"symbol_rate_hz": rs, "samples_per_symbol": sps, "symbols": nsym, "seed": a.seed,
             "bits_hex": np.packbits(bits.astype(np.uint8)).tobytes().hex(),
             "bits_note": "bit 0 -> +1, bit 1 -> -1, one symbol after another; hex holds `symbols` bits, MSB first"})


KINDS = {"pulse": pulse, "chirp": chirp, "twotone": twotone, "am": am, "bpsk": bpsk}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="kind", required=True)
    for name, hlp in (("pulse", "bursts of a tone, then silence"),
                      ("chirp", "a frequency sweep, repeated"),
                      ("twotone", "two equal tones"),
                      ("am", "a tone with a cosine envelope"),
                      ("bpsk", "random bits, one carrier phase per bit")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("-o", "--out", default=f"{name}.npy",
                       help=f"output file (default {name}.npy; the .json goes beside it)")
        p.add_argument("--rate", type=float, choices=RATES, default=2000.0,
                       help="sample rate in MS/s; give replay.py the same --rate (default 2000)")
        p.add_argument("--max-samples", type=int, default=65536,
                       help="loop size limit; replay's memory holds 65536 (default)")
        if name == "pulse":
            p.add_argument("--width-us", type=float, default=1.0, help="burst length (default 1)")
            p.add_argument("--period-us", type=float, default=10.0, help="burst start to burst start (default 10)")
            p.add_argument("--offset-mhz", type=float, default=0.0,
                           help="the burst's tone, from the TX frequency (default 0)")
        if name == "chirp":
            p.add_argument("--bw", type=float, default=8.0, help="sweep width in MHz (default 8)")
            p.add_argument("--period-us", type=float, default=10.0, help="one sweep (default 10)")
            p.add_argument("--down", action="store_true", help="sweep down instead of up")
        if name == "twotone":
            p.add_argument("--sep", type=float, default=5.0, help="tone spacing in MHz (default 5)")
            p.add_argument("--offset-mhz", type=float, default=0.0,
                           help="the pair's centre, from the TX frequency (default 0)")
        if name == "am":
            p.add_argument("--mod-mhz", type=float, default=1.0, help="envelope frequency in MHz (default 1)")
            p.add_argument("--depth", type=float, default=0.5, help="modulation depth, 0 to 1 (default 0.5)")
            p.add_argument("--offset-mhz", type=float, default=0.0,
                           help="the carrier, from the TX frequency (default 0)")
        if name == "bpsk":
            p.add_argument("--symbol-mhz", type=float, default=10.0,
                           help="symbol rate in Msymbol/s; rate/symbol rate must be whole (default 10)")
            p.add_argument("--symbols", type=int, default=0, help="number of bits; 0 = as many as fit (default 0)")
            p.add_argument("--seed", type=int, default=1, help="seed for the random bits (default 1)")
    a = ap.parse_args(argv)
    if not S <= a.max_samples <= 65536:
        sys.exit(f"--max-samples must be from {S} to 65536")
    rate = a.rate * 1e6

    x, summary, scope, analyzer, extra = KINDS[a.kind](a, rate)
    n = len(x)
    assert n % S == 0 and n <= a.max_samples, n     # every kind above guarantees this

    np.save(a.out, x.astype(np.complex64))
    meta = a.out[:-4] + ".json" if a.out.endswith(".npy") else a.out + ".json"
    settings = {k: v for k, v in vars(a).items() if k not in ("out", "kind")}
    with open(meta, "w") as f:
        json.dump({"kind": a.kind, "rate_hz": rate, "samples": n, "loop_us": n / rate * 1e6,
                   "settings": settings, "summary": summary,
                   "on_a_scope": scope, "on_an_analyzer": analyzer, **extra,
                   "note": "complex baseband, centred on the TX frequency (replay.py --tx-mhz); "
                           "play it at rate_hz, or every frequency and time scales with the rate"},
                  f, indent=1)

    print(f"{a.kind} at {a.rate:g} MS/s: {summary}")
    print(f"loop: {n} samples ({n / rate * 1e6:g} us), repeating {rate / n:,.0f} times a second")
    print(f"on a scope: {scope}")
    print(f"on an analyzer: {analyzer}")
    print(f"wrote {a.out} and {meta}")
    print(f"send it: {REPLAY} play {a.out} --rate {a.rate:g} --tx-mhz 100")


if __name__ == "__main__":
    main()
