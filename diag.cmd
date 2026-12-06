@echo off
rem One command that answers "why is the controller silent on this machine".
rem Prints: Windows build, WinMM device list, Windows MIDI Services endpoints,
rem then 20 s of raw WinMM callbacks. Copy the whole output.
setlocal
cd /d "%~dp0"
echo === Windows
ver
echo === WinMM ports
if exist ".venv\Scripts\python.exe" (".venv\Scripts\python.exe" bridge.py --list-midi) else (py bridge.py --list-midi)
echo.
echo === Windows MIDI Services
where midi 2>nul
midi --version 2>nul
midi enumerate endpoints 2>nul
echo.
echo === Raw WinMM callbacks, 20 s: touch the controller now
if exist ".venv\Scripts\python.exe" (".venv\Scripts\python.exe" midi_probe.py --raw --seconds 20) else (py midi_probe.py --raw --seconds 20)
echo === end
