"""Minimal serial console driver for the ZCU111's PS UART (COM8), stdlib only (Win32 via ctypes).

  python -I uart.py catch  [--port COM8] [--log FILE] [--timeout 180]
      Logs the port and taps a key every 100 ms until a U-Boot prompt appears,
      so autoboot is interrupted. Start it BEFORE jtag_boot_uboot.tcl.
  python -I uart.py cmd    [--port COM8] [--log FILE] [--timeout 30] [--prompt RE] "cmd1" ["cmd2" ...]
      Sends each command, waits for the prompt, prints what came back.
  python -I uart.py listen [--port COM8] [--log FILE] --seconds N
      Just logs (e.g. to watch a boot).
"""
import argparse
import ctypes
import re
import sys
import time
from ctypes import wintypes

UBOOT_PROMPT = r"(ZynqMP> |=> )$"

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
for fn in ("ReadFile", "WriteFile"):
    getattr(k32, fn).argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.PurgeComm.argtypes = [wintypes.HANDLE, wintypes.DWORD]
INVALID = wintypes.HANDLE(-1).value


class DCB(ctypes.Structure):
    _fields_ = [("DCBlength", wintypes.DWORD), ("BaudRate", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("wReserved", wintypes.WORD), ("XonLim", wintypes.WORD), ("XoffLim", wintypes.WORD),
                ("ByteSize", ctypes.c_ubyte), ("Parity", ctypes.c_ubyte), ("StopBits", ctypes.c_ubyte),
                ("XonChar", ctypes.c_char), ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
                ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char), ("wReserved1", wintypes.WORD)]


class COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [(n, wintypes.DWORD) for n in ("ReadIntervalTimeout", "ReadTotalTimeoutMultiplier",
                                               "ReadTotalTimeoutConstant", "WriteTotalTimeoutMultiplier",
                                               "WriteTotalTimeoutConstant")]


class Port:
    def __init__(self, name, baud=115200, log=None):
        self.h = k32.CreateFileW("\\\\.\\" + name, 0xC0000000, 0, None, 3, 0, None)
        if self.h in (None, INVALID):
            raise OSError(f"cannot open {name} (error {ctypes.get_last_error()}): is another terminal using it?")
        dcb = DCB()
        dcb.DCBlength = ctypes.sizeof(DCB)
        if not k32.GetCommState(self.h, ctypes.byref(dcb)):
            raise OSError("GetCommState failed")
        dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits = baud, 8, 0, 0
        dcb.flags = 0x1  # binary; DTR/RTS left deasserted, no flow control (don't toggle modem lines)
        if not k32.SetCommState(self.h, ctypes.byref(dcb)):
            raise OSError("SetCommState failed")
        to = COMMTIMEOUTS(0xFFFFFFFF, 0, 50, 0, 2000)  # reads return what's there, or wait <= 50 ms
        k32.SetCommTimeouts(self.h, ctypes.byref(to))
        k32.PurgeComm(self.h, 0x0008 | 0x0004)  # clear RX/TX buffers
        self.log = open(log, "ab") if log else None
        self.buf = b""

    def read(self):
        b = ctypes.create_string_buffer(4096)
        n = wintypes.DWORD()
        k32.ReadFile(self.h, b, 4096, ctypes.byref(n), None)
        data = b.raw[:n.value]
        if data and self.log:
            self.log.write(data)
            self.log.flush()
        return data

    def write(self, data):
        for i in range(0, len(data), 8):  # U-Boot polls its UART; don't outrun it
            piece = data[i:i + 8]
            n = wintypes.DWORD()
            k32.WriteFile(self.h, piece, len(piece), ctypes.byref(n), None)
            time.sleep(0.004)

    def read_until(self, pattern, timeout):
        rx = re.compile(pattern.encode() if isinstance(pattern, str) else pattern)
        end = time.time() + timeout
        while time.time() < end:
            self.buf += self.read()
            m = rx.search(self.buf)
            if m:
                out, self.buf = self.buf[:m.end()], self.buf[m.end():]
                return out
        out, self.buf = self.buf, b""
        raise TimeoutError(out)

    def close(self):
        k32.CloseHandle(self.h)
        if self.log:
            self.log.close()


def run_cmd(port, cmd, prompt=UBOOT_PROMPT, timeout=30):
    """Send one command, return its output (echo and prompt stripped)."""
    port.write(cmd.encode() + b"\r")
    out = port.read_until(prompt, timeout).decode("utf-8", "replace").replace("\r", "")
    lines = out.split("\n")
    if lines and lines[0].strip().endswith(cmd.strip()[-20:]):
        lines = lines[1:]
    return "\n".join(lines[:-1]).rstrip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["catch", "cmd", "listen"])
    ap.add_argument("cmds", nargs="*")
    ap.add_argument("--port", default="COM8")
    ap.add_argument("--log")
    ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--prompt", default=UBOOT_PROMPT)
    a = ap.parse_intermixed_args()  # commands may come after the options
    p = Port(a.port, log=a.log)
    try:
        if a.mode == "listen":
            end = time.time() + a.seconds
            while time.time() < end:
                d = p.read()
                if d:
                    sys.stdout.write(d.decode("utf-8", "replace"))
                    sys.stdout.flush()
        elif a.mode == "catch":
            # our own keypresses echo after the prompt, so allow trailing spaces
            rx = re.compile(a.prompt.rstrip("$").encode() + rb" *$")
            end, seen = time.time() + a.timeout, b""
            print(f"waiting up to {a.timeout:.0f} s for a U-Boot prompt on {a.port} ...", flush=True)
            while time.time() < end:
                d = p.read()
                if d:
                    seen += d
                    sys.stdout.write(d.decode("utf-8", "replace"))
                    sys.stdout.flush()
                if b"U-Boot" in seen or b"autoboot" in seen:
                    p.write(b" ")  # any key stops autoboot
                if rx.search(seen[-64:]):
                    print("\n== U-Boot prompt reached; autoboot stopped")
                    return 0
                time.sleep(0.1)
            print("\n== no U-Boot prompt before the timeout")
            return 1
        else:
            p.write(b"\x03")  # Ctrl-C: drop anything left on U-Boot's input line
            time.sleep(0.2)
            p.write(b"\r")
            p.read_until(a.prompt, 5)
            for c in a.cmds:
                print(f"{c}\n{run_cmd(p, c, a.prompt, a.timeout)}\n", flush=True)
    finally:
        p.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
