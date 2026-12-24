@echo off
rem SPDX-License-Identifier: GPL-3.0-or-later
rem Copyright (C) 2026 notthepotato and contributors
rem
rem Shows what the Switchover boot menu will look like and checks aliases.txt.
rem Double-click it from the stick in Windows.

setlocal
rem Keep the folder first: after a "cd", %~dp0 can point somewhere else.
set "HERE=%~dp0"
set "TOOL=%HERE%switchover\tools\preview_aliases.py"
cd /d "%HERE%"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "%TOOL%" "%HERE%."
    goto done
)
where python >nul 2>nul
if %errorlevel%==0 (
    python "%TOOL%" "%HERE%."
    goto done
)
echo Python isn't installed on this PC, so the preview can't run here.
echo Install it from python.org, then double-click this file again.

:done
echo.
pause
