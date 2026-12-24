# Switchover *(working name)*

A USB stick that moves you from Windows to Linux without losing your stuff.

Switchover brings over:
- your **files**: Desktop, Documents, Downloads, Music, Pictures, Videos and OneDrive, following folders you moved
- **everything else that looks like yours**: folders such as `C:\Projects` or *Saved Games* that are easy to forget
- **browsers**: the whole Firefox profile; bookmarks and history from Chrome, Edge, Brave, Vivaldi and Opera (Opera GX as a bookmarks file)
- **Wi-Fi networks** with their passwords
- **settings**: wallpaper, dark mode, time zone and keyboard layouts
- **fonts** you installed yourself
- **Steam games**, so they don't have to be downloaded again
- **a list of your Windows apps**, with their Linux versions or alternatives and a script that installs them

It works whether you're keeping Windows (dual boot), replacing it, or moving
to a different PC. It never changes anything on the Windows drive.

The same stick is also a multi-ISO boot stick: drop Linux ISOs into a folder
and give them friendly menu names with a plain text file.

**New here? Follow the [setup guide](docs/SETUP.md)**: what you need, making
the USB stick, and step-by-step instructions for each way of switching.

> **Status: early, and not yet tested on real hardware.** Every change is
> tested automatically: the migration tool against simulated Windows drives and
> real NTFS file systems, the picker in a browser, the Windows helper on
> Windows, and a real stick that's built and booted in an emulated PC, with
> Secure Boot too. See [What's tested](#whats-tested). Keep a backup of
> anything important.

## How it works

1. **In Windows:** run `Get ready (run in Windows).bat` from the stick. It shows
   your BitLocker recovery key, turns off Fast Startup, exports Wi-Fi passwords
   and fixes the dual-boot clock, asking before each step.
2. **Boot the stick** and pick a Kubuntu ISO from its menu.
3. **Run `Run-Switchover.sh`** from the stick. A page opens in your browser:
   pick the Windows drive, tick what to bring, choose where it goes.

| You want to... | Choose | |
|---|---|---|
| Keep Windows (dual boot) | **Into this Linux account** | Install Linux next to Windows first, then run Switchover from your new Linux. It also checks the boot menu and the clock. |
| Replace Windows | **Save a bundle** | From the live session, save everything to a second USB drive, install Linux over Windows, then open the bundle. |
| Move to a new PC | **Into this Linux account** | Connect the old Windows drive to the Linux PC. |

The full walkthrough is the [setup guide](docs/SETUP.md). A shorter version
also travels on the stick as [`usb/START HERE.txt`](usb/START%20HERE.txt).

Safety rules the copier never breaks:
- **Windows drives are only ever mounted read-only.**
- **Nothing on the Linux side is overwritten.** If a different file with the
  same name exists, Windows' copy is saved as `name (from Windows).ext`.
- **Running it again resumes.** Files already copied are skipped.
- **Nothing is left out silently.** Files that can't be copied (only in the
  cloud, damaged, or in a OneDrive folder Linux can't open) are counted, listed
  and shown before you start and when it's done. So are folders you didn't pick.
- **"Done" means it's on the drive**, not still in memory. A bundle is then
  read back and compared with what was read from Windows, which catches failing
  and fake USB drives before you erase anything.
- **It refuses to copy into a live session's home folder**, because that only
  lives in RAM and is wiped on restart. It offers a bundle instead.

The command line does the same things without the UI:

```sh
bash Run-Switchover.sh disks                                   # find Windows, open read-only
bash Run-Switchover.sh scan /media/me/Windows                  # what's there
bash Run-Switchover.sh migrate /media/me/Windows --user Alex   # into this account
bash Run-Switchover.sh export /media/me/Windows /media/me/USB/bundle --user Alex
bash Run-Switchover.sh check /media/me/USB/bundle              # read it back: is every file intact?
bash Run-Switchover.sh import /media/me/USB/bundle
bash Run-Switchover.sh bootcheck --fix                         # dual-boot menu + clock
```

## The ISO library

Put ISOs in the stick's `ISO` folder. Folders inside it become submenus.
Name them in `aliases.txt`:

```sh
folder '^tools$'                     'Rescue and tools'
alias  '^kubuntu-([0-9.]+)-desktop'  'Kubuntu ${m1}'
label  '^Pop_OS ([0-9.]+)'           'Pop!_OS ${m1}'
hide   '^test-'
```

| Rule | Matches |
|---|---|
| `alias 'pattern' 'Name'` | the ISO's file name |
| `label 'pattern' 'Name'` | the ISO's own volume label (still works if you rename the file) |
| `folder 'pattern' 'Name'` | a subfolder of `ISO` |
| `hide 'pattern'` | files and folders to leave out |

GRUB applies the rules every time the stick boots, so new ISOs that match an
existing rule are named automatically. To check your rules without
rebooting, double-click `Preview menu.bat` on Windows or run
`python usb/switchover/tools/preview_aliases.py /path/to/stick`.

## Making a stick

```sh
sudo apt install gdisk exfatprogs dosfstools grub-efi-amd64-bin \
                 grub-efi-amd64-signed shim-signed sbsigntool openssl binutils
sudo ./build/make-stick.sh /dev/sdX      # erases the stick; asks you to type its name
```

See [the setup guide](docs/SETUP.md#option-b-build-a-switchover-stick) for
finding the stick's name and the first boot with Secure Boot on.

This makes an exFAT partition (Windows can read and write it) and a small EFI
partition. The EFI partition holds Ubuntu's Microsoft-signed shim and a GRUB
signed with your own key. On each PC's first boot with Secure Boot on, enroll
`ENROLL_THIS_KEY.cer` once in the blue MokManager screen. The private key
stays in `~/.switchover-keys` and must never be committed.

## Repository layout

```
usb/                         what goes on the stick's exFAT partition
  START HERE.txt             user guide
  Run-Switchover.sh          starts the migration tool on Linux
  Get ready (run in Windows).bat
  Preview menu.bat           checks aliases.txt on Windows
  aliases.txt                ISO names
  ISO/                       drop ISOs here
  switchover/grub/           the boot menu (grub.cfg, iso-library.cfg, boot-recipes.cfg)
  switchover/swmigrate/      the migration tool (Python, standard library only)
  switchover/tools/          preview_aliases.py, Get-ReadyToSwitch.ps1
esp/EFI/BOOT/stub-grub.cfg   config built into our grubx64.efi
build/make-stick.sh          stick builder
docs/DESIGN.md               decisions, architecture, roadmap
tests/                       python -m unittest discover -s tests
```

## What's tested

```sh
python3 -m unittest discover -s tests -v   # the test suite
python3 tests/isolation_check.py           # every piece on its own, each in a fresh process
sudo python3 -m unittest tests/test_real_ntfs.py   # with Linux's real NTFS drivers (needs ntfs-3g)
sudo python3 tests/boot_test.py            # builds a stick and boots it in QEMU (see the file for what it needs)
```

GitHub Actions runs all of it on every push.

`isolation_check.py` runs each test alone, each test file alone, the suite in
shuffled orders, every module imported by itself, and each category migrated
(and exported, then imported) alone, checking it touches nothing outside its
own folders. It also runs every command and script in a bare environment.
Run it as a normal user too: root ignores file permissions.

| Part | How it's checked |
|---|---|
| Registry reader, Windows scanner, copier, bundles, Wi-Fi, apps, browsers, boot check, CLI | Unit and end-to-end tests against a generated Windows drive with real registry hive files |
| Picker UI | Clicked through in headless Chrome (skipped if Playwright isn't installed) |
| OneDrive files, junctions | Real NTFS images with the same reparse points Windows makes, opened with `ntfs-3g` and the kernel's `ntfs3` |
| `make-stick.sh`, the boot menu, `aliases.txt`, every boot recipe | A stick is built and booted in an emulated UEFI PC, and its menu is used to start ISOs laid out like Kubuntu's, Mint's, Debian's, Arch's and Fedora's, with Ubuntu's real signed kernel |
| Secure Boot | The same with Secure Boot on: enrolling the key in MokManager, booting, and refusing an unsigned kernel |
| `Get-ReadyToSwitch.ps1`, `Preview menu.bat` | Run on Windows. (A test PC has no BitLocker and no Wi-Fi, so those two steps only show they're skipped properly.) |
| **Real PCs, real distro ISOs, BitLocker** | **Not yet** |

Running the migration tool needs Python 3.8+ and nothing else. Optional system
tools it uses when present: `udisksctl`, `lsblk`, `nmcli`, `timedatectl`,
`plasma-apply-*` / `kwriteconfig6` (KDE), `gsettings` (GNOME), `fc-cache`,
`pkexec`.

## Contributing

Issues and pull requests are welcome, especially:
- test reports from real PCs
- entries for `usb/switchover/swmigrate/data/app-map.json` (Windows app → Linux app)
- boot recipes for ISOs that don't boot from the library yet

By contributing, you agree that your work is licensed under GPL-3.0-or-later.
**Never commit signing keys or anything from `usb/switchover/handoff/`**, which
can hold Wi-Fi passwords and BitLocker keys. Both are in `.gitignore`.

## License

Switchover is free software, licensed under the
[GNU General Public License v3.0 or later](LICENSE). The stick also carries
third-party components (GRUB, shim, the Kubuntu ISO you add) under their own
licenses. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Trademarks

Switchover is an independent project, not affiliated with or endorsed by
Microsoft, Canonical, KDE, Valve, Mozilla, Google or any Linux distribution.
Windows, OneDrive and BitLocker are trademarks of the Microsoft group of
companies. Ubuntu and Kubuntu are trademarks of Canonical Ltd. Other names
belong to their owners and are used only to describe compatibility.
