# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# Switchover "Get ready": run this inside Windows before switching to Linux.
# It explains each step and asks before changing anything.
#
# Works with Windows PowerShell 5.1 (built into Windows 10 and 11).
# Keep this file plain ASCII.

$ErrorActionPreference = 'Stop'

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    # Ask Windows to run this again as administrator (it shows a Yes/No prompt).
    try {
        Start-Process -FilePath 'powershell.exe' -Verb RunAs `
            -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    } catch {
        Write-Host 'Switchover needs permission to make these changes. Run it again and choose Yes.'
        Read-Host 'Press Enter to close'
    }
    exit
}

trap {
    Write-Host ''
    Write-Host "Something went wrong: $($_.Exception.Message)" -ForegroundColor Red
    Read-Host 'Press Enter to close'
    exit 1
}

$StickRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Handoff = Join-Path $StickRoot 'switchover\handoff'
New-Item -ItemType Directory -Force -Path $Handoff | Out-Null
$SystemDrive = $env:SystemDrive
$Done = New-Object System.Collections.Generic.List[string]

function Ask([string]$Question, [string]$Default = 'Y') {
    $hint = 'y/N'
    if ($Default -eq 'Y') { $hint = 'Y/n' }
    $a = Read-Host "$Question [$hint]"
    if ([string]::IsNullOrWhiteSpace($a)) { $a = $Default }
    return $a.Trim().ToUpper().StartsWith('Y')
}

function Section([string]$Text) {
    Write-Host ''
    Write-Host "== $Text ==" -ForegroundColor Cyan
}

Clear-Host
Write-Host 'Switchover: get this PC ready to move to Linux' -ForegroundColor Green
Write-Host 'Nothing changes unless you say yes. Press Ctrl+C to stop at any time.'
try {
    $os = Get-CimInstance Win32_OperatingSystem
    Write-Host "$($os.Caption) ($($os.Version)) on $env:COMPUTERNAME"
} catch { }

# --- 1. BitLocker ----------------------------------------------------------
Section 'Drive encryption (BitLocker)'
$bl = $null
try { $bl = Get-BitLockerVolume -MountPoint $SystemDrive -ErrorAction Stop } catch { $bl = $null }
# (A drive is still encrypted while its protection is paused.)
if ($bl -and "$($bl.VolumeStatus)" -ne 'FullyDecrypted') {
    $rp = $bl.KeyProtector | Where-Object { "$($_.KeyProtectorType)" -eq 'RecoveryPassword' } | Select-Object -First 1
    Write-Host "Drive $SystemDrive is encrypted. Linux needs its recovery key to read it."
    if ($rp) {
        Write-Host ''
        Write-Host "   $($rp.RecoveryPassword)" -ForegroundColor Yellow
        Write-Host ''
        Write-Host 'Write it down or take a photo of it now.'
        if (Ask 'Also save the key to this USB stick? Anyone with the stick could then unlock the drive.' 'N') {
            $keyFile = Join-Path $Handoff 'bitlocker-recovery-key.txt'
            Set-Content -Path $keyFile -Value "$env:COMPUTERNAME drive $SystemDrive`r`n$($rp.RecoveryPassword)" -Encoding ASCII
            $Done.Add("BitLocker key saved to $keyFile (delete it when you're done)")
        }
    } else {
        Write-Host 'No recovery key was found. You can add one with:' -ForegroundColor Yellow
        Write-Host "   manage-bde -protectors -add $SystemDrive -RecoveryPassword"
    }
    Write-Host ''
    if ("$($bl.ProtectionStatus)" -ne 'On') { Write-Host 'BitLocker is paused at the moment.' } else {
        Write-Host 'If you set up dual boot, Windows may ask for this key once after the boot menu'
        Write-Host 'changes. Pausing BitLocker until Windows next starts avoids that.'
        if (Ask 'Pause BitLocker until Windows next starts?' 'Y') {
            try {
                Suspend-BitLocker -MountPoint $SystemDrive -RebootCount 1 | Out-Null
                $Done.Add('BitLocker paused until Windows next starts')
            } catch {
                Write-Host "Couldn't pause BitLocker: $($_.Exception.Message)" -ForegroundColor Yellow
            }
        }
    }
} elseif ($bl) {
    Write-Host "Drive $SystemDrive isn't encrypted. Nothing to do."
} else {
    Write-Host "Couldn't check BitLocker on this edition of Windows. If Linux asks for a key,"
    Write-Host 'find it at https://aka.ms/myrecoverykey'
}

# --- 2. Fast Startup ---------------------------------------------------------
Section 'Fast Startup'
$powerKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power'
$hb = $null
try { $hb = (Get-ItemProperty -Path $powerKey -Name HiberbootEnabled -ErrorAction Stop).HiberbootEnabled } catch { }
if ($hb -eq 1) {
    Write-Host "Fast Startup leaves Windows half-asleep when you shut down. Linux can then only"
    Write-Host 'read the drive, and the newest changes may be missing.'
    if (Ask 'Turn Fast Startup off?' 'Y') {
        try {
            Set-ItemProperty -Path $powerKey -Name HiberbootEnabled -Value 0
            $Done.Add('Fast Startup turned off')
        } catch {
            Write-Host "Couldn't change it: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
} else {
    Write-Host 'Fast Startup is already off.'
}

# --- 3. Wi-Fi ------------------------------------------------------------------
Section 'Wi-Fi networks'
Write-Host 'Windows locks saved Wi-Fi passwords so Linux cannot read them. Switchover can'
Write-Host 'bring them if they are exported now. They stay readable on this stick until'
Write-Host 'Switchover imports them (it can delete them afterwards).'
if (Ask 'Export your saved Wi-Fi networks and passwords to the stick?' 'Y') {
    $wifiDir = Join-Path $Handoff 'wifi'
    New-Item -ItemType Directory -Force -Path $wifiDir | Out-Null
    # netsh can write to stderr; in PowerShell 5.1 that must not stop the script
    $ErrorActionPreference = 'Continue'
    $out = & netsh wlan export profile key=clear folder="$wifiDir" 2>&1
    $ErrorActionPreference = 'Stop'
    $n = @(Get-ChildItem -Path $wifiDir -Filter '*.xml' -ErrorAction SilentlyContinue).Count
    if ($n -gt 0) {
        $Done.Add("$n Wi-Fi networks exported")
        Write-Host "Exported $n networks."
    } else {
        Write-Host 'No Wi-Fi networks were exported (this PC may not have Wi-Fi).'
        Write-Host ($out | Out-String)
    }
}

# --- 4. Dual boot ----------------------------------------------------------------
Section 'Keeping Windows too (dual boot)'
if (Ask 'Will you keep Windows and Linux side by side on this PC?' 'N') {
    Write-Host ''
    Write-Host 'Windows and Linux read the PC clock differently, which makes the time jump by'
    Write-Host 'hours when you switch. Telling Windows to read it the Linux way fixes that.'
    if (Ask 'Fix the clock now?' 'Y') {
        try {
            New-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\TimeZoneInformation' `
                -Name RealTimeIsUniversal -PropertyType DWord -Value 1 -Force | Out-Null
            $Done.Add('Windows now keeps the clock in UTC, like Linux')
        } catch {
            Write-Host "Couldn't change it: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    try {
        $vol = Get-Volume -DriveLetter $SystemDrive.TrimEnd(':')
        $freeGB = [math]::Round($vol.SizeRemaining / 1GB)
        Write-Host ''
        Write-Host "Drive $SystemDrive has $freeGB GB free. Linux needs about 40 GB or more."
    } catch { }
    Write-Host 'To make room: Disk Management > right-click the Windows drive > Shrink Volume.'
    Write-Host 'Or let the Linux installer shrink it (choose "Install alongside Windows").'
    if (Ask 'Open Disk Management now?' 'N') { Start-Process 'diskmgmt.msc' }
}

# --- 5. Passwords and cloud files ---------------------------------------------------
Section 'Saved passwords and OneDrive'
Write-Host 'Firefox passwords come along by themselves.'
Write-Host 'Chrome, Edge and Brave lock saved passwords to Windows. To bring them, export'
Write-Host 'them to a file, import that file on Linux, then delete it:'
Write-Host '  Chrome: open chrome://password-manager/settings and choose Export passwords'
Write-Host '  Edge:   Settings > Passwords > the ... menu > Export passwords'
Write-Host '  Brave:  open brave://settings/passwords and choose Export passwords'
if ($env:OneDrive) {
    Write-Host ''
    Write-Host 'OneDrive files marked "online-only" are not on this PC, so they cannot be copied.'
    Write-Host 'To bring them: right-click your OneDrive folder > Always keep on this device.'
}

# --- done ------------------------------------------------------------------------
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm'
$readme = @(
    "Prepared by Switchover's Get Ready helper on $env:COMPUTERNAME, $stamp.",
    'Switchover reads this folder when you run it on Linux.',
    'The wifi folder (if any) holds Wi-Fi passwords in plain text: delete it once imported.'
)
Set-Content -Path (Join-Path $Handoff 'README.txt') -Value $readme -Encoding ASCII

Section 'Done'
if ($Done.Count -gt 0) { $Done | ForEach-Object { Write-Host "  - $_" } } else { Write-Host '  Nothing was changed.' }
Write-Host ''
Write-Host 'Next: choose Restart (not Shut down), and start the PC from this USB stick.'
Write-Host '(Usually by pressing F12, F11, F8 or Esc right after it turns on.)'
Read-Host 'Press Enter to close'
