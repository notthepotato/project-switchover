#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# make-stick.sh: turn a USB stick into a Switchover stick.
#
#   THIS ERASES THE WHOLE STICK.
#
# Run it on Linux (an installed system or a Kubuntu/Ubuntu live session):
#
#   sudo apt install gdisk exfatprogs dosfstools grub-efi-amd64-bin \
#                    grub-efi-amd64-signed shim-signed sbsigntool openssl binutils
#   sudo ./build/make-stick.sh /dev/sdX            # the stick, NOT a partition
#   sudo ./build/make-stick.sh /dev/sdX --dry-run  # show what it would do
#
# Layout it makes (GPT):
#   1  exFAT "SWITCHOVER"   everything else; Windows sees it as a normal drive
#   2  FAT32 EFI partition  shim + our signed GRUB + MokManager + the public key
#
# Secure Boot: our GRUB is signed with a key that's made the first time this
# runs (kept in --key-dir, default ~/.switchover-keys). On each PC's first boot
# from the stick, MokManager asks to enroll ENROLL_THIS_KEY.cer once.
# The private key never goes on the stick or into git.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USB_SRC="$REPO/usb"
STUB="$REPO/esp/EFI/BOOT/stub-grub.cfg"
DATA_LABEL="SWITCHOVER"
EFI_LABEL="SW-EFI"
EFI_SIZE="64M"

# Every module grub.cfg loads must be built in: under Secure Boot GRUB refuses
# to load modules from files. Keep in sync with usb/switchover/grub/grub.cfg.
MODULES="memdisk tar normal configfile search search_fs_file search_fs_uuid search_label
part_gpt part_msdos fat exfat ntfs iso9660 udf loopback regexp test true probe
eval echo sleep linux chain efifwsetup reboot halt font all_video gfxterm
gfxmenu png jpeg gzio minicmd ls cat help"
# Debian's and Ubuntu's GRUB needs this one to start a signed kernel under Secure
# Boot (it's no dependency of "linux", and without it the PC just freezes).
if [ -f /usr/lib/grub/x86_64-efi/peimage.mod ]; then MODULES="$MODULES peimage"; fi

SHIM_CANDIDATES="/usr/lib/shim/shimx64.efi.signed.latest /usr/lib/shim/shimx64.efi.signed"
MOKMANAGER="/usr/lib/shim/mmx64.efi"
SIGNED_GRUB="/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed"
FONT="/usr/share/grub/unicode.pf2"

DEV=""
DRY=0
REAL_HOME="$(getent passwd "${SUDO_USER:-$(id -un)}" | cut -d: -f6)"
KEYDIR="${REAL_HOME:-$HOME}/.switchover-keys"

die() { echo "make-stick: $*" >&2; exit 1; }
run() { echo "+ $*"; if [ "$DRY" = 0 ]; then "$@"; fi; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --key-dir) KEYDIR="$2"; shift ;;
        -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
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
        /cdrom|/run/live/medium|/rofs) die "$DEV is the live USB you're running from. Use a different stick." ;;
    esac
done < <(lsblk -nro MOUNTPOINTS "$DEV" 2>/dev/null || lsblk -nro MOUNTPOINT "$DEV")

# --- tools ------------------------------------------------------------------------
need() { command -v "$1" >/dev/null 2>&1 || die "missing $1 (package: $2)"; }
need sgdisk gdisk
need mkfs.exfat exfatprogs
need mkfs.fat dosfstools
need grub-mkimage grub-efi-amd64-bin
need sbsign sbsigntool
need openssl openssl
need objcopy binutils
[ -d /usr/lib/grub/x86_64-efi ] || die "missing GRUB's EFI modules (package: grub-efi-amd64-bin)"
SHIM=""
for s in $SHIM_CANDIDATES; do [ -f "$s" ] && SHIM="$s" && break; done
[ -n "$SHIM" ] || die "missing shim (package: shim-signed)"
[ -f "$MOKMANAGER" ] || die "missing MokManager $MOKMANAGER (package: shim-signed)"
[ -f "$SIGNED_GRUB" ] || die "missing $SIGNED_GRUB (package: grub-efi-amd64-signed); it's needed for the SBAT level"

echo
lsblk -o NAME,SIZE,MODEL,TRAN,FSTYPE,LABEL,MOUNTPOINTS "$DEV" 2>/dev/null || lsblk "$DEV"
echo
if [ "$DRY" = 0 ]; then
    read -r -p "Everything on $DEV will be erased. Type $DEV to continue: " answer
    [ "$answer" = "$DEV" ] || die "cancelled"
fi

WORK="$(mktemp -d)"
cleanup() {
    for m in "$WORK/data" "$WORK/efi"; do mountpoint -q "$m" 2>/dev/null && umount "$m" || true; done
    rm -rf "$WORK"
}
trap cleanup EXIT

# --- signing key ------------------------------------------------------------------
KEY="$KEYDIR/switchover-mok.key"
CRT="$KEYDIR/switchover-mok.crt"
CER="$KEYDIR/switchover-mok.cer"
if [ ! -f "$KEY" ]; then
    echo "Making a new Secure Boot signing key in $KEYDIR (keep it private, back it up)."
    run mkdir -p "$KEYDIR"
    run chmod 700 "$KEYDIR"
    run openssl req -new -x509 -newkey rsa:2048 -nodes -days 3650 -sha256 \
        -subj "/CN=Switchover stick key ($(hostname))/" -keyout "$KEY" -out "$CRT"
    run openssl x509 -in "$CRT" -outform DER -out "$CER"
    run chmod 600 "$KEY"
    [ -n "${SUDO_USER:-}" ] && run chown -R "$SUDO_USER": "$KEYDIR"
fi

# --- build and sign GRUB --------------------------------------------------------------
# Claim the same SBAT generation as the distro's own signed GRUB, which is built
# from the same source package as the modules we use.
objcopy -O binary --only-section=.sbat "$SIGNED_GRUB" "$WORK/distro.sbat" 2>/dev/null || true
GRUB_SBAT_LINE="$(tr -d '\0' < "$WORK/distro.sbat" 2>/dev/null | grep -m1 '^grub,' || true)"
[ -n "$GRUB_SBAT_LINE" ] || die "couldn't read the SBAT level from $SIGNED_GRUB"
GRUB_VERSION="$(echo "$GRUB_SBAT_LINE" | cut -d, -f5)"
cat > "$WORK/sbat.csv" <<EOF
sbat,1,SBAT Version,sbat,1,https://github.com/rhboot/shim/blob/main/SBAT.md
$GRUB_SBAT_LINE
grub.switchover,1,Switchover,grub,$GRUB_VERSION,https://github.com/notthepotato
EOF
echo "SBAT: $GRUB_SBAT_LINE"

# The stub config goes on GRUB's built-in memory disk. (Not in with -c: that's run
# by GRUB's early parser, which knows no comments and no "if".)
run mkdir -p "$WORK/memdisk/boot/grub"
run cp "$STUB" "$WORK/memdisk/boot/grub/grub.cfg"
run tar -C "$WORK/memdisk" -cf "$WORK/memdisk.tar" boot
# shellcheck disable=SC2086
run grub-mkimage -O x86_64-efi -p "(memdisk)/boot/grub" -m "$WORK/memdisk.tar" --sbat "$WORK/sbat.csv" \
    -o "$WORK/grubx64.unsigned.efi" $MODULES
run sbsign --key "$KEY" --cert "$CRT" --output "$WORK/grubx64.efi" "$WORK/grubx64.unsigned.efi"

# --- partition and format -------------------------------------------------------------
part() { case "$DEV" in *[0-9]) echo "${DEV}p$1" ;; *) echo "${DEV}$1" ;; esac; }
for p in $(lsblk -nro PATH "$DEV" | tail -n +2); do umount "$p" 2>/dev/null || true; done
run wipefs -a "$DEV"
run sgdisk --zap-all "$DEV"
run sgdisk -n "1:0:-$EFI_SIZE" -t 1:0700 -c "1:$DATA_LABEL" \
           -n 2:0:0 -t 2:EF00 -c "2:$EFI_LABEL" "$DEV"
run partprobe "$DEV" || true
run udevadm settle
run mkfs.exfat -L "$DATA_LABEL" "$(part 1)"
run mkfs.fat -F 32 -n "$EFI_LABEL" "$(part 2)"

# --- copy files ----------------------------------------------------------------------------
run mkdir -p "$WORK/data" "$WORK/efi"
run mount "$(part 1)" "$WORK/data"
run mount "$(part 2)" "$WORK/efi"

run mkdir -p "$WORK/efi/EFI/BOOT"
run cp "$SHIM" "$WORK/efi/EFI/BOOT/BOOTX64.EFI"
run cp "$WORK/grubx64.efi" "$WORK/efi/EFI/BOOT/grubx64.efi"
run cp "$MOKMANAGER" "$WORK/efi/EFI/BOOT/mmx64.efi"
run cp "$CER" "$WORK/efi/ENROLL_THIS_KEY.cer"

# exFAT has no owners or permissions, so don't try to keep them
run cp -r --no-preserve=mode,ownership "$USB_SRC/." "$WORK/data/"
run find "$WORK/data" -name __pycache__ -type d -prune -exec rm -rf {} +
if [ -f "$FONT" ]; then
    run mkdir -p "$WORK/data/switchover/grub/fonts"
    run cp "$FONT" "$WORK/data/switchover/grub/fonts/unicode.pf2"
fi
run cp "$CER" "$WORK/data/switchover/ENROLL_THIS_KEY.cer"
run sync

echo
echo "Done. The stick is ready."
echo
echo "First boot on each PC with Secure Boot on:"
echo "  1. 'Security Violation' appears: press Enter for OK. Then a blue 'Shim UEFI"
echo "     key management' screen: press any key within 10 seconds."
echo "  2. Enroll key from disk > SW-EFI > ENROLL_THIS_KEY.cer > Continue > Yes."
echo "  3. Reboot. From then on that PC boots the stick normally."
echo
echo "Then put a Kubuntu ISO in the ISO folder, and you're set."
