#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# boot-files.sh OUTPUT_FOLDER: makes what a stick needs to start.
#
#   efi.img      the start of the stick's EFI partition (FAT32, 1 GB). The rest of the
#                partition is free space, which doesn't matter what's in it.
#   unicode.pf2  the menu's font
#   keep-stick.img  is on efi.img already; Setup also puts it on older sticks
#
# The programs on it are Ubuntu's own, unchanged: shim, signed by Microsoft, and
# GRUB, signed by Canonical. So a PC with Secure Boot on starts the stick like it
# starts any Ubuntu stick, with nothing to enroll. They're downloaded from
# Ubuntu's archive and checked against the SHA-256 below.
#
# GRUB comes from Ubuntu 24.04 on purpose. From 26.04 on, Ubuntu's signed GRUB
# can't read NTFS any more, not even with Secure Boot off.
# When Ubuntu releases a security update of either, put it here.
#
# Needs: curl cpio dpkg mtools dosfstools

set -euo pipefail

SNAPSHOT="https://snapshot.ubuntu.com/ubuntu/20261220T000000Z/pool/main"
SHIM_DEB="s/shim-signed/shim-signed_1.59+15.8-0ubuntu2_amd64.deb"
SHIM_SHA="f8ed71ce2d91a304b6d5eb84997f846f331b554578bc02dbfe78e13ad8ac81a9"
GRUB_DEB="g/grub2-signed/grub-efi-amd64-signed_1.202.5+2.12-1ubuntu7.3_amd64.deb"
GRUB_SHA="8bd5cd99c3af82aab23af0f15f54c91799f343416412e122df661ef36a44a511"
FONT_DEB="g/grub2/grub-common_2.12-1ubuntu7.3_amd64.deb"
FONT_SHA="464e7c3a9f261b2120a6755fbf753384669c666a5cc7cd571cf836d6da88373f"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ $# = 1 ] || { echo "usage: $0 OUTPUT_FOLDER" >&2; exit 2; }
mkdir -p "$1"
OUT="$(cd "$1" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
die() { echo "boot-files: $*" >&2; exit 1; }
for tool in curl cpio dpkg-deb mcopy mkfs.fat; do command -v "$tool" >/dev/null || die "missing $tool (sudo apt install curl cpio dpkg mtools dosfstools)"; done

get() {  # path in the archive, its SHA-256
    curl -fsSL --retry 5 --retry-all-errors -o "$WORK/p.deb" "$SNAPSHOT/$1" || die "couldn't download $1"
    echo "$2  $WORK/p.deb" | sha256sum -c --quiet || die "$1 isn't what it should be"
    dpkg-deb -x "$WORK/p.deb" "$WORK/root"
}
get "$SHIM_DEB" "$SHIM_SHA"
get "$GRUB_DEB" "$GRUB_SHA"
get "$FONT_DEB" "$FONT_SHA"

# The add-on for the initrd of Ubuntu-family ISOs: see live-addon/mount.ntfs
mkdir -p "$WORK/addon/usr/sbin"
cp "$REPO/live-addon/mount.ntfs" "$WORK/addon/usr/sbin/"
chmod 755 "$WORK/addon/usr/sbin/mount.ntfs"
touch -d @0 "$WORK/addon/usr/sbin/mount.ntfs"
(cd "$WORK/addon" && echo usr/sbin/mount.ntfs | cpio -o --quiet -H newc -R 0:0 --reproducible) > "$WORK/keep-stick.img"

efi="$WORK/efi/EFI"
mkdir -p "$efi/BOOT" "$efi/ubuntu"
cp "$WORK/root/usr/lib/shim/shimx64.efi.signed.latest" "$efi/BOOT/BOOTX64.EFI"
cp "$WORK/root/usr/lib/shim/mmx64.efi" "$efi/BOOT/mmx64.efi"
cp "$WORK/root/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed" "$efi/BOOT/grubx64.efi"
cp "$REPO/esp/EFI/ubuntu/grub.cfg" "$efi/ubuntu/grub.cfg"

mkdir -p "$WORK/efi/switchover/isos"
cp "$REPO/esp/switchover/menu.cfg" "$WORK/root/usr/share/grub/unicode.pf2" "$WORK/keep-stick.img" "$WORK/efi/switchover/"

truncate -s 1G "$WORK/efi.img"
mkfs.fat -F 32 -n SW-EFI "$WORK/efi.img" > /dev/null
mcopy -s -i "$WORK/efi.img" "$efi" "$WORK/efi/switchover" ::/
# Files are put one after the other, so everything used is at the start
if [ -n "$(tail -c +$((16 * 1024 * 1024 + 1)) "$WORK/efi.img" | tr -d '\0' | head -c 1)" ]; then die "efi.img is bigger than expected"; fi
truncate -s 16M "$WORK/efi.img"
mv "$WORK/efi.img" "$OUT/efi.img"
cp "$WORK/root/usr/share/grub/unicode.pf2" "$WORK/keep-stick.img" "$OUT/"
echo "Made $OUT/efi.img, $OUT/unicode.pf2 and $OUT/keep-stick.img"
