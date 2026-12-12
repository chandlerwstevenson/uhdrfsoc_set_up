# build.tcl -- ZCU111 play-and-capture design for PYNQ 3.1 (Vivado batch).
#
#   vivado -mode batch -source build.tcl -tclargs <project dir> bd
#       create the project and block design, write <out>/pc.hwh
#   vivado -mode batch -source build.tcl -tclargs <project dir> bit
#       synthesize, implement, write <out>/pc.bit (+ pc.hwh, timing report)
#
# <out> is the out/ folder next to this script. Keep <project dir> short:
# Vivado on Windows fails on paths over 260 characters.
#
# Design: PS (board preset) + RF data converter (ADC tile 0 converter 0 =
# ADC224 ch0 in I/Q; DAC tile 1 slices 0..3 = DAC229 ch0..3 in I/Q), both at
# 4.096 GS/s from the tile PLLs (409.6 MHz reference: xrfclk LMX2594_409.6),
# decimation / interpolation 8 -> 512 MS/s complex, 4 samples per fabric
# clock -> 128 MHz. The fabric clock comes from the DAC tile's output clock
# through an MMCM, so it is frequency-locked to the converters. pc_core plays
# the TX memory to the DACs and captures the ADC into the RX memory; the PS
# reaches both memories through AXI BRAM controllers and pc_core's registers
# through AXI GPIO.

if {[llength $argv] != 2} { error "usage: -tclargs <project dir> bd|bit" }
lassign $argv proj_dir stage
set here    [file normalize [file dirname [info script]]]
set out_dir [file join $here out]
set part    xczu28dr-ffvg1517-2-e
set board   xilinx.com:zcu111:part0:1.4
set bd_name pc
file mkdir $out_dir
set_param general.maxThreads 4

# converter plan (MHz, GS/s, factors, samples per fabric clock)
set ref_mhz   409.600
set fs_gsps   4.096
set factor    8
set spc       4
set fab_mhz   [format %.3f [expr {$fs_gsps * 1000.0 / $factor / $spc}]]

proc latest {vlnv_prefix} {
  set defs [lsort -dictionary [get_ipdefs -all "${vlnv_prefix}:*"]]
  if {![llength $defs]} { error "no IP $vlnv_prefix" }
  return [lindex $defs end]
}

proc copy_out {src dst} {
  if {![file exists $src]} { error "missing $src" }
  file copy -force $src $dst
  puts "PC_BUILD wrote $dst"
}

if {$stage eq "bd"} {
  if {[file exists $proj_dir]} { error "$proj_dir exists: remove it first" }
  create_project pc $proj_dir -part $part
  set_property board_part $board [current_project]
  add_files -norecurse [file join $here pc_core.v]
  update_compile_order -fileset sources_1

  create_bd_design $bd_name

  # ---- processing system: board preset, one master port (HPM0_LPD, the
  # 0x8000_0000 window), pl_clk0 = 100 MHz, one fabric reset
  set ps [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:zynq_ultra_ps_e] ps]
  apply_bd_automation -rule xilinx.com:bd_rule:zynq_ultra_ps_e -config {apply_board_preset "1"} $ps
  set_property -dict [list \
    CONFIG.PSU__USE__M_AXI_GP0 {0} \
    CONFIG.PSU__USE__M_AXI_GP1 {0} \
    CONFIG.PSU__USE__M_AXI_GP2 {1} \
    CONFIG.PSU__MAXIGP2__DATA_WIDTH {128} \
    CONFIG.PSU__FPGA_PL0_ENABLE {1} \
    CONFIG.PSU__CRL_APB__PL0_REF_CTRL__SRCSEL {IOPLL} \
    CONFIG.PSU__CRL_APB__PL0_REF_CTRL__FREQMHZ {100} \
    CONFIG.PSU__FPGA_PL1_ENABLE {0} \
    CONFIG.PSU__FPGA_PL2_ENABLE {0} \
    CONFIG.PSU__FPGA_PL3_ENABLE {0} \
    CONFIG.PSU__USE__FABRIC__RST {1} \
    CONFIG.PSU__NUM_FABRIC_RESETS {1} \
  ] $ps

  # ---- RF data converter
  set rfdc [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:usp_rf_data_converter] rfdc]
  set cfg [list \
    CONFIG.ADC0_Enable 1 CONFIG.ADC0_PLL_Enable true \
    CONFIG.ADC0_Refclk_Freq $ref_mhz CONFIG.ADC0_Sampling_Rate $fs_gsps \
    CONFIG.DAC0_Enable 0 \
    CONFIG.DAC1_Enable 1 CONFIG.DAC1_PLL_Enable true \
    CONFIG.DAC1_Refclk_Freq $ref_mhz CONFIG.DAC1_Sampling_Rate $fs_gsps \
    CONFIG.DAC_Slice00_Enable false ]
  foreach s {0 1} {
    lappend cfg CONFIG.ADC_Slice0${s}_Enable true CONFIG.ADC_Data_Type0${s} 1 \
        CONFIG.ADC_Decimation_Mode0${s} $factor CONFIG.ADC_Data_Width0${s} $spc \
        CONFIG.ADC_Mixer_Type0${s} 2 CONFIG.ADC_Mixer_Mode0${s} 0
  }
  foreach s {2 3} { lappend cfg CONFIG.ADC_Slice0${s}_Enable false }
  foreach s {0 1 2 3} {
    lappend cfg CONFIG.DAC_Slice1${s}_Enable true \
        CONFIG.DAC_Interpolation_Mode1${s} $factor CONFIG.DAC_Data_Width1${s} [expr {2 * $spc}] \
        CONFIG.DAC_Mixer_Type1${s} 2 CONFIG.DAC_Mixer_Mode1${s} 0
  }
  set_property -dict $cfg $rfdc
  foreach k {ADC0_Enable ADC0_Fabric_Freq ADC0_Outclk_Freq DAC0_Enable DAC1_Enable DAC1_Fabric_Freq DAC1_Outclk_Freq} {
    puts "PC_BUILD rfdc $k = [get_property CONFIG.$k $rfdc]"
  }
  foreach k {ADC0_Fabric_Freq DAC1_Fabric_Freq} {
    if {abs([get_property CONFIG.$k $rfdc] - $fab_mhz) > 0.001} {
      error "rfdc $k is [get_property CONFIG.$k $rfdc], want $fab_mhz"
    }
  }
  set outclk [get_property CONFIG.DAC1_Outclk_Freq $rfdc]

  # ---- fabric clock: DAC tile 1 output clock -> BUFG -> MMCM -> fab_mhz
  set bufg [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:util_ds_buf] bufg_dac]
  set_property CONFIG.C_BUF_TYPE BUFG $bufg
  set mmcm [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:clk_wiz] fab_clk]
  set_property -dict [list \
    CONFIG.PRIM_SOURCE Global_buffer CONFIG.PRIM_IN_FREQ $outclk \
    CONFIG.CLKOUT1_REQUESTED_OUT_FREQ $fab_mhz \
    CONFIG.USE_RESET true CONFIG.RESET_TYPE ACTIVE_HIGH CONFIG.USE_LOCKED true ] $mmcm
  set mult [get_property CONFIG.MMCM_CLKFBOUT_MULT_F $mmcm]
  set divc [get_property CONFIG.MMCM_DIVCLK_DIVIDE $mmcm]
  set div0 [get_property CONFIG.MMCM_CLKOUT0_DIVIDE_F $mmcm]
  set got  [expr {$outclk * $mult / $divc / $div0}]
  puts "PC_BUILD mmcm $outclk MHz x $mult / $divc / $div0 = $got MHz"
  if {abs($got - $fab_mhz) > 1e-6} { error "MMCM gives $got MHz, not $fab_mhz" }

  # ---- resets
  set rst_ps  [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:proc_sys_reset] rst_ps]
  set rst_fab [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:proc_sys_reset] rst_fab]

  # ---- AXI: interconnect, memories, registers
  set ic [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:smartconnect] axi_ic]
  set_property -dict [list CONFIG.NUM_SI 1 CONFIG.NUM_MI 6] $ic
  foreach m {bram_tx bram_rx} {
    set c [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:axi_bram_ctrl] $m]
    set_property -dict [list CONFIG.PROTOCOL AXI4 CONFIG.DATA_WIDTH [expr {32 * $spc}] \
        CONFIG.SINGLE_PORT_BRAM 1 CONFIG.ECC_TYPE 0 CONFIG.READ_LATENCY 2] $c
  }
  set g_ctrl [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:axi_gpio] gpio_ctrl]
  set_property -dict [list CONFIG.C_IS_DUAL 1 CONFIG.C_GPIO_WIDTH 32 CONFIG.C_ALL_OUTPUTS 1 \
      CONFIG.C_GPIO2_WIDTH 32 CONFIG.C_ALL_INPUTS_2 1] $g_ctrl
  set g_len [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:axi_gpio] gpio_len]
  set_property -dict [list CONFIG.C_IS_DUAL 1 CONFIG.C_GPIO_WIDTH 32 CONFIG.C_ALL_OUTPUTS 1 \
      CONFIG.C_GPIO2_WIDTH 32 CONFIG.C_ALL_OUTPUTS_2 1] $g_len
  set g_ts [create_bd_cell -type ip -vlnv [latest xilinx.com:ip:axi_gpio] gpio_ts]
  set_property -dict [list CONFIG.C_IS_DUAL 1 CONFIG.C_GPIO_WIDTH 32 CONFIG.C_ALL_INPUTS 1 \
      CONFIG.C_GPIO2_WIDTH 32 CONFIG.C_ALL_INPUTS_2 1] $g_ts

  # ---- play-and-capture core
  set pc [create_bd_cell -type module -reference pc_core pc]
  set_property -dict [list CONFIG.S $spc CONFIG.AW 16] $pc

  # ---- clocks and resets
  set pl_clk [get_bd_pins ps/pl_clk0]
  set fab    [get_bd_pins fab_clk/clk_out1]
  connect_bd_net [get_bd_pins rfdc/clk_dac1] [get_bd_pins bufg_dac/BUFG_I]
  connect_bd_net [get_bd_pins bufg_dac/BUFG_O] [get_bd_pins fab_clk/clk_in1]
  connect_bd_net $pl_clk [get_bd_pins ps/maxihpm0_lpd_aclk] [get_bd_pins axi_ic/aclk] \
      [get_bd_pins rfdc/s_axi_aclk] [get_bd_pins bram_tx/s_axi_aclk] [get_bd_pins bram_rx/s_axi_aclk] \
      [get_bd_pins gpio_ctrl/s_axi_aclk] [get_bd_pins gpio_len/s_axi_aclk] [get_bd_pins gpio_ts/s_axi_aclk] \
      [get_bd_pins rst_ps/slowest_sync_clk] [get_bd_pins pc/ctl_clk]
  connect_bd_net $fab [get_bd_pins rfdc/m0_axis_aclk] [get_bd_pins rfdc/s1_axis_aclk] \
      [get_bd_pins rst_fab/slowest_sync_clk] [get_bd_pins pc/clk]
  connect_bd_net [get_bd_pins ps/pl_resetn0] [get_bd_pins rst_ps/ext_reset_in] [get_bd_pins rst_fab/ext_reset_in]
  connect_bd_net [get_bd_pins fab_clk/locked] [get_bd_pins rst_fab/dcm_locked] [get_bd_pins pc/mmcm_locked]
  connect_bd_net [get_bd_pins pc/mmcm_reset] [get_bd_pins fab_clk/reset]
  connect_bd_net [get_bd_pins rst_ps/peripheral_aresetn] [get_bd_pins axi_ic/aresetn] \
      [get_bd_pins rfdc/s_axi_aresetn] [get_bd_pins bram_tx/s_axi_aresetn] [get_bd_pins bram_rx/s_axi_aresetn] \
      [get_bd_pins gpio_ctrl/s_axi_aresetn] [get_bd_pins gpio_len/s_axi_aresetn] [get_bd_pins gpio_ts/s_axi_aresetn]
  connect_bd_net [get_bd_pins rst_fab/peripheral_aresetn] [get_bd_pins rfdc/m0_axis_aresetn] \
      [get_bd_pins rfdc/s1_axis_aresetn] [get_bd_pins pc/rstn]

  # ---- AXI
  connect_bd_intf_net [get_bd_intf_pins ps/M_AXI_HPM0_LPD] [get_bd_intf_pins axi_ic/S00_AXI]
  set i 0
  foreach peer {rfdc/s_axi bram_tx/S_AXI bram_rx/S_AXI gpio_ctrl/S_AXI gpio_len/S_AXI gpio_ts/S_AXI} {
    connect_bd_intf_net [get_bd_intf_pins axi_ic/M0${i}_AXI] [get_bd_intf_pins $peer]
    incr i
  }
  connect_bd_intf_net [get_bd_intf_pins bram_tx/BRAM_PORTA] [get_bd_intf_pins pc/TX_BRAM]
  connect_bd_intf_net [get_bd_intf_pins bram_rx/BRAM_PORTA] [get_bd_intf_pins pc/RX_BRAM]
  connect_bd_net [get_bd_pins gpio_ctrl/gpio_io_o]  [get_bd_pins pc/ctrl]
  connect_bd_net [get_bd_pins gpio_ctrl/gpio2_io_i] [get_bd_pins pc/status]
  connect_bd_net [get_bd_pins gpio_len/gpio_io_o]   [get_bd_pins pc/tx_len]
  connect_bd_net [get_bd_pins gpio_len/gpio2_io_o]  [get_bd_pins pc/rx_len]
  connect_bd_net [get_bd_pins gpio_ts/gpio_io_i]    [get_bd_pins pc/ts_lo]
  connect_bd_net [get_bd_pins gpio_ts/gpio2_io_i]   [get_bd_pins pc/ts_hi]

  # ---- converter streams: DAC tile 1 slices 0..3 <- pc DAC 0..3; ADC
  # tile 0 converter 0: m00 = I, m01 = Q
  foreach s {0 1 2 3} {
    connect_bd_intf_net [get_bd_intf_pins pc/m_axis_dac$s] [get_bd_intf_pins rfdc/s1${s}_axis]
  }
  connect_bd_intf_net [get_bd_intf_pins rfdc/m00_axis] [get_bd_intf_pins pc/s_axis_adc_i]
  connect_bd_intf_net [get_bd_intf_pins rfdc/m01_axis] [get_bd_intf_pins pc/s_axis_adc_q]

  # ---- package pins: converter clocks, SYSREF, analog in/out
  foreach p {adc0_clk dac1_clk sysref_in vin0_01 vout10 vout11 vout12 vout13} {
    set ip [get_bd_intf_pins rfdc/$p]
    if {![llength $ip]} { error "rfdc has no interface $p: [join [get_bd_intf_pins rfdc/*] { }]" }
    make_bd_intf_pins_external $ip
  }

  # ---- addresses (HPM0_LPD window at 0x8000_0000)
  set space [get_bd_addr_spaces ps/Data]
  foreach {seg off range} {
    rfdc/s_axi/Reg      0x80000000 256K
    gpio_ctrl/S_AXI/Reg 0x80040000 64K
    gpio_len/S_AXI/Reg  0x80050000 64K
    gpio_ts/S_AXI/Reg   0x80060000 64K
    bram_tx/S_AXI/Mem0  0x80100000 1M
    bram_rx/S_AXI/Mem0  0x80200000 1M
  } {
    assign_bd_address -offset $off -range $range -target_address_space $space [get_bd_addr_segs $seg]
  }
  foreach seg [get_bd_addr_segs ps/Data/*] {
    puts "PC_BUILD addr [get_property name $seg] [get_property offset $seg] [get_property range $seg]"
  }

  validate_bd_design
  save_bd_design
  set bd_file [get_files $bd_name.bd]
  make_wrapper -files $bd_file -top
  set wrapper [glob [file join [get_property directory [current_project]] pc.gen sources_1 bd $bd_name hdl ${bd_name}_wrapper.v]]
  add_files -norecurse $wrapper
  set_property top ${bd_name}_wrapper [current_fileset]
  generate_target all $bd_file
  copy_out [file join [get_property directory [current_project]] pc.gen sources_1 bd $bd_name hw_handoff $bd_name.hwh] \
      [file join $out_dir pc.hwh]
  puts "PC_BUILD stage bd done"
} elseif {$stage eq "bit"} {
  open_project [file join $proj_dir pc.xpr]
  reset_run synth_1
  launch_runs impl_1 -to_step write_bitstream -jobs 2
  wait_on_run impl_1
  if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} { error "impl_1 failed: [get_property STATUS [get_runs impl_1]]" }
  open_run impl_1
  report_timing_summary -file [file join $out_dir timing.txt]
  report_utilization -file [file join $out_dir utilization.txt]
  set wns [get_property SLACK [get_timing_paths -max_paths 1 -setup]]
  set whs [get_property SLACK [get_timing_paths -max_paths 1 -hold]]
  puts "PC_BUILD timing WNS $wns WHS $whs"
  set rd [get_property DIRECTORY [get_runs impl_1]]
  copy_out [file join $rd ${bd_name}_wrapper.bit] [file join $out_dir pc.bit]
  copy_out [file join $proj_dir pc.gen sources_1 bd $bd_name hw_handoff $bd_name.hwh] [file join $out_dir pc.hwh]
  if {$wns < 0 || $whs < 0} { error "timing not met: WNS $wns WHS $whs" }
  puts "PC_BUILD stage bit done"
} else {
  error "stage must be bd or bit"
}
