# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# Uses Switchover-Setup.exe on this PC, with a virtual disk as the USB stick.
# For throwaway test machines: it changes Windows' settings and shrinks drive C:.
param([string]$Exe, [string]$Isos, [string]$Out)
$ErrorActionPreference = 'Stop'
$Out = (New-Item -ItemType Directory -Force $Out).FullName
$Exe = (Resolve-Path $Exe).Path
$Isos = (Resolve-Path $Isos).Path

function Check($What, [bool]$Ok) { if ($Ok) { Write-Host "ok    $What" } else { throw "FAIL  $What" } }
function Setup([string]$Log, [int]$Expect, [string[]]$Options) {
    $Log = Join-Path $Out $Log
    $p = Start-Process $Exe -ArgumentList (@('--log', "`"$Log`"") + $Options) -PassThru
    if (-not $p.WaitForExit(600000)) { $p.Kill(); Get-Content $Log; throw 'it hangs' }
    $text = if (Test-Path $Log) { Get-Content -Raw $Log } else { '' }
    Write-Host $text
    if ($p.ExitCode -ne $Expect) { throw "exit code $($p.ExitCode), not $Expect" }
    return $text
}

# Pictures of the window, to look at
$p = Start-Process $Exe -ArgumentList '--pictures', "`"$Out\pictures`"" -PassThru
if (-not $p.WaitForExit(60000)) { $p.Kill(); throw 'taking pictures hangs' }
Check 'a picture of every page' (@(Get-ChildItem "$Out\pictures\*.png").Count -eq 10)

$vhd = "$Out\stick.vhd"
"create vdisk file=`"$vhd`" maximum=4096 type=expandable`r`nselect vdisk file=`"$vhd`"`r`nattach vdisk" | diskpart | Out-Host
$disk = @(Get-Disk | Where-Object FriendlyName -like '*Virtual Disk*' | Where-Object Size -eq 4GB)
Check 'one virtual disk' ($disk.Count -eq 1)
$n = $disk[0].Number
# Something on it already, open in Windows, like a stick somebody used
Initialize-Disk $n -PartitionStyle MBR
$old = New-Partition -DiskNumber $n -UseMaximumSize -AssignDriveLetter
Format-Volume -Partition $old -FileSystem FAT32 -NewFileSystemLabel OLD | Out-Null
Set-Content "$($old.DriveLetter):\old.txt" 'old'

# Drives that must never be touched
$system = (Get-Disk | Where-Object IsBoot)[0].Number
Setup 'refuse-system.log' 1 @('--any-disk', '--disk', $system) | Out-Null
Setup 'refuse-not-usb.log' 1 @('--disk', $n) | Out-Null
Check 'the old file is still there' (Test-Path "$($old.DriveLetter):\old.txt")

# Plans that can't work are refused before anything is erased
$small = "$Isos\kubuntu-24.04.1-desktop-amd64.iso"
Copy-Item $small "$($old.DriveLetter):\mine.iso"
$log = Setup 'iso-on-stick.log' 1 @('--any-disk', '--disk', $n, '--iso', "`"$($old.DriveLetter):\mine.iso`"")
Check 'it says the ISO would be erased' ($log -match 'on the drive that would be erased')
$big = "$Out\big.iso"
Copy-Item $small $big
$f = [IO.File]::Open($big, 'Open'); $f.SetLength(3500MB); $f.Close()
$log = Setup 'too-small.log' 1 @('--any-disk', '--disk', $n, '--iso', "`"$big`"")
Check 'it says the stick is too small' ($log -match 'too small')
Check 'both files are still there' ((Test-Path "$($old.DriveLetter):\old.txt") -and (Test-Path "$($old.DriveLetter):\mine.iso"))

$key = 'HKLM:\SYSTEM\CurrentControlSet\Control'
Set-ItemProperty "$key\Session Manager\Power" -Name HiberbootEnabled -Value 1
$before = (Get-Partition -DriveLetter C).Size

# The stick is pulled out while the ISO is being copied: Windows must stay as it is
$f = [IO.File]::Open($big, 'Open'); $f.SetLength(2500MB); $f.Close()
$pulled = "$Out\pulled.log"
$p = Start-Process $Exe -PassThru -ArgumentList '--log', "`"$pulled`"", '--any-disk', '--disk', $n, '--iso', "`"$big`"", '--fast-startup-off', '--room', '1'
for ($i = 0; $i -lt 1200 -and -not $p.HasExited -and -not ((Test-Path $pulled) -and (Get-Content -Raw $pulled) -match 'Copying big'); $i++) { Start-Sleep -Milliseconds 50 }
"select vdisk file=`"$vhd`"`r`ndetach vdisk" | diskpart | Out-Host
if (-not $p.WaitForExit(120000)) { $p.Kill(); throw 'it hangs without the stick' }
$log = Get-Content -Raw $pulled
Write-Host $log
Check 'it fails without the stick' ($p.ExitCode -eq 1 -and $log -match 'failed:')
Check 'Fast Startup is still on' ((Get-ItemProperty "$key\Session Manager\Power").HiberbootEnabled -eq 1)
Check 'drive C: is as big as before' ($before -eq (Get-Partition -DriveLetter C).Size)
Remove-Item $big
"select vdisk file=`"$vhd`"`r`nattach vdisk" | diskpart | Out-Host
$n = @(Get-Disk | Where-Object FriendlyName -like '*Virtual Disk*' | Where-Object Size -eq 4GB)[0].Number

$log = Setup 'make.log' 0 @('--any-disk', '--disk', $n, '--iso', "`"$Isos\kubuntu-24.04.1-desktop-amd64.iso`"", '--fast-startup-off', '--clock', '--room', '1')
Check 'Fast Startup is off' ((Get-ItemProperty "$key\Session Manager\Power").HiberbootEnabled -eq 0)
Check 'the clock is set' ((Get-ItemProperty "$key\TimeZoneInformation").RealTimeIsUniversal -eq 1)
Check 'drive C: is 1 GB smaller' ([math]::Abs($before - (Get-Partition -DriveLetter C).Size - 1GB) -lt 3MB)

$vol = Get-Volume | Where-Object FileSystemLabel -eq 'SWITCHOVER'
Check 'an NTFS volume' ($vol.FileSystem -eq 'NTFS' -and $vol.DriveLetter)
$stick = "$($vol.DriveLetter):"
foreach ($f in 'START HERE.txt', 'Run-Switchover.sh', 'aliases.txt', 'switchover\grub\grub.cfg', 'switchover\grub\fonts\unicode.pf2', 'switchover\handoff\README.txt', 'switchover\swmigrate\cli.py') {
    Check "$f is on it" (Test-Path "$stick\$f")
}
Check 'the ISO is intact' ((Get-FileHash "$stick\ISO\kubuntu-24.04.1-desktop-amd64.iso").Hash -eq (Get-FileHash "$Isos\kubuntu-24.04.1-desktop-amd64.iso").Hash)
$types = (Get-Partition -DiskNumber $n).Type
Check 'an EFI partition' ($types -contains 'System')

# Run again, keeping what's there
Add-Content "$stick\aliases.txt" '# mine'
Set-Content "$stick\my file.txt" 'mine'
Remove-Item "$stick\START HERE.txt"
foreach ($iso in 'linuxmint-22-cinnamon-64bit.iso', 'unsigned.iso') {
    Setup "keep-$iso.log" 0 @('--any-disk', '--disk', $n, '--keep', '--iso', "`"$Isos\$iso`"") | Out-Null
}
$log = Setup 'keep-arch.log' 3 @('--any-disk', '--disk', $n, '--keep', '--iso', "`"$Isos\archlinux-2024.12.01-x86_64.iso`"")
Check 'it says Arch needs Secure Boot off' ($log -match 'only starts with Secure Boot turned off')
Check 'what was on it is still there' ((Test-Path "$stick\my file.txt") -and (Get-Content -Raw "$stick\aliases.txt") -match '# mine')
Check 'missing files are back' (Test-Path "$stick\START HERE.txt")
Check 'four ISOs' (@(Get-ChildItem "$stick\ISO\*.iso").Count -eq 4)

# An ISO that's on the stick already, and one whose kernel was cut off halfway last time
$log = Setup 'keep-same.log' 0 @('--any-disk', '--disk', $n, '--keep', '--iso', "`"$stick\ISO\linuxmint-22-cinnamon-64bit.iso`"")
Check 'it does not copy an ISO onto itself' ($log -notmatch 'Copying linuxmint' -and (Test-Path "$stick\ISO\linuxmint-22-cinnamon-64bit.iso"))
$mount = (New-Item -ItemType Directory -Force "$Out\efi").FullName
$efi = "$mount\switchover\isos\kubuntu-24.04.1-desktop-amd64"
$part = Get-Partition -DiskNumber $n | Where-Object Type -eq 'System'
$part | Add-PartitionAccessPath -AccessPath $mount
$size = (Get-Item "$efi\initrd").Length
Remove-Item "$efi\entry.cfg"
Set-Content "$efi\initrd" 'half'
$part | Remove-PartitionAccessPath -AccessPath $mount
Setup 'keep-halfway.log' 0 @('--any-disk', '--disk', $n, '--keep') | Out-Null
$part | Add-PartitionAccessPath -AccessPath $mount
Check 'the kernel is whole again' ((Get-Item "$efi\initrd").Length -eq $size -and (Test-Path "$efi\entry.cfg"))
$part | Remove-PartitionAccessPath -AccessPath $mount

# More room than there is
$before = (Get-Partition -DriveLetter C).Size
$log = Setup 'no-room.log' 3 @('--any-disk', '--disk', $n, '--keep', '--room', '90000')
Check 'it says how much there is' ($log -match 'can only give up \d+ GB')
Check 'drive C: keeps its size' ($before -eq (Get-Partition -DriveLetter C).Size)

# Something on the stick is open
$open = [IO.File]::Open("$stick\my file.txt", 'Open', 'Read', 'None')
$log = Setup 'in-use.log' 1 @('--any-disk', '--disk', $n)
$open.Close()
Check 'it says the stick is in use' ($log -match 'Another program is using')
Check 'and leaves it alone' (Test-Path "$stick\my file.txt")

Remove-Item "$stick\my file.txt"
"select vdisk file=`"$vhd`"`r`ndetach vdisk" | diskpart | Out-Host
Write-Host 'All good'
