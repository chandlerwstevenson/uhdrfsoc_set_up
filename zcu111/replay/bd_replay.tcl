# bd_replay.tcl -- adds the replay memory to uhd-rfsoc's ZCU111 block design.
# build_replay.ps1 sources it right after the design script (which has already
# run its own checks), then the flow validates and saves the design as usual.
#
# What it changes, inside the eth100g hierarchy:
#   - removes dma_tvalid_zero (the tie-off of udp_player's spare s_axis_dma input)
#   - adds replay (replay_src.v) on that input, on the converter clock
#   - adds replay_ctl (AXI GPIO: ch1 = ctrl out, ch2 = status in) at 0x8030_0000
#   - adds replay_mem (AXI BRAM controller, 256 KiB) at 0x8040_0000
# and gives axi_interconnect_pl two more master ports for them.
# Nothing else in the design changes: with the player's CTRL dac_src = 1 (what
# the daemon sets) the DAC is fed exactly as before.

if {$v49_nch != 1} { error "bd_replay: 1-channel builds only (got $v49_nch)" }
set rp_beat [get_property CONFIG.M_WIDTH [get_bd_cells eth100g/udp_player]]
if {$rp_beat != 256} { error "bd_replay: needs a 256-bit DAC beat (S = 8), got $rp_beat" }

current_bd_instance /eth100g
delete_bd_objs [get_bd_nets -of_objects [get_bd_pins dma_tvalid_zero/dout]] [get_bd_cells dma_tvalid_zero]

set rp [create_bd_cell -type module -reference replay_src replay]
set_property -dict [list CONFIG.S 8 CONFIG.AW 13] $rp

set rm [create_bd_cell -type ip -vlnv [v49_vlnv xilinx.com:ip:axi_bram_ctrl:4.1] replay_mem]
set_property -dict [list CONFIG.PROTOCOL AXI4 CONFIG.DATA_WIDTH 256 CONFIG.SINGLE_PORT_BRAM 1 \
    CONFIG.ECC_TYPE 0 CONFIG.READ_LATENCY 2] $rm

set rc [create_bd_cell -type ip -vlnv [v49_vlnv xilinx.com:ip:axi_gpio:2.0] replay_ctl]
set_property -dict [list CONFIG.C_IS_DUAL 1 CONFIG.C_ALL_OUTPUTS 1 CONFIG.C_GPIO_WIDTH 32 \
    CONFIG.C_ALL_INPUTS_2 1 CONFIG.C_GPIO2_WIDTH 32] $rc

create_bd_intf_pin -mode Slave -vlnv xilinx.com:interface:aximm_rtl:1.0 S_AXI_REPLAY_CTL
create_bd_intf_pin -mode Slave -vlnv xilinx.com:interface:aximm_rtl:1.0 S_AXI_REPLAY_MEM
connect_bd_intf_net [get_bd_intf_pins S_AXI_REPLAY_CTL] [get_bd_intf_pins replay_ctl/S_AXI]
connect_bd_intf_net [get_bd_intf_pins S_AXI_REPLAY_MEM] [get_bd_intf_pins replay_mem/S_AXI]
connect_bd_intf_net [get_bd_intf_pins replay_mem/BRAM_PORTA] [get_bd_intf_pins replay/BRAM]
connect_bd_intf_net [get_bd_intf_pins replay/m_axis] [get_bd_intf_pins udp_player/s_axis_dma]
connect_bd_net [get_bd_pins replay_ctl/gpio_io_o] [get_bd_pins replay/ctrl]
connect_bd_net [get_bd_pins replay/status] [get_bd_pins replay_ctl/gpio2_io_i]
connect_bd_net [get_bd_pins adc_clk] [get_bd_pins replay/adc_clk]
connect_bd_net [get_bd_pins adc_aresetn] [get_bd_pins replay/adc_aresetn]
connect_bd_net [get_bd_pins s_axi_aclk] [get_bd_pins replay/ctl_clk] \
    [get_bd_pins replay_mem/s_axi_aclk] [get_bd_pins replay_ctl/s_axi_aclk]
connect_bd_net [get_bd_pins s_axi_aresetn] [get_bd_pins replay_mem/s_axi_aresetn] \
    [get_bd_pins replay_ctl/s_axi_aresetn]
current_bd_instance /

set ic [get_bd_cells axi_interconnect_pl]
set n0 [get_property CONFIG.NUM_MI $ic]
set_property CONFIG.NUM_MI [expr {$n0 + 2}] $ic
connect_bd_intf_net [get_bd_intf_pins axi_interconnect_pl/M[format %02d $n0]_AXI] \
    [get_bd_intf_pins eth100g/S_AXI_REPLAY_CTL]
connect_bd_intf_net [get_bd_intf_pins axi_interconnect_pl/M[format %02d [expr {$n0 + 1}]]_AXI] \
    [get_bd_intf_pins eth100g/S_AXI_REPLAY_MEM]

set ps [get_bd_addr_spaces zynq_ultra_ps_e/Data]
assign_bd_address -offset 0x80300000 -range 0x00010000 -target_address_space $ps \
    [get_bd_addr_segs eth100g/replay_ctl/S_AXI/Reg] -force
assign_bd_address -offset 0x80400000 -range 0x00040000 -target_address_space $ps \
    [get_bd_addr_segs eth100g/replay_mem/S_AXI/Mem0] -force
puts "V49_BD replay: eth100g/replay on udp_player/s_axis_dma, ctl 0x80300000, mem 0x80400000 (256 KiB), axi_interconnect_pl NUM_MI $n0 -> [expr {$n0 + 2}]"
