# Switchover design

This is the plan for the whole project. The **Status** table below says what's
built. Everything not marked as built is the target, not current behavior.

## Status

| Part | State |
|---|---|
| GRUB menu + ISO library + `aliases.txt` + preview tool | Built; boot-tested in QEMU with stand-in ISOs, and once with the real Kubuntu 26.04.1. **Real PCs: not yet** |
| Migration tool (`swmigrate`): scanner, copier, bundles, browsers, settings, Wi-Fi, fonts, apps, Steam | Built and tested against simulated Windows drives and real NTFS images |
| Picker UI (local web page) | Built; browser-tested headless |
| Dual-boot check (boot menu + clock) | Built and tested; the fix runs `pkexec` + `update-grub`, **needs testing on hardware** |
| Windows "Get ready" helper | Built; run on Windows in CI (no BitLocker or Wi-Fi there) |
| `Switchover-Setup.exe` (`setup/`) | Built; in CI it makes a stick on a virtual disk on Windows, which is then booted. **BitLocker, Wi-Fi export and real USB sticks: not yet** |
| Stick builder `build/make-stick.sh` | Built; run in CI, and the stick it makes is booted with Secure Boot on and off |
| Switchover's own live system | Not built. For now, put a stock Kubuntu ISO in the ISO folder and run `Run-Switchover.sh` from it |
| Calamares installer with our look and migration step | Not built. For now, Kubuntu's own installer does the installing |

## Goal

A USB stick that gets someone from Windows to Linux without losing their stuff:

1. Boot it on a PC that has Windows.
2. Pick what to bring: files, browser data, Wi-Fi and settings, and a list of
   their programs matched to Linux versions or alternatives.
3. Install Linux next to Windows, in place of Windows, or onto another drive,
   with the boot menu set up automatically.

The same stick is also a multi-ISO boot stick. Drop Linux ISOs into a folder
and name them with a plain text file.

## Decisions so far

| Topic | Decision |
|---|---|
| Boot menu | Our own menu for Ubuntu's signed GRUB (not Ventoy) |
| ISOs on the stick | Linux ISOs and single-file EFI tools. **No Windows ISOs.** |
| ISO names | `aliases.txt` rules, evaluated by GRUB at boot (no regeneration step) |
| Secure Boot | Ubuntu's own shim and GRUB, unchanged. No key of ours, nothing to enroll. |
| Making the stick | `Switchover-Setup.exe` on Windows (C#, .NET Framework: one file, nothing to install), `make-stick.sh` on Linux |
| Linux that gets installed | KDE Plasma on a Kubuntu LTS base, rebranded (for now: stock Kubuntu) |
| Installer | Calamares with our own branding and custom modules (for now: Kubuntu's installer) |
| Migration tool | Python 3 standard library only, so it runs on any stock live or installed system |
| Picker UI | A local web page served on 127.0.0.1, so it needs no GUI toolkit |
| Install modes | Dual boot, Replace Windows, Old drive → new disk/PC |
| Second internal drive | Ask the user every time |
| What migrates | Personal files, browser data, Wi-Fi + settings, app list → Linux apps. The user picks in a UI. |
| Look | Our own style. Familiar step-by-step flow, no Windows visuals. |
| License | GPL-3.0-or-later |

## The stick

```
USB stick (GPT)
├── Partition 1: NTFS, label SWITCHOVER (most of the stick)
│   ├── ISO/                      drop Linux ISOs here; subfolders = submenus
│   ├── aliases.txt               friendly names for ISOs
│   ├── Preview menu.bat          check aliases.txt from Windows
│   └── switchover/
│       ├── grub/                 grub.cfg, iso-library.cfg, boot-recipes.cfg
│       ├── live/                 Switchover's live system (vmlinuz, initrd, filesystem.squashfs)
│       ├── tools/                preview_aliases.py, Windows helper
│       └── handoff/              data exported by the Windows helper (created at runtime)
└── Partition 2: FAT32 EFI system partition (1 GB)
    EFI/BOOT/
        ├── BOOTX64.EFI           shim (Microsoft-signed, from Ubuntu)
        ├── grubx64.efi           GRUB (Canonical-signed, from Ubuntu 24.04)
        └── mmx64.efi             MokManager
    EFI/ubuntu/grub.cfg           decides which menu to open
    switchover/menu.cfg           the menu with Secure Boot on
    switchover/isos/<name>/       kernel, initrd and menu entries of each prepared ISO
```

The data partition comes first and is NTFS. Windows shows it as a normal drive, so
ISOs can be dragged in. It allows files over 4 GB, which many desktop ISOs are. And
Ubuntu's startup scripts (casper) look for ISOs on it. They don't on exFAT, which
the stick used to be: `is_supported_fs` in casper doesn't list it, and there's no
exFAT driver in Kubuntu's initrd.

Boot flow: firmware → shim → GRUB → `EFI/ubuntu/grub.cfg`, and then:

- **Secure Boot off:** GRUB finds the data partition and opens
  `switchover/grub/grub.cfg`, which lists the ISO folder.
- **Secure Boot on:** GRUB doesn't read NTFS (it turns off most file systems then),
  so it opens `switchover/menu.cfg` on the EFI partition. The kernels it starts were
  copied there from the ISOs by Setup or `make-stick.sh`. Once the kernel runs, it
  opens the ISO on the NTFS partition itself.

## ISO library

- `iso-library.cfg` lists `*.iso`/`*.ISO` in `/ISO`. Folders become submenus,
  filled in when they're opened.
- For each item it resets some variables and `source`s `aliases.txt`, which is
  plain GRUB script calling `alias`, `label`, `folder` and `hide`. These use
  GRUB's `regexp`, so `( )` captures land in `${m1}` to `${m3}`.
- `label` rules open the ISO only when a label rule is actually reached.
- Ubuntu-family ISOs (casper) get our own small menu, `casper.cfg`, because
  they need an add-on to their initrd: `live-addon/mount.ntfs` keeps the
  stick's NTFS driver alive until the PC restarts, and makes the stick show
  up in the live session (at `/run/switchover`).
- Other ISOs start through their own `/boot/grub/loopback.cfg`, or else
  built-in recipes (Debian live, archiso, Fedora live, single-file EFI tools).
  If nothing fits, there's a readable error message.
- `preview_aliases.py` reimplements the same logic in Python, so rules can be
  checked on Windows without rebooting. **Any change to one must be made to
  the other.** Tests cover the Python side.

## Switchover live system

- Rebranded Kubuntu LTS live system (casper) in `/switchover/live`.
- The boot menu passes `switchover.mode=migrate|fresh|try`. `migrate` and
  `fresh` start the installer automatically; `try` goes to the desktop.

## Migration

### How it's built

```
swmigrate/
  regf.py        read-only parser for registry hive files (SOFTWARE, SYSTEM, NTUSER.DAT)
  windows.py     scan a mounted Windows drive -> Inventory (model.py)
  browsers.py    find profiles on Windows; install them on Linux; bookmarks -> HTML
  steam.py       Steam libraries and games (VDF parser)
  apps.py        installed programs -> data/app-map.json -> report + install-apps.sh
  wifi.py        netsh XML exports -> nmcli
  linuxenv.py    XDG folders, KDE/GNOME settings
  migrate.py     the copier, home/bundle targets, bundles as a source
  disks.py       lsblk + udisksctl: list, unlock BitLocker, mount read-only
  bootcheck.py   dual-boot menu and clock check/fix
  webui.py + ui/ the picker (token-protected local web server)
  cli.py         the same things from a terminal
```

**Three ways to run it, one engine:**
- **migrate:** Windows drive → this Linux account (dual boot, old drive → new PC)
- **export:** Windows drive → bundle folder (before replacing Windows)
- **import:** bundle → this Linux account

A bundle is a folder with `switchover-bundle.json` (the inventory with
relative paths) plus the copied files. Importing it runs exactly the same
code as a direct migration. Paths in a bundle can't point outside it.

**The copier's rules:**
- It never writes to the source.
- It never overwrites anything: a different file with the same name gets
  `(from Windows)` added to its name.
- A file already there with the same size and timestamp is skipped, which
  makes reruns resume.
- Each file is copied to a short hidden `.switchover-….part` file and renamed
  when it's complete.
- Names longer than Linux's 255-byte limit are shortened, keeping the
  extension and adding a short hash. NTFS allows 255 *characters*, and CJK
  names can exceed 255 bytes. The same name is chosen on every run.
- If a file sits where a folder needs to go, the folder is created as
  `name (from Windows)` instead.
- A damaged registry hive skips only the settings it holds. Files are
  unaffected.
- Names from a bundle (fonts, Steam folders, browser profiles) must be plain
  names, never paths, so a bundle from someone else can't write outside its
  folders.
- Symlinks and junctions are never followed. Links people made themselves are
  listed in the log.
- Files the NTFS driver can't open are errors, never skipped silently. With
  `ntfs-3g` that's everything in OneDrive: Windows marks those files with
  reparse points the driver shows as broken links. If udisks opened the drive
  that way, it's reopened with the kernel's `ntfs3`.
- "Done" comes after `syncfs`, and only if it reports no error.
- A bundle has `switchover-checksums.sha256` with the SHA-256 of what was *read
  from Windows*. After the flush every file is read back from the drive (not
  from memory) and compared; damaged copies are removed so a rerun replaces them.
- Several accounts, or several runs with different categories, can go into one
  bundle: the manifest is merged, and names the accounts that aren't finished.
- A full, read-only or unplugged drive stops the copy with one clear message.
- Junk is skipped: `desktop.ini`, `Thumbs.db`, `.lnk` shortcuts, `~$` Office
  lock files.
- OneDrive online-only placeholders (no data on disk) are reported, not
  copied.

**The picker UI** listens on 127.0.0.1 only. API calls need a random token
(passed in the URL fragment, so it's never sent to a server) and a matching
`Host` header. "Open folder" only works inside the home folder, the source or
the destination.

### Phase 1: "Get ready" inside Windows (optional, recommended)

`Get ready (run in Windows).bat` runs `switchover/tools/Get-ReadyToSwitch.ps1`
as administrator. It explains each step and asks before doing it:

- **BitLocker:** show the recovery key (optionally save it to the stick, with
  a warning) and offer to pause protection until Windows next starts, so a
  changed boot menu doesn't trigger a recovery prompt.
- **Fast Startup:** turn it off so the Windows partition is cleanly closed.
- **Wi-Fi:** `netsh wlan export profile key=clear` into
  `switchover/handoff/wifi`. The keys are plain text on the stick until
  Switchover imports them; the UI offers to delete them afterwards.
- **Dual boot:** set `RealTimeIsUniversal` so the clock agrees with Linux, show
  free space, and offer to open Disk Management to shrink Windows. Linux
  can't resize a BitLocker volume, so that has to happen in Windows.
- **Browser passwords and OneDrive:** explain how to export Chrome/Edge/Brave
  passwords (they're locked to Windows with DPAPI) and how to make
  online-only OneDrive files local.

### Phase 2: on Linux

- **Find Windows:** `lsblk` lists NTFS and BitLocker partitions.
  `udisksctl` unlocks BitLocker with the recovery key (written to a 0600 temp
  file that's deleted right away) and mounts read-only. No root needed.
  Hibernated volumes are still readable read-only; the user is warned.
- **Scan:** read SOFTWARE, SYSTEM and each NTUSER.DAT with our own hive
  parser (`regf.py`), follow "User Shell Folders" redirection (OneDrive or
  other drives), measure each category, find browsers, fonts and Steam
  games, and classify installed programs.
- **Picker UI:** one Windows account at a time (run again for others). Tick
  categories with sizes, choose individual browser profiles, Wi-Fi networks,
  Steam games and the apps for the install script, then choose a
  destination. It checks free space before starting.

| Category | What happens |
|---|---|
| Personal files | Desktop, Documents, Downloads, Music, Pictures and Videos go to the user's XDG folders (translated names are respected). The OneDrive folder goes to `~/OneDrive`, minus any folders already copied under their own category. |
| Other folders | What's in `C:\Users\<name>`, in `C:\` and in Public outside every other category, if it has files in it. Windows' and drivers' folders are never shown; games, tools and programs' dot-folders are shown but not ticked. They go to `~/From Windows` (`Drive` for `C:\`). |
| Browser data | Firefox: the whole profile goes to the snap or native profile folder, is registered in `profiles.ini`/`installs.ini` as the default, and the original ini files are backed up once. Chromium family: Bookmarks, History, Favicons, Top Sites and Shortcuts go into that browser's Linux profile folder (only if that profile doesn't exist yet), and bookmarks are also saved as an HTML file any browser can import. |
| Settings | Wallpaper is copied to `Pictures/Wallpapers` and applied, along with dark/light mode, time zone and keyboard layouts. KDE uses `plasma-apply-*`/`kwriteconfig`; GNOME uses `gsettings`. |
| Fonts | Per-user fonts go to `~/.local/share/fonts/From Windows`, then `fc-cache`. Windows' own fonts are never copied. |
| Wi-Fi | `nmcli connection add` for each WPA/WPA2/WPA3-personal or open network. Enterprise and WEP networks are listed as manual. |
| Apps | `Your Windows apps.html` plus `install-apps.sh` (apt + Flathub), from `data/app-map.json`. |
| Steam | Games and their manifests go to `~/SteamLibrary-from-Windows/steamapps`, to add in Steam under Settings > Storage. |

## Install modes

**Today**, Kubuntu's own installer does the installing (it has "install
alongside Windows" and manual partitioning for a second drive), and
Switchover moves the data:

| Mode | Steps |
|---|---|
| Dual boot | Install alongside Windows → boot Linux → Switchover **migrate** → **boot check** (shows Windows in GRUB through a drop-in in `/etc/default/grub.d`, installs os-prober if missing, runs `update-grub`, fixes the clock) |
| Replace Windows | Live session → Switchover **export** to another USB drive → install over Windows → Switchover **import** |
| Old drive → new PC | Attach the drive → Switchover **migrate** |

**The goal** is to do this inside our own installer (Calamares):

### Dual boot

- Linux goes into space freed by shrinking Windows (only if the volume is
  clean and not hibernated) or onto another drive. If there's a second drive,
  **the user is asked every time** where Linux and the boot files go:
  - Linux + its own new EFI partition on the second drive (Windows' drive untouched)
  - Linux on the second drive, boot files in Windows' existing EFI partition
  - Linux next to Windows, boot files on the second drive
- The installed system uses Kubuntu's own signed shim + GRUB, so it needs no
  key enrollment. The UEFI boot order is set with `efibootmgr`.

### Replace Windows

- Requires confirming there's a backup.
- In place: shrink Windows → install Linux in the free space → copy chosen data
  → remove the Windows partitions and boot entry → grow the Linux partition.
- Needs free space ≥ chosen data + ~25 GB. Otherwise data is staged on
  another drive first, as the bundle does today.

## Secure Boot

- The stick uses Ubuntu's shim (Microsoft-signed), GRUB (Canonical-signed) and
  MokManager exactly as Ubuntu ships them, pinned by SHA-256 in
  `build/boot-files.sh`. That GRUB has a fixed set of modules, without `eval`,
  `exfat` and `udf`, so the menus don't use them.
- GRUB is the one from Ubuntu 24.04. From 26.04 on, Ubuntu's signed GRUB has no
  NTFS module, so it couldn't list the ISO folder even with Secure Boot off.
- Kubuntu ISOs in the library boot under Secure Boot: their kernels are
  Canonical-signed, and Ubuntu's shim trusts that key.
- The live system's kernel (when it exists) is Canonical-signed too.
- ISO library under Secure Boot: Ubuntu-family ISOs boot once they're prepared. Other
  distros and unsigned tools need Secure Boot turned off for that boot.
- shim and GRUB builds will need updating over time as SBAT revocations land.

## Branding and trademarks

- Our own name and visual style. "Windows" is a Microsoft trademark and
  appears only to describe what the tool migrates from. No Microsoft logos,
  fonts or setup screens are imitated.
- Ubuntu and Kubuntu are Canonical trademarks. Canonical's IP policy requires
  removing their branding from a modified image, so the live system ships
  rebranded and credits them in the notices.
- Distro names in `aliases.txt` are just text patterns.

## Roadmap

| # | Milestone |
|---|---|
| M0 | GRUB menu, ISO library, `aliases.txt`, preview tool, tests: **done** |
| M1 | Stick builder and a QEMU + OVMF test harness (Secure Boot on/off): **done**. Still to do: a boot test matrix with real distro ISOs |
| M2 | Rebranded live system that autostarts Switchover: **next** |
| M3 | Migration engine with CLI: **done** |
| M4 | Picker UI: **done**. Calamares branding and a migration step inside the installer: to do |
| M5 | Install modes via Kubuntu's installer + Switchover's migrate/export/import + boot check: **done**. Our own partitioning and bootloader placement: to do |
| M6 | Phase 1 Windows helper: **written** and run on Windows in CI; BitLocker and Wi-Fi need a real PC |
| M7 | App map: **first version**. Translations, more app entries, polish: to do |
| M8 | Real-hardware testing: BitLocker unlock via udisks, Fast Startup volumes, snap Firefox, KDE settings |

## Known risks / open questions

- **Nothing has run on real hardware yet.** Likely rough spots:
  - udisks' BitLocker support (needs udisks 2.10+)
  - mounting hibernated NTFS volumes
  - Firefox as a snap claiming the copied profile
  - KDE applying keyboard settings without a re-login
- Firefox refuses a profile from a newer version. The live session's Firefox
  is usually current, but an old Kubuntu ISO might not be.
- Chromium-family passwords and cookies can't be decrypted outside Windows.
  Users must export passwords to CSV in Windows.
- Registry transaction logs aren't replayed, so a hive from an unclean
  shutdown may miss the newest changes. The Fast Startup warning covers the
  common case.

- Other distros' initramfs may lack NTFS support and fail to find their ISO.
  This needs a test matrix.
- GRUB wildcard expansion and kernel command lines struggle with spaces in
  paths (the preview tool warns).
- GRUB's regex is POSIX leftmost-longest while the preview uses Python, so
  captures can differ for patterns containing `|`.
- Menu order follows the folder's on-disk order (usually copy order), not
  alphabetical.
- Many Windows 11 PCs have device encryption (BitLocker) on by default.
- Some PCs, mostly "Secured-core" ones, don't trust Microsoft's third-party key by
  default and refuse every Linux stick until that's changed in their settings.
