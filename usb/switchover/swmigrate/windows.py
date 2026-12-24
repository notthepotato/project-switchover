# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Scan a Windows installation (mounted read-only) and list what can move.

Nothing here writes to the Windows drive.
"""

from __future__ import annotations

import os
import re
import stat
from typing import Callable, Dict, List, Optional

from . import apps as apps_mod
from . import browsers, steam
from .fsutil import find_ci, is_junk, link_kind, onedrive_blocked, tree_stats
from .maps import klids_to_xkb, windows_tz_to_iana
from .model import Folder, FontFile, Inventory, OtherFolder, Stats, UserSettings, WindowsInfo, WindowsUser
from .regf import READ_ERRORS, Hive, HiveError

SKIP_PROFILES = {"default", "default user", "public", "all users", "defaultuser0",
                 "wdagutilityaccount", "defaultappool"}

# category -> (value name under "User Shell Folders", default folder name)
SHELL_FOLDERS = {
    "desktop": ("Desktop", "Desktop"),
    "documents": ("Personal", "Documents"),
    "downloads": ("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"),
    "music": ("My Music", "Music"),
    "pictures": ("My Pictures", "Pictures"),
    "videos": ("My Video", "Videos"),
}
FONT_EXTS = (".ttf", ".otf", ".ttc", ".otc")

# -- "Other folders": everything else that might be somebody's --
# In C:\Users\<name>: Windows' own, never shown.
PROFILE_SKIP = {"appdata", "application data", "cookies", "local settings", "nethood", "printhood", "recent",
                "sendto", "start menu", "templates", "my documents", "microsoftedgebackups", "intelgraphicsprofiles",
                "links", "searches", "onedrivetemp"}
# Kept even though other folders starting with a dot are programs' settings and caches.
DOT_KEEP = {".ssh", ".gnupg"}
# Shown, but not ticked: programs can download or make these again.
PROFILE_UNTICKED = {"anaconda3", "miniconda3", "scoop", "node_modules", "go", "favorites"}
# In C:\: Windows' and drivers' own, never shown.
DRIVE_SKIP = {"windows", "program files", "program files (x86)", "program files (arm)", "programdata", "users",
              "perflogs", "recovery", "system volume information", "documents and settings", "msocache", "config.msi",
              "boot", "efi", "onedrivetemp", "inetpub", "intel", "amd", "nvidia", "esd", "windows10upgrade",
              "windowsapps", "wpsystem", "wudownloadcache", "deliveryoptimization", "swsetup", "system.sav", "hp",
              "dell", "drivers", "esupport", "temp", "tmp", "found.000"}
# Shown, but not ticked: games, tools and leftovers that are big or easy to get again.
DRIVE_UNTICKED = {"steamlibrary", "steam", "xboxgames", "riot games", "epic games", "games", "gog games", "ea games",
                  "ubisoft", "battle.net", "windows.old", "msys64", "cygwin64", "mingw64", "tools", "python"}
LOOSE_SKIP = re.compile(r"^(\$|ntuser\.|bootmgr$|bootnxt$|boottel\.dat$|(pagefile|hiberfil|swapfile)\.sys$|dumpstack\.log|.*\.(blf|regtrans-ms)$)",
                        re.IGNORECASE)
ONEDRIVE_BLOCKED = ("It's in OneDrive, and Linux opened this drive with a driver that can't read OneDrive's files. "
                    "They will NOT be copied.")

Progress = Callable[[str], None]


def is_windows_root(path: str) -> bool:
    return bool(path) and find_ci(path, "Windows", "System32", "config", "SOFTWARE") is not None


def _open_hive(path: Optional[str], warnings: List[str], what: str) -> Optional[Hive]:
    if not path:
        warnings.append(f"Couldn't find {what}.")
        return None
    try:
        return Hive.open(path)
    except (OSError, HiveError) as e:
        warnings.append(f"Couldn't read {what}: {e}")
        return None


class WindowsDrive:
    """Translates Windows paths (C:\\Users\\...) to paths on this machine."""

    def __init__(self, root: str, system_drive: str = "C") -> None:
        self.root = root
        self.system_drive = system_drive.upper()

    def to_local(self, winpath: str, env: Optional[Dict[str, str]] = None) -> Optional[str]:
        if not winpath:
            return None
        p = self.expand(winpath, env or {})
        p = p.replace("/", "\\")
        m = re.match(r"^([A-Za-z]):\\?(.*)$", p)
        if not m:
            return None
        if m.group(1).upper() != self.system_drive:
            return None  # lives on another drive we haven't got mounted here
        rest = m.group(2)
        return find_ci(self.root, rest) if rest else self.root

    def blocked(self, winpath: str, env: Optional[Dict[str, str]] = None) -> bool:
        """Is it, or a folder it's in, there but impossible to open with this driver?"""
        parts = self.expand(winpath, env or {}).replace("/", "\\").split("\\")
        for n in range(2, len(parts) + 1):
            local = self.to_local("\\".join(parts[:n]))
            if local and os.path.islink(local):
                return link_kind(local) == "blocked"
        return False

    def expand(self, s: str, env: Dict[str, str]) -> str:
        base = {"SYSTEMDRIVE": f"{self.system_drive}:", "SYSTEMROOT": f"{self.system_drive}:\\Windows",
                "WINDIR": f"{self.system_drive}:\\Windows"}
        base.update({k.upper(): v for k, v in env.items()})

        def sub(m: "re.Match[str]") -> str:
            return base.get(m.group(1).upper(), m.group(0))
        for _ in range(3):  # nested variables, e.g. %USERPROFILE% -> %SystemDrive%\Users\X
            new = re.sub(r"%([^%]+)%", sub, s)
            if new == s:
                break
            s = new
        return s


def _windows_info(software: Optional[Hive], system: Optional[Hive], root: str) -> WindowsInfo:
    info = WindowsInfo()
    if software:
        cv = "Microsoft\\Windows NT\\CurrentVersion"
        product = software.value(cv, "ProductName") or ""
        build = str(software.value(cv, "CurrentBuild") or software.value(cv, "CurrentBuildNumber") or "")
        try:
            if int(build) >= 22000 and isinstance(product, str):
                product = product.replace("Windows 10", "Windows 11")  # Windows 11 still says 10 here
        except ValueError:
            pass
        info.product = product if isinstance(product, str) else ""
        info.build = build
        info.version = str(software.value(cv, "DisplayVersion") or software.value(cv, "ReleaseId") or "")
        sysroot = software.value(cv, "SystemRoot")
        if isinstance(sysroot, str) and re.match(r"^[A-Za-z]:", sysroot):
            info.system_drive = sysroot[0].upper()
    if system:
        current = system.value("Select", "Current")
        cs = f"ControlSet{current:03d}" if isinstance(current, int) else "ControlSet001"
        name = system.value(f"{cs}\\Control\\ComputerName\\ComputerName", "ComputerName")
        info.computer_name = name if isinstance(name, str) else ""
        tz = system.value(f"{cs}\\Control\\TimeZoneInformation", "TimeZoneKeyName")
        info.timezone_windows = tz if isinstance(tz, str) else None
        info.timezone = windows_tz_to_iana(info.timezone_windows)
        utc = system.value(f"{cs}\\Control\\TimeZoneInformation", "RealTimeIsUniversal")
        info.rtc_is_utc = bool(utc) if isinstance(utc, int) else False
        hb = system.value(f"{cs}\\Control\\Session Manager\\Power", "HiberbootEnabled")
        info.fast_startup = bool(hb) if isinstance(hb, int) else None
    hib = find_ci(root, "hiberfil.sys")
    if hib:
        try:
            with open(hib, "rb") as f:
                info.hibernated = f.read(4).lower() in (b"hibr", b"rstr")
        except OSError:
            pass
    return info


def _profiles(software: Optional[Hive], drive: WindowsDrive) -> List[tuple]:
    """[(name, local_path, sid)] for real user accounts."""
    found: List[tuple] = []
    seen = set()
    try:
        pl = software.key("Microsoft\\Windows NT\\CurrentVersion\\ProfileList") if software else None
        for k in (pl.subkeys() if pl else []):
            sid = k.name
            if not (sid.startswith("S-1-5-21-") or sid.startswith("S-1-12-1-")):
                continue
            img = k.value("ProfileImagePath")
            if not isinstance(img, str):
                continue
            local = drive.to_local(img)
            if not local or not os.path.isdir(local):
                continue
            name = os.path.basename(local.rstrip("/"))
            if name.lower() in SKIP_PROFILES or local in seen:
                continue
            seen.add(local)
            found.append((name, local, sid))
    except READ_ERRORS:
        pass  # damaged hive: the Users folder listing below still finds everyone
    users_dir = find_ci(drive.root, "Users")
    if users_dir:
        for name in sorted(os.listdir(users_dir)):
            local = os.path.join(users_dir, name)
            if name.lower() in SKIP_PROFILES or local in seen or not os.path.isdir(local) or os.path.islink(local):
                continue
            if find_ci(local, "NTUSER.DAT"):
                seen.add(local)
                found.append((name, local, ""))
    return found


def _user(name: str, profile: str, sid: str, drive: WindowsDrive, software: Optional[Hive],
          warnings: List[str], with_sizes: bool, progress: Progress) -> WindowsUser:
    u = WindowsUser(name=name, profile=profile, sid=sid)
    progress(f"Reading settings for {name}")
    ntuser = _open_hive(find_ci(profile, "NTUSER.DAT"), u.notes, f"{name}'s settings (NTUSER.DAT)")
    damaged = []

    def reg(fn, default=None):
        """Run a registry read; a damaged hive gives the default instead of a crash."""
        if ntuser is None:
            return default
        try:
            return fn()
        except READ_ERRORS:
            if not damaged:
                damaged.append(1)
                u.notes.append(f"Part of {name}'s Windows settings (NTUSER.DAT) is damaged, so some "
                               "settings were skipped. Files are unaffected.")
            return default

    def look_for(what: str, fn, default):
        """Damaged settings of one program mustn't stop everything else from being found."""
        try:
            return fn()
        except Exception as e:
            u.notes.append(f"{name}'s {what} couldn't be read ({e}), so they were skipped.")
            return default

    win_profile = f"{drive.system_drive}:\\Users\\{name}"
    env = {"USERPROFILE": win_profile, "HOMEDRIVE": f"{drive.system_drive}:", "HOMEPATH": f"\\Users\\{name}"}
    try:
        onedrive = reg(lambda: ntuser.value("Environment", "OneDrive"))
        if isinstance(onedrive, str):
            env["ONEDRIVE"] = onedrive
        env.setdefault("APPDATA", win_profile + "\\AppData\\Roaming")
        env.setdefault("LOCALAPPDATA", win_profile + "\\AppData\\Local")

        # -- folders (following redirection, e.g. Documents moved into OneDrive)
        def shell_folders():
            k = ntuser.key("Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\User Shell Folders")
            return {n.lower(): v for n, v in k.value_map().items()} if k else {}
        usf = reg(shell_folders, {}) or {}
        for cat, (value, default) in SHELL_FOLDERS.items():
            winpath = usf.get(value.lower())
            if not isinstance(winpath, str) or not winpath:
                winpath = f"{win_profile}\\{default}"
            shown = drive.expand(winpath, env)
            local = drive.to_local(winpath, env)
            note = ""
            blocked = drive.blocked(winpath, env)
            if blocked:
                local, note = None, ONEDRIVE_BLOCKED
            elif local is None:
                m = re.match(r"^([A-Za-z]):", shown)
                if m and m.group(1).upper() != drive.system_drive:
                    note = f"This folder is on drive {m.group(1).upper()}:, which isn't part of this Windows partition."
                else:
                    note = "This folder doesn't exist."
            u.folders[cat] = Folder(category=cat, path=local, windows_path=shown, note=note, blocked=blocked)

        od_win = env.get("ONEDRIVE") or f"{win_profile}\\OneDrive"
        od_local = drive.to_local(od_win, env)
        od_blocked = drive.blocked(od_win, env)
        u.folders["onedrive"] = Folder(category="onedrive", path=od_local if od_local and os.path.isdir(od_local) else None,
                                       windows_path=drive.expand(od_win, env), blocked=od_blocked,
                                       note=ONEDRIVE_BLOCKED if od_blocked else "" if od_local else "No OneDrive folder on this PC.")
        # don't count redirected folders twice: they're copied under their own category
        if od_local:
            u.folders["onedrive"].exclude = [f.path for c, f in u.folders.items()
                                             if c != "onedrive" and f.path and f.path.startswith(od_local.rstrip("/") + "/")]
        if with_sizes:
            for cat, f in u.folders.items():
                if f.path:
                    progress(f"Measuring {name}'s {cat}")
                    f.stats = tree_stats(f.path, f.exclude)
        u.other = _other_folders(u, drive, with_sizes, progress)

        # -- settings
        s = UserSettings()
        wp = reg(lambda: ntuser.value("Control Panel\\Desktop", "Wallpaper"))
        wp_local = drive.to_local(wp, env) if isinstance(wp, str) and wp else None
        if wp_local and os.path.isfile(wp_local):
            s.wallpaper = wp_local
        light = reg(lambda: ntuser.value("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", "AppsUseLightTheme"))
        if isinstance(light, int):
            s.dark_mode = light == 0

        def keyboard():
            preload = ntuser.key("Keyboard Layout\\Preload")
            subst = ntuser.key("Keyboard Layout\\Substitutes")
            subs = {k.lower(): v for k, v in (subst.value_map().items() if subst else []) if isinstance(v, str)}
            if not preload:
                return []
            ordered = sorted(preload.value_map().items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 99)
            return [subs.get(str(v).lower(), str(v)) for _, v in ordered if isinstance(v, str)]
        s.keyboard_klids = reg(keyboard, []) or []
        s.keyboard_xkb = klids_to_xkb(s.keyboard_klids)
        loc = reg(lambda: ntuser.value("Control Panel\\International", "LocaleName"))
        s.locale = loc if isinstance(loc, str) else None
        if not s.wallpaper:
            tw = find_ci(profile, "AppData/Roaming/Microsoft/Windows/Themes/TranscodedWallpaper")
            if tw and os.path.isfile(tw) and os.path.getsize(tw) > 0:
                s.wallpaper = tw
        u.settings = s

        # -- fonts the user installed for themselves (not Windows' own fonts)
        fonts_dir = find_ci(profile, "AppData/Local/Microsoft/Windows/Fonts")
        if fonts_dir and os.path.isdir(fonts_dir):
            for fn in sorted(os.listdir(fonts_dir)):
                p = os.path.join(fonts_dir, fn)
                if fn.lower().endswith(FONT_EXTS) and os.path.isfile(p):
                    u.fonts.append(FontFile(name=fn, path=p, size=os.path.getsize(p)))

        # -- browsers
        progress(f"Looking for {name}'s browsers")
        u.browsers = look_for("browsers", lambda: browsers.scan_windows_profiles(profile, with_sizes), [])

        # -- Steam
        steam_path = reg(lambda: ntuser.value("Software\\Valve\\Steam", "SteamPath"))
        steam_dir = drive.to_local(steam_path.replace("/", "\\"), env) if isinstance(steam_path, str) else None
        if not steam_dir:
            steam_dir = find_ci(drive.root, "Program Files (x86)/Steam")
        if steam_dir:
            progress("Looking for Steam games")
            u.steam = look_for("Steam games", lambda: steam.scan_games(
                steam_dir, lambda p: drive.to_local(p, env), sizes=with_sizes), [])

        # -- apps
        try:
            u.apps = apps_mod.collect(software, ntuser)
        except READ_ERRORS:
            u.notes.append("The list of installed programs is damaged, so the app list may be incomplete.")
            u.apps = reg(lambda: apps_mod.collect(None, ntuser), []) or []
    finally:
        if ntuser:
            ntuser.close()
    return u


def _loose_stats(folder: str) -> Stats:
    s = Stats()
    try:
        entries = list(os.scandir(folder))
    except OSError:
        s.unreadable += 1
        return s
    for e in entries:
        try:
            st = os.lstat(e.path)
        except OSError:
            s.unreadable += 1
            continue
        if stat.S_ISREG(st.st_mode) and not LOOSE_SKIP.match(e.name) and not is_junk(e.name, False):
            s.files += 1
            s.bytes += st.st_size
            s.largest = max(s.largest, st.st_size)
    return s


def _other_folders(u: WindowsUser, drive: WindowsDrive, with_sizes: bool, progress: Progress) -> List[OtherFolder]:
    """Folders with files in them that no other category brings, so that nobody
    finds out after erasing Windows that C:\\Projects was never copied."""
    taken = [f.path for f in u.folders.values() if f.path]
    out: List[OtherFolder] = []

    def add(where: str, folder: str, windows_folder: str, name: str, suggested: bool) -> None:
        path = os.path.join(folder, name)
        if any(path == t or path.startswith(t + "/") for t in taken):
            return
        exclude = [t for t in taken if t.startswith(path + "/")]
        progress(f"Looking at {windows_folder}\\{name}")
        stats = tree_stats(path, exclude)
        if stats.files or stats.online_only or stats.blocked or stats.unreadable:
            out.append(OtherFolder(id=f"{where}:{name}", name=name, path=path, windows_path=f"{windows_folder}\\{name}",
                                   suggested=suggested, stats=stats, exclude=exclude))

    def look(where: str, folder: str, windows_folder: str, skip: set, unticked: set) -> None:
        try:
            names = sorted(os.listdir(folder), key=str.lower)
        except OSError:
            return
        loose = _loose_stats(folder)
        if loose.files:
            out.append(OtherFolder(id=f"{where}:*", name="Files in " + windows_folder, path=folder, loose=True,
                                   windows_path=windows_folder, stats=loose))
        for name in names:
            low = name.lower()
            path = os.path.join(folder, name)
            if low in skip or low.startswith("$"):
                continue
            try:
                if not stat.S_ISDIR(os.lstat(path).st_mode):
                    continue
            except OSError as e:
                u.notes.append(f"{windows_folder}\\{name} can't be read ({e.strerror or e}), so it can't be copied.")
                continue
            if where == "profile" and low.startswith("onedrive") and u.folders["onedrive"].path == path:
                continue
            add(where, folder, windows_folder, name, low not in unticked and (not low.startswith(".") or low in DOT_KEEP))

    if with_sizes:
        look("profile", u.profile, f"{drive.system_drive}:\\Users\\{u.name}", PROFILE_SKIP, PROFILE_UNTICKED)
        look("drive", drive.root, f"{drive.system_drive}:", DRIVE_SKIP, DRIVE_UNTICKED)
        users = find_ci(drive.root, "Users")
        if users and os.path.isdir(os.path.join(users, "Public")):
            add("shared", users, f"{drive.system_drive}:\\Users", "Public", True)
    return out


def scan(root: str, with_sizes: bool = True, progress: Optional[Progress] = None,
         wifi_dir: Optional[str] = None) -> Inventory:
    from .wifi import load_exports  # local import keeps module load light

    progress = progress or (lambda _m: None)
    root = os.path.abspath(root)
    inv = Inventory(kind="windows", root=root)
    if not is_windows_root(root):
        raise ValueError(f"{root} doesn't look like a Windows drive (no Windows\\System32\\config)")
    progress("Reading Windows' settings")
    cfg = find_ci(root, "Windows/System32/config")
    software = _open_hive(find_ci(cfg, "SOFTWARE"), inv.warnings, "the SOFTWARE registry hive")
    system = _open_hive(find_ci(cfg, "SYSTEM"), inv.warnings, "the SYSTEM registry hive")
    try:
        try:
            inv.windows = _windows_info(software, system, root)
        except READ_ERRORS:
            inv.warnings.append("Part of Windows' own settings is damaged, so the Windows version, "
                                "time zone and computer name may be missing.")
            inv.windows = _windows_info(None, None, root)
        drive = WindowsDrive(root, inv.windows.system_drive)
        if inv.windows.hibernated:
            inv.warnings.append("Windows was hibernated or shut down with Fast Startup, so it's only safe to read. "
                                "That's all Switchover does, but recent changes may be missing. "
                                "For a clean copy, start Windows and choose Restart, or run the Get Ready helper.")
        if onedrive_blocked(root):
            inv.warnings.append("OneDrive's files on this drive can't be read, because Linux opened it with an older NTFS "
                                "driver (ntfs-3g). They will NOT be copied, even the ones that are on this PC. To fix it, "
                                "eject the Windows drive in your file manager and let Switchover open it, or copy "
                                "those files to another folder in Windows first.")
        for name, local, sid in _profiles(software, drive):
            inv.users.append(_user(name, local, sid, drive, software, inv.warnings, with_sizes, progress))
        if not inv.users:
            inv.warnings.append("No user accounts were found on this Windows drive.")
    finally:
        for h in (software, system):
            if h:
                h.close()
    inv.wifi = load_exports(wifi_dir)
    return inv
