@echo off
rem Start the bridge.  Usage:  run.cmd [map.toml] [options]
rem   run.cmd                       -> bcr2000.toml
rem   run.cmd xtouch-mini.toml --map
setlocal
cd /d "%~dp0"
set "CFG=bcr2000.toml"
set "REST="
:parse
if "%~1"=="" goto :run
if /i "%~x1"==".toml" (
  set "CFG=%~1"
) else (
  set "REST=%REST% %1"
)
shift
goto :parse
:run
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" bridge.py "%CFG%" %REST%
) else (
  py bridge.py "%CFG%" %REST%
)
