#!/usr/bin/env python3
"""chan_est.py -- measure the channel between a ZCU111 transmitter and its
receiver with the play-and-capture setup.

    python chan_est.py measure [--mhz 915] [--dac-mask 0x4] [--out chan]
    python chan_est.py estimate --tx chan_probe.iq --rx chan_rx.iq [--bg chan_bg.iq]
    python chan_est.py probe [--out probe]     only write the probe waveform
    python chan_est.py simulate [--paths 37:-40:0] [--out sim]   synthetic files of a known channel
    python chan_est.py selftest                a simulated channel; no board needed

`measure` needs the board program and its SSH tunnel (README step 3). It
plays a probe in a loop and records the receiver, then records once more
with the transmitter off. It prints the channel's gain, each path's delay,
gain and phase, the noise on the estimate and any frequency offset, and
writes:

    chan_freq.csv     the frequency response H(f), one row per bin of the probe
    chan_impulse.csv  the impulse response h(t), one row per sample
    chan.json         the summary
    chan_probe.iq, chan_rx.iq, chan_bg.iq    the raw samples, for `estimate`

Exit code 0 when the probe came back, 2 when it did not (nothing connected).
Standard library only, like pc_client.py; Python 3.8 or newer.

How it works. The probe is one period of N samples (4096 by default, 8 us at
512 MS/s) with equal power in every bin across --bw-mhz and none at DC. It is
played in a loop, so after the first period every period of the recording
is the same apart from noise. The first period is skipped, the others are
averaged (63 periods: 18 dB less noise), and the averaged spectrum is divided
by the probe's: H[k] = Y[k] / X[k]. Playing and recording start on the same
clock tick, so a delay found here is the real delay from transmitter to
receiver, modulo the probe period. The noise is measured from how much the
periods differ from their average.
"""
import argparse
import array
import bisect
import cmath
import csv
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pc_client import MAX_SAMPLES, RATE_MSPS, Client  # noqa: E402

FULL_SCALE = 32767
SPUR_RATIO = 15.0      # a bin is a spur when, with the transmitter off, it stands 11.8 dB over its noise
MIN_SNR_DB = 10.0      # below this (after averaging) the probe did not come back
MAX_DRIFT_DEG = 30.0   # a frequency offset that turns the phase more than this over the recording is removed
_TWIDDLES = {}


# ---- FFT and small helpers
def fft(a, inverse=False):
    """Radix-2 FFT of a list of complex numbers; the length must be a power
    of two. The inverse includes the 1/n."""
    n = len(a)
    if n < 1 or n & (n - 1):
        raise ValueError(f"FFT length {n} is not a power of two")
    a = list(a)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            a[i], a[j] = a[j], a[i]
    key = (n, inverse)
    if key not in _TWIDDLES:
        sign = 2j if inverse else -2j
        _TWIDDLES[key] = [cmath.exp(sign * math.pi * k / n) for k in range(n // 2)]
    tw = _TWIDDLES[key]
    size = 2
    while size <= n:
        half, step = size // 2, n // size
        for k in range(half):
            w = tw[k * step]
            for s in range(k, n, size):
                t = a[s + half] * w
                u = a[s]
                a[s] = u + t
                a[s + half] = u - t
        size *= 2
    if inverse:
        a = [v / n for v in a]
    return a


def signed(k, n):
    """Bin k of an n-point FFT as a signed frequency index, -n/2 .. n/2-1."""
    return k - n if k >= n // 2 else k


def _db10(p):
    return 10 * math.log10(p) if p and p > 0 else None


def _r(v, nd):
    return None if v is None else round(v, nd)


def iq_from_bytes(data):
    """The board's format (int16 I, Q, little-endian) -> complex numbers in counts."""
    s = array.array("h")
    s.frombytes(data[:len(data) // 4 * 4])
    if sys.byteorder != "little":
        s.byteswap()
    return [complex(i, q) for i, q in zip(s[0::2], s[1::2])]


def iq_to_bytes(x):
    s = array.array("h")
    for v in x:
        s.append(max(-32768, min(32767, int(round(v.real)))))
        s.append(max(-32768, min(32767, int(round(v.imag)))))
    if sys.byteorder != "little":
        s.byteswap()
    return s.tobytes()


def read_iq(path):
    with open(path, "rb") as f:
        return iq_from_bytes(f.read())


def write_iq(path, x):
    with open(path, "wb") as f:
        f.write(iq_to_bytes(x))


# ---- the probe
def make_probe(n=4096, bw_mhz=400.0, amp=0.5, rate=RATE_MSPS):
    """One period of the probe: n complex samples in counts, equal power in
    every bin within +-bw_mhz/2 except DC, peak |x| = amp * full scale.
    Newman phases (pi i^2 / m) keep its peak-to-average power low."""
    if n < 16 or n & (n - 1) or n > MAX_SAMPLES:
        raise ValueError(f"--n must be a power of two from 16 to {MAX_SAMPLES}")
    if not 0 < amp <= 1:
        raise ValueError("--amp must be in (0, 1]")
    half = int(bw_mhz / 2 / rate * n + 1e-9)
    if half < 1 or 2 * half >= n:
        raise ValueError(f"--bw-mhz must be from {2 * rate / n:g} to under {rate:g} MHz")
    ks = [s for s in range(-half, half + 1) if s != 0]
    spec = [0j] * n
    for i, s in enumerate(ks):
        spec[s % n] = cmath.exp(1j * math.pi * i * i / len(ks))
    x = fft(spec, inverse=True)
    g = amp * FULL_SCALE / max(abs(v) for v in x)
    return [complex(round(v.real * g), round(v.imag * g)) for v in x]


def papr_db(x):
    p = [abs(v) ** 2 for v in x]
    return 10 * math.log10(max(p) / (sum(p) / len(p)))


# ---- the estimate
def _periods(y, n, skip):
    return [y[skip + i * n: skip + (i + 1) * n] for i in range((len(y) - skip) // n)]


def _spectra(periods, noise_periods):
    """Spectrum of the average period, and the noise power in each bin of
    one period, measured from how much the periods differ from the average."""
    p, n = len(periods), len(periods[0])
    acc = [0j] * n
    for seg in periods:
        acc = [a + b for a, b in zip(acc, seg)]
    mean = [a / p for a in acc]
    q = min(p, noise_periods)
    nz = [0.0] * n
    for seg in periods[:q]:
        r = fft([a - b for a, b in zip(seg, mean)])
        nz = [z + v.real * v.real + v.imag * v.imag for z, v in zip(nz, r)]
    return fft(mean), [z / q * p / (p - 1) for z in nz]


def _freq_offset(spectra, bins, n, rate):
    """Frequency offset (Hz) from the phase step between successive periods,
    measured only in `bins` (the probe's, without spurs or DC), so a tone
    that is the same in every period cannot pull it towards zero.
    Unambiguous within +-rate/(2n): +-62.5 kHz for n = 4096."""
    c = 0j
    for a, b in zip(spectra, spectra[1:]):
        c += sum(b[k] * a[k].conjugate() for k in bins)
    return cmath.phase(c) / (2 * math.pi * n) * rate * 1e6 if c else 0.0


def estimate(x, y, bg=None, rate=RATE_MSPS, skip_periods=1, noise_periods=16, upsample=8,
             dyn_db=25.0, center_mhz=None, cfo_correct=True):
    """Channel estimate from one probe period x and a recording y that
    started on the same clock tick as the looped playback (both lists of
    complex counts). bg: an optional recording with the transmitter off,
    to find spurs that are there without the probe. Returns a dict; see
    report() and write_results()."""
    n = len(x)
    if n < 16 or n & (n - 1):
        raise ValueError(f"the probe has {n} samples; it must be a power of two, 16 or more")
    skip = skip_periods * n
    p = (len(y) - skip) // n
    if p < 2:
        raise ValueError(f"the recording has {len(y)} samples; it needs at least {skip + 2 * n} "
                         f"({skip_periods} period(s) skipped plus 2 to average)")
    fs = rate * 1e6
    warnings = []
    peak_rx = max(max(abs(v.real), abs(v.imag)) for v in y)
    if peak_rx >= 32000:
        warnings.append(f"the receiver clipped (peak {peak_rx:.0f} of 32767): lower --amp or add attenuation")

    X = fft(x)
    xmax = max(abs(v) for v in X)
    if xmax == 0:
        raise ValueError("the probe is all zeros")
    excited = [abs(v) > 0.1 * xmax for v in X]
    ss = [signed(k, n) for k in range(n) if excited[k]]
    smin, smax = min(ss), max(ss)
    order = [s % n for s in range(smin, smax + 1)]          # every bin of the band, low to high

    spurs = set()
    if bg is not None:
        pb = (len(bg) - skip) // n
        if pb >= 2:
            yb, nb = _spectra(_periods(bg, n, skip), noise_periods)
            for k in order:
                v = nb[k] / pb
                if v > 0 and (abs(yb[k]) ** 2 - v) / v > SPUR_RATIO:
                    spurs.add(k)
        else:
            warnings.append("the transmitter-off recording is too short; spurs were not checked")
    flag = {}
    for k in order:
        flag[k] = ("dc" if k == 0 else "gap" if not excited[k] else "spur" if k in spurs else "ok")
    use = [k for k in order if flag[k] == "ok"]
    if not use:
        raise ValueError("the probe has no usable bins")

    # the spectrum of every period; the offset from how the probe's bins turn from one to the next
    spectra = [fft(seg) for seg in _periods(y, n, skip)]
    cfo = _freq_offset(spectra, use, n, rate)
    drift = 360.0 * cfo * len(y) / fs
    corrected = False
    if cfo_correct and abs(drift) > MAX_DRIFT_DEG:
        y = [v * cmath.exp(-2j * math.pi * cfo * t / fs) for t, v in enumerate(y)]
        spectra = [fft(seg) for seg in _periods(y, n, skip)]
        corrected = True
    Y = {k: sum(f[k] for f in spectra) / p for k in order}
    noise = {k: sum(abs(f[k] - Y[k]) ** 2 for f in spectra) / (p - 1) for k in order}   # one period's

    H = {k: Y[k] / X[k] for k in order if excited[k]}
    nvar = {k: noise[k] / p for k in order}                 # noise power left in the average
    sig = {k: max(abs(Y[k]) ** 2 - nvar[k], 0.0) for k in order}
    s_tot, n_tot = sum(sig[k] for k in use), sum(noise[k] for k in use)
    snr1 = _db10(s_tot / n_tot) if n_tot > 0 and s_tot > 0 else None
    snr = snr1 + 10 * math.log10(p) if snr1 is not None else None
    gain = _db10(sum(sig[k] / abs(X[k]) ** 2 for k in use) / len(use))
    # noise on the frequency offset: phase noise of the period-to-period correlation
    v_tot = sum(2 * sig[k] * noise[k] + noise[k] ** 2 for k in use)
    cfo_sd = math.sqrt(v_tot / (2 * (p - 1))) / s_tot / (2 * math.pi * n) * fs if s_tot > 0 else None

    # impulse response: Hann window over the band (side lobes under -31 dB),
    # scaled so that a single path of gain g peaks at |g|
    sv = [signed(k, n) for k in order]
    win = [0.5 - 0.5 * math.cos(2 * math.pi * (s - smin + 1) / (smax - smin + 2)) for s in sv]
    wsum = sum(win)

    def impulse(hb, size):
        z = [0j] * size
        for s, w, k in zip(sv, win, order):
            z[s % size] = w * hb[k]
        return [v * size / wsum for v in fft(z, inverse=True)]

    hb = {k: (H[k] if flag[k] == "ok" else 0j) for k in order}
    h1 = impulse(hb, n)
    d0 = max(range(n), key=lambda t: abs(h1[t]))
    # fill DC, spur and gap bins from their neighbours, with the bulk delay taken out first
    ramp = {k: cmath.exp(2j * math.pi * signed(k, n) * d0 / n) for k in order}
    fs_ = [signed(k, n) for k in use]
    fv = [H[k] * ramp[k] for k in use]
    for k in order:
        if flag[k] == "ok":
            continue
        s = signed(k, n)
        j = bisect.bisect_left(fs_, s)
        if j == 0:
            v = fv[0]
        elif j == len(fs_):
            v = fv[-1]
        else:
            t = (s - fs_[j - 1]) / (fs_[j] - fs_[j - 1])
            v = fv[j - 1] * (1 - t) + fv[j] * t
        hb[k] = v / ramp[k]
    size = n * upsample
    hu = impulse(hb, size)
    mags = [abs(v) for v in hu]
    hvar = sum(w * w * nvar[k] / abs(X[k]) ** 2 for w, k in zip(win, order) if flag[k] == "ok") / wsum ** 2
    floor = math.sqrt(hvar)

    found = snr is not None and snr >= MIN_SNR_DB
    paths = []
    if found:
        thr = max(max(mags) * 10 ** (-dyn_db / 20), 5 * floor)
        for i in range(size):
            b = mags[i]
            if b <= thr:
                continue
            a, c = mags[i - 1], mags[(i + 1) % size]
            if not (b >= a and b > c):
                continue
            den = a - 2 * b + c
            dlt = 0.5 * (a - c) / den if den else 0.0
            pk = b - 0.25 * (a - c) * dlt
            tau = ((i + dlt) / upsample) % n
            paths.append({"delay_samples": tau, "delay_ns": tau / rate * 1e3, "gain_db": 20 * math.log10(pk),
                          "phase_deg": math.degrees(cmath.phase(hu[i])), "amp": pk})
        found = bool(paths)
    dref, spread = None, None
    if paths:
        top = max(paths, key=lambda q: q["amp"])
        dref = top["delay_samples"]
        for q in paths:
            q["relative_ns"] = (((q["delay_samples"] - dref + n / 2) % n) - n / 2) / rate * 1e3
            q["strongest"] = q is top
        paths.sort(key=lambda q: q["relative_ns"])
        pw = [q["amp"] ** 2 for q in paths]
        mu = sum(w * q["relative_ns"] for w, q in zip(pw, paths)) / sum(pw)
        spread = math.sqrt(sum(w * (q["relative_ns"] - mu) ** 2 for w, q in zip(pw, paths)) / sum(pw))
        for q in paths:
            del q["amp"]
            for key, nd in (("delay_samples", 4), ("delay_ns", 4), ("relative_ns", 4), ("gain_db", 3),
                            ("phase_deg", 2)):
                q[key] = round(q[key], nd)

    # ripple: |H|^2 smoothed over 2 MHz (so per-bin noise does not count), 1st to 99th percentile
    wid = max(1, int(round(2.0 / (rate / n))))
    pw = [abs(H[k]) ** 2 for k in use]
    sm = [sum(pw[i:i + wid]) / len(pw[i:i + wid]) for i in range(0, max(1, len(pw) - wid + 1))]
    mag_db = sorted(10 * math.log10(v) for v in sm if v > 0)
    ripple = (mag_db[int(0.99 * (len(mag_db) - 1))] - mag_db[int(0.01 * (len(mag_db) - 1))]) if mag_db else None
    bins = []
    for k, s in zip(order, sv):
        h = H.get(k)
        off = s * rate / n
        pmd = None
        if h and dref is not None:
            pmd = math.degrees(cmath.phase(h * cmath.exp(2j * math.pi * s * dref / n)))
        bins.append({"bin": s, "offset_mhz": off, "rf_mhz": None if center_mhz is None else center_mhz + off,
                     "h": h, "snr_db": _db10(sig[k] / nvar[k]) if nvar[k] > 0 else None,
                     "phase_minus_delay_deg": pmd, "flag": flag[k]})
    if found and abs(drift) > MAX_DRIFT_DEG and not corrected:
        warnings.append(f"the phase drifts {drift:.0f} deg over the recording; averaging lost signal")
    return {
        "signal_found": found, "n": n, "rate_msps": rate, "period_us": n / rate, "bin_khz": rate * 1e3 / n,
        "recorded_samples": len(y), "skipped_periods": skip_periods, "averaged_periods": p,
        "center_mhz": center_mhz, "band_mhz": [smin * rate / n, smax * rate / n],
        "band_bins": len(order), "used_bins": len(use), "probe_papr_db": round(papr_db(x), 2),
        "snr_db_per_period": _r(snr1, 2), "snr_db": _r(snr, 2), "gain_db": _r(gain, 3),
        "ripple_db": _r(ripple, 3) if found else None,
        "impulse_floor_db": _r(20 * math.log10(floor) if floor > 0 else None, 2),
        "paths": paths, "rms_delay_spread_ns": _r(spread, 4),
        "freq_offset_hz": round(cfo, 3) if found else None,
        "freq_offset_noise_hz": _r(cfo_sd, 3) if found else None,
        "drift_deg": round(drift, 2) if found else None, "freq_offset_corrected": corrected and found,
        "spur_mhz": [signed(k, n) * rate / n for k in sorted(spurs, key=lambda k: signed(k, n))],
        "warnings": warnings, "bins": bins, "h": [hu[t * upsample] for t in range(n)],
    }


# ---- output
def report(res, log=print):
    n, rate = res["n"], res["rate_msps"]
    lo, hi = res["band_mhz"]
    log(f"probe: {n} samples ({res['period_us']:g} us) looped, {res['used_bins']} bins from {lo:+.1f} to "
        f"{hi:+.1f} MHz, peak-to-average {res['probe_papr_db']:.1f} dB")
    k = res["skipped_periods"]
    log(f"recording: {res['recorded_samples']} samples; first {'period' if k == 1 else f'{k} periods'} skipped, "
        f"{res['averaged_periods']} averaged")
    for w in res["warnings"]:
        log(f"WARNING: {w}")
    if res["spur_mhz"]:
        log("spurs left out (there with the transmitter off too): "
            + ", ".join(f"{f:+.3f}" for f in res["spur_mhz"]) + " MHz")
    if not res["signal_found"]:
        s = res["snr_db"]
        log(f"NO SIGNAL: the probe did not come back above the noise (SNR after averaging "
            f"{'below 0' if s is None else f'{s:.1f}'} dB, needs {MIN_SNR_DB:g}). Is a cable or antenna connected?")
        return
    log(f"SNR in the band: {res['snr_db_per_period']:.1f} dB in one period, {res['snr_db']:.1f} dB after averaging")
    log(f"gain: {res['gain_db']:.2f} dB (DAC full scale to ADC full scale), ripple {res['ripple_db']:.2f} dB "
        f"across the band (2 MHz smoothing)")
    log(f"paths (delay from the start of playback, modulo {res['period_us']:g} us):")
    for q in res["paths"]:
        log(f"  {q['delay_samples']:10.3f} samples {q['delay_ns']:10.3f} ns {q['gain_db']:8.2f} dB "
            f"{q['phase_deg']:8.1f} deg" + ("   strongest" if q["strongest"] else ""))
    log(f"rms delay spread: {res['rms_delay_spread_ns']:.3f} ns")
    log(f"frequency offset: {res['freq_offset_hz']:+.1f} Hz, noise {res['freq_offset_noise_hz']:.1f} Hz RMS "
        f"({res['drift_deg']:+.1f} deg over the recording"
        f"{', corrected' if res['freq_offset_corrected'] else ''})")


def write_results(prefix, res):
    def num(v, nd):
        return "" if v is None else f"{v:.{nd}f}"

    with open(prefix + "_freq.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["bin", "offset_mhz", "rf_mhz", "h_re", "h_im", "mag_db", "phase_deg",
                    "phase_minus_delay_deg", "snr_db", "flag"])
        for b in res["bins"]:
            h = b["h"]
            w.writerow([b["bin"], num(b["offset_mhz"], 6), num(b["rf_mhz"], 6),
                        num(h.real if h else None, 9), num(h.imag if h else None, 9),
                        num(20 * math.log10(abs(h)) if h else None, 4),
                        num(math.degrees(cmath.phase(h)) if h else None, 3),
                        num(b["phase_minus_delay_deg"], 3), num(b["snr_db"], 2), b["flag"]])
    with open(prefix + "_impulse.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sample", "delay_ns", "h_re", "h_im", "mag_db"])
        for t, h in enumerate(res["h"]):
            w.writerow([t, f"{t / res['rate_msps'] * 1e3:.4f}", f"{h.real:.9f}", f"{h.imag:.9f}",
                        num(20 * math.log10(abs(h)) if h else None, 3)])
    with open(prefix + ".json", "w") as f:
        json.dump({k: v for k, v in res.items() if k not in ("bins", "h")}, f, indent=1)
    return [prefix + "_freq.csv", prefix + "_impulse.csv", prefix + ".json"]


# ---- with the board
def measure(cl, n=4096, bw_mhz=400.0, amp=0.5, rx=MAX_SAMPLES, mhz=None, dac_mask=None,
            background=True, skip_periods=1, cfo_correct=True, out="chan", log=print):
    """Play the probe in a loop, record, record again with the transmitter
    off, save the raw samples under `out`, and return estimate()'s dict."""
    if not 0 < rx <= MAX_SAMPLES:
        raise ValueError(f"--rx must be 1..{MAX_SAMPLES}")
    if rx < (skip_periods + 2) * n:
        raise ValueError(f"--rx {rx} is too short for --n {n}: it needs {(skip_periods + 2) * n} or more")
    info, _ = cl.request({"cmd": "info"})
    hdr = {"cmd": "config"}
    if mhz is not None:
        hdr.update(tx_mhz=mhz, rx_mhz=mhz)
    if dac_mask is not None:
        hdr["dac_mask"] = dac_mask
    if len(hdr) > 1:
        info, _ = cl.request(hdr)
    if info["tx_mhz"] != info["rx_mhz"]:
        raise ValueError(f"the DAC is tuned to {info['tx_mhz']:g} MHz and the ADC to {info['rx_mhz']:g} MHz: "
                         "give --mhz to tune both to one frequency")
    rate = float(info.get("rate_msps", RATE_MSPS))
    x = make_probe(n, bw_mhz, amp, rate)
    log(f"{'MOCK board' if info.get('mock') else 'board'}: {info['tx_mhz']:g} MHz, DAC mask "
        f"{info['dac_mask']:#x}; playing the probe and recording {rx} samples")
    reply, data = cl.request({"cmd": "run", "rx_samples": rx, "loop": True}, iq_to_bytes(x))
    y = iq_from_bytes(data)
    bg, reply_bg = None, None
    if background:
        log("recording again with the transmitter off")
        reply_bg, data_bg = cl.request({"cmd": "run", "rx_samples": rx})
        bg = iq_from_bytes(data_bg)
    write_iq(out + "_probe.iq", x)
    for name, r, d in (("rx", reply, y), ("bg", reply_bg, bg)):
        if d is None:
            continue
        write_iq(f"{out}_{name}.iq", d)
        with open(f"{out}_{name}.json", "w") as f:
            json.dump(dict(r, format="complex int16 I,Q little-endian"), f, indent=1)
    res = estimate(x, y, bg, rate=rate, skip_periods=skip_periods, center_mhz=info["tx_mhz"],
                   cfo_correct=cfo_correct)
    for r in (reply, reply_bg):
        st = (r or {}).get("status", {})
        bad = [k for k in ("dac_stall", "adc_gap", "tx_len_clamped", "rx_len_clamped") if st.get(k)]
        if bad:
            res["warnings"].append(f"the board flagged {bad} on a run")
    res["dac_mask"] = info["dac_mask"]
    res["mock"] = bool(info.get("mock"))
    return res


# ---- a simulated channel, for selftest and for trying things without a board
def simulate(x, paths, rx, noise_rms=0.0, spur=None, cfo_hz=0.0, rate=RATE_MSPS, seed=1):
    """What the receiver would record if x were looped through a channel of
    paths [(delay in samples, gain, phase in degrees)] from the start of
    playback: nothing until the first path arrives, then the steady state.
    spur: (offset MHz, amplitude in counts), a tone that is there anyway.
    cfo_hz: frequency offset of the received signal. noise_rms: complex
    noise, counts RMS."""
    n = len(x)
    X = fft(x)
    hk = [sum(g * cmath.exp(1j * math.radians(ph) - 2j * math.pi * signed(k, n) * d / n) for d, g, ph in paths)
          for k in range(n)]
    yss = fft([a * b for a, b in zip(X, hk)], inverse=True)
    first = int(min(d for d, _, _ in paths)) if paths else rx
    rng = random.Random(seed)
    sd = noise_rms / math.sqrt(2)
    rot, turn = cmath.exp(2j * math.pi * cfo_hz / (rate * 1e6)), 1 + 0j
    y = []
    for t in range(rx):
        v = yss[t % n] * turn if t >= first else 0j
        turn *= rot
        if spur:
            v += spur[1] * cmath.exp(2j * math.pi * spur[0] / rate * t + 0.7j)
        y.append(v + complex(rng.gauss(0, sd), rng.gauss(0, sd)))
    return y


def parse_paths(text):
    """"37:-40:0,112.6:-46:120" -> [(37.0, -40.0, 0.0), (112.6, -46.0, 120.0)]:
    delay in samples, gain in dB, phase in degrees. "" -> no paths."""
    out = []
    for item in filter(None, (t.strip() for t in text.split(","))):
        parts = item.split(":")
        if len(parts) != 3:
            raise ValueError(f"path {item!r}: write delay_samples:gain_dB:phase_deg, e.g. 37:-40:0")
        out.append(tuple(float(v) for v in parts))
    return out


def write_simulation(out, paths_db, noise_rms=28.0, spur=None, cfo_hz=0.0, n=4096, bw_mhz=400.0, amp=0.5,
                     rx=MAX_SAMPLES, mhz=915.0, seed=1, log=print):
    """Write the files `measure` would have written for a known channel:
    out_probe.iq, out_rx.iq and out_bg.iq, with .json files that hold the
    truth, so `estimate` can compare its answer with it."""
    if not 0 < rx <= MAX_SAMPLES:
        raise ValueError(f"--rx must be 1..{MAX_SAMPLES}")
    for d, _, _ in paths_db:
        if not 0 <= d < n:
            raise ValueError(f"path delay {d:g} must be from 0 to under {n} samples (one probe period)")
    x = make_probe(n, bw_mhz, amp)
    lin = [(d, 10 ** (g / 20), ph) for d, g, ph in paths_db]
    y = simulate(x, lin, rx, noise_rms, spur, cfo_hz, seed=seed)
    bg = simulate(x, [], rx, noise_rms, spur, seed=seed + 1000)
    truth = {"paths": [{"delay_samples": d, "delay_ns": d / RATE_MSPS * 1e3, "gain_db": g, "phase_deg": ph}
                       for d, g, ph in paths_db],
             "noise_rms": noise_rms, "spur_mhz": spur[0] if spur else None, "spur_amp": spur[1] if spur else None,
             "cfo_hz": cfo_hz, "seed": seed}
    write_iq(out + "_probe.iq", x)
    for name, d, extra in (("rx", y, {"truth": truth}), ("bg", bg, {})):
        write_iq(f"{out}_{name}.iq", d)
        with open(f"{out}_{name}.json", "w") as f:
            json.dump(dict({"simulated": True, "tx_mhz": mhz, "rx_mhz": mhz, "rate_msps": RATE_MSPS,
                            "rx_samples": rx, "tx_samples": n, "loop": name == "rx",
                            "format": "complex int16 I,Q little-endian"}, **extra), f, indent=1)
    log(f"wrote {out}_probe.iq ({n} samples), {out}_rx.iq and {out}_bg.iq ({rx} samples each), and their .json")
    log("the channel:" if paths_db else "the channel: no paths, noise only (like nothing plugged in)")
    for d, g, ph in paths_db:
        log(f"  {d:10.3f} samples {d / RATE_MSPS * 1e3:10.3f} ns {g:8.2f} dB {ph:8.1f} deg")
    log(f"noise {noise_rms:g} counts RMS; " + (f"spur at {spur[0]:+g} MHz, {spur[1]:g} counts; " if spur else "no spur; ")
        + (f"frequency offset {cfo_hz:+g} Hz" if cfo_hz else "no frequency offset"))
    log(f"estimate it:  python chan_est.py estimate --tx {out}_probe.iq --rx {out}_rx.iq --bg {out}_bg.iq --out {out}")
    return truth


def compare_truth(res, truth, log=print):
    """Print the estimate next to the truth of a simulation."""
    n, rate = res["n"], res["rate_msps"]
    log("compared with the truth in the .json:")
    tp, got = truth.get("paths", []), list(res["paths"])
    if not tp:
        log("  no paths (noise only): " + ("NO SIGNAL, as it should be" if not res["signal_found"]
                                           else f"WRONG, found {len(got)} path(s)"))
    for t in tp:
        near = min(got, key=lambda q: abs((q["delay_samples"] - t["delay_samples"] + n / 2) % n - n / 2),
                   default=None)
        dd = None if near is None else (near["delay_samples"] - t["delay_samples"] + n / 2) % n - n / 2
        if near is None or abs(dd) > 1.0:
            log(f"  {t['delay_samples']:10.3f} samples {t['gain_db']:8.2f} dB {t['phase_deg']:8.1f} deg   NOT FOUND")
            continue
        got.remove(near)
        dp = (near["phase_deg"] - t["phase_deg"] + 180) % 360 - 180
        log(f"  {t['delay_samples']:10.3f} samples {t['gain_db']:8.2f} dB {t['phase_deg']:8.1f} deg   found, off by "
            f"{dd:+.3f} samples ({dd / rate * 1e3:+.3f} ns), {near['gain_db'] - t['gain_db']:+.2f} dB, {dp:+.1f} deg")
    for q in got:
        log(f"  extra path found at {q['delay_samples']:.3f} samples, {q['gain_db']:.2f} dB (not in the truth)")
    if truth.get("spur_mhz") is not None:
        log(f"  spur at {truth['spur_mhz']:+g} MHz: " + ("left out, as it should be"
                                                       if truth["spur_mhz"] in res["spur_mhz"] else "NOT FOUND"))
    if truth.get("cfo_hz") and res["signal_found"]:
        log(f"  frequency offset {truth['cfo_hz']:+g} Hz: found {res['freq_offset_hz']:+.1f} Hz")


def selftest(log=print):
    """Two paths, a spur and noise through simulate(); checks the estimate."""
    n, rate = 1024, RATE_MSPS
    paths = [(137.3, 0.01, 30.0), (149.8, 0.004, -100.0)]
    spur = (50.0, 40.0)
    x = make_probe(n, 400.0, 0.5)
    y = simulate(x, paths, 32 * n, noise_rms=30.0, spur=spur, seed=2)
    bg = simulate(x, [], 32 * n, noise_rms=30.0, spur=spur, seed=3)
    res = estimate(x, y, bg)
    report(res, log)
    fails = []
    got = res["paths"]
    if len(got) != len(paths):
        fails.append(f"found {len(got)} paths, expected {len(paths)}")
    for (d, g, ph), q in zip(paths, got):
        if abs(q["delay_samples"] - d) > 0.05:
            fails.append(f"path at {d}: delay {q['delay_samples']}")
        if abs(q["gain_db"] - 20 * math.log10(g)) > 0.5:
            fails.append(f"path at {d}: gain {q['gain_db']} dB, expected {20 * math.log10(g):.2f}")
        if abs((q["phase_deg"] - ph + 180) % 360 - 180) > 5:
            fails.append(f"path at {d}: phase {q['phase_deg']}, expected {ph}")
    if res["spur_mhz"] != [spur[0]]:
        fails.append(f"spurs {res['spur_mhz']}, expected [{spur[0]}]")
    quiet = estimate(x, simulate(x, [], 32 * n, noise_rms=30.0, seed=4))
    if quiet["signal_found"]:
        fails.append("noise alone was reported as a signal")
    log(f"noise alone: signal found = {quiet['signal_found']} (expected False)")
    for f in fails:
        log(f"FAIL: {f}")
    log("SELFTEST: " + ("FAIL" if fails else "PASS"))
    return not fails


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def probe_opts(p):
        p.add_argument("--n", type=int, default=4096, help="probe period in samples, a power of two (4096)")
        p.add_argument("--bw-mhz", type=float, default=400.0, help="probe bandwidth around the NCO (400)")
        p.add_argument("--amp", type=float, default=0.5, help="probe peak, fraction of full scale (0.5)")

    def est_opts(p):
        p.add_argument("--skip-periods", type=int, default=1, help="periods skipped at the start (1)")
        p.add_argument("--no-cfo-correct", action="store_true", help="do not remove a frequency offset")
        p.add_argument("--out", default="chan", help="output prefix (chan)")

    m = sub.add_parser("measure", help="play the probe, record, estimate (needs the board program)")
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=49800)
    probe_opts(m)
    m.add_argument("--rx", type=int, default=MAX_SAMPLES, help=f"samples to record ({MAX_SAMPLES})")
    m.add_argument("--mhz", type=float, help="tune the DAC and the ADC to this frequency first")
    m.add_argument("--dac-mask", type=lambda s: int(s, 0), help="DAC229 channels that play (bit n = channel n)")
    m.add_argument("--no-background", action="store_true", help="skip the transmitter-off recording")
    est_opts(m)
    e = sub.add_parser("estimate", help="estimate from saved .iq files")
    e.add_argument("--tx", required=True, help="one period of the looped probe (.iq)")
    e.add_argument("--rx", required=True, help="the recording (.iq)")
    e.add_argument("--bg", help="a recording with the transmitter off (.iq), to find spurs")
    e.add_argument("--center-mhz", type=float, help="NCO frequency (default: from the recording's .json)")
    e.add_argument("--rate-msps", type=float, default=RATE_MSPS)
    est_opts(e)
    pr = sub.add_parser("probe", help="write the probe as a .iq file")
    probe_opts(pr)
    pr.add_argument("--out", default="probe", help="output prefix (probe)")
    sm = sub.add_parser("simulate", help="write synthetic files of a known channel, for `estimate`")
    probe_opts(sm)
    sm.add_argument("--paths", default="37:-40:0",
                    help='paths "delay_samples:gain_dB:phase_deg,..." (37:-40:0); "" for noise only')
    sm.add_argument("--noise", type=float, default=28.0, help="receiver noise, counts RMS (28)")
    sm.add_argument("--spur-mhz", type=float, help="add a tone at this offset, there with the transmitter off too")
    sm.add_argument("--spur-amp", type=float, default=40.0, help="the tone's amplitude in counts (40)")
    sm.add_argument("--cfo-hz", type=float, default=0.0, help="frequency offset of the received signal (0)")
    sm.add_argument("--rx", type=int, default=MAX_SAMPLES, help=f"samples to record ({MAX_SAMPLES})")
    sm.add_argument("--mhz", type=float, default=915.0, help="NCO frequency to write in the .json (915)")
    sm.add_argument("--seed", type=int, default=1, help="noise seed (1)")
    sm.add_argument("--out", default="sim", help="output prefix (sim)")
    sub.add_parser("selftest", help="check the estimate on a simulated channel")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "selftest":
            return 0 if selftest() else 1
        if a.cmd == "probe":
            x = make_probe(a.n, a.bw_mhz, a.amp)
            write_iq(a.out + ".iq", x)
            print(f"wrote {a.out}.iq: {a.n} samples, {a.bw_mhz:g} MHz wide, peak-to-average {papr_db(x):.1f} dB")
            print(f"play it:  python pc_client.py run --tx {a.out}.iq --loop --rx {MAX_SAMPLES} --out capture")
            print(f"then:     python chan_est.py estimate --tx {a.out}.iq --rx capture.iq")
            return 0
        if a.cmd == "simulate":
            spur = (a.spur_mhz, a.spur_amp) if a.spur_mhz is not None else None
            write_simulation(a.out, parse_paths(a.paths), a.noise, spur, a.cfo_hz, a.n, a.bw_mhz, a.amp,
                             a.rx, a.mhz, a.seed)
            return 0
        truth = None
        if a.cmd == "measure":
            res = measure(Client(a.host, a.port), a.n, a.bw_mhz, a.amp, a.rx, a.mhz, a.dac_mask,
                          not a.no_background, a.skip_periods, not a.no_cfo_correct, a.out)
        else:
            center = a.center_mhz
            meta = os.path.splitext(a.rx)[0] + ".json"
            if os.path.exists(meta):
                with open(meta) as f:
                    meta = json.load(f)
                truth = meta.get("truth")
                if center is None:
                    center = meta.get("tx_mhz")
            res = estimate(read_iq(a.tx), read_iq(a.rx), read_iq(a.bg) if a.bg else None, rate=a.rate_msps,
                           skip_periods=a.skip_periods, center_mhz=center, cfo_correct=not a.no_cfo_correct)
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    report(res)
    if truth is not None:
        compare_truth(res, truth)
    print("wrote " + ", ".join(write_results(a.out, res)))
    return 0 if res["signal_found"] else 2


if __name__ == "__main__":
    sys.exit(main())
