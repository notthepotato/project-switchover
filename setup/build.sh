#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# Builds Switchover-Setup.exe, on Linux. Needs the .NET SDK 8 or later, zip,
# and what build/boot-files.sh needs.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
rm -rf payload
mkdir -p payload/usb
../build/boot-files.sh payload/boot
cp -r ../usb/. payload/usb/
find payload/usb \( -name __pycache__ -o -name handoff \) -type d -prune -exec rm -rf {} +
mkdir -p payload/usb/switchover/grub/fonts
cp payload/boot/unicode.pf2 payload/usb/switchover/grub/fonts/
cp ../LICENSE ../THIRD_PARTY_NOTICES.md payload/usb/switchover/
# Windows' Notepad and cmd are fine with these as they are; .gitattributes sets the line ends
(cd payload/usb && zip -qr -X ../usb.zip .)
cp payload/boot/keep-stick.img payload/
gzip -9 -n -c payload/boot/efi.img > payload/efi.img.gz
dotnet build -c Release -nologo -v q -o out Switchover-Setup.csproj
ls -l out/Switchover-Setup.exe
