@echo off
rem  stops the order portal running on http://127.0.0.1:8770 (and the knapsack it started).
rem  A new start (start_portal.bat) also stops an older portal by itself.
setlocal
cd /d "%~dp0"
set "PYV=%LOCALAPPDATA%\knapsack\venv\Scripts\python.exe"
if not exist "%PYV%" set "PYV=python"
"%PYV%" run_portal.py --stop %*
pause
