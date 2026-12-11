# READ-ONLY. Lists JTAG targets and reads the ZynqMP boot-mode registers over JTAG.
# Does not halt, reset or write anything; the running firmware keeps running.
#   xsdb read_bootmode.tcl
connect -url tcp:127.0.0.1:3121
puts "== JTAG targets"
puts [targets]
targets -set -nocase -filter {name =~ "*PSU*"}

proc mode_name {m} {
  set names {0 JTAG 1 QSPI24 2 QSPI32 3 SD0 4 NAND 5 SD1 6 eMMC 7 USB0 8 PJTAG0 9 PJTAG1 14 SD1-LS}
  if {[dict exists $names $m]} { return [dict get $names $m] }
  return "unknown($m)"
}
set por  [lindex [mrd -value 0xFF5E0204] 0]
set user [lindex [mrd -value 0xFF5E0200] 0]
set mb   [lindex [mrd -value 0xFFCA0010] 0]
set por_mode [expr {$por & 0xF}]
puts [format "== BOOT_MODE_POR  (CRL_APB 0xFF5E0204) = 0x%08X -> pins %s = %s" $por \
  [string range [format %04b $por_mode] 0 3] [mode_name $por_mode]]
puts [format "== BOOT_MODE_USER (CRL_APB 0xFF5E0200) = 0x%08X (use_alt=%d alt=%s)" $user \
  [expr {($user >> 8) & 1}] [mode_name [expr {($user >> 12) & 0xF}]]]
puts [format "== CSU_MULTI_BOOT (0xFFCA0010)        = 0x%08X" $mb]
puts "   UG1271 SW6 map: JTAG=0000  QSPI32=0010 (factory default)  SD=1110"
disconnect
