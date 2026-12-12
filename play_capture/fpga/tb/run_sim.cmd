@echo off
rem Simulate pc_core with Vivado's xsim. Usage: run_sim.cmd <vivado bin dir> <work dir>
setlocal
set VB=%~1
set W=%~2
set HERE=%~dp0
if not exist "%W%" mkdir "%W%"
cd /d "%W%"
call "%VB%\xvlog.bat" --sv "%HERE%..\pc_core.v" "%HERE%tb_pc_core.sv"
if errorlevel 1 exit /b 1
call "%VB%\xvlog.bat" "%VB%\..\data\verilog\src\glbl.v"
if errorlevel 1 exit /b 1
call "%VB%\xelab.bat" -L xpm -debug off -s tb tb_pc_core glbl
if errorlevel 1 exit /b 1
call "%VB%\xsim.bat" tb -R
if errorlevel 1 exit /b 1
