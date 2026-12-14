#!/usr/bin/env python3
"""my_experiment.py -- a starting point for your own laptop-side code.

It plays a waveform on the ZCU111's transmitters, records the receiver at
the same moment, and gives you both as lists of complex numbers, scaled
so that 1.0 is full scale. Write your own signal in make_waveform() and
your own processing in analyse().

Before running it, start the board program and its SSH tunnel (README
step 3). Standard library only, like pc_client.py.
"""
import array
import cmath
import math
import sys

from pc_client import RATE_MSPS, Client

FULL_SCALE = 32767


def make_waveform(n=4096):
    """The transmit signal: n complex samples, each with |x| <= 1, at
    RATE_MSPS (512 MS/s). With loop=True below it repeats, so keep a whole
    number of cycles in it. Here: a 10 MHz tone at half scale."""
    cycles = round(10.0 * n / RATE_MSPS)
    return [0.5 * cmath.exp(2j * math.pi * cycles * i / n) for i in range(n)]


def analyse(tx, rx):
    """Your processing. rx is what the receiver recorded, from the same
    instant the transmitter started. Here: the receiver's average power."""
    power = sum(abs(v) ** 2 for v in rx) / len(rx)
    print(f"sent {len(tx)} samples, recorded {len(rx)}; "
          f"received power {10 * math.log10(power + 1e-30):.1f} dBFS")


def to_bytes(samples):
    """Complex numbers -> the board's format: int16 I, Q, little-endian."""
    out = array.array("h")
    for v in samples:
        out.append(max(-32768, min(32767, round(v.real * FULL_SCALE))))
        out.append(max(-32768, min(32767, round(v.imag * FULL_SCALE))))
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def from_bytes(data):
    """The board's format -> complex numbers."""
    s = array.array("h")
    s.frombytes(data)
    if sys.byteorder != "little":
        s.byteswap()
    return [complex(s[i], s[i + 1]) / FULL_SCALE for i in range(0, len(s), 2)]


def main():
    board = Client("127.0.0.1", 49800)
    tx = make_waveform()
    # loop=True repeats tx for as long as the recording runs; up to 262144
    # samples each way. board.request({"cmd": "config", "tx_mhz": ...,
    # "rx_mhz": ...}) retunes; see pc_server.py for every request.
    reply, data = board.request({"cmd": "run", "rx_samples": 65536, "loop": True}, to_bytes(tx))
    rx = from_bytes(data)
    analyse(tx, rx)


if __name__ == "__main__":
    main()
