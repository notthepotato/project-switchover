@echo off
rem SPDX-License-Identifier: GPL-3.0-or-later
rem Copyright (C) 2026 notthepotato and contributors
rem
rem Double-click this in Windows before switching. It explains each step and
rem asks before changing anything (BitLocker key, Fast Startup, Wi-Fi export,
rem dual-boot clock). Windows will ask to let it make changes: choose Yes.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0switchover\tools\Get-ReadyToSwitch.ps1"
