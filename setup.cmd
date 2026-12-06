@echo off
rem One-time setup: a project-local Python env. No compiler, no admin rights.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet mido
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet --only-binary=:all: python-rtmidi >nul 2>&1
if errorlevel 1 echo [i] no python-rtmidi wheel for this Python - the built-in winmm backend is used instead
".venv\Scripts\python.exe" -c "import sys; print('python', sys.version.split()[0])"
".venv\Scripts\python.exe" bridge.py --list-midi
echo.
echo Ready. Next:  run.cmd --map   (mapping page)   or   learn.py   (just show what the controller sends)
exit /b 0
:fail
echo Could not create .venv - is Python 3.11+ installed and on PATH?
exit /b 1
