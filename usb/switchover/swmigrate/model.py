# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""What a scan finds, and what the user picked. All JSON-friendly."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional

# Order matters: it's the order shown in the UI and run during migration.
FOLDER_CATEGORIES = ["desktop", "documents", "downloads", "music", "pictures", "videos", "onedrive"]
CATEGORIES = FOLDER_CATEGORIES + ["other", "browsers", "settings", "fonts", "wifi", "apps", "steam"]
DEFAULT_OFF = {"steam"}

LABELS = {
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "music": "Music",
    "pictures": "Pictures",
    "videos": "Videos",
    "onedrive": "OneDrive (files stored on this PC)",
    "other": "Other folders",
    "browsers": "Browser data",
    "settings": "Wallpaper, dark mode, time zone, keyboard",
    "fonts": "Fonts you installed",
    "wifi": "Wi-Fi networks",
    "apps": "Your apps (a list with Linux versions to install)",
    "steam": "Steam games",
}


@dataclass
class Stats:
    files: int = 0
    bytes: int = 0
    online_only: int = 0      # cloud placeholders that aren't on this PC
    skipped: int = 0          # junk we never copy (desktop.ini, shortcuts, ...)
    unreadable: int = 0       # folders or files that couldn't be opened (permissions, disk errors)
    blocked: int = 0          # OneDrive files or folders the NTFS driver in use can't open
    links: int = 0            # links to other places, which aren't followed
    largest: int = 0          # size of the biggest file


@dataclass
class Folder:
    category: str
    path: Optional[str]           # absolute path on this machine, or None
    windows_path: str = ""        # where Windows had it, e.g. C:\Users\A\Documents
    stats: Stats = field(default_factory=Stats)
    note: str = ""
    exclude: List[str] = field(default_factory=list)  # absolute paths to leave out
    blocked: bool = False         # it's there, but the NTFS driver in use can't open it


@dataclass
class OtherFolder:
    """A folder outside the usual ones, e.g. C:\\Projects or C:\\Users\\A\\Saved Games."""
    id: str                       # where it is: "profile:Projects", "drive:Projects"
    name: str                     # its own name
    path: str                     # absolute path on this machine
    windows_path: str = ""
    loose: bool = False           # only the files directly in it, not its folders
    suggested: bool = True        # ticked unless the user says otherwise
    stats: Stats = field(default_factory=Stats)
    exclude: List[str] = field(default_factory=list)


@dataclass
class BrowserProfile:
    id: str                       # unique, e.g. "chrome:Default"
    browser: str                  # firefox, chrome, edge, brave, vivaldi, chromium, opera
    family: str                   # firefox or chromium
    name: str                     # profile name shown to the user
    path: str
    dirname: str = ""             # folder name of the profile
    bookmarks: int = 0
    stats: Stats = field(default_factory=Stats)


@dataclass
class FontFile:
    name: str
    path: str
    size: int = 0


@dataclass
class SteamGame:
    appid: str
    name: str
    installdir: str
    manifest: str                 # path to appmanifest_<id>.acf
    game_dir: str                 # path to steamapps/common/<installdir>
    size: int = 0


@dataclass
class UserSettings:
    wallpaper: Optional[str] = None
    dark_mode: Optional[bool] = None
    keyboard_klids: List[str] = field(default_factory=list)
    keyboard_xkb: List[str] = field(default_factory=list)
    locale: Optional[str] = None
    timezone_windows: Optional[str] = None
    timezone: Optional[str] = None


@dataclass
class App:
    name: str
    version: str = ""
    publisher: str = ""
    scope: str = "machine"        # machine or user
    status: str = "unknown"       # see data/app-map.json
    linux_name: str = ""
    flatpak: str = ""
    apt: str = ""
    url: str = ""
    note: str = ""
    alternatives: List[Dict[str, str]] = field(default_factory=list)


@dataclass
class WifiProfile:
    name: str
    ssid: str
    auth: str = ""
    encryption: str = ""
    key: Optional[str] = None
    hidden: bool = False
    source: str = ""              # the exported XML file
    supported: bool = True
    note: str = ""


@dataclass
class WindowsUser:
    name: str
    profile: str                  # absolute path of C:\Users\<name> on this machine
    sid: str = ""
    folders: Dict[str, Folder] = field(default_factory=dict)
    other: List[OtherFolder] = field(default_factory=list)
    browsers: List[BrowserProfile] = field(default_factory=list)
    fonts: List[FontFile] = field(default_factory=list)
    settings: UserSettings = field(default_factory=UserSettings)
    steam: List[SteamGame] = field(default_factory=list)
    apps: List[App] = field(default_factory=list)   # this user's apps + machine-wide apps
    notes: List[str] = field(default_factory=list)


@dataclass
class WindowsInfo:
    product: str = ""
    version: str = ""
    build: str = ""
    computer_name: str = ""
    system_drive: str = "C"
    timezone_windows: Optional[str] = None
    timezone: Optional[str] = None
    fast_startup: Optional[bool] = None
    hibernated: bool = False
    rtc_is_utc: Optional[bool] = None


@dataclass
class Inventory:
    kind: str                     # "windows" or "bundle"
    root: str
    windows: WindowsInfo = field(default_factory=WindowsInfo)
    users: List[WindowsUser] = field(default_factory=list)
    wifi: List[WifiProfile] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def user(self, name: Optional[str]) -> WindowsUser:
        if not self.users:
            raise LookupError("no Windows user accounts were found")
        if name is None:
            if len(self.users) == 1:
                return self.users[0]
            raise LookupError("pick a user: " + ", ".join(u.name for u in self.users))
        for u in self.users:
            if u.name.lower() == name.lower():
                return u
        raise LookupError(f"no Windows user called {name!r}")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Selection:
    user: Optional[str] = None
    categories: List[str] = field(default_factory=lambda: [c for c in CATEGORIES if c not in DEFAULT_OFF])
    other: Optional[List[str]] = None      # ids of other folders; None = the suggested ones
    browsers: Optional[List[str]] = None   # profile ids; None = all
    wifi: Optional[List[str]] = None       # profile names; None = all
    steam: Optional[List[str]] = None      # appids; None = all
    apps: Optional[List[str]] = None       # app names to put in the install script; None = all
    apply_settings: bool = True
    delete_wifi_export: bool = False
    check: bool = True                     # read a bundle back afterwards and compare

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Selection":
        known = {f.name for f in fields(cls)}
        sel = cls(**{k: v for k, v in (d or {}).items() if k in known})
        bad = [c for c in sel.categories if c not in CATEGORIES]
        if bad:
            raise ValueError("unknown categories: " + ", ".join(bad))
        return sel


# -- rebuilding dataclasses from JSON (bundles) --------------------------------

def _build(cls, d):
    if d is None:
        return None
    kwargs = {}
    for f in fields(cls):
        if f.name not in d:
            continue
        v = d[f.name]
        kwargs[f.name] = v
    return cls(**kwargs)


def inventory_from_dict(d: Dict[str, Any]) -> Inventory:
    inv = Inventory(kind=d["kind"], root=d["root"])
    inv.windows = _build(WindowsInfo, d.get("windows") or {})
    inv.warnings = list(d.get("warnings") or [])
    inv.wifi = [_build(WifiProfile, w) for w in d.get("wifi") or []]
    for ud in d.get("users") or []:
        u = WindowsUser(name=ud["name"], profile=ud["profile"], sid=ud.get("sid", ""))
        for cat, fd in (ud.get("folders") or {}).items():
            f = _build(Folder, fd)
            f.stats = _build(Stats, fd.get("stats") or {})
            u.folders[cat] = f
        for od in ud.get("other") or []:
            o = _build(OtherFolder, od)
            o.stats = _build(Stats, od.get("stats") or {})
            u.other.append(o)
        for bd in ud.get("browsers") or []:
            b = _build(BrowserProfile, bd)
            b.stats = _build(Stats, bd.get("stats") or {})
            u.browsers.append(b)
        u.fonts = [_build(FontFile, x) for x in ud.get("fonts") or []]
        u.settings = _build(UserSettings, ud.get("settings") or {})
        u.steam = [_build(SteamGame, x) for x in ud.get("steam") or []]
        u.apps = [_build(App, x) for x in ud.get("apps") or []]
        u.notes = list(ud.get("notes") or [])
        inv.users.append(u)
    return inv
