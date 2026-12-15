#!/usr/bin/env python3
"""make_ofdm.py -- make an OFDM frame for `replay.py play`.

The frame is a short gap of zeros, a preamble (one known OFDM symbol sent
twice, for finding the frame and estimating the channel) and then data
symbols. replay.py loops the whole frame, so a receiver sees the same frame
over and over. Data bits are scrambled (XORed with a known sequence, saved
in the .json) so that repetitive data doesn't make the samples peaky.

  python make_ofdm.py                                    # 64 subcarriers in 20 MHz, QPSK
  python make_ofdm.py --bw 40 --subcarriers 128 --mod 16qam --message "hello"
  sudo ... replay.py play ofdm.npy --rate 500 --tx-mhz 915

It writes ofdm.npy (complex baseband samples at --rate, centred on 0 Hz) and
ofdm.json (every setting and the data bits, for decoding a recording later).

  subcarrier spacing = bandwidth / subcarriers
  FFT size           = rate / spacing
  symbol             = FFT size samples, plus a cyclic prefix of --cp of that

Needs only numpy; runs on the laptop or on the board.
"""
from __future__ import annotations

import argparse
import json
import sys

import numpy as np

BITS = {"bpsk": 1, "qpsk": 2, "16qam": 4, "64qam": 6}


# ---------------------------------------------------------------------------
# bits <-> QAM symbols (Gray coded, average power 1)
# ---------------------------------------------------------------------------
def qam_map(bits: np.ndarray, mod: str) -> np.ndarray:
    if mod == "bpsk":
        return (1.0 - 2.0 * bits).astype(complex)
    k = BITS[mod]
    m = 2 ** (k // 2)                              # levels per axis
    b = bits.reshape(-1, k)

    def pam(g):                                    # Gray bits (MSB first) -> level
        n = np.zeros(len(g), dtype=int)
        acc = np.zeros(len(g), dtype=int)
        for i in range(g.shape[1]):
            acc ^= g[:, i]
            n = (n << 1) | acc
        return 2 * n - (m - 1)

    scale = 1 / np.sqrt(2 * (m * m - 1) / 3)
    return scale * (pam(b[:, :k // 2]) + 1j * pam(b[:, k // 2:]))


def qam_demap(x: np.ndarray, mod: str) -> np.ndarray:
    if mod == "bpsk":
        return (x.real < 0).astype(int)
    k = BITS[mod]
    m = 2 ** (k // 2)
    scale = 1 / np.sqrt(2 * (m * m - 1) / 3)

    def unpam(v):                                  # level -> Gray bits (MSB first)
        n = np.clip(np.round((v / scale + (m - 1)) / 2), 0, m - 1).astype(int)
        g = n ^ (n >> 1)
        return np.stack([(g >> (k // 2 - 1 - i)) & 1 for i in range(k // 2)], axis=1)

    return np.hstack([unpam(x.real), unpam(x.imag)]).ravel()


# ---------------------------------------------------------------------------
# the frame
# ---------------------------------------------------------------------------
def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", default="ofdm.npy", help="output file (default ofdm.npy; the .json goes beside it)")
    ap.add_argument("--rate", type=float, default=500, help="sample rate in MS/s; give replay.py the same --rate (default 500)")
    ap.add_argument("--bw", type=float, default=20, help="occupied bandwidth in MHz (default 20)")
    ap.add_argument("--subcarriers", type=int, default=64, help="subcarriers in use, data and pilots; the centre one stays empty (default 64)")
    ap.add_argument("--cp", type=float, default=0.25, help="cyclic prefix as a fraction of the FFT size (default 0.25)")
    ap.add_argument("--mod", choices=list(BITS), default="qpsk", help="data modulation (default qpsk)")
    ap.add_argument("--pilot-every", type=int, default=8, help="every Nth subcarrier is a known pilot; 0 = no pilots (default 8)")
    ap.add_argument("--symbols", type=int, default=0, help="data symbols; 0 = as many as fit (default 0)")
    ap.add_argument("--message", default=None, help="text to send; the rest of the frame is zeros (default: random bits)")
    ap.add_argument("--seed", type=int, default=1, help="seed for the preamble, pilots and random bits (default 1)")
    ap.add_argument("--gap-us", type=float, default=2.0, help="zeros before the preamble, in microseconds (default 2)")
    ap.add_argument("--max-samples", type=int, default=65536, help="frame size limit; replay's memory holds 65536 (default)")
    a = ap.parse_args(argv)

    rate, bw, K = a.rate * 1e6, a.bw * 1e6, a.subcarriers
    if K < 2:
        sys.exit("--subcarriers must be at least 2")
    nfft = int(round(rate * K / bw))
    spacing = rate / nfft
    bw_real = K * spacing
    if bw_real > 0.8 * rate:
        sys.exit(f"{bw_real / 1e6:g} MHz is more than 80% of the {a.rate:g} MS/s rate, "
                 "where the converter's filters cut off: lower --bw or raise --rate")
    ncp = int(round(a.cp * nfft))
    L = nfft + ncp                                 # samples per symbol

    # subcarrier numbers, 0 = centre (empty): -K/2 .. -1 and 1 .. K - K/2
    used = np.r_[np.arange(-(K // 2), 0), np.arange(1, K - K // 2 + 1)]
    pe = a.pilot_every
    is_pilot = np.zeros(K, bool)
    if pe > 0:
        is_pilot[pe // 2::pe] = True
    pilots, data = used[is_pilot], used[~is_pilot]
    if len(data) == 0:
        sys.exit("no data subcarriers left: raise --pilot-every")

    rng = np.random.default_rng(a.seed)
    preamble = 1.0 - 2.0 * rng.integers(0, 2, K)   # BPSK on every used subcarrier
    pilot_vals = 1.0 - 2.0 * rng.integers(0, 2, len(pilots))

    gap = int(round(a.gap_us * 1e-6 * rate))
    fit = (a.max_samples - gap - 2 * L) // L
    nsym = a.symbols or fit
    if fit < 1 or nsym > fit:
        sys.exit(f"{nsym if a.symbols else 1} data symbol(s) of {L} samples don't fit in {a.max_samples} samples "
                 f"after the gap and preamble (room for {max(fit, 0)}). Shorter symbols: fewer --subcarriers "
                 "for the same --bw, a lower --rate or a smaller --cp; or fewer --symbols")

    k = BITS[a.mod]
    nbits = nsym * len(data) * k
    # the payload is XORed with a known random sequence before mapping: runs of
    # identical bits (a message padded with zeros) would otherwise put the same
    # symbol on every subcarrier and make the samples very peaky
    scrambler = rng.integers(0, 2, nbits)
    if a.message is not None:
        msg = np.unpackbits(np.frombuffer(a.message.encode(), dtype=np.uint8)).astype(int)
        if len(msg) > nbits:
            sys.exit(f"message is {len(msg) // 8} bytes; this frame carries {nbits // 8}")
        payload = np.r_[msg, np.zeros(nbits - len(msg), dtype=int)]
    else:
        msg = np.zeros(0, dtype=int)
        payload = rng.integers(0, 2, nbits)
    bits = payload ^ scrambler                     # what goes on the air

    def symbol(values):                            # K values -> one symbol with its cyclic prefix
        X = np.zeros(nfft, complex)
        X[used % nfft] = values
        x = np.fft.ifft(X) * nfft / np.sqrt(K)     # average power 1
        return np.r_[x[-ncp:], x] if ncp else x

    qam = qam_map(bits, a.mod).reshape(nsym, len(data))
    parts = [np.zeros(gap, complex), symbol(preamble), symbol(preamble)]
    for s in range(nsym):
        v = np.zeros(K, complex)
        v[is_pilot] = pilot_vals
        v[~is_pilot] = qam[s]
        parts.append(symbol(v))
    frame = np.concatenate(parts)
    pad = (-len(frame)) % 8                        # replay plays whole words of 8 samples
    frame = np.r_[np.zeros(pad, complex), frame]
    gap += pad

    # self-check: demodulate the frame we just made
    back = []
    for s in range(nsym):
        start = gap + (2 + s) * L + ncp
        Y = np.fft.fft(frame[start:start + nfft]) * np.sqrt(K) / nfft
        back.append(Y[data % nfft])
    errors = int(np.sum((qam_demap(np.concatenate(back), a.mod) ^ scrambler) != payload))

    body = frame[gap:]
    papr = 10 * np.log10(np.max(np.abs(body) ** 2) / np.mean(np.abs(body) ** 2))

    np.save(a.out, frame.astype(np.complex64))
    meta = a.out[:-4] + ".json" if a.out.endswith(".npy") else a.out + ".json"
    with open(meta, "w") as f:
        json.dump({
            "rate_hz": rate, "fft_size": nfft, "cp_samples": ncp, "spacing_hz": spacing,
            "bandwidth_hz": bw_real, "subcarriers": used.tolist(), "pilot_subcarriers": pilots.tolist(),
            "pilot_values": pilot_vals.tolist(), "data_subcarriers": data.tolist(), "modulation": a.mod,
            "gap_samples": gap, "preamble_symbols": 2, "preamble_values": preamble.tolist(),
            "data_symbols": nsym, "frame_samples": len(frame), "seed": a.seed,
            "message": a.message, "message_bits": len(msg),
            "data_bits": nbits, "payload_bits_hex": np.packbits(payload).tobytes().hex(),
            "scrambler_bits_hex": np.packbits(scrambler).tobytes().hex(),
            "note": "subcarrier n sits at n * spacing_hz from the TX frequency; FFT bin = n mod fft_size; "
                    "sent bits = payload XOR scrambler, Gray-coded, filling data_subcarriers in order, "
                    "symbol after symbol; hex strings hold data_bits bits, MSB first",
        }, f, indent=1)

    print(f"OFDM at {a.rate:g} MS/s: {K} subcarriers ({len(data)} data, {len(pilots)} pilots) in "
          f"{bw_real / 1e6:.3f} MHz, spacing {spacing / 1e3:.3f} kHz, FFT {nfft}, cyclic prefix {ncp}")
    print(f"frame: {gap / rate * 1e6:.2f} us gap + 2 preamble + {nsym} data symbols of {L / rate * 1e6:.3f} us "
          f"= {len(frame)} samples ({len(frame) / rate * 1e6:.1f} us), repeating {rate / len(frame):,.0f} times a second")
    what = f'message "{a.message}" ({len(msg)} bits), then zeros' if a.message is not None else "random bits"
    print(f"data: {nbits} bits per frame ({a.mod}): {what}, scrambled")
    print(f"peak-to-average power {papr:.1f} dB; self-check: {nbits} bits decoded back, {errors} errors")
    print(f"wrote {a.out} and {meta}")
    print(f"send it: sudo /usr/local/share/pynq-venv/bin/python /home/xilinx/replay/replay.py play {a.out} "
          f"--rate {a.rate:g} --tx-mhz 915")
    if errors:
        sys.exit("self-check FAILED")


if __name__ == "__main__":
    main()
