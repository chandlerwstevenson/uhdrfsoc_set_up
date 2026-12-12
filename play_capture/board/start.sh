#!/bin/bash
# start.sh -- start the play-and-capture server on the ZCU111 (needs root):
#   sudo ./start.sh [--port 49800] [--tx-mhz 1000] [--rx-mhz 1000] [--dac-mask 0xF]
# pc.bit and pc.hwh must sit next to this script. Loading pc.bit replaces
# whatever design is loaded, so this first stops uhd-rfsoc's daemon if it is
# installed. To go back to uhd-rfsoc afterwards:
#   cd ~/jupyter_notebooks/uhd-rfsoc && sudo ./run_daemon.sh start --clock-source internal
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
PY=${PYNQ_PYTHON:-/usr/local/share/pynq-venv/bin/python}
UHD=${UHD_RFSOC_DIR:-/home/xilinx/jupyter_notebooks/uhd-rfsoc}
[ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
for f in pc.bit pc.hwh pc_server.py; do
  [ -f "$HERE/$f" ] || { echo "missing $HERE/$f" >&2; exit 1; }
done
if [ -x "$UHD/run_daemon.sh" ]; then
  echo "stopping uhd-rfsoc's daemon (if running)"
  (cd "$UHD" && ./run_daemon.sh stop) || true
fi
exec env BOARD=ZCU111 XILINX_XRT=/usr "$PY" "$HERE/pc_server.py" --bit "$HERE/pc.bit" "$@"
