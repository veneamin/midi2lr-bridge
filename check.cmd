@echo off
rem Probe the configured apps: settings files, port, authorization. No MIDI needed.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" bridge.py bcr2000.toml --check %*
) else (
  py bridge.py bcr2000.toml --check %*
)
