# Setup guide

This guide takes you from downloading Switchover to having your files,
browsers and settings on Linux.

> **Switchover is early and hasn't been tested on real hardware yet.** Try it
> on a spare PC first, and back up anything important before installing
> Linux. Switchover itself only reads from Windows, but installing Linux
> means changing partitions, and that's where data can be lost.

**Contents**

1. [What you need](#1-what-you-need)
2. [Get Switchover](#2-get-switchover)
3. [Set up the USB stick](#3-set-up-the-usb-stick) ([quick setup](#option-a-quick-setup-recommended-for-now) or [Switchover stick](#option-b-build-a-switchover-stick))
4. [Prepare Windows](#4-prepare-windows)
5. [Start the PC from USB](#5-start-the-pc-from-usb)
6. [Run Switchover](#6-run-switchover)
7. [Step by step: keep Windows, replace Windows, or move to a new PC](#7-step-by-step)
8. [After switching](#8-after-switching)
9. [Undoing things](#9-undoing-things)
10. [Troubleshooting](#10-troubleshooting)
11. [For developers](#11-for-developers)

---

## 1. What you need

- **A PC running Windows 10 or 11.** It must be 64-bit with UEFI firmware,
  which covers almost every PC from the last decade.
- **A USB stick, 8 GB or larger**, for Kubuntu. It gets erased.
- **A second USB drive** for Switchover's files. If you're replacing
  Windows, it also needs enough free space for everything you're bringing.
  A USB hard drive or SSD works best.
- **Kubuntu 26.04 LTS.** Download the ISO from
  [kubuntu.org/download](https://kubuntu.org/download/).
- **A tool to write the ISO to the stick:** [Rufus](https://rufus.ie) on
  Windows, or KDE ISO Image Writer or [balenaEtcher](https://etcher.balena.io).
- **Your BitLocker recovery key**, if your Windows drive is encrypted. It's
  at [aka.ms/myrecoverykey](https://aka.ms/myrecoverykey), and the Windows
  helper in step 4 also shows it.

Switchover needs Python 3 and nothing else. Kubuntu already includes it.

## 2. Get Switchover

Download it from
[github.com/notthepotato/project-switchover](https://github.com/notthepotato/project-switchover):
click **Code**, then **Download ZIP**, and unzip it. Or clone it:

```sh
git clone https://github.com/notthepotato/project-switchover.git
```

The `usb` folder is everything that goes on a stick. The other folders are
for building the Switchover stick (`build`, `esp`) and for development
(`tests`, `docs`).

## 3. Set up the USB stick

There are two ways:

| | Option A: quick setup | Option B: Switchover stick |
|---|---|---|
| What you get | A normal Kubuntu USB, plus a drive with Switchover's files | One stick with Switchover's boot menu, your own folder of ISOs, and the migration tool |
| You need | Any Windows or Linux PC | A Linux PC (a Kubuntu live session works) |
| Tested | Uses standard tools | Booted in an emulated PC, with and without Secure Boot. **Not yet on real hardware** |

### Option A: Quick setup (recommended for now)

1. **Make the Kubuntu USB.** In Rufus, pick the stick under *Device*, click
   **SELECT** and choose the Kubuntu ISO, then click **START**. If Rufus asks
   how to write the image, pick the option it recommends. This erases the
   stick.
2. **Copy Switchover to the second drive.** Copy everything *inside* the
   `usb` folder to the top level of the second drive. Afterwards the drive
   should contain `START HERE.txt`, `Run-Switchover.sh`,
   `Get ready (run in Windows).bat` and a `switchover` folder.

### Option B: Build a Switchover stick

This erases the stick you give it. It refuses anything that isn't a
removable USB drive, and it won't touch the disk you're running from.

1. **On a Linux PC, install the tools:**

   ```sh
   sudo apt update
   sudo apt install gdisk exfatprogs dosfstools grub-efi-amd64-bin \
                    grub-efi-amd64-signed shim-signed sbsigntool openssl binutils
   ```

   If apt can't find a package, run `sudo add-apt-repository universe` and
   try again.

2. **Find the stick's name.** Plug it in and run:

   ```sh
   lsblk -o NAME,SIZE,MODEL,TRAN
   ```

   Look for the drive whose `TRAN` is `usb` and whose size matches, for
   example `sdb`. Use the whole drive (`/dev/sdb`), not a partition
   (`/dev/sdb1`).

3. **Build it.** From the project folder:

   ```sh
   sudo ./build/make-stick.sh /dev/sdX --dry-run   # shows what it will do
   sudo ./build/make-stick.sh /dev/sdX             # does it; asks you to type the name
   ```

4. **Look after the signing key.** The first run creates a Secure Boot
   signing key in `~/.switchover-keys`:
   - Back that folder up somewhere private, and never commit it or share it.
   - Building later sticks with the same key means PCs that already trust it
     won't ask again.
   - In a live session the key disappears when you restart, so copy it off
     before then.

5. **Add ISOs.** Copy the Kubuntu ISO, and any other Linux ISOs, into the
   stick's `ISO` folder from Windows or Linux. Avoid spaces in their names,
   and don't start a name with `-`.

6. **Name them (optional).** Edit `aliases.txt` on the stick; instructions are
   at the top of the file. To check your rules, double-click
   `Preview menu.bat` on Windows (needs Python), or run
   `python3 switchover/tools/preview_aliases.py /path/to/stick`.

**First boot on each PC with Secure Boot on:** the PC doesn't trust your key
yet, so you enroll it once:

1. A box says "Verification failed: (0x1A) Security Violation". That's
   expected: press **Enter** for OK. Then a blue "Shim UEFI key management"
   screen appears. Press any key within 10 seconds, or it gives up and you
   start over.
2. Choose **Enroll key from disk**, pick the **SW-EFI** volume, then
   **ENROLL_THIS_KEY.cer**.
3. Choose **Continue**, then **Yes**, then **Reboot**.

From then on, that PC starts the stick normally. With Secure Boot off, there's
nothing to enroll.

## 4. Prepare Windows

Recommended for every kind of switch. In Windows, open the drive with
Switchover on it and double-click **`Get ready (run in Windows).bat`**. Choose
**Yes** when Windows asks to let it make changes.

If Windows shows "Windows protected your PC" (common for files downloaded
from the internet), click **More info**, then **Run anyway**.

It goes through these steps and asks before each one:

| Step | What it does | How to undo it |
|---|---|---|
| BitLocker | Shows your recovery key. Offers to save it to the stick (only do that if you'll keep the stick safe). Offers to pause BitLocker until Windows next starts, so a changed boot menu doesn't make Windows ask for the key. | The pause ends by itself when Windows starts again |
| Fast Startup | Turns it off. With it on, Windows never fully shuts down, so Linux can only read the drive and may miss recent changes. | Control Panel > Power Options > *Choose what the power buttons do* > *Turn on fast startup* |
| Wi-Fi | Exports your saved Wi-Fi networks and passwords to `switchover\handoff\wifi` on the stick. **The passwords are plain text until Switchover imports them.** | Delete that folder |
| Dual boot: clock | Makes Windows keep the PC's clock the way Linux does, so the time doesn't jump by hours when you switch between them | In an admin Command Prompt: `reg delete "HKLM\SYSTEM\CurrentControlSet\Control\TimeZoneInformation" /v RealTimeIsUniversal /f` |
| Dual boot: space | Shows free space (Linux needs about 40 GB or more) and can open Disk Management so you can shrink Windows | — |
| Passwords and OneDrive | Explains how to export Chrome, Edge and Brave passwords to a file, and how to make "online-only" OneDrive files available on the PC | Delete the password file once you've imported it |

When it's done, choose **Restart**, not Shut down.

## 5. Start the PC from USB

Plug in the Kubuntu stick (or the Switchover stick), then either:

- **From Windows:** go to Settings > System > Recovery (on Windows 10:
  Settings > Update & Security > Recovery). Under *Advanced startup*, click
  **Restart now**, then choose **Use a device** and pick the USB stick. You
  can also hold **Shift** while clicking Restart.
- **While the PC starts:** press its boot menu key, often **F12**, **F11**,
  **F10**, **F8** or **Esc**. Many PCs show the key briefly on screen.

If the stick isn't listed, check the PC's firmware settings: USB booting may
be turned off, or Secure Boot may need to be off (with the Switchover stick,
enroll the key as in [step 3](#option-b-build-a-switchover-stick) instead).

**Which menu entry to pick:**
- **Kubuntu stick:** choose the first entry to start Kubuntu.
- **Switchover stick:** choose your Kubuntu ISO under **Your ISOs**. The top
  three entries are for Switchover's own system, which isn't built yet; they
  only show a message.

## 6. Run Switchover

In Kubuntu, either the live session or an installed system:

1. Plug in the drive with Switchover and open it in **Dolphin**, the file
   manager.
2. Right-click an empty spot in the folder, choose **Open Terminal Here**, and
   run:

   ```sh
   bash Run-Switchover.sh
   ```

   Type `bash` in front: USB drives often don't let files run directly.

3. Your browser opens the Switchover page. If it doesn't, copy the address the
   terminal printed (it starts with `http://127.0.0.1`) into the browser. Keep
   the terminal open: closing it stops Switchover.

The page has four steps:

1. **Where's Windows?** Switchover lists the Windows drives it finds and
   opens them read-only. A BitLocker drive shows a box for its recovery key.
   **Or open a folder** opens a bundle you saved earlier. On an installed
   Linux next to Windows, a **Dual-boot check** may appear here too (see
   [step 7A](#a-keep-windows-dual-boot)).
2. **Whose stuff?** If Windows has several accounts, pick one. Run Switchover
   again for the others.
3. **What should come along?** Tick what to bring, then choose:
   - which **other folders**: anything on the drive outside the usual places
     that looks like yours, such as `C:\Projects` or *Saved Games*. Games and
     programs' own folders are listed but not ticked. They end up in a folder
     called **From Windows**.
   - which browser profiles, Wi-Fi networks and Steam games
   - which apps go into the install script
   - whether to apply your settings to this desktop now
   - whether to delete the exported Wi-Fi password files afterwards
4. **Where should it go?**
   - **Into this Linux account** copies straight into your home folder.
   - **Save a bundle** copies everything into one folder, for example on a USB
     drive, to bring back after installing Linux. Use a new or empty folder,
     not on the Windows drive. For another Windows account of the same PC, use
     the same folder again: each account is kept apart.

   It checks there's enough space before starting. **Read the red and yellow
   notes here:** they say what will *not* be copied.

Then it copies. At the end it waits until everything is really on the drive, so
the last step can take a while on a slow USB stick. A bundle is then read back
and compared, file by file. It finishes with a summary. A ✓ means that category
worked; ! means something in it didn't, with the reason. From the summary you
can open the Switchover folder or run the app installer. Close Switchover
with **Close Switchover**, or press Ctrl+C in the terminal.

**From the command line instead:**

```sh
bash Run-Switchover.sh disks                                    # find Windows drives, open read-only
bash Run-Switchover.sh scan /media/you/Windows                  # see what's there
bash Run-Switchover.sh migrate /media/you/Windows --user Alex   # into this account
bash Run-Switchover.sh export /media/you/Windows /media/you/USB/bundle --user Alex
bash Run-Switchover.sh check /media/you/USB/bundle              # read it back: is every file intact?
bash Run-Switchover.sh import /media/you/USB/bundle
bash Run-Switchover.sh bootcheck --fix                          # dual-boot menu and clock
bash Run-Switchover.sh --help                                   # all options
```

`--only` and `--skip` pick categories (for example `--only desktop,documents`),
and `--dry-run` shows the plan without copying anything.

## 7. Step by step

### A. Keep Windows (dual boot)

1. **Prepare Windows** ([step 4](#4-prepare-windows)). Answer **yes** to
   keeping Windows, and make room for Linux if you can.
2. **Install Kubuntu.** Boot the Kubuntu stick and start the installer. When
   it asks about the disk:
   - Choose the option to install **alongside Windows**.
   - To use a second drive, choose **manual partitioning**. There you can
     also choose which drive gets the boot loader.
   - **Double-check you didn't pick "Erase disk"**: that deletes Windows.
3. **Start your new Kubuntu.** Remove the stick, restart, and finish
   Kubuntu's setup.
4. **Run Switchover** ([step 6](#6-run-switchover)). Pick the Windows drive
   and what to bring, then choose **Into this Linux account**.
5. **Dual-boot check.** On Switchover's first page, a *Dual-boot check* card
   appears if Windows is missing from the boot menu or the clocks disagree.
   Click **Fix**; it asks for your password.
6. **Check Windows.** Restart and start Windows once to make sure it still
   boots. If you didn't pause BitLocker, Windows may ask for the recovery key
   this one time.

### B. Replace Windows

1. **Prepare Windows** ([step 4](#4-prepare-windows)).
2. **Boot the Kubuntu stick** and use Kubuntu without installing it.
3. **Plug in the drive with Switchover**, and a drive with enough free space
   for the bundle. That can be the same drive.
4. **Save a bundle.** Run Switchover, pick the Windows drive and what to
   bring, choose **Save a bundle**, and give it a new folder on that drive,
   for example `/media/kubuntu/MyDrive/switchover-bundle`. ("Into this Linux
   account" is blocked here, because a live session's home folder is wiped
   when you restart.)
5. **Check the bundle.** Switchover reads it back by itself and says whether
   every file is intact. **If it says the bundle isn't safe, don't erase
   Windows**: use a different drive. Also look at what it says wasn't copied,
   and open a few files in the bundle's folder yourself; `reports` holds the
   log. If you have another backup option, use it too. Then eject the drive
   before unplugging it.
6. **Install Kubuntu.**
   - **Unplug the bundle drive first**, so it can't be erased by mistake.
   - Install Kubuntu, choosing to erase the disk. **This deletes Windows and
     everything on that drive.**
7. **Bring your stuff back.** Start your new Kubuntu, plug in both drives and
   run Switchover. Under **Or open a folder**, enter the bundle's folder, then
   choose **Into this Linux account**.
8. **Delete the bundle** once you've checked everything: it contains your
   Wi-Fi passwords if you brought them.

### C. Old Windows drive → new Linux PC

1. Connect the old drive to the Linux PC, either inside it or with a USB
   adapter for SATA or NVMe drives.
2. Run Switchover, pick that drive, and choose **Into this Linux account**.
3. If the old drive uses BitLocker, you need its recovery key. It's in the
   Microsoft account that was signed in on the old PC.

## 8. After switching

Everything Switchover writes about the switch goes in **Documents/Switchover**.

| What | Where it went / what to do |
|---|---|
| Your apps | Open **Your Windows apps.html** for the Linux version or alternative of each program. To install them, click **Install my apps** on the summary, or run `bash ~/Documents/Switchover/install-apps.sh`. It asks for your password for Kubuntu packages, installs Flathub apps for your account, and lists anything that failed. |
| Firefox | Opens with your Windows profile, named "From Windows (…)": bookmarks, history, saved passwords and add-ons. Your previous Linux profile is still listed at `about:profiles`. |
| Chrome, Edge, Brave… | Bookmarks and history are placed where that browser will find them once you install it. If the browser already had a profile, import **Bookmarks - … .html** from Documents/Switchover instead. Passwords: import the file you exported in Windows (in Chrome, go to `chrome://password-manager/settings` and choose **Import passwords**; in Firefox, `about:logins` > **…** > **Import from a File**), then delete that file. |
| Wi-Fi | Your networks are in the network menu. |
| Wallpaper, dark mode, time zone | Applied right away. The wallpaper file is in Pictures/Wallpapers. |
| Keyboard layouts | Take effect after you log out and back in. |
| Fonts | In `~/.local/share/fonts/From Windows`. They show up in apps after you restart them. |
| Steam games | Install Steam, then go to **Settings > Storage**, add a drive, and pick `~/SteamLibrary-from-Windows`. For Windows-only games, turn on Steam Play in **Settings > Compatibility**. |
| Other folders | In **From Windows** in your home folder. What came from `C:\` itself is in its **Drive** folder. |
| OneDrive | Files that were on the PC are in `~/OneDrive`. Online-only files weren't copied; they're still at onedrive.com. |
| Log | `switchover-log.txt` lists everything that happened, including any file that couldn't be copied. |

**Clean up:** delete `switchover/handoff/wifi` from the stick (Wi-Fi
passwords) and `switchover/handoff/bitlocker-recovery-key.txt` if you saved
it.

**Running Switchover again is safe.** Files that are already there are
skipped, nothing on Linux is ever overwritten, and if a file changed in the
meantime, Windows' copy is saved next to yours as `name (from Windows)`.

## 9. Undoing things

- **Copied files:** delete them. Nothing on Windows was changed.
- **Firefox profile:** pick your old profile at `about:profiles`. The original
  `profiles.ini` is backed up next to it as `profiles.ini.before-switchover`
  (in `~/snap/firefox/common/.mozilla/firefox`, or `~/.mozilla/firefox`).
- **Wallpaper, theme, time zone, keyboard:** change them back in System
  Settings.
- **Boot menu fix:**
  `sudo rm /etc/default/grub.d/99-switchover.cfg && sudo update-grub`
- **Clock fix (on the Linux side):** `timedatectl set-local-rtc 0`
- **Changes made in Windows:** see the table in [step 4](#4-prepare-windows).

## 10. Troubleshooting

**Switchover doesn't start**
- *"No such file or directory":* open the terminal in the drive's top folder
  (right-click there > **Open Terminal Here**).
- *"Switchover needs Python 3":* run `sudo apt install python3`.
- *The browser didn't open:* copy the address the terminal printed into your
  browser.

**It can't find or open Windows**
- *"No Windows drive found" or "Couldn't open":* Windows probably wasn't fully
  shut down. Start Windows and choose **Restart**, or run the Windows helper
  to turn off Fast Startup.
- *Linux doesn't see the internal drive at all:* some PCs, often laptops, run
  their storage in Intel RST/VMD (RAID) mode, which Linux can't read.
  Switching that setting in the firmware can stop Windows from booting, so
  look up your PC model with "AHCI Linux" before changing it.
- *The BitLocker key isn't accepted:* check it's the 48-digit recovery key
  for this drive. If unlocking still fails, open the drive yourself,
  read-only, and use **Or open a folder** with `/mnt/windows`:

  ```sh
  lsblk -f                     # find the BitLocker partition, e.g. /dev/nvme0n1p3
  sudo cryptsetup open --type bitlk --readonly /dev/nvme0n1p3 windows
  sudo mkdir -p /mnt/windows
  sudo mount -o ro /dev/mapper/windows /mnt/windows
  ```

**It won't start copying**
- *"This is a live session…":* choose **Save a bundle**, or install Linux first
  and run Switchover there.
- *"Not enough space":* bring fewer things, or pick a bigger drive.
- *"That folder isn't empty":* give the bundle a new folder name.
- *"That bundle is from another PC":* give this PC's bundle its own folder.
- *"…formatted as FAT32, which can't hold files over 4 GB":* reformat the
  drive as exFAT (this erases it), or use another one.

**Something didn't come across**
- *"OneDrive's files on this drive can't be read":* Linux has two drivers for
  Windows drives, and the older one (`ntfs-3g`) can't open anything in OneDrive,
  even files that are fully on the PC. Windows 11 often keeps Desktop, Documents
  and Pictures there. Switchover switches to the newer driver by itself when it
  can. If the drive was already open, eject it in the file manager (it's in the
  sidebar) and click **Look again**. If that doesn't help, start Windows and
  copy those files to a folder outside OneDrive.
- *"Firefox is open":* close Firefox and run Switchover again. It skips
  everything already copied.
- *"! … files had problems":* the summary and the log list each file and why.
  Usually it's OneDrive online-only files, or folders Linux has no permission
  to read.
- *Wi-Fi networks weren't added:* work or school (enterprise) networks have to
  be set up by hand. If none came across, the Windows helper's export may not
  have run.

**The Switchover stick**
- *Blue "Security Violation" or key management screen:* enroll the key; see
  [step 3](#option-b-build-a-switchover-stick).
- *"The kernel in this ISO was rejected":* with Secure Boot on, only
  Ubuntu-family ISOs start from the menu. Turn Secure Boot off for other
  distributions.
- *"Switchover can't boot this ISO":* please
  [open an issue](https://github.com/notthepotato/project-switchover/issues)
  with the ISO's file name.
- *An ISO is missing from the menu:* it must end in `.iso` or `.ISO`, with no
  spaces in its name and not starting with `-`. `Preview menu.bat` shows what
  the menu will list.

**Reporting a problem:** please
[open an issue](https://github.com/notthepotato/project-switchover/issues)
with:
- `Documents/Switchover/switchover-log.txt` (for a bundle, the `reports`
  folder)
- the terminal output
- a screenshot of the screen it was on
- the output of `lsblk -f`, and your Kubuntu version

## 11. For developers

```sh
bash usb/Run-Switchover.sh               # run the tool straight from the repo
python3 -m unittest discover -s tests -v # the test suite
python3 tests/isolation_check.py         # every piece on its own, in fresh processes
sudo python3 tests/boot_test.py          # builds a stick and boots it in QEMU
```

- The tests build a simulated Windows drive with real registry files, so they
  need no Windows and no root.
- The picker's browser tests run only when Playwright and Chrome are
  installed; otherwise they're skipped.
- Run `isolation_check.py` as a normal user too, because root ignores file
  permissions.

How the pieces fit together is in [DESIGN.md](DESIGN.md), and the repository
layout is in the [README](../README.md#repository-layout).
