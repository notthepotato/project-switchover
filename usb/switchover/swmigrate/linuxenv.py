# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""The Linux side: where things go, and applying settings on KDE or GNOME."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .maps import split_xkb

Runner = Callable[[Sequence[str]], Tuple[int, str]]

XDG_KEYS = {
    "desktop": ("XDG_DESKTOP_DIR", "Desktop"),
    "documents": ("XDG_DOCUMENTS_DIR", "Documents"),
    "downloads": ("XDG_DOWNLOAD_DIR", "Downloads"),
    "music": ("XDG_MUSIC_DIR", "Music"),
    "pictures": ("XDG_PICTURES_DIR", "Pictures"),
    "videos": ("XDG_VIDEOS_DIR", "Videos"),
}


def default_runner(cmd: Sequence[str]) -> Tuple[int, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        return 127, f"{cmd[0]} isn't installed"
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def xdg_dirs(home: str) -> Dict[str, str]:
    """The user's Desktop/Documents/... folders (they're translated on
    non-English systems, so read user-dirs.dirs instead of guessing)."""
    found: Dict[str, str] = {}
    cfg = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "user-dirs.dirs")
    values: Dict[str, str] = {}
    try:
        with open(cfg, encoding="utf-8") as f:
            for line in f:
                m = re.match(r'^\s*(XDG_\w+_DIR)\s*=\s*"(.*)"\s*$', line)
                if m:
                    values[m.group(1)] = m.group(2).replace("$HOME", home)
    except OSError:
        pass
    for cat, (key, default) in XDG_KEYS.items():
        p = values.get(key)
        # XDG sets unused dirs to $HOME itself; never dump files straight into home
        if not p or os.path.normpath(p) == os.path.normpath(home):
            p = os.path.join(home, default)
        found[cat] = p
    return found


def detect_desktop() -> str:
    d = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()
    if "kde" in d or "plasma" in d:
        return "kde"
    if "gnome" in d or "ubuntu" in d or "unity" in d:
        return "gnome"
    return "other"


def is_live_session(cmdline: str = "/proc/cmdline", casper_mark: str = "/run/.casper-boot") -> bool:
    # Newer Ubuntu and Kubuntu ISOs don't say "boot=casper" any more, but casper leaves a mark
    if os.path.exists(casper_mark):
        return True
    try:
        with open(cmdline, encoding="utf-8") as f:
            cmd = f.read()
    except OSError:
        return False
    return any(s in cmd for s in ("boot=casper", "boot=live", "rd.live.image", "iso-scan/filename="))


def which_first(*names: str) -> Optional[str]:
    for n in names:
        if shutil.which(n):
            return n
    return None


class SettingsApplier:
    """Applies settings to the current desktop session. Each method returns
    (ok, message) and never raises, so one failure doesn't stop the rest."""

    def __init__(self, desktop: Optional[str] = None, run: Runner = default_runner,
                 which: Callable[..., Optional[str]] = which_first,
                 zoneinfo_dir: str = "/usr/share/zoneinfo") -> None:
        self.desktop = desktop or detect_desktop()
        self.run = run
        self.which = which
        self.zoneinfo_dir = zoneinfo_dir

    def _do(self, cmd: List[str], ok_msg: str) -> Tuple[bool, str]:
        code, out = self.run(cmd)
        if code == 0:
            return True, ok_msg
        first = (out or "").strip().splitlines()[0] if (out or "").strip() else f"exit code {code}"
        return False, f"{cmd[0]} failed: {first}"

    def wallpaper(self, path: str) -> Tuple[bool, str]:
        if self.desktop == "kde":
            tool = self.which("plasma-apply-wallpaperimage")
            if tool:
                return self._do([tool, path], "Wallpaper set")
        if self.desktop == "gnome" and self.which("gsettings"):
            uri = "file://" + path
            ok1 = self._do(["gsettings", "set", "org.gnome.desktop.background", "picture-uri", uri], "")
            self._do(["gsettings", "set", "org.gnome.desktop.background", "picture-uri-dark", uri], "")
            return (True, "Wallpaper set") if ok1[0] else ok1
        return False, f"Couldn't set the wallpaper automatically; it's saved at {path}"

    def dark_mode(self, dark: bool) -> Tuple[bool, str]:
        word = "dark" if dark else "light"
        if self.desktop == "kde":
            tool = self.which("plasma-apply-colorscheme")
            if tool:
                return self._do([tool, "BreezeDark" if dark else "BreezeLight"], f"Switched to {word} mode")
        if self.desktop == "gnome" and self.which("gsettings"):
            return self._do(["gsettings", "set", "org.gnome.desktop.interface", "color-scheme",
                             "prefer-dark" if dark else "default"], f"Switched to {word} mode")
        return False, f"Couldn't switch to {word} mode automatically"

    def timezone(self, zone: Optional[str]) -> Tuple[bool, str]:
        if not zone:
            return False, "Windows' time zone isn't in our list; set it in System Settings"
        if not os.path.exists(os.path.join(self.zoneinfo_dir, zone)):
            return False, f"Time zone {zone} isn't known on this system"
        if not self.which("timedatectl"):
            return False, "timedatectl isn't available"
        return self._do(["timedatectl", "set-timezone", zone], f"Time zone set to {zone}")

    def keyboard(self, layouts: List[str]) -> Tuple[bool, str]:
        if not layouts:
            return False, "No keyboard layouts to set"
        pairs = [split_xkb(x) for x in layouts]
        names = ", ".join(layouts)
        if self.desktop == "kde":
            tool = self.which("kwriteconfig6", "kwriteconfig5")
            if tool:
                lay = ",".join(p[0] for p in pairs)
                var = ",".join(p[1] for p in pairs)
                ok = True
                msgs = []
                for key, val in (("LayoutList", lay), ("VariantList", var), ("Use", "true")):
                    r = self._do([tool, "--file", "kxkbrc", "--group", "Layout", "--key", key, val], "")
                    ok &= r[0]
                    if not r[0]:
                        msgs.append(r[1])
                return (True, f"Keyboard layouts set to {names} (takes effect after you log in again)") if ok else (False, "; ".join(msgs))
        if self.desktop == "gnome" and self.which("gsettings"):
            items = ", ".join(f"('xkb', '{l}+{v}')" if v else f"('xkb', '{l}')" for l, v in pairs)
            return self._do(["gsettings", "set", "org.gnome.desktop.input-sources", "sources", f"[{items}]"],
                            f"Keyboard layouts set to {names}")
        return False, f"Set your keyboard layouts ({names}) in System Settings"

    def refresh_fonts(self) -> Tuple[bool, str]:
        if not self.which("fc-cache"):
            return False, "fc-cache isn't available; fonts appear after you log in again"
        return self._do(["fc-cache", "-f"], "Fonts installed")


def guess_image_ext(path: str) -> str:
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return ".jpg"
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"BM"):
        return ".bmp"
    return ".jpg"
