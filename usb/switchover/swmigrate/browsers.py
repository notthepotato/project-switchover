# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Browser profiles: find them on Windows, bring them to Linux.

Firefox profiles are cross-platform: the whole profile moves (bookmarks,
history, saved passwords, extensions, settings).

Chrome, Edge, Brave, Vivaldi, Opera and Chromium encrypt cookies and saved
passwords with a Windows-only key, so we bring what's portable: bookmarks
and history. Bookmarks are also exported as an HTML file that any browser
can import. Passwords come from the export the Get Ready helper asks for.
"""

from __future__ import annotations

import configparser
import html
import io
import json
import os
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple

from .fsutil import find_ci, tree_stats
from .model import BrowserProfile

# browser -> path of its "User Data" folder relative to the Windows profile
CHROMIUM_WINDOWS = {
    "chrome": "AppData/Local/Google/Chrome/User Data",
    "edge": "AppData/Local/Microsoft/Edge/User Data",
    "brave": "AppData/Local/BraveSoftware/Brave-Browser/User Data",
    "vivaldi": "AppData/Local/Vivaldi/User Data",
    "chromium": "AppData/Local/Chromium/User Data",
}
OPERA_WINDOWS = {
    "opera": "AppData/Roaming/Opera Software/Opera Stable",
    "operagx": "AppData/Roaming/Opera Software/Opera GX Stable",
}
FIREFOX_WINDOWS = "AppData/Roaming/Mozilla/Firefox"

# browser -> its config folder on Linux (native packages / Flathub)
CHROMIUM_LINUX = {
    "chrome": [".config/google-chrome", ".var/app/com.google.Chrome/config/google-chrome"],
    "edge": [".config/microsoft-edge", ".var/app/com.microsoft.Edge/config/microsoft-edge"],
    "brave": [".config/BraveSoftware/Brave-Browser", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser"],
    "vivaldi": [".config/vivaldi", ".var/app/com.vivaldi.Vivaldi/config/vivaldi"],
    "chromium": [".config/chromium", "snap/chromium/common/chromium"],
    "opera": [".config/opera", ".var/app/com.opera.Opera/config/opera"],
}
NICE = {"firefox": "Firefox", "chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave",
        "vivaldi": "Vivaldi", "chromium": "Chromium", "opera": "Opera", "operagx": "Opera GX"}

# Portable files in a Chromium profile (the rest is caches or Windows-encrypted)
CHROMIUM_PORTABLE = ["Bookmarks", "History", "Favicons", "Top Sites", "Shortcuts"]
# Never copy these out of a Firefox profile
FIREFOX_SKIP = {"parent.lock", "lock", ".parentlock", "compatibility.ini"}


# -- finding profiles on Windows ---------------------------------------------------

def _count_bookmarks(path: Optional[str]) -> int:
    if not path:
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return 0
    n = 0
    stack = list((data.get("roots") or {}).values())
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("type") == "url":
            n += 1
        stack.extend(node.get("children") or [])
    return n


def _chromium_profiles(browser: str, user_data: str) -> List[BrowserProfile]:
    names: Dict[str, str] = {}
    ls = find_ci(user_data, "Local State")
    if ls:
        try:
            with open(ls, encoding="utf-8") as f:
                cache = json.load(f).get("profile", {}).get("info_cache", {})
            names = {k: (v.get("name") or k) for k, v in cache.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass
    out = []
    for d in sorted(os.listdir(user_data)):
        p = os.path.join(user_data, d)
        if not os.path.isdir(p) or not (d == "Default" or d.startswith("Profile ")):
            continue
        bm = find_ci(p, "Bookmarks")
        hist = find_ci(p, "History")
        if not bm and not hist:
            continue
        size = sum(os.path.getsize(x) for x in (find_ci(p, n) for n in CHROMIUM_PORTABLE) if x and os.path.isfile(x))
        out.append(BrowserProfile(id=f"{browser}:{d}", browser=browser, family="chromium",
                                  name=names.get(d, d), path=p, dirname=d,
                                  bookmarks=_count_bookmarks(bm)))
        out[-1].stats.bytes = size
        out[-1].stats.files = sum(1 for n in CHROMIUM_PORTABLE if find_ci(p, n))
    return out


def _firefox_profiles(ff_dir: str, with_sizes: bool) -> List[BrowserProfile]:
    ini = find_ci(ff_dir, "profiles.ini")
    if not ini:
        return []
    cp = configparser.RawConfigParser(strict=False)
    try:
        with open(ini, encoding="utf-8", errors="replace") as f:
            cp.read_file(f)
    except (OSError, configparser.Error):
        return []
    out = []
    for sec in cp.sections():
        if not sec.lower().startswith("profile"):
            continue
        rel = cp.get(sec, "Path", fallback="")
        if not rel:
            continue
        if cp.get(sec, "IsRelative", fallback="1") == "1":
            path = find_ci(ff_dir, rel)
        else:
            path = None  # absolute Windows path elsewhere; rare
        if not path or not os.path.isdir(path):
            continue
        if not (find_ci(path, "places.sqlite") or find_ci(path, "prefs.js")):
            continue
        dirname = os.path.basename(path)
        bp = BrowserProfile(id=f"firefox:{dirname}", browser="firefox", family="firefox",
                            name=cp.get(sec, "Name", fallback=dirname), path=path, dirname=dirname)
        if with_sizes:
            bp.stats = tree_stats(path)
        out.append(bp)
    return out


def scan_windows_profiles(profile_dir: str, with_sizes: bool = True) -> List[BrowserProfile]:
    found: List[BrowserProfile] = []
    ff = find_ci(profile_dir, FIREFOX_WINDOWS)
    if ff:
        found += _firefox_profiles(ff, with_sizes)
    for browser, rel in CHROMIUM_WINDOWS.items():
        ud = find_ci(profile_dir, rel)
        if ud and os.path.isdir(ud):
            found += _chromium_profiles(browser, ud)
    for browser, rel in OPERA_WINDOWS.items():
        top = find_ci(profile_dir, rel)
        # Newer versions keep the profile in a Default folder, older ones right here.
        path = next((p for p in (find_ci(top, "Default"), top)
                     if p and os.path.isdir(p) and (find_ci(p, "Bookmarks") or find_ci(p, "History"))), None)
        if not path:
            continue
        dirname = os.path.basename(top)
        bp = BrowserProfile(id=f"{browser}:{dirname}", browser=browser, family="chromium", name=NICE[browser],
                            path=path, dirname=dirname, bookmarks=_count_bookmarks(find_ci(path, "Bookmarks")))
        files = [x for x in (find_ci(path, n) for n in CHROMIUM_PORTABLE) if x and os.path.isfile(x)]
        bp.stats.bytes = sum(os.path.getsize(x) for x in files)
        bp.stats.files = len(files)
        found.append(bp)
    return found


# -- bookmarks as HTML (imports into any browser) ---------------------------------

def _webkit_to_unix(ts) -> int:
    try:
        v = int(ts)
    except (TypeError, ValueError):
        return 0
    return max(0, v // 1_000_000 - 11_644_473_600) if v else 0


def chromium_bookmarks_html(bookmarks_json: Dict, title: str = "Bookmarks") -> str:
    e = html.escape
    out = io.StringIO()
    out.write("<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"
              "<META HTTP-EQUIV=\"Content-Type\" CONTENT=\"text/html; charset=UTF-8\">\n"
              f"<TITLE>{e(title)}</TITLE>\n<H1>{e(title)}</H1>\n<DL><p>\n")

    def walk(node: Dict, depth: int) -> None:
        pad = "    " * depth
        if node.get("type") == "url":
            add = _webkit_to_unix(node.get("date_added"))
            out.write(f'{pad}<DT><A HREF="{e(node.get("url", ""))}" ADD_DATE="{add}">{e(node.get("name", ""))}</A>\n')
        elif node.get("type") == "folder" or "children" in node:
            add = _webkit_to_unix(node.get("date_added"))
            out.write(f'{pad}<DT><H3 ADD_DATE="{add}">{e(node.get("name", ""))}</H3>\n{pad}<DL><p>\n')
            for c in node.get("children") or []:
                walk(c, depth + 1)
            out.write(f"{pad}</DL><p>\n")

    roots = bookmarks_json.get("roots") or {}
    for key in ("bookmark_bar", "other", "synced"):
        node = roots.get(key)
        if isinstance(node, dict) and node.get("children"):
            walk(node, 1)
    out.write("</DL><p>\n")
    return out.getvalue()


# -- putting profiles in place on Linux ------------------------------------------

def firefox_linux_base(home: str) -> str:
    """Kubuntu ships Firefox as a snap, which keeps profiles somewhere else."""
    snap = os.path.join(home, "snap", "firefox", "common", ".mozilla", "firefox")
    if os.path.isdir(os.path.dirname(snap)) or os.path.exists("/snap/bin/firefox"):
        return snap
    # Since version 147 a new Firefox keeps its profiles in .config, but goes on using .mozilla where that
    # exists. Making a new .mozilla would hide the profile somebody already has.
    flatpak = os.path.join(home, ".var", "app", "org.mozilla.firefox")
    usual = os.path.join(home, ".mozilla", "firefox")
    for base in (usual, os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "mozilla", "firefox"),
                 os.path.join(flatpak, ".mozilla", "firefox"), os.path.join(flatpak, "config", "mozilla", "firefox")):
        if os.path.exists(os.path.join(base, "profiles.ini")):
            return base
    return usual


def firefox_running() -> bool:
    try:
        r = subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), "firefox"], capture_output=True)
        return r.returncode == 0
    except OSError:
        return False


def register_firefox_profile(base: str, profile_dirname: str, display_name: str) -> None:
    """Add the copied profile to profiles.ini and make it the one Firefox opens."""
    os.makedirs(base, exist_ok=True)
    ini_path = os.path.join(base, "profiles.ini")
    installs_path = os.path.join(base, "installs.ini")
    for p in (ini_path, installs_path):
        backup = f"{p}.before-switchover"
        if os.path.exists(p) and not os.path.exists(backup):
            shutil.copy2(p, backup)  # one backup of the original, not one per run

    cp = configparser.RawConfigParser(strict=False)
    cp.optionxform = str  # keep key case (Firefox expects Name, Path, ...)
    if os.path.exists(ini_path):
        with open(ini_path, encoding="utf-8", errors="replace") as f:
            cp.read_file(f)
    rel = profile_dirname
    existing = [s for s in cp.sections() if s.startswith("Profile")]
    section = next((s for s in existing if cp.get(s, "Path", fallback="") == rel), None)
    if section is None:
        n = 0
        while f"Profile{n}" in cp.sections():
            n += 1
        section = f"Profile{n}"
        cp.add_section(section)
    for s in existing:
        if cp.has_option(s, "Default"):
            cp.remove_option(s, "Default")
    cp.set(section, "Name", display_name)
    cp.set(section, "IsRelative", "1")
    cp.set(section, "Path", rel)
    cp.set(section, "Default", "1")
    if not cp.has_section("General"):
        cp.add_section("General")
    cp.set("General", "StartWithLastProfile", "1")
    if not cp.has_option("General", "Version"):
        cp.set("General", "Version", "2")
    for s in cp.sections():       # per-install defaults also live here
        if s.startswith("Install"):
            cp.set(s, "Default", rel)
    with open(ini_path, "w", encoding="utf-8") as f:
        cp.write(f, space_around_delimiters=False)

    if os.path.exists(installs_path):
        ic = configparser.RawConfigParser(strict=False)
        ic.optionxform = str
        with open(installs_path, encoding="utf-8", errors="replace") as f:
            ic.read_file(f)
        for s in ic.sections():
            ic.set(s, "Default", rel)
        with open(installs_path, "w", encoding="utf-8") as f:
            ic.write(f, space_around_delimiters=False)


def register_chromium_profile(base: str, dirname: str, display_name: str) -> None:
    """Chrome and its relatives only show the profiles listed in "Local State": without this, a profile
    called "Profile 1" would be ignored. Only for a browser that has never been started here."""
    path = os.path.join(base, "Local State")
    state: Dict = {}
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        pass
    profile = state.setdefault("profile", {})
    profile.setdefault("info_cache", {}).setdefault(dirname, {"name": display_name})
    profile.setdefault("last_used", dirname)
    os.makedirs(base, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)


def chromium_linux_profile_dir(browser: str, home: str, dirname: str) -> Tuple[str, bool]:
    """Where a Chromium-family profile goes on Linux, and whether it's safe to
    fill (only if the browser hasn't been started here yet)."""
    candidates = [os.path.join(home, c) for c in CHROMIUM_LINUX.get(browser, [])]
    base = next((c for c in candidates if os.path.isdir(c)), candidates[0] if candidates else None)
    if base is None:
        return "", False
    # Opera keeps its single profile directly in its config folder
    target = base if browser == "opera" else os.path.join(base, dirname)
    # Every profile gets a Preferences file the first time it's opened. Bookmarks without one are ours,
    # from a run that was stopped.
    try:
        used = any(os.path.exists(os.path.join(base, d, "Preferences")) for d in ["."] + os.listdir(base))
    except OSError:
        used = False
    return target, not used
