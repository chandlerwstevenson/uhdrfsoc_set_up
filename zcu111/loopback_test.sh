#!/usr/bin/env bash
# zcu111/loopback_test.sh -- 100G near-end loopback test on the ZCU111, with
# no cable and no host PC. Run it on the board, in its copy of this repository:
#
#   ~/jupyter_notebooks/uhd-rfsoc/zcu111/loopback_test.sh
#
# Asks for the sudo password once. Takes about a minute:
#  1. stops the daemon (the bitstream it loaded stays loaded);
#  2. runs rfsoc/server/bringup.py --link-only --loopback --no-refclk, which
#     turns on the transceivers' internal loopback and resets the link
#     (--no-refclk: the ZCU111 has no 8A34001; its 156.25 MHz GT reference is
#     the Si570, which needs no programming);
#  3. waits 3 s for the resets to settle, then watches the link for 12 s with
#     zcu111/watch_link.py (reads registers only);
#  4. restarts the daemon (--clock-source internal), which turns loopback off.
# Output also goes to /tmp/loopback_test.log. Pass: "watch result: rc=0".
set -u
cd "$(dirname "$0")/.."
PY=/usr/local/share/pynq-venv/bin/python3
LOG=/tmp/loopback_test.log
./run_daemon.sh stop
echo "== 100G loopback test" | tee $LOG
( cd rfsoc/server && sudo env BOARD=ZCU111 XILINX_XRT=/usr $PY \
    bringup.py --link-only --loopback --no-refclk ) 2>&1 | tee -a $LOG
rc=${PIPESTATUS[0]}
echo "== bring-up result: rc=$rc (0 = rx aligned at least once)" | tee -a $LOG
sleep 3
echo "== link watch (read-only, 12 s)" | tee -a $LOG
sudo env BOARD=ZCU111 XILINX_XRT=/usr $PY zcu111/watch_link.py 12 2>&1 | tee -a $LOG
wrc=${PIPESTATUS[0]}
echo "== watch result: rc=$wrc (0 = stable)" | tee -a $LOG
echo "== restarting the daemon"
./run_daemon.sh start --clock-source internal
