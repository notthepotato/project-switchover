@echo off
rem SPDX-License-Identifier: GPL-3.0-or-later
rem Copyright (C) 2026 notthepotato and contributors
rem
rem Shows what the Switchover boot menu will look like and checks aliases.txt.
rem Double-click it from the stick in Windows.

setlocal
cd /d "%~dp0"
set "TOOL=%~dp0switchover\tools\preview_aliases.py"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "%TOOL%" "%~dp0."
    goto done
)
where python >nul 2>nul
if %errorlevel%==0 (
    python "%TOOL%" "%~dp0."
    goto done
)
echo Python isn't installed on this PC, so the preview can't run here.
echo Install it from python.org, then double-click this file again.

:done
echo.
pause
