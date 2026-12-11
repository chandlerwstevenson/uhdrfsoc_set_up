# Boots PYNQ's own U-Boot on the ZCU111 entirely over JTAG, whatever SW6 says.
# Writes ONLY to RAM: nothing on the SD card or QSPI flash is touched.
# This RESETS the board (the running firmware stops until the next reset/boot).
#   xsdb jtag_boot_uboot.tcl <boot_dir>
# <boot_dir> holds pmufw.bin fsbl.bin bl31.bin system.dtb u-boot.bin (extract_boot.py).
# Sequence follows AMD's JTAG boot flow (what `petalinux-boot --jtag` generates).
# Start uart.py catch BEFORE running this, so U-Boot's autoboot is interrupted.
set dir [lindex $argv 0]
foreach f {pmufw.bin fsbl.bin bl31.bin system.dtb u-boot.bin} {
  if {![file exists [file join $dir $f]]} { error "missing [file join $dir $f]" }
}
connect -url tcp:127.0.0.1:3121

puts "== 1/6 Force JTAG boot mode for the next reset, then reset the system"
targets -set -nocase -filter {name =~ "*PSU*"}
mwr 0xFFCA0010 0x0          ;# CSU_MULTI_BOOT = 0
mwr 0xFF5E0200 0x0100       ;# BOOT_MODE_USER: use_alt=1, alt mode = JTAG
rst -system
after 2000

puts "== 2/6 PMU firmware"
targets -set -nocase -filter {name =~ "*PSU*"}
mask_write 0xFFCA0038 0x1C0 0x1C0   ;# expose the PMU MicroBlaze on JTAG
after 500
targets -set -nocase -filter {name =~ "*MicroBlaze PMU*"}
catch {stop}
after 500
dow -data [file join $dir pmufw.bin] 0xFFDC0000
rwr pc 0xFFDC0000
con
after 2000

puts "== 3/6 Release A53-0 and run the FSBL (PS init: clocks, MIO, DDR)"
targets -set -nocase -filter {name =~ "*APU*"}
mwr 0xFFFF0000 0x14000000           ;# spin-in-place at the reset vector
mask_write 0xFD1A0104 0x501 0x0     ;# take A53-0 out of reset
after 500
targets -set -nocase -filter {name =~ "*A53*#0"}
catch {stop}
after 500
dow -data [file join $dir fsbl.bin] 0xFFFC0000
rwr pc 0xFFFC0000
con
after 4000
catch {stop}
after 500

puts "== 4/6 Device tree -> 0x00100000"
dow -data [file join $dir system.dtb] 0x00100000
puts "== 5/6 U-Boot -> 0x08000000"
dow -data [file join $dir u-boot.bin] 0x08000000
puts "== 6/6 ARM Trusted Firmware -> 0xFFFEA000, start it (it hands off to U-Boot)"
dow -data [file join $dir bl31.bin] 0xFFFEA000
rwr pc 0xFFFEA000
con
after 1000
puts "== done: U-Boot should now be on the PS UART (COM8)"
disconnect
