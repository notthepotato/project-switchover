#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# make-stick.sh: turn a USB stick into a Switchover stick, on Linux.
# (On Windows, Switchover-Setup.exe does the same.)
#
#   THIS ERASES THE WHOLE STICK.
#
#   sudo apt install gdisk ntfs-3g mtools dosfstools curl
#   sudo ./build/make-stick.sh /dev/sdX            # the stick, NOT a partition
#   sudo ./build/make-stick.sh /dev/sdX --dry-run  # show what it would do
#
# Layout it makes (GPT):
#   1  NTFS "SWITCHOVER"    everything else; Windows sees it as a normal drive
#   2  FAT32 EFI partition  Ubuntu's signed shim and GRUB (see boot-files.sh)
#
# Why NTFS: ISOs can be over 4 GB, so FAT32 is out, and Ubuntu's startup code
# only looks for ISOs on file systems it knows. exFAT isn't one of them.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USB_SRC="$REPO/usb"
DATA_LABEL="SWITCHOVER"
EFI_LABEL="SW-EFI"
EFI_SIZE="64M"    # the size of efi.img

DEV=""
DRY=0

die() { echo "make-stick: $*" >&2; exit 1; }
run() { echo "+ $*"; if [ "$DRY" = 0 ]; then "$@"; fi; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        /dev/*) DEV="$1" ;;
        *) die "unknown argument: $1" ;;
    esac
    shift
done

[ -n "$DEV" ] || die "say which stick, e.g. sudo $0 /dev/sdb"
[ "$(id -u)" = 0 ] || [ "$DRY" = 1 ] || die "run it with sudo"
[ -b "$DEV" ] || die "$DEV isn't a block device"
[ "$(lsblk -dno TYPE "$DEV")" = "disk" ] || die "$DEV is a partition; give the whole stick, e.g. /dev/sdb"

# --- safety: only removable USB disks, never the running system -----------------
TRAN="$(lsblk -dno TRAN "$DEV" | tr -d ' ')"
RM="$(lsblk -dno RM "$DEV" | tr -d ' ')"
if [ "$TRAN" != "usb" ] && [ "$RM" != "1" ]; then
    die "$DEV isn't a removable USB drive (transport: ${TRAN:-unknown}). Refusing to erase it."
fi
while read -r mp; do
    case "$mp" in
        /|/boot|/boot/efi|/home|/usr|/var) die "$DEV holds $mp of the running system. Refusing." ;;
        /cdrom|/run/live/medium|/rofs|/isodevice) die "$DEV is the live USB you're running from. Use a different stick." ;;
    esac
done < <(lsblk -nro MOUNTPOINTS "$DEV" 2>/dev/null || lsblk -nro MOUNTPOINT "$DEV")

# --- tools ------------------------------------------------------------------------
need() { command -v "$1" >/dev/null 2>&1 || die "missing $1 (package: $2)"; }
need sgdisk gdisk
need mkntfs ntfs-3g
need mkfs.fat dosfstools
need mcopy mtools
need curl curl

echo
lsblk -o NAME,SIZE,MODEL,TRAN,FSTYPE,LABEL,MOUNTPOINTS "$DEV" 2>/dev/null || lsblk "$DEV"
echo
if [ "$DRY" = 0 ]; then
    read -r -p "Everything on $DEV will be erased. Type $DEV to continue: " answer
    [ "$answer" = "$DEV" ] || die "cancelled"
fi

WORK="$(mktemp -d)"
cleanup() {
    if mountpoint -q "$WORK/data" 2>/dev/null; then umount "$WORK/data" || return; fi
    rm -rf "$WORK"
}
trap cleanup EXIT

# Before touching the stick, so that a failed download leaves it alone
run "$REPO/build/boot-files.sh" "$WORK/boot"

# --- partition and format -------------------------------------------------------------
part() { case "$DEV" in *[0-9]) echo "${DEV}p$1" ;; *) echo "${DEV}$1" ;; esac; }
for p in $(lsblk -nro PATH "$DEV" | tail -n +2); do umount "$p" 2>/dev/null || true; done
run wipefs -a "$DEV"
run sgdisk --zap-all "$DEV"
run sgdisk -n "1:0:-65M" -t 1:0700 -c "1:$DATA_LABEL" \
           -n "2:0:+$EFI_SIZE" -t 2:EF00 -c "2:$EFI_LABEL" "$DEV"
run partx -u "$DEV" || true
run udevadm settle || true
run mkntfs --quick --label "$DATA_LABEL" "$(part 1)"
run dd "if=$WORK/boot/efi.img" "of=$(part 2)" bs=1M conv=fsync status=none

# --- copy files ----------------------------------------------------------------------------
run mkdir -p "$WORK/data"
run mount -t ntfs-3g "$(part 1)" "$WORK/data"
run cp -r --no-preserve=mode,ownership "$USB_SRC/." "$WORK/data/"
run find "$WORK/data" -name __pycache__ -type d -prune -exec rm -rf {} +
run mkdir -p "$WORK/data/switchover/grub/fonts"
run cp "$WORK/boot/unicode.pf2" "$WORK/data/switchover/grub/fonts/unicode.pf2"
run umount "$WORK/data"
run sync

echo
echo "Done. The stick is ready."
echo "Put a Kubuntu ISO in its ISO folder, and start a PC from it."
