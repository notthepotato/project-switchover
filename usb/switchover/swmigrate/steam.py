# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Find installed Steam games so they can be copied instead of re-downloaded."""

from __future__ import annotations

import os
import re
from typing import Callable, Dict, List, Optional

from .fsutil import find_ci, tree_stats
from .model import SteamGame

# Steamworks Common Redistributables: Steam reinstalls it itself.
SKIP_APPIDS = {"228980"}


def parse_vdf(text: str) -> Dict:
    """Minimal Valve KeyValues parser ("key" "value" and "key" { ... })."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    pos = 0

    def unescape(s: str) -> str:
        return s.replace('\\"', '"').replace("\\\\", "\\")

    def parse_block() -> Dict:
        nonlocal pos
        out: Dict = {}
        while pos < len(tokens):
            s, brace = tokens[pos]
            pos += 1
            if brace == "}":
                return out
            if brace == "{":
                continue  # stray brace; ignore
            key = unescape(s)
            if pos >= len(tokens):
                break
            s2, brace2 = tokens[pos]
            pos += 1
            if brace2 == "{":
                out[key] = parse_block()
            elif brace2 == "}":
                return out
            else:
                out[key] = unescape(s2)
        return out

    return parse_block()


def _read(path: str) -> Dict:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return parse_vdf(f.read())
    except OSError:
        return {}


def library_paths(steam_dir: str, to_local: Callable[[str], Optional[str]]) -> List[str]:
    libs = [steam_dir]
    vdf = find_ci(steam_dir, "steamapps", "libraryfolders.vdf")
    data = _read(vdf) if vdf else {}
    folders = data.get("libraryfolders") or data.get("LibraryFolders") or {}
    for v in folders.values():
        p = v.get("path") if isinstance(v, dict) else (v if isinstance(v, str) and ("\\" in v or ":" in v) else None)
        if not p:
            continue
        local = to_local(p)
        if local and os.path.isdir(local) and os.path.realpath(local) not in {os.path.realpath(x) for x in libs}:
            libs.append(local)
    return libs


def scan_games(steam_dir: Optional[str], to_local: Callable[[str], Optional[str]],
               sizes: bool = True) -> List[SteamGame]:
    if not steam_dir or not os.path.isdir(steam_dir):
        return []
    games: List[SteamGame] = []
    seen = set()
    for lib in library_paths(steam_dir, to_local):
        apps_dir = find_ci(lib, "steamapps")
        if not apps_dir:
            continue
        for name in sorted(os.listdir(apps_dir)):
            m = re.match(r"appmanifest_(\d+)\.acf$", name, re.IGNORECASE)
            if not m:
                continue
            data = _read(os.path.join(apps_dir, name)).get("AppState", {})
            appid = str(data.get("appid") or m.group(1))
            installdir = data.get("installdir", "")
            if appid in SKIP_APPIDS or appid in seen or not installdir:
                continue
            game_dir = find_ci(apps_dir, "common", installdir)
            if not game_dir or not os.path.isdir(game_dir):
                continue
            seen.add(appid)
            size = tree_stats(game_dir).bytes if sizes else int(data.get("SizeOnDisk") or 0)
            games.append(SteamGame(appid=appid, name=data.get("name", installdir), installdir=installdir,
                                   manifest=os.path.join(apps_dir, name), game_dir=game_dir, size=size))
    return games
