# Dual-boot test, on one page

For trying Switchover on a real PC that keeps Windows. Set aside about two
hours; most of that is waiting. The [setup guide](SETUP.md) has the details.

**You need:** a PC with 64-bit Windows 10 or 11, a USB stick of 8 GB or more
(it gets erased), internet, and the charger.

## Before

- [ ] Back up the whole Windows drive to another drive with a disk imaging
      program. Copying only your files saves the files, but not Windows. Then
      unplug that drive.
- [ ] If Windows' drive is encrypted, have the recovery key on paper or your
      phone. Setup shows it; it's also at
      [aka.ms/myrecoverykey](https://aka.ms/myrecoverykey).
- [ ] Restart Windows once, so no update is half done.

## 1. Make the stick (in Windows)

- [ ] Run [Switchover-Setup.exe](https://github.com/notthepotato/project-switchover/releases/latest/download/Switchover-Setup.exe).
      At "Windows protected your PC": **More info**, **Run anyway**.
- [ ] Choose **Keep Windows and add Linux**, your stick, and **Download Kubuntu**.
- [ ] On **This PC**, tick **Make room for Linux now**. 60 GB is comfortable.
- [ ] Drive encrypted? That page also shows the recovery key. Save it somewhere
      that isn't this PC and tick **I've saved the key**, or **Next** stays grey.
- [ ] Read the **Check** page, tick **Erase everything on** (your stick), then
      **Erase and start**.
- [ ] At the end, look for notes with a **!** before you go on.

## 2. Start Kubuntu from the stick

- [ ] Click **Restart to the stick**, then **Use a device** and the USB stick.
      Not listed? Press F12, F11, F8 or Esc while the PC starts.
- [ ] Pick **Kubuntu**. Leave Secure Boot on.
- [ ] Choose **Install Kubuntu**. (**Try Kubuntu** looks around first, and has
      an installer too.)

## 3. Install it next to Windows

Click through language, place and keyboard. The page that matters is
**Partitions**:

- [ ] At the top, check it's the disk Windows is on (its size, and *Windows Boot
      Manager* in the bar below).
- [ ] Choose **Replace a partition**, then click the grey **Free Space** in the
      *Current* bar. "Partition" sounds scary here, but only the free space is used.
- [ ] Look at the *After* bar: every Windows partition is still there, and
      Kubuntu is only where the free space was.
- [ ] **Never "Erase disk".** Not sure? **Cancel** changes nothing.

![The Partitions page with the free space picked](setup/kubuntu-free-space.png)

- [ ] Pick a name and password, check the summary, **Install**.
- [ ] When it's done, tick **Restart now** and click **Done**. Pull the stick out
      when the screen goes black. If the stick's menu comes up again, pull it
      out then and restart the PC.

## 4. Check both

- [ ] A menu lists **Kubuntu GNU/Linux** and **Windows Boot Manager**. Kubuntu
      starts by itself after 10 seconds. If there's no menu, or Windows isn't in
      it, the next step fixes that.
- [ ] In Kubuntu, plug the stick in, open **SWITCHOVER**, right-click, **Open
      Terminal Here**, and run `bash Run-Switchover.sh`. If a **Dual-boot check**
      card shows up, click **Fix**. Then bring your files over.
- [ ] Restart and start Windows. It may ask for the BitLocker key this one time.
- [ ] Is the clock right in both?

## If something goes wrong

| What | Do this |
|---|---|
| The PC always starts Linux | Press the boot menu key (F12, F11, F8 or Esc) and pick **Windows Boot Manager** |
| It always starts Windows | The same key, and pick **ubuntu** |
| Windows asks for the BitLocker key every time | Enter it once, search Windows for *Manage BitLocker*, choose **Suspend protection**, and restart Windows the way you'll usually start it. Windows then gets used to it |
| You want it all gone | In Windows' Disk Management, delete the Kubuntu partition, then right-click C: and **Extend Volume** |
| The screen stays black for minutes after installing | Hold the power button until the PC is off, take the stick out, and start it. The installation was finished already |
| Setup says something didn't work | **Show the log**, or open `%TEMP%\Switchover-Setup.log` |

**Worth writing down for a bug report:** the PC's model, what Setup's last page
said, a photo of anything odd, and that log.
