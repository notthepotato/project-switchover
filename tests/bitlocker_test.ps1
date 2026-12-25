# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# Setup's BitLocker steps, on a virtual disk that stands in for Windows' own drive.
# For throwaway test machines. Setup takes "Windows' drive" from %SystemDrive%.
param([string]$Exe, [string]$Out)
$ErrorActionPreference = 'Stop'
$Out = (New-Item -ItemType Directory -Force $Out).FullName
$Exe = (Resolve-Path $Exe).Path

function Check($What, [bool]$Ok) { if ($Ok) { Write-Host "ok    $What" } else { throw "FAIL  $What" } }

Get-WindowsFeature *BitLocker* | Out-Host
Install-WindowsFeature BitLocker -IncludeAllSubFeature -IncludeManagementTools | Out-Host
Get-Service BDESVC | Out-Host
Get-Command manage-bde | Out-Host

$vhd = "$Out\windows.vhdx"
"create vdisk file=`"$vhd`" maximum=81920 type=expandable`r`nselect vdisk file=`"$vhd`"`r`nattach vdisk" | diskpart | Out-Host
$n = @(Get-Disk | Where-Object FriendlyName -like '*Virtual Disk*' | Where-Object Size -eq 80GB)[0].Number
Initialize-Disk $n -PartitionStyle GPT
New-Partition -DiskNumber $n -UseMaximumSize -DriveLetter W | Format-Volume -FileSystem NTFS -NewFileSystemLabel FAKEWIN | Out-Host
[IO.File]::WriteAllBytes('W:\mine.bin', (New-Object byte[] 50MB))
manage-bde -on W: -RecoveryPassword -UsedSpaceOnly -SkipHardwareTest | Out-Host
manage-bde -status W: | Out-Host
