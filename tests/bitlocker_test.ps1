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

function Setup([string]$Log, [int]$Expect, [string[]]$Options) {
    $Log = Join-Path $Out $Log
    $env:SystemDrive = 'W:'
    $p = Start-Process $Exe -ArgumentList (@('--log', "`"$Log`"") + $Options) -PassThru
    $env:SystemDrive = 'C:'
    if (-not $p.WaitForExit(600000)) { $p.Kill(); Get-Content $Log; throw 'it hangs' }
    $text = if (Test-Path $Log) { Get-Content -Raw $Log } else { '' }
    Write-Host $text
    if ($p.ExitCode -ne $Expect) { throw "exit code $($p.ExitCode), not $Expect" }
    return $text
}
function NewDisk([string]$File, [int]$MB) {
    "create vdisk file=`"$File`" maximum=$MB type=expandable`r`nselect vdisk file=`"$File`"`r`nattach vdisk" | diskpart | Out-Host
    return @(Get-Disk | Where-Object FriendlyName -like '*Virtual Disk*' | Where-Object Size -eq ($MB * 1MB))[0].Number
}

$n = NewDisk "$Out\windows.vhdx" 81920
Initialize-Disk $n -PartitionStyle GPT
New-Partition -DiskNumber $n -UseMaximumSize -DriveLetter W | Format-Volume -FileSystem NTFS -NewFileSystemLabel FAKEWIN | Out-Host
$random = New-Object byte[] 64MB
(New-Object Random 1).NextBytes($random)
$f = [IO.File]::Create('W:\mine.bin')
for ($i = 0; $i -lt 48; $i++) { $f.Write($random, 0, $random.Length) }
$f.Close()
$hash = (Get-FileHash W:\mine.bin).Hash
$stick = NewDisk "$Out\stick.vhd" 4096
Setup 'make.log' 0 @('--any-disk', '--disk', $stick) | Out-Null

# Windows is still encrypting its drive
manage-bde -on W: -RecoveryPassword -UsedSpaceOnly -SkipHardwareTest | Out-Host
manage-bde -pause W: | Out-Host
$size = (Get-Partition -DriveLetter W).Size
$log = Setup 'halfway.log' 0 @('--bitlocker')
Check 'it sees that Windows is still encrypting' ($log -match 'encrypted True, on False, halfway True')
$log = Setup 'halfway-room.log' 3 @('--any-disk', '--disk', $stick, '--keep', '--room', '30')
Check 'it does not resize the drive now' ($log -match 'encrypting or decrypting' -and (Get-Partition -DriveLetter W).Size -eq $size)

manage-bde -resume W: | Out-Host
for ($i = 0; $i -lt 300 -and (Get-BitLockerVolume W:).VolumeStatus -ne 'FullyEncrypted'; $i++) { Start-Sleep 1 }
$volume = Get-BitLockerVolume W:
$key = ($volume.KeyProtector | Where-Object KeyProtectorType -eq 'RecoveryPassword').RecoveryPassword
Write-Host "$($volume.VolumeStatus) $($volume.ProtectionStatus)"
$log = Setup 'on.log' 0 @('--bitlocker')
Check 'it sees the encryption and the key' ($log -match "encrypted True, on True, halfway False, percent 100, key $key")

# Room for Linux
Setup 'room.log' 0 @('--any-disk', '--disk', $stick, '--keep', '--room', '30') | Out-Null
Check 'the encrypted drive is 30 GB smaller' ([math]::Abs($size - (Get-Partition -DriveLetter W).Size - 30GB) -lt 3MB)
Check 'it is still encrypted' ((Get-BitLockerVolume W:).ProtectionStatus -eq 'On')
manage-bde -lock W: -ForceDismount | Out-Host
Check 'locked' ((Get-BitLockerVolume W:).LockStatus -eq 'Locked')
manage-bde -unlock W: -RecoveryPassword $key | Out-Host
Check 'the key opens it, and the file is intact' ((Get-FileHash W:\mine.bin).Hash -eq $hash)
chkdsk W: | Out-Host
Check 'chkdsk finds nothing wrong' ($LASTEXITCODE -eq 0)

$env:SystemDrive = 'W:'
$p = Start-Process $Exe -PassThru -Wait -ArgumentList '--log', "`"$Out\pause.log`"", '--any-disk', '--disk', $stick, '--keep', '--pause-bitlocker'
$env:SystemDrive = 'C:'
Get-Content "$Out\pause.log" | Out-Host
manage-bde -status W: | Out-Host
manage-bde -protectors -enable W: | Out-Host
# (exploring) what Windows answers for each count, then what Setup does
$v = Get-CimInstance -Namespace root\CIMV2\Security\MicrosoftVolumeEncryption -ClassName Win32_EncryptableVolume -Filter "DriveLetter='W:'"
foreach ($c in 1, 0) {
    $r = Invoke-CimMethod -InputObject $v -MethodName DisableKeyProtectors -Arguments @{DisableCount = [uint32]$c}
    Write-Host ("count $c -> 0x{0:X}, protection {1}" -f $r.ReturnValue, (Get-BitLockerVolume W:).ProtectionStatus)
    Invoke-CimMethod -InputObject $v -MethodName EnableKeyProtectors | Out-Host
}
"select vdisk file=`"$Out\stick.vhd`"`r`ndetach vdisk`r`nselect vdisk file=`"$Out\windows.vhdx`"`r`ndetach vdisk" | diskpart | Out-Host
