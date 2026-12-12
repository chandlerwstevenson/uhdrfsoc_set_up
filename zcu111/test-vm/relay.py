#!/usr/bin/env python3
"""TCP relay for the test VM: <listen> -> <target>.

Default 127.0.0.1:49710 -> 10.0.2.2:49710, i.e. the VM's own loopback to the
PC's loopback (VirtualBox NAT), where an SSH tunnel leads to the board's
control port. board-up.sh starts it.

  relay.py [listen_host:port] [target_host:port]
"""
import socket
import sys
import threading


def addr(s, default):
    host, _, port = (s or default).rpartition(":")
    return host, int(port)


def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def main():
    listen = addr(sys.argv[1] if len(sys.argv) > 1 else None, "127.0.0.1:49710")
    target = addr(sys.argv[2] if len(sys.argv) > 2 else None, "10.0.2.2:49710")
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(listen)
    srv.listen(8)
    print(f"relay {listen[0]}:{listen[1]} -> {target[0]}:{target[1]}", flush=True)
    while True:
        c, _ = srv.accept()
        try:
            u = socket.create_connection(target, timeout=10)
        except OSError as e:
            print(f"target unreachable: {e}", flush=True)
            c.close()
            continue
        u.settimeout(None)
        for x, y in ((c, u), (u, c)):
            threading.Thread(target=pipe, args=(x, y), daemon=True).start()


if __name__ == "__main__":
    main()
