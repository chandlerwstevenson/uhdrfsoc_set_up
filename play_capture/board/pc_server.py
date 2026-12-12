#!/usr/bin/env python3
"""pc_server.py -- board side of the ZCU111 play-and-capture setup.

Start it as root with start.sh. It sets the RF reference clocks, loads
pc.bit, starts the converter tiles and the fabric clock, then serves
requests on a loopback-only TCP port. The laptop reaches that port through
an SSH tunnel, so only someone who can log in to the board can use it.

Protocol, both directions: a 4-byte big-endian length, a JSON header of that
length, then header["nbytes"] bytes of payload (none when 0 or absent).
Samples are complex int16, interleaved I, Q, little-endian.

Requests ({"cmd": ...}):
  info                     state, settings, limits
  config  tx_mhz, rx_mhz   set the DAC and ADC NCO frequencies (MHz)
          dac_mask         which of the 4 DACs play (bit n = DAC tile 1 ch n)
  run     rx_samples       capture this many samples (<= 262144)
          loop             replay the TX waveform until the capture ends
          reuse_tx         play the waveform already in memory (no payload)
          payload          the TX waveform (<= 262144 samples), or none
  quit                     stop the server (the design stays loaded, DACs idle)
"""
import argparse
import json
import os
import socket
import struct
import sys
import time

os.environ.setdefault("BOARD", "ZCU111")
import numpy as np  # noqa: E402
import pynq  # noqa: E402
import xrfclk  # noqa: E402
import xrfdc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))

# fixed by fpga/build.tcl and fpga/pc_core.v
S = 4                          # complex samples per memory word
WORDS = 1 << 16                # words per memory
MAX_SAMPLES = S * WORDS        # 262144 per memory
FS_MSPS = 4096.0               # converter sample rate
FACTOR = 8                     # decimation / interpolation
RATE_MSPS = FS_MSPS / FACTOR   # 512 complex MS/s in the memories
FAB_MHZ = RATE_MSPS / S        # 128 MHz fabric clock
LMK_MHZ, LMX_MHZ = 122.88, 409.6
ADC_TILE, ADC_BLOCK = 0, 0     # ADC224 channel 0
DAC_TILE = 1                   # DAC229 channels 0..3
DAC_BLOCKS = (0, 1, 2, 3)
ADDR = {"gpio_ctrl": 0x80040000, "gpio_len": 0x80050000, "gpio_ts": 0x80060000,
        "bram_tx": 0x80100000, "bram_rx": 0x80200000}

GPIO_DATA1, GPIO_DATA2 = 0x0, 0x8
START, LOOP, ABORT, TXEN = 1, 2, 4, 8
MMCM_RESET = 1 << 31


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def nyquist_zone(mhz):
    return max(1, int(np.ceil(abs(mhz) / (FS_MSPS / 2))))


class Board:
    def __init__(self, bit, tx_mhz, rx_mhz, dac_mask):
        log(f"reference clocks: LMK04208 {LMK_MHZ} MHz, LMX2594 {LMX_MHZ} MHz")
        xrfclk.set_ref_clks(lmk_freq=LMK_MHZ, lmx_freq=LMX_MHZ)
        log(f"loading {bit}")
        self.ol = pynq.Overlay(bit)
        self.rfdc = self.ol.rfdc
        self._check_addresses()
        self.ctrl = pynq.MMIO(ADDR["gpio_ctrl"], 0x10000)
        self.lens = pynq.MMIO(ADDR["gpio_len"], 0x10000)
        self.tsr = pynq.MMIO(ADDR["gpio_ts"], 0x10000)
        self.tx = pynq.MMIO(ADDR["bram_tx"], MAX_SAMPLES * 4)
        self.rx = pynq.MMIO(ADDR["bram_rx"], MAX_SAMPLES * 4)
        self.ctrl.write(GPIO_DATA1, 0)
        self._start_tiles()
        self._start_fabric_clock()
        self.tx_samples = 0
        self.dac_mask = dac_mask
        self.set_nco(tx_mhz, rx_mhz)
        st = self.status()
        log(f"ready: MMCM locked {st['mmcm_locked']}, ADC valid {st['adc_valid']}, "
            f"DAC ready {st['dac_ready']}")

    def _check_addresses(self):
        def addr(v):
            return int(v, 0) if isinstance(v, str) else int(v)
        for name, want in ADDR.items():
            d = self.ol.ip_dict.get(name) or self.ol.mem_dict.get(name)
            if d is None or "phys_addr" not in d:
                continue
            if addr(d["phys_addr"]) != want:
                raise RuntimeError(f"{name} is at {d['phys_addr']}, expected {want:#x}: "
                                   "pc.hwh does not match this server")

    # ---- converters and fabric clock
    def tile_state(self):
        st = self.rfdc.IPStatus
        a = st["ADCTileStatus"][ADC_TILE]
        d = st["DACTileStatus"][DAC_TILE]
        return {"adc_tile": {"state": a["TileState"], "power_up": a["PowerUpState"], "pll": a["PLLState"]},
                "dac_tile": {"state": d["TileState"], "power_up": d["PowerUpState"], "pll": d["PLLState"]}}

    def _start_tiles(self):
        tiles = (("ADC", ADC_TILE, self.rfdc.adc_tiles[ADC_TILE], "ADCTileStatus"),
                 ("DAC", DAC_TILE, self.rfdc.dac_tiles[DAC_TILE], "DACTileStatus"))
        for kind, n, tile, key in tiles:
            if self.rfdc.IPStatus[key][n]["PowerUpState"] != 1:
                log(f"starting {kind} tile {n}")
                tile.StartUp()
            deadline = time.monotonic() + 3.0
            while self.rfdc.IPStatus[key][n]["PowerUpState"] != 1:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"{kind} tile {n} did not power up: {self.rfdc.IPStatus[key][n]}")
                time.sleep(0.05)
        log(f"tiles up: {self.tile_state()}")

    def _start_fabric_clock(self):
        # the MMCM runs from the DAC tile's output clock, which only starts
        # with the tile: reset it now, wait for lock, then restart the
        # converter FIFOs on the now-running fabric clock
        self.ctrl.write(GPIO_DATA1, MMCM_RESET)
        time.sleep(0.001)
        self.ctrl.write(GPIO_DATA1, 0)
        deadline = time.monotonic() + 1.0
        while not self.status()["mmcm_locked"]:
            if time.monotonic() > deadline:
                raise RuntimeError("fabric clock MMCM did not lock")
            time.sleep(0.01)
        time.sleep(0.01)
        for tile in (self.rfdc.adc_tiles[ADC_TILE], self.rfdc.dac_tiles[DAC_TILE]):
            tile.SetupFIFO(False)
            tile.SetupFIFO(True)
        time.sleep(0.01)
        log(f"fabric clock locked ({FAB_MHZ:g} MHz)")

    def set_nco(self, tx_mhz, rx_mhz):
        # sign conventions as rfsoc_sam (Gen1): DAC +f and ADC -f in odd zones
        for b in DAC_BLOCKS:
            blk = self.rfdc.dac_tiles[DAC_TILE].blocks[b]
            zone = nyquist_zone(tx_mhz)
            blk.NyquistZone = zone
            blk.MixerSettings = {
                "CoarseMixFreq": xrfdc.COARSE_MIX_BYPASS,
                "EventSource": xrfdc.EVNT_SRC_IMMEDIATE,
                "FineMixerScale": xrfdc.MIXER_SCALE_0P7,
                "Freq": tx_mhz if zone % 2 else -tx_mhz,
                "MixerMode": xrfdc.MIXER_MODE_C2R,
                "MixerType": xrfdc.MIXER_TYPE_FINE,
                "PhaseOffset": 0.0,
            }
            blk.UpdateEvent(xrfdc.EVENT_MIXER)
        blk = self.rfdc.adc_tiles[ADC_TILE].blocks[ADC_BLOCK]
        zone = nyquist_zone(rx_mhz)
        blk.NyquistZone = zone
        blk.MixerSettings = {
            "CoarseMixFreq": xrfdc.COARSE_MIX_BYPASS,
            "EventSource": xrfdc.EVNT_SRC_TILE,
            "FineMixerScale": xrfdc.MIXER_SCALE_1P0,
            "Freq": rx_mhz if zone % 2 == 0 else -rx_mhz,
            "MixerMode": xrfdc.MIXER_MODE_R2C,
            "MixerType": xrfdc.MIXER_TYPE_FINE,
            "PhaseOffset": 0.0,
        }
        blk.UpdateEvent(xrfdc.EVENT_MIXER)
        self.tx_mhz, self.rx_mhz = float(tx_mhz), float(rx_mhz)
        log(f"NCO: DAC {self.tx_mhz:g} MHz, ADC {self.rx_mhz:g} MHz, DAC mask {self.dac_mask:#x}")

    # ---- play and capture
    def status(self):
        v = self.ctrl.read(GPIO_DATA2)
        return {"raw": v, "busy": bool(v & 1), "done": bool(v & 2), "dac_ready": bool(v & 4),
                "adc_valid": bool(v & 8), "dac_stall": bool(v & 16), "adc_gap": bool(v & 32),
                "runs": (v >> 8) & 0xFF, "mmcm_locked": bool(v & (1 << 16)),
                "tx_len_clamped": bool(v & (1 << 17)), "rx_len_clamped": bool(v & (1 << 18))}

    def write_tx(self, payload):
        n = len(payload) // 4
        if n * 4 != len(payload) or not 0 < n <= MAX_SAMPLES:
            raise ValueError(f"TX waveform must be 1..{MAX_SAMPLES} complex int16 samples")
        pad = (-n) % S
        data = np.frombuffer(payload, dtype="<u4")
        if pad:
            data = np.concatenate([data, np.zeros(pad, dtype="<u4")])
        self.tx.array[:len(data)] = data
        if not np.array_equal(self.tx.array[:len(data)], data):
            raise RuntimeError("TX memory read-back mismatch")
        self.tx_samples = n

    def run(self, rx_samples, loop=False, reuse_tx=False, payload=b""):
        if not 0 <= rx_samples <= MAX_SAMPLES:
            raise ValueError(f"rx_samples must be 0..{MAX_SAMPLES}")
        if payload:
            self.write_tx(payload)
        elif not reuse_tx:
            self.tx_samples = 0
        tx_words = -(-self.tx_samples // S)
        rx_words = -(-rx_samples // S)
        if not self.status()["mmcm_locked"]:
            raise RuntimeError("fabric clock not locked")
        self.lens.write(GPIO_DATA1, tx_words)
        self.lens.write(GPIO_DATA2, rx_words)
        before = self.status()["runs"]
        base = (TXEN if tx_words else 0) | (LOOP if loop else 0) | ((self.dac_mask & 0xF) << 4)
        self.ctrl.write(GPIO_DATA1, base)
        self.ctrl.write(GPIO_DATA1, base | START)
        deadline = time.monotonic() + 1.0
        while True:
            st = self.status()
            if st["runs"] == (before + 1) & 0xFF and st["done"]:
                break
            if time.monotonic() > deadline:
                self.ctrl.write(GPIO_DATA1, ABORT)
                self.ctrl.write(GPIO_DATA1, 0)
                raise RuntimeError(f"run did not finish: {st}")
            time.sleep(0.0005)
        self.ctrl.write(GPIO_DATA1, base)
        ts = self.tsr.read(GPIO_DATA1) | (self.tsr.read(GPIO_DATA2) << 32)
        data = np.array(self.rx.array[:rx_words * S], dtype="<u4")[:rx_samples]
        hdr = {"ok": True, "rx_samples": int(rx_samples), "tx_samples": int(self.tx_samples),
               "loop": bool(loop), "start_cycle": int(ts), "fabric_mhz": FAB_MHZ,
               "rate_msps": RATE_MSPS, "tx_mhz": self.tx_mhz, "rx_mhz": self.rx_mhz,
               "dac_mask": self.dac_mask, "status": st}
        return hdr, data.tobytes()

    def info(self):
        return {"ok": True, "rate_msps": RATE_MSPS, "fs_msps": FS_MSPS, "factor": FACTOR,
                "max_samples": MAX_SAMPLES, "samples_per_word": S, "tx_mhz": self.tx_mhz,
                "rx_mhz": self.rx_mhz, "dac_mask": self.dac_mask, "tx_samples": self.tx_samples,
                "adc": f"tile {ADC_TILE} (ADC22{4 + ADC_TILE}) channel {ADC_BLOCK}",
                "dac": f"tile {DAC_TILE} (DAC22{8 + DAC_TILE}) channels {list(DAC_BLOCKS)}",
                "status": self.status(), "tiles": self.tile_state()}

    def idle(self):
        self.ctrl.write(GPIO_DATA1, ABORT)
        self.ctrl.write(GPIO_DATA1, 0)


# ---- wire format
def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def recv_msg(conn):
    head = recv_exact(conn, 4)
    if head is None:
        return None, None
    (n,) = struct.unpack(">I", head)
    if n > 1 << 16:
        raise ValueError("header too long")
    hdr = json.loads(recv_exact(conn, n))
    nbytes = int(hdr.get("nbytes", 0))
    if nbytes > MAX_SAMPLES * 4:
        raise ValueError("payload too long")
    payload = recv_exact(conn, nbytes) if nbytes else b""
    return hdr, payload


def send_msg(conn, hdr, payload=b""):
    hdr = dict(hdr, nbytes=len(payload))
    body = json.dumps(hdr).encode()
    conn.sendall(struct.pack(">I", len(body)) + body + payload)


def handle(board, hdr, payload):
    cmd = hdr.get("cmd")
    if cmd == "info":
        return board.info(), b""
    if cmd == "config":
        if "dac_mask" in hdr:
            board.dac_mask = int(hdr["dac_mask"]) & 0xF
        board.set_nco(float(hdr.get("tx_mhz", board.tx_mhz)), float(hdr.get("rx_mhz", board.rx_mhz)))
        return board.info(), b""
    if cmd == "run":
        return board.run(int(hdr.get("rx_samples", 0)), bool(hdr.get("loop", False)),
                         bool(hdr.get("reuse_tx", False)), payload)
    if cmd == "quit":
        return {"ok": True}, b""
    raise ValueError(f"unknown cmd {cmd!r}")


def serve(board, port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    log(f"listening on 127.0.0.1:{port} (reach it through an SSH tunnel); Ctrl-C to stop")
    while True:
        conn, _ = srv.accept()
        with conn:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            while True:
                try:
                    hdr, payload = recv_msg(conn)
                except (ValueError, json.JSONDecodeError, ConnectionError) as e:
                    log(f"bad request: {e}")
                    break
                if hdr is None:
                    break
                try:
                    reply, out = handle(board, hdr, payload)
                except Exception as e:  # report to the client, keep serving
                    log(f"{hdr.get('cmd')}: {type(e).__name__}: {e}")
                    reply, out = {"ok": False, "error": f"{type(e).__name__}: {e}"}, b""
                try:
                    send_msg(conn, reply, out)
                except ConnectionError:
                    break
                if hdr.get("cmd") == "quit":
                    return


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bit", default=os.path.join(HERE, "pc.bit"))
    ap.add_argument("--port", type=int, default=49800)
    ap.add_argument("--tx-mhz", type=float, default=1000.0, help="DAC NCO (MHz)")
    ap.add_argument("--rx-mhz", type=float, default=1000.0, help="ADC NCO (MHz)")
    ap.add_argument("--dac-mask", type=lambda s: int(s, 0), default=0xF,
                    help="DACs that play (bit n = DAC229 channel n)")
    a = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("needs root: start it with start.sh (sudo)")
    board = Board(a.bit, a.tx_mhz, a.rx_mhz, a.dac_mask & 0xF)
    try:
        serve(board, a.port)
    except KeyboardInterrupt:
        pass
    finally:
        board.idle()
        log("stopped; pc.bit stays loaded with the DACs idle")


if __name__ == "__main__":
    main()
