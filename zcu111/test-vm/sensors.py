#!/usr/bin/env python3
"""Open the board through UHD and print every sensor, the RX rate and the
device time. Changes nothing on the board; UHD claims it while this runs.

  host/tools/uhd-rfsoc python3 zcu111/test-vm/sensors.py [device args]

Default device args: type=rfsoc,addr=127.0.0.1,dpdk_port=net_tap0 (the test VM).
"""
import sys

import uhd


def show(s):
    return f"{s.value} {s.unit}".strip()


args = sys.argv[1] if len(sys.argv) > 1 else "type=rfsoc,addr=127.0.0.1,dpdk_port=net_tap0"
u = uhd.usrp.MultiUSRP(args)
for n in u.get_mboard_sensor_names(0):
    print(f"mboard {n:15s} {show(u.get_mboard_sensor(n, 0))}")
for n in u.get_rx_sensor_names(0):
    print(f"rx0    {n:15s} {show(u.get_rx_sensor(n, 0))}")
print(f"rx rate {u.get_rx_rate(0) / 1e6:g} MS/s, device time {u.get_time_now().get_real_secs():.3f} s")
