# build_replay.ps1 -- build the ZCU111 uhd-rfsoc bitstream with the replay
# memory (zcu111/replay) and without the 100G block, on Windows.
#
#   .\build_replay.ps1 [-Vivado <vivado.bat>] [-Out <dir>] [-Jobs 2] [-Resume] [-NoRun]
#
# -Resume continues the project a stopped or crashed build left in <Out>
# (build.tcl's impl step): synthesis runs that did not finish are reset and
# rerun, finished ones are kept.
#
# It writes <Out>\build_replay.tcl: a copy of fpga/flow/build.tcl with five
# edits (each must match exactly once, or this script stops):
#   1. $flow points at fpga/flow (the copy lives in <Out>)
#   2. gen_top_nocmac.tcl replaces v49_gen_top (no cmac_100g in the top)
#   3. create_cmac_ip.tcl is not sourced (no cmac_usplus licence needed)
#   4. replay_src.v is added to the project, and bd_replay.tcl patches the
#      block design right after the design script has built and checked it
#   5. on resume, unfinished synthesis runs are reset before they relaunch
#   6. the RF data converter's out-of-context synthesis runs light (no
#      flattening, RuntimeOptimized, no incremental synthesis): Vivado 2026.2
#      crashed twice in its cross-boundary optimization (nloptAssert); the
#      core is a wrapper of the hard converter blocks, so nothing is lost
# then runs it (unless -NoRun): the 1-channel fs 4000 template, factor 2
# (2000 MS/s; the daemon retunes it to 1000 and 500 MS/s), Vivado 2026.2
# IP versions (versions_2026.txt), PYNQ 3.1.
# Output: <Out>\bitstreams\zcu111_v49_1ch_qsfp_f2_fs4000.{bit,hwh} plus the
# timing and utilization reports. About 1 h 45 min and up to ~14 GB of
# memory at 2 jobs on a 4-core laptop; -Jobs 1 lowers the synthesis peak.
# After a crash or a stop, -Resume finishes the build in the same project.
param(
  [string]$Vivado = 'C:\AMDDesignTools\2026.2\Vivado\bin\vivado.bat',
  [string]$Out    = 'C:\uhb_replay',
  [int]$Jobs      = 2,
  [switch]$Resume,
  [switch]$NoRun
)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = (Resolve-Path (Join-Path $here '..\..')).Path
$fwd  = { param($p) ($p -replace '\\', '/') }
$flow = & $fwd (Join-Path $repo 'fpga\flow')
$rp   = & $fwd $here

$src = [IO.File]::ReadAllText((Join-Path $repo 'fpga\flow\build.tcl')) -replace "`r`n", "`n"
function Edit-Once([string]$text, [string]$old, [string]$new) {
  $n = ([regex]::Matches($text, [regex]::Escape($old))).Count
  if ($n -ne 1) { throw "build.tcl: expected one '$old', found $n (upstream changed?)" }
  return $text.Replace($old, $new)
}
$src = Edit-Once $src 'set flow        [file dirname [file normalize [info script]]]' `
                      "set flow        {$flow}  ;# build_replay.ps1: this copy lives in the output folder"
$light = @'
# build_replay.ps1: synthesize the RF data converter out of context without
# flattening, RuntimeOptimized, no incremental synthesis (Vivado 2026.2 crashed
# in its cross-boundary optimization; the core wraps the hard converters)
proc replay_light_rfdc {} {
  foreach r [get_runs -quiet *usp_rf_data_converter*_synth_1] {
    set_property STEPS.SYNTH_DESIGN.ARGS.FLATTEN_HIERARCHY none $r
    set_property STEPS.SYNTH_DESIGN.ARGS.DIRECTIVE RuntimeOptimized $r
    catch {set_property AUTO_INCREMENTAL_CHECKPOINT 0 $r}
    puts "V49 replay: $r synthesizes light (no flattening, RuntimeOptimized)"
  }
}
'@
$src = Edit-Once $src "`nproc v49_write_outputs " `
                      ("`nsource {$rp/gen_top_nocmac.tcl}  ;# build_replay.ps1: no cmac_100g`n`n" +
                       ($light -replace "`r`n", "`n") + "`n`nproc v49_write_outputs ")
$src = Edit-Once $src "`nsource `$fpga/ip/src/cmac_100g/create_cmac_ip.tcl`n" `
                      "`nputs `"V49 replay variant: no cmac_100g / cmac_usplus (no 100G block)`"`n"
$src = Edit-Once $src "add_files -fileset constrs_1 -norecurse `$here/`$bd.xdc`nsource `$here/`$bd.tcl`n" `
                      ("add_files -fileset constrs_1 -norecurse `$here/`$bd.xdc`n" +
                       "add_files -norecurse {$rp/replay_src.v}`nupdate_compile_order -fileset sources_1`n" +
                       "source `$here/`$bd.tcl`nsource {$rp/bd_replay.tcl}  ;# build_replay.ps1`n")
$src = Edit-Once $src "  open_project ./`$proj_name/`$proj_name.xpr`n" `
                      ("  open_project ./`$proj_name/`$proj_name.xpr`n" +
                       "  # build_replay.ps1: rerun the synthesis runs a stop or crash left unfinished`n" +
                       "  foreach r [get_runs -filter {IS_SYNTHESIS}] {`n" +
                       "    set st [get_property STATUS `$r]`n" +
                       "    if {![string match {*Complete*} `$st] && ![string match {*cached*} `$st]} { puts `"V49 replay: reset `$r (`$st)`"; reset_run `$r }`n" +
                       "  }`n  replay_light_rfdc`n")
$src = Edit-Once $src "`nv49_implement `$proj_name `$design_name `$variant `$jobs `$board_xdc_nets`n" `
                      ("`ncatch {create_ip_run [get_files `${design_name}.bd]}  ;# build_replay.ps1`nreplay_light_rfdc`n" +
                       "v49_implement `$proj_name `$design_name `$variant `$jobs `$board_xdc_nets`n")

New-Item -ItemType Directory -Force $Out | Out-Null
$tcl = Join-Path $Out 'build_replay.tcl'
[IO.File]::WriteAllText($tcl, $src, (New-Object Text.UTF8Encoding($false)))

$env:V49_VERSIONS_FILE = & $fwd (Join-Path $here 'versions_2026.txt')
$env:V49_OUT           = & $fwd $Out
$env:V49_PYNQ          = '3.1'
$env:V49_IMPL_STRATEGY = 'Performance_ExtraTimingOpt'
$step = if ($Resume) { 'impl' } else { 'bit' }
$log  = if ($Resume) { 'vivado_resume.log' } else { 'vivado.log' }
$args_ = @('-mode', 'batch', '-nojournal', '-log', (& $fwd (Join-Path $Out $log)),
           '-source', (& $fwd $tcl), '-tclargs', 'zcu111', '1', $step, "$Jobs", '2', '4000')
"wrote $tcl"
"run:  `"$Vivado`" $($args_ -join ' ')"
if (-not $NoRun) { & $Vivado @args_; exit $LASTEXITCODE }
