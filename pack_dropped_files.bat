@echo off
rem  Drag STEP / STL / 3MF files onto this file to pack them (quantity 1 each).
rem  For the browser interface use start_packbox_app.bat instead.
rem  Settings:
set BOX=380 284 380
set GAP=5
set WALL_XY=5
set WALL_Z=3
rem  QUALITY: 0 = max parts per build ... 1 = max part quality (HP rules)
set QUALITY=0.5
rem  PRIORITY: balanced / look / accuracy / mechanical
set PRIORITY=balanced
rem  GROUPING: mixed (best fit) / grouped (identical parts together)
set GROUPING=mixed
rem  CROSS_SECTION: on / off (HP p10 fused-area optimizer), EXTRA = mm it may add to the build height
set CROSS_SECTION=on
set EXTRA=0
set OUT=%~dp0packed_%DATE:~-4%%DATE:~3,2%%DATE:~0,2%_%TIME:~0,2%%TIME:~3,2%
set OUT=%OUT: =0%

rem  If you installed into a virtual environment, activate it here, e.g.:
rem  call "%~dp0packbox-env\Scripts\activate.bat"

python "%~dp0packbox.py" --box %BOX% --gap %GAP% --wall-xy %WALL_XY% --wall-z %WALL_Z% --quality %QUALITY% --priority %PRIORITY% --grouping %GROUPING% --cross-section %CROSS_SECTION% --cs-extra-height %EXTRA% -o "%OUT%" %*
echo.
echo Output: %OUT%.step / .3mf / _report.csv / _preview.png
pause
