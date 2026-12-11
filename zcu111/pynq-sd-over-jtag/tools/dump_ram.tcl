# READ-ONLY: copy a block of the board's DDR to a file on the laptop over JTAG.
# Reads through the debug access port; does not halt the CPU or change anything.
#   xsdb dump_ram.tcl <hex_addr> <byte_count> <out_file>
lassign $argv addr bytes out
connect -url tcp:127.0.0.1:3121
targets -set -nocase -filter {name =~ "*PSU*"}
set words [expr {($bytes + 3) / 4}]
set t0 [clock milliseconds]
mrd -force -bin -file $out $addr $words
puts [format "== dumped %d words from %s to %s in %.1f s" $words $addr $out [expr {([clock milliseconds] - $t0) / 1000.0}]]
disconnect
