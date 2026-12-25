**Switchover-Setup.exe** makes a USB stick that moves a PC from Windows to Linux, and gets Windows ready for it. It's one file with nothing to install, for 64-bit Windows 10 and 11.

1. Download `Switchover-Setup.exe` below and open it. Windows may say "Windows protected your PC", because the file isn't signed: click **More info**, then **Run anyway**.
2. Say how you're switching, pick a USB stick (8 GB or bigger, it gets erased) and let it download Kubuntu.
3. Restart to the stick.

New in this version (sticks made with 0.3.5 are fine as they are):
- The last page says to take a photo of the next steps, because it's gone after the restart.
- Setup explains better how to make a BitLocker recovery key when there is none.
- The BitLocker steps are now tested on a really encrypted drive: finding the key, making the drive smaller, and leaving it alone while Windows is still encrypting it.

New in 0.3.5, about not losing anything (update sticks made before it: run Setup, pick the stick, and keep what's on it):
- Setup asks twice before erasing a drive that Windows can't read, such as an encrypted backup drive or one from a Mac. It used to look empty.
- A Switchover stick that's already plugged in is kept by default, not erased.
- You can't get past the page about BitLocker before Setup has looked, or without a recovery key unless you say so.
- Setup doesn't make Windows' drive smaller on a nearly empty battery, or while Windows is encrypting it.
- The last page says so when there's no room for Linux yet, and which choices in Kubuntu's installer are safe.
- Saving a bundle warns when it's on the same disk as Windows, and names the Windows accounts that aren't in it yet.
- Setup doesn't download a Kubuntu again that's on the stick already, and an interrupted copy no longer leaves a broken menu entry.

New in 0.3.4:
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
