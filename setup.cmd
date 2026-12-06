@echo off
rem One-time setup: a project-local Python env. No compiler, no admin rights.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet mido python-rtmidi
if errorlevel 1 echo [i] python-rtmidi not installed - the built-in winmm backend will be used
".venv\Scripts\python.exe" -c "import sys; print('python', sys.version.split()[0])"
".venv\Scripts\python.exe" bridge.py --list-midi
echo.
echo Ready. Next:  run.cmd --map   (mapping page)   or   learn.py   (just show what the controller sends)
exit /b 0
:fail
echo Could not create .venv - is Python 3.11+ installed and on PATH?
exit /b 1
