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
3. [Make the USB stick](#3-make-the-usb-stick)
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
- **A USB stick, 8 GB or larger.** It gets erased.
- **An internet connection** to download Kubuntu (5 GB), or a Kubuntu ISO you
  already have.
- **A second USB drive**, only if you're replacing Windows. It needs enough
  free space for everything you're bringing. A USB hard drive or SSD works best.
- **Your BitLocker recovery key**, if your Windows drive is encrypted. It's
  at [aka.ms/myrecoverykey](https://aka.ms/myrecoverykey), and
  Switchover Setup also shows it.

Switchover needs Python 3 and nothing else. Kubuntu already includes it.

## 2. Get Switchover

Download
[Switchover-Setup.exe](https://github.com/notthepotato/project-switchover/releases/latest/download/Switchover-Setup.exe)
on your Windows PC. It's one file, with nothing to install.

When you open it, Windows may say "Windows protected your PC", because the file
isn't signed. Click **More info**, then **Run anyway**. Then choose **Yes** when
Windows asks to let it make changes.

## 3. Make the USB stick

![Switchover Setup's first page](setup/start.png)

1. **Start:** say how you're switching.
2. **USB stick:** plug it in and pick it. Everything on it will be erased. If it
   already is a Switchover stick, you can keep what's on it.
3. **Linux:** let it download Kubuntu, or choose an ISO file.
4. **This PC:** what to change in Windows; see [step 4](#4-prepare-windows).
5. **Check:** everything it's going to do. Nothing has changed until you press
   **Erase and start**.

It downloads Kubuntu straight onto the stick, compares it with Ubuntu's
checksum, and reads it back from the stick to catch bad and fake ones. If
something goes wrong with the stick, it stops before changing anything in Windows.

**More ISOs:** run it again, pick the stick, keep what's on it and choose another
ISO. You can also copy ISOs into the stick's `ISO` folder yourself, but then they
only show up on PCs with Secure Boot off. Avoid spaces in their names, and don't
start a name with `-`. To give them other names in the menu, edit `aliases.txt` on
the stick; `Preview menu.bat` checks it (needs Python). The Secure Boot menu
doesn't use `aliases.txt`.

**On Linux instead:** the script `build/make-stick.sh` makes the same stick; see
the [README](../README.md#making-a-stick-on-linux). **Sticks made with version 0.2.0**
need to be made again: Kubuntu can't start from them.

## 4. Prepare Windows

Recommended for every kind of switch. Switchover Setup does this on its **This PC**
page. The same steps are on the stick as **`Get ready (run in Windows).bat`**,
which asks before each one, for a PC where you didn't run Setup.

The steps:

| Step | What it does | How to undo it |
|---|---|---|
| BitLocker | Shows your recovery key. Offers to save it to the stick (only do that if you'll keep the stick safe). Offers to pause BitLocker until Windows next starts, so a changed boot menu doesn't make Windows ask for the key. | The pause ends by itself when Windows starts again |
| Fast Startup | Turns it off. With it on, Windows never fully shuts down, so Linux can only read the drive and may miss recent changes. | Control Panel > Power Options > *Choose what the power buttons do* > *Turn on fast startup* |
| Wi-Fi | Exports your saved Wi-Fi networks and passwords to `switchover\handoff\wifi` on the stick. **The passwords are plain text until Switchover imports them.** | Delete that folder |
| Dual boot: clock | Makes Windows keep the PC's clock the way Linux does, so the time doesn't jump by hours when you switch between them | In an admin Command Prompt: `reg delete "HKLM\SYSTEM\CurrentControlSet\Control\TimeZoneInformation" /v RealTimeIsUniversal /f` |
| Dual boot: space | Makes Windows' drive smaller to leave room for Linux (40 GB or more is good). An encrypted drive can only be made smaller this way, not by the Linux installer. The .bat opens Disk Management instead. | In Disk Management: right-click the Windows drive > *Extend Volume* |
| Passwords and OneDrive | Explains how to export Chrome, Edge and Brave passwords to a file, and how to make "online-only" OneDrive files available on the PC | Delete the password file once you've imported it |

When it's done, choose **Restart**, not Shut down.

## 5. Start the PC from USB

Plug in the stick, then either:

- **From Windows:** click **Restart to the stick** on Setup's last page, or go to Settings > System > Recovery (on Windows 10:
  Settings > Update & Security > Recovery). Under *Advanced startup*, click
  **Restart now**, then choose **Use a device** and pick the USB stick. You
  can also hold **Shift** while clicking Restart.
- **While the PC starts:** press its boot menu key, often **F12**, **F11**,
  **F10**, **F8** or **Esc**. Many PCs show the key briefly on screen.

If the stick isn't listed, check the PC's firmware settings: USB booting may be
turned off. Secure Boot can stay on.

**Which menu entry to pick:** Kubuntu, with its version. If the screen stays black
or garbled, use **(safe graphics)**. The menu looks a bit different with Secure
Boot off: every ISO in the `ISO` folder is listed, and picking Kubuntu asks how to
start it. Choose **Start it**.

## 6. Run Switchover

In Kubuntu, either the live session or an installed system:

1. Open the **SWITCHOVER** drive in **Dolphin**, the file manager.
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
2. **Install Kubuntu.** Start the PC from the stick and start the installer. When
   it asks about the disk:
   - If Setup made room for Linux: choose **Replace a partition** and click the
     free space, *not* one of Windows' partitions.
   - Otherwise choose the option to install **alongside Windows**.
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
2. **Start the PC from the stick** and use Kubuntu without installing it.
3. **Plug in the second USB drive**, with enough free space for the bundle, and
   open it in Dolphin.
4. **Save a bundle.** Run Switchover, pick the Windows drive and what to
   bring, choose **Save a bundle**, and give it a new folder on that drive,
   for example `/run/media/kubuntu/MyDrive/switchover-bundle`. ("Into this Linux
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
     everything on that disk**, also other drives on it such as D:, and other
     Windows accounts. Only what you picked is in the bundle.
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
- *"Security Violation", or a blue key management screen:* the PC is set to refuse
  Linux. Look in its firmware settings for "Allow Microsoft 3rd Party UEFI CA" (or
  similar) and turn it on, or turn Secure Boot off.
- *"Could not find the ISO":* the stick was made with version 0.2.0 or formatted
  as exFAT. Make it again.
- *"The kernel in this ISO was rejected":* with Secure Boot on, only
  Ubuntu-family ISOs start from the menu. Turn Secure Boot off for other
  distributions.
- *"Switchover can't boot this ISO":* please
  [open an issue](https://github.com/notthepotato/project-switchover/issues)
  with the ISO's file name.
- *An ISO is missing from the menu:* with Secure Boot on, add it with Switchover
  Setup. Otherwise it must end in `.iso` or `.ISO`, with no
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
