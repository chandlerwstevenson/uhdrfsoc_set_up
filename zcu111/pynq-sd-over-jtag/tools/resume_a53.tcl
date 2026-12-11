# Let Cortex-A53 #0 run if the debugger caught it at reset (hw_server's reset catch after `rst -system`).
# Writes nothing; just resumes the core so the FSBL the boot ROM loaded from the card can run.
connect -url tcp:127.0.0.1:3121
targets -set -nocase -filter {name =~ "*A53*#0"}
puts "before: [lindex [split [targets] \n] [expr {[targets] eq {} ? 0 : 0}]]"
puts [targets]
if {[catch {con} err]} { puts "con: $err" } else { puts "== A53 #0 resumed" }
after 1000
puts [targets]
disconnect
