@echo off
rem Probe the configured apps: settings files, port, authorization. No MIDI needed.
rem Usage:  check.cmd [map.toml]      (default map: bcr2000.toml)
setlocal
cd /d "%~dp0"
set "CFG=bcr2000.toml"
if /i "%~x1"==".toml" (
  set "CFG=%~1"
  shift
)
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" bridge.py "%CFG%" --check %*
) else (
  py bridge.py "%CFG%" --check %*
)
