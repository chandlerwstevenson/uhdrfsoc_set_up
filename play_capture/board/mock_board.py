#!/usr/bin/env python3
"""mock_board.py -- pc_server.py with the hardware replaced by a model, to
test the laptop <-> board path without loading pc.bit (no root needed):

    python mock_board.py [--port 49801]

The model plays the TX memory (looped if asked) and "captures" it back
attenuated by 40 dB, delayed by 37 samples, with noise, so pc_client.py's
tone command sees its tone and every byte crosses the real link.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BOARD", "ZCU111")
import numpy as np  # noqa: E402
import pc_server as srv  # noqa: E402


class MockBoard:
    def __init__(self):
        self.tx_mem = np.zeros(srv.MAX_SAMPLES, dtype="<u4")
        self.tx_samples = 0
        self.tx_mhz = self.rx_mhz = 1000.0
        self.dac_mask = 0xF
        self.runs = 0
        self.cycle = 0
        self.rng = np.random.default_rng(1)

    def status(self):
        return {"raw": 0, "busy": False, "done": True, "dac_ready": True, "adc_valid": True,
                "dac_stall": False, "adc_gap": False, "runs": self.runs & 0xFF,
                "mmcm_locked": True, "tx_len_clamped": False, "rx_len_clamped": False}

    def tile_state(self):
        return {"adc_tile": "mock", "dac_tile": "mock"}

    def set_nco(self, tx_mhz, rx_mhz):
        self.tx_mhz, self.rx_mhz = float(tx_mhz), float(rx_mhz)

    def info(self):
        return {"ok": True, "mock": True, "rate_msps": srv.RATE_MSPS, "max_samples": srv.MAX_SAMPLES,
                "tx_mhz": self.tx_mhz, "rx_mhz": self.rx_mhz, "dac_mask": self.dac_mask,
                "tx_samples": self.tx_samples, "status": self.status()}

    def run(self, rx_samples, loop=False, reuse_tx=False, payload=b""):
        if not 0 <= rx_samples <= srv.MAX_SAMPLES:
            raise ValueError(f"rx_samples must be 0..{srv.MAX_SAMPLES}")
        if payload:
            n = len(payload) // 4
            self.tx_mem[:n] = np.frombuffer(payload, dtype="<u4")
            self.tx_samples = n
        elif not reuse_tx:
            self.tx_samples = 0
        self.runs += 1
        self.cycle += 12345678
        iq = self.tx_mem[:self.tx_samples].view("<i2").reshape(-1, 2).astype(float)
        x = iq[:, 0] + 1j * iq[:, 1]
        y = np.zeros(rx_samples, complex)
        if len(x) and self.dac_mask:
            reps = -(-(rx_samples + 37) // len(x)) if loop else 1
            played = np.tile(x, reps)[:max(rx_samples - 37, 0)]
            y[37:37 + len(played)] = played * 0.01
        y += (self.rng.normal(size=rx_samples) + 1j * self.rng.normal(size=rx_samples)) * 20
        out = np.empty((rx_samples, 2), "<i2")
        out[:, 0] = np.clip(np.round(y.real), -32768, 32767)
        out[:, 1] = np.clip(np.round(y.imag), -32768, 32767)
        hdr = {"ok": True, "mock": True, "rx_samples": int(rx_samples), "tx_samples": int(self.tx_samples),
               "loop": bool(loop), "start_cycle": self.cycle, "fabric_mhz": srv.FAB_MHZ,
               "rate_msps": srv.RATE_MSPS, "tx_mhz": self.tx_mhz, "rx_mhz": self.rx_mhz,
               "dac_mask": self.dac_mask, "status": self.status()}
        return hdr, out.tobytes()

    def idle(self):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=49801)
    a = ap.parse_args()
    srv.serve(MockBoard(), a.port)
