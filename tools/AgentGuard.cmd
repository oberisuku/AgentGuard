@echo off
setlocal
cd /d "%~dp0"
if not exist "tools\connect.py" cd /d "%~dp0.."
if not exist "tools\connect.py" goto fail
set "PYTHONUTF8=1"
set "PY=.client-env\Scripts\python.exe"
set "PROBE=import sys;sys.exit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)"
if /i "%~1"=="check-env" goto node
if not "%~1"=="" if not "%~1"=="1" goto python
:node
node --version 2>nul || goto missingnode
call npm.cmd --version 2>nul || goto missingnode
:python
if exist "%PY%" (
  "%PY%" -c "%PROBE%" 2>nul && goto deps
  echo Existing .client-env is unavailable. Extract the client to a new folder and select 1.
  goto fail
)
for %%V in (3.11 3.12 3.13) do (
  py -%%V -c "%PROBE%" >nul 2>&1 && (
    echo Python %%V found via py.
    if /i "%~1"=="check-env" exit /b 0
    py -%%V -m venv .client-env || goto fail
    goto deps
  )
)
python -c "%PROBE%" >nul 2>&1 || goto missingpy
python --version
if /i "%~1"=="check-env" exit /b 0
python -m venv .client-env || goto fail
:deps
if /i "%~1"=="check-env" (
  "%PY%" --version
  exit /b 0
)
"%PY%" -I -c "import httpx" 2>nul
if errorlevel 1 (
  echo Installing client dependencies...
  "%PY%" -I -m pip install httpx || goto fail
)
"%PY%" tools\assistant_cli.py "%~1"
if errorlevel 1 goto fail
pause
exit /b 0
:missingpy
echo Python 3.11-3.13 not detected. Install Python and reopen CodeArts:
echo winget install --id Python.Python.3.11 -e
echo https://www.python.org/downloads/windows/
goto fail
:missingnode
echo Node.js and npm required. Install Node.js LTS and reopen CodeArts:
echo winget install --id OpenJS.NodeJS.LTS -e
echo https://nodejs.org/en/download
:fail
echo AgentGuard could not complete this step. See the message above.
if /i not "%~1"=="check-env" pause
exit /b 1
