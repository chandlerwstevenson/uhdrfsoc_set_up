# gen_top_nocmac.tcl -- a replacement for build.tcl's v49_gen_top, sourced by
# the build_replay.ps1 flow. The same RTL top, but with no cmac_100g (no 100G
# block, so no cmac_usplus licence). The CMAC side of the block design is
# closed in fabric instead: user clock = the CMAC init clock (pl_clk0,
# 100 MHz), never in reset, link status 0, and TX looped to RX through one
# register stage (as the GT near-end loopback would), so the streamer /
# arbiter / player logic stays in the design.
proc v49_gen_top {wrapper out link ties} {
  set f [open $wrapper]; set src [read $f]; close $f
  if {![regexp {module\s+(\w+)\s*\(} $src -> wname]} { error "v49_gen_top: no module in $wrapper" }
  set design [string range $wname 0 end-8]
  set ports {}
  foreach line [split $src "\n"] {
    if {[regexp {^\s*(input|output|inout)\s*(\[[^\]]+\])?\s*(\w+)\s*;} $line -> d w n]} {
      lappend ports [list $d [string map {" " ""} $w] $n]
    }
  }
  set cm {cmac_usr_clk cmac_usr_rstn cmac_ctl cmac_status cmac_init_clk cmac_refclk_khz
          cmac_usrclk_khz cmac_tx_tdata cmac_tx_tkeep cmac_tx_tvalid cmac_tx_tlast cmac_tx_tuser
          cmac_tx_tready cmac_rx_tdata cmac_rx_tkeep cmac_rx_tvalid cmac_rx_tlast cmac_rx_tuser}
  set have {}; set width [dict create]
  foreach p $ports { lassign $p d w n; if {$n in $cm} { lappend have $n; dict set width $n $w } }
  foreach k {cmac_usr_clk cmac_usr_rstn cmac_status cmac_init_clk cmac_refclk_khz cmac_usrclk_khz
             cmac_tx_tdata cmac_tx_tkeep cmac_tx_tvalid cmac_tx_tlast cmac_tx_tready
             cmac_rx_tdata cmac_rx_tkeep cmac_rx_tvalid cmac_rx_tlast} {
    if {$k ni $have} { error "v49_gen_top (no CMAC): wrapper lacks $k" }
  }
  set decl {}
  foreach p $ports { lassign $p d w n; if {$n ni $have} { lappend decl "    $d wire [expr {$w ne {} ? "$w " : {}}]$n" } }
  foreach {port v} $ties { lappend decl "    output wire $port" }
  set L [list "// GENERATED (local no-CMAC test variant of build.tcl's v49_gen_top) -- do not edit." \
              "`timescale 1ps/1ps" "module ${design}_top (" [join $decl ",\n"] ");"]
  foreach n $have { set w [dict get $width $n]; lappend L "  wire [expr {$w ne {} ? "$w " : {}}]$n;" }
  foreach {port v} $ties { lappend L "  assign $port = 1'b$v;" }
  set conns {}
  foreach p $ports { lappend conns "    .[lindex $p 2]([lindex $p 2])" }
  lappend L "" "  $wname ${design}_i (" [join $conns ",\n"] "  );" ""
  lappend L "  assign cmac_usr_clk    = cmac_init_clk;" \
            "  assign cmac_usr_rstn   = 1'b1;" \
            "  assign cmac_status     = 0;" \
            "  assign cmac_refclk_khz = 0;" \
            "  assign cmac_usrclk_khz = 0;" \
            "  assign cmac_tx_tready  = 1'b1;"
  foreach {tx rx} {cmac_tx_tdata cmac_rx_tdata cmac_tx_tkeep cmac_rx_tkeep
                   cmac_tx_tvalid cmac_rx_tvalid cmac_tx_tlast cmac_rx_tlast} {
    set w [dict get $width $tx]
    lappend L "  reg [expr {$w ne {} ? "$w " : {}}]lb_$rx;" \
              "  always @(posedge cmac_usr_clk) lb_$rx <= $tx;" \
              "  assign $rx = lb_$rx;"
  }
  if {"cmac_rx_tuser" in $have} { lappend L "  assign cmac_rx_tuser = 1'b0;" }
  lappend L "endmodule"
  set f [open $out w]; puts $f [join $L "\n"]; close $f
  puts "V49_TOP ${design}_top (no CMAC): [llength $ports] wrapper ports, CMAC side looped in fabric"
}
