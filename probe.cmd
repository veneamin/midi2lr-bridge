@echo off
rem Live MIDI monitor: every message, on the console. Use when the map page stays empty.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" midi_probe.py %*
) else (
  py midi_probe.py %*
)
