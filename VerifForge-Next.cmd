@echo off
setlocal
cd /d "%~dp0"
py -3 -I -B "%~dp0scripts\veriforge.py" %*
if errorlevel 1 (
  echo Check the diagnostic above. The Windows launcher needs Python 3.12 or newer.
  if "%~1"=="" pause
  exit /b 1
)
