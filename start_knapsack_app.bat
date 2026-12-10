@echo off
rem  knapsack 7 launcher for Windows - double-click to start the browser interface (http://127.0.0.1:8800).
rem  First start: creates a private Python environment in %LOCALAPPDATA%\knapsack7\venv and installs the
rem  packages (a few minutes, ~350 MB download). Close this window to stop knapsack. knapsack 6 keeps its own
rem  environment and port: both can run at the same time.
setlocal
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\knapsack7\venv"
set "PYV=%VENV%\Scripts\python.exe"

if exist "%PYV%" (
  "%PYV%" -c "import cadquery, trimesh, fcl, scipy, numpy, matplotlib, lxml, networkx" >nul 2>&1 && goto run
)

set "PY="
for %%v in (3.13 3.12 3.11 3.14) do (
  if not defined PY (
    py -%%v -c "import sys" >nul 2>&1 && set "PY=py -%%v"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,14) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo No suitable Python found ^(need 3.10 - 3.14; 3.15 does not work yet^).
  echo Install Python 3.14 from https://www.python.org/downloads/windows/ and start this again.
  pause
  exit /b 1
)
echo knapsack: first start - setting up in %VENV%
echo          ^(about 350 MB download, 2 GB on disk, a few minutes - only needed once^)
if exist "%VENV%" rmdir /s /q "%VENV%"
%PY% -m venv "%VENV%" || (echo could not create the Python environment & pause & exit /b 1)
"%PYV%" -m pip install --upgrade pip
"%PYV%" -m pip install -r requirements.txt || (echo package installation failed - see the messages above & pause & exit /b 1)

:run
echo knapsack: starting ...
"%PYV%" knapsack_app.py %*
pause
