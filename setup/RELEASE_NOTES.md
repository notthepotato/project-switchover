**Switchover-Setup.exe** makes a USB stick that moves a PC from Windows to Linux, and gets Windows ready for it. It's one file with nothing to install, for 64-bit Windows 10 and 11.

1. Download `Switchover-Setup.exe` below and open it. Windows may say "Windows protected your PC", because the file isn't signed: click **More info**, then **Run anyway**.
2. Say how you're switching, pick a USB stick (8 GB or bigger, it gets erased) and let it download Kubuntu.
3. Restart to the stick.

New in this version (update sticks you already made: run Setup, pick the stick, and keep what's on it):
- BitLocker recovery keys work with or without dashes, and typos are pointed out.
- A drive with paused BitLocker opens in Switchover without a key.
- Setup notices when Windows is still encrypting or decrypting its drive, which Linux can't read, and doesn't resize it then.

New in 0.3.3:
- Saving a bundle to an NTFS drive from the stick's Kubuntu works. Looking for Windows left that drive open read-only.
- Switchover refuses to save a bundle in the memory of a system that runs from the stick, where a restart would wipe it.

New in 0.3.2:
- Restarting after installing Kubuntu no longer hangs on a black screen.
- The stick opens while Kubuntu runs from it, so Switchover can be started from there.
- Switchover notices again that it's running from the stick. It didn't with new Kubuntu versions when Secure Boot was on, so it could have copied files to a home folder that's wiped at the next restart.
- A drive with paused BitLocker is treated as encrypted.
- A [one-page guide](https://github.com/notthepotato/project-switchover/blob/master/docs/DUAL-BOOT-TEST.md) for adding Linux next to Windows.

New in 0.3.1:
- Setup never picks a drive that looks like a backup drive by itself, shows what's on each drive, and asks once more before erasing one like that.
- It checks the plan before erasing anything: whether everything fits, and that the ISO (or Setup itself) isn't on the drive being erased.
- Running it again doesn't make Windows' drive smaller a second time.
- When something goes wrong, the message stays on the screen.

New in 0.3.0:
- The setup app.
- Sticks start with Secure Boot on, with nothing to enroll.
- Kubuntu starts from the stick. Sticks made with 0.2.0 were exFAT, which Kubuntu's startup can't read, so make those again.

It's tested automatically on Windows and in an emulated PC, but not on real hardware yet. Back up anything important first.
