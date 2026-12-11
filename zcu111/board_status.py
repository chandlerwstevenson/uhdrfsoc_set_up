#!/usr/bin/env python3
"""Ask the uhd-rfsoc daemon how the board is doing, without a host PC or a
100G link: ping, info, then every sensor (clocks locked, MTS, temperatures,
100G alignment...).

  python3 zcu111/board_status.py [host] [--port 49710]

Run it on the board (host defaults to 127.0.0.1) or on any machine that
reaches the board's 1 GbE address. It claims the device for the sensor reads
and releases it again; if a UHD application holds the board it stops with
"claimed". Changes no setting. Standard library only."""
import argparse
import socket
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("host", nargs="?", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=49710, help="control port [49710]")
    ap.add_argument("--timeout", type=float, default=10.0)
    a = ap.parse_args()

    with socket.create_connection((a.host, a.port), timeout=a.timeout) as s:
        f = s.makefile("rw", encoding="utf-8", newline="\n")

        def req(line: str) -> str:
            f.write(line + "\n")
            f.flush()
            reply = f.readline().rstrip("\r\n")
            if not reply:
                raise SystemExit(f"no reply to {line!r}: the daemon closed the connection")
            return reply

        print("ping:", req("ping"))
        info = req("info")
        if info.startswith("OK"):
            print("info:")
            for kv in info[2:].replace(";", " ").split():
                print("   ", kv)
        else:
            print("info:", info)

        r = req("claim")
        if not r.startswith("OK"):
            print("claim:", r, "(is a UHD application using the board?)")
            return 1
        try:
            names = req("list_sensors")
            if not names.startswith("OK"):
                print("list_sensors:", names)
                return 1
            print("sensors:")
            for name in names.split()[1:]:
                r = req(f"get_sensor {name}")
                if not r.startswith("OK "):
                    print(f"    {name:16s} {r}")
                    continue
                _, _typ, rest = r.split(" ", 2)
                val, unit = rest.rsplit(" ", 1) if " " in rest else (rest, "-")
                print(f"    {name:16s} {val}" + ("" if unit == "-" else f" {unit}"))
        finally:
            req("unclaim")
    return 0


if __name__ == "__main__":
    sys.exit(main())
