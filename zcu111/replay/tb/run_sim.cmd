@echo off
rem Simulate replay_src with Vivado's xsim. Usage: run_sim.cmd <vivado bin dir> <work dir>
rem Prints "PASS: replay_src" when every check passes.
setlocal
set VB=%~1
set W=%~2
set HERE=%~dp0
if not exist "%W%" mkdir "%W%"
cd /d "%W%"
call "%VB%\xvlog.bat" --sv "%HERE%..\replay_src.v" "%HERE%tb_replay_src.sv"
if errorlevel 1 exit /b 1
call "%VB%\xvlog.bat" "%VB%\..\data\verilog\src\glbl.v"
if errorlevel 1 exit /b 1
call "%VB%\xelab.bat" -L xpm -debug off -s tb tb_replay_src glbl
if errorlevel 1 exit /b 1
call "%VB%\xsim.bat" tb -R
if errorlevel 1 exit /b 1
