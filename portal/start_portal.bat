@echo off
rem  order portal launcher for Windows - double-click: http://127.0.0.1:8770 (demo data on the first start).
rem  Uses knapsack's Python environment %LOCALAPPDATA%\knapsack\venv and installs the portal's packages into it.
setlocal
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\knapsack\venv"
set "PYV=%VENV%\Scripts\python.exe"
if exist "%PYV%" (
  "%PYV%" -c "import cadquery, trimesh, fcl, fastapi, sqlalchemy, argon2, jinja2, multipart" >nul 2>&1 && goto run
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
  echo No suitable Python found ^(need 3.10 - 3.13^). Install it from https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
echo order portal: first start - setting up %VENV%
if not exist "%PYV%" %PY% -m venv "%VENV%"
"%PYV%" -m pip install --upgrade pip
"%PYV%" -m pip install -r ..\requirements.txt -r requirements.txt || (echo package installation failed & pause & exit /b 1)
:run
"%PYV%" run_portal.py %*
pause
