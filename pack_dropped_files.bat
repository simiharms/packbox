@echo off
rem  Drag STEP / STL / 3MF files onto this file to pack them (quantity 1 each).
rem  knapsack 7: you orient the parts in the browser interface (start_knapsack_app.bat); files dropped here are
rem  packed as they are, turned about Z only. Start start_knapsack_app.bat once first: it sets up the Python
rem  environment this file uses (%LOCALAPPDATA%\knapsack7\venv).
rem  Settings (the rule book's defaults, see RULES.md):
set BOX=380 284 380
set GAP=5
rem  WALL_XY: to the side walls (at least 10 mm, HP56 p39, C-BOX); WALL_Z / WALL_TOP: floor / top (knapsack defaults)
set WALL_XY=10
set WALL_Z=10
set WALL_TOP=10
rem  The goal mix and the quality are fixed in knapsack 7 (knapsack_v7.V7_PINNED).
rem  GROUPING: scattered (copies fill gaps) / grouped (identical parts side by side, bottoms in one plane)
set GROUPING=scattered
rem  CROSS_SECTION: on / off (the pass that smooths the fused area per layer, P-JUMPS), EXTRA = mm it may add to the
rem  build height
set CROSS_SECTION=on
set EXTRA=0
set OUT=%~dp0packed_%DATE:~-4%%DATE:~3,2%%DATE:~0,2%_%TIME:~0,2%%TIME:~3,2%
set OUT=%OUT: =0%

rem  Python: the environment of start_knapsack_app.bat, else the python on the PATH (it needs requirements.txt)
set "PY=python"
if exist "%LOCALAPPDATA%\knapsack7\venv\Scripts\python.exe" set "PY=%LOCALAPPDATA%\knapsack7\venv\Scripts\python.exe"

"%PY%" "%~dp0knapsack.py" --box %BOX% --gap %GAP% --wall-xy %WALL_XY% --wall-z %WALL_Z% --wall-top %WALL_TOP% --grouping %GROUPING% --cross-section %CROSS_SECTION% --cs-extra-height %EXTRA% -o "%OUT%" %*
echo.
echo Output: %OUT%.step / .3mf / _report.csv / _preview.png
pause
