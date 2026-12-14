#!/usr/bin/env bash
# zcu111/dataplane_test.sh -- the FPGA's sample data plane end to end, on the
# ZCU111 alone: no cable, no host PC. Run it on the board, in its copy of
# this repository:
#
#   ~/jupyter_notebooks/uhd-rfsoc/zcu111/dataplane_test.sh
#
# Asks for the sudo password once. Takes about a minute:
#  1. stops the daemon (the bitstream it loaded stays loaded);
#  2. rfsoc/server/bringup.py --link-only --loopback --no-refclk: the 100G
#     transceivers loop their output back into their input, inside the chip;
#  3. upstream's host/benchmark/loopback_test.py points the RX streamer at the
#     FPGA's own address, so its sample packets (a counter pattern) go out
#     through the 100G MAC, come straight back in and are played by the TX
#     player on the DAC:
#       ADC clock -> udp_streamer -> 100G MAC TX -> loopback -> 100G MAC RX
#         -> udp_player (checks addresses, headers, sequence, length) -> DAC
#     It checks every counter for a 16 M-sample burst, then streams
#     continuously for 3 s;
#  4. restarts the daemon (--clock-source internal), which turns loopback off.
# The pattern plays on a DAC output during the test. Output also goes to
# /tmp/dataplane_test.log. Pass: "RESULT: PASS".
set -u
cd "$(dirname "$0")/.."
PY=/usr/local/share/pynq-venv/bin/python3
LOG=/tmp/dataplane_test.log
RUN="sudo env BOARD=ZCU111 XILINX_XRT=/usr $PY"
[ -f host/benchmark/loopback_test.py ] || { echo "missing host/benchmark/loopback_test.py (deploy_to_board.sh copies it)"; exit 2; }
./run_daemon.sh stop
echo "== FPGA data-plane test (100G loopback)" | tee $LOG
( cd rfsoc/server && $RUN bringup.py --link-only --loopback --no-refclk ) 2>&1 | tee -a $LOG
echo "== bring-up result: rc=${PIPESTATUS[0]}" | tee -a $LOG
sleep 3
echo "== host/benchmark/loopback_test.py" | tee -a $LOG
$RUN host/benchmark/loopback_test.py 2>&1 | tee -a $LOG
rc=${PIPESTATUS[0]}
echo "== data-plane result: rc=$rc (0 = pass)" | tee -a $LOG
echo "== restarting the daemon"
./run_daemon.sh start --clock-source internal
exit "$rc"
