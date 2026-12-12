#!/bin/bash
# Run in the test VM after each VM boot, with the PC's SSH tunnel to the
# board open (PC 127.0.0.1:49710 -> board 127.0.0.1:49710). It sets up what
# DPDK and the module need:
#   - 1 GB of hugepages for DPDK
#   - a relay from the VM's 127.0.0.1:49710 to 10.0.2.2:49710 (VirtualBox NAT's
#     address for the PC's loopback). The daemon reports its address as
#     127.0.0.1, where the tunnel ends on the board, and UHD connects to the
#     reported address.
# Then it pings the daemon.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)

sudo sysctl -q -w vm.nr_hugepages=512
if ! pgrep -f "$HERE/relay.py" >/dev/null; then
    nohup python3 "$HERE/relay.py" >/tmp/uhd-rfsoc-relay.log 2>&1 &
    sleep 1
fi
python3 - <<'EOF' || { echo "board not reachable: is the SSH tunnel open on the PC?"; exit 1; }
import socket
s = socket.create_connection(("127.0.0.1", 49710), timeout=5)
s.sendall(b"ping\n")
print("board:", s.recv(64).decode().strip())
EOF
