@echo off
rem Start the bridge. First run: py -m venv .venv && .venv\Scripts\pip install mido python-rtmidi
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" bridge.py bcr2000.toml %*
) else (
  py bridge.py bcr2000.toml %*
)
