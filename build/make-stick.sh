#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# make-stick.sh: turn a USB stick into a Switchover stick, on Linux.
# (On Windows, Switchover-Setup.exe does the same.)
#
#   THIS ERASES THE WHOLE STICK.
#
#   sudo apt install gdisk ntfs-3g mtools dosfstools curl cpio xorriso
#   sudo ./build/make-stick.sh /dev/sdX kubuntu.iso   # the stick, NOT a partition
#   sudo ./build/make-stick.sh /dev/sdX --dry-run     # show what it would do
#
# Give it the ISOs you want to start with Secure Boot on (Ubuntu, Kubuntu and
# similar). GRUB can't open the ISO folder then, so their kernels get a copy on
# the EFI partition. With Secure Boot off, any ISO in the ISO folder shows up.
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
EFI_SIZE="1024M"    # what boot-files.sh makes the file system for

DEV=""
DRY=0
ISOS=()

die() { echo "make-stick: $*" >&2; exit 1; }
run() { echo "+ $*"; if [ "$DRY" = 0 ]; then "$@"; fi; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
        /dev/*) DEV="$1" ;;
        *.iso) [ -f "$1" ] || die "no such file: $1"; ISOS+=("$1") ;;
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
need cpio cpio
if [ ${#ISOS[@]} -gt 0 ]; then need xorriso xorriso; fi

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
run sgdisk -n "1:0:-1026M" -t 1:0700 -c "1:$DATA_LABEL" \
           -n "2:0:+$EFI_SIZE" -t 2:EF00 -c "2:$EFI_LABEL" "$DEV"
run partx -u "$DEV" || true
run udevadm settle || true
run mkntfs --quick --label "$DATA_LABEL" "$(part 1)"
run dd "if=$WORK/boot/efi.img" "of=$(part 2)" bs=1M conv=fsync status=none

# --- ISOs ------------------------------------------------------------------------------------
# One ISO's kernel and menu entries, for the menu in esp/switchover/menu.cfg.
# setup/BootMenu.cs does the same.
prepare_iso() {  # path, name on the stick
    local name="${2%.iso}" d="$WORK/iso/${2%.iso}" kernel initrd options title
    kernel="$(xorriso -indev "$1" -find /casper -maxdepth 1 -type f -name 'vmlinuz*' 2>/dev/null | tr -d "'" | head -n1 || true)"
    initrd="$(xorriso -indev "$1" -find /casper -maxdepth 1 -type f -name 'initrd*' 2>/dev/null | tr -d "'" | head -n1 || true)"
    if [ -z "$kernel" ] || [ -z "$initrd" ]; then
        echo "Note: $2 only starts with Secure Boot turned off."
        return
    fi
    mkdir -p "$d"
    xorriso -osirrox on -indev "$1" -extract "$kernel" "$d/vmlinuz" -extract "$initrd" "$d/initrd" 2>/dev/null
    xorriso -osirrox on -indev "$1" -extract /boot/grub/loopback.cfg "$WORK/loopback.cfg" 2>/dev/null || : > "$WORK/loopback.cfg"
    options="$(sed -nE 's/^[[:space:]]*linux(efi)?[[:space:]]+[^[:space:]]*vmlinuz[^[:space:]]*[[:space:]]+(.*\$\{?iso_path\}?.*)$/\2/p' "$WORK/loopback.cfg" \
        | head -n1 | sed -E "s|\"||g; s|\\$\{iso_path\}|/ISO/$2|g; s|\\\$iso_path|/ISO/$2|g")"
    if [ -z "$options" ]; then options="boot=casper iso-scan/filename=/ISO/$2 --- quiet splash"; fi
    title="$(echo "$name" | sed -E 's/^([a-z]*ubuntu)-([0-9.]+[0-9]).*/\u\1 \2/')"
    for safe in "" "nomodeset "; do
        printf 'menuentry "%s%s" --class iso {\n  set gfxpayload=keep\n  linux ($sw_boot)/switchover/isos/%s/vmlinuz %s%s\n  initrd ($sw_boot)/switchover/isos/%s/initrd ($sw_boot)/switchover/keep-stick.img\n}\n' \
            "$title" "${safe:+ (safe graphics)}" "$name" "$safe" "$options" "$name"
    done > "$d/entry.cfg"
    chmod -R u+w "$d"
    run mcopy -s -i "$(part 2)" "$d" ::/switchover/isos/
}

# --- copy files ----------------------------------------------------------------------------
run mkdir -p "$WORK/data"
run mount -t ntfs-3g "$(part 1)" "$WORK/data"
run cp -r --no-preserve=mode,ownership "$USB_SRC/." "$WORK/data/"
run find "$WORK/data" -name __pycache__ -type d -prune -exec rm -rf {} +
run mkdir -p "$WORK/data/switchover/grub/fonts"
run cp "$WORK/boot/unicode.pf2" "$WORK/data/switchover/grub/fonts/unicode.pf2"
for iso in ${ISOS[@]+"${ISOS[@]}"}; do
    name="$(basename "$iso" | tr ' ' '-' | sed 's/^-*//')"
    run cp --no-preserve=mode,ownership "$iso" "$WORK/data/ISO/$name"
    if [ "$DRY" = 0 ]; then prepare_iso "$iso" "$name"; fi
done
run umount "$WORK/data"
run sync

echo
echo "Done. The stick is ready."
if [ ${#ISOS[@]} -eq 0 ]; then echo "Put a Kubuntu ISO in its ISO folder, and start a PC with Secure Boot off from it."; fi
