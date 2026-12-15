@echo off
setlocal
set "PYTHONUTF8=1"
"%~dp0..\..\..\.venv\Scripts\python.exe" -B "%~dp0check.py" %*
