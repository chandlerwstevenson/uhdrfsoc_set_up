# Makes the ZCU111 boot from the SD card on this ONE reset, whatever SW6 says,
# then resets it. A power cycle goes back to SW6's mode.
# Writes only two PS registers; nothing on the SD card or QSPI flash is touched.
#   xsdb boot_from_sd_once.tcl
connect -url tcp:127.0.0.1:3121
targets -set -nocase -filter {name =~ "*PSU*"}
mwr 0xFFCA0010 0x0          ;# CSU_MULTI_BOOT = 0 (first boot image on the card)
mwr 0xFF5E0200 0xE100       ;# BOOT_MODE_USER: use_alt=1, alt mode = 1110 (SD1 with level shifter, UG1271 "SD")
rst -system
puts "== reset into SD boot"
# With the debugger attached, hw_server catches A53 #0 at its reset vector after the boot ROM
# has loaded the FSBL (seen 2026-12-02: "Cortex-A53 #0 (Reset Catch)"). Let it run.
after 3000
targets -set -nocase -filter {name =~ "*A53*#0"}
if {[catch {con} err]} { puts "== A53 #0 not resumed: $err" } else { puts "== A53 #0 resumed; watch COM8" }
disconnect
