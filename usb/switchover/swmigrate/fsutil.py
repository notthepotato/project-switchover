# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""File helpers shared by the scanner and the copier."""

from __future__ import annotations

import os
from typing import Callable, Iterable, Iterator, Optional, Set, Tuple

from .model import Stats

# Never copied: Windows-only clutter and Office lock files.
SKIP_NAMES = {
    "desktop.ini", "thumbs.db", "ehthumbs.db", "ehthumbs_vista.db",
    "$recycle.bin", "system volume information", ".ds_store",
}
SKIP_SUFFIXES = (".lnk",)      # Windows shortcuts don't work on Linux

# Cloud "online-only" placeholders (OneDrive Files On-Demand) take no disk
# space. Tiny files can legitimately take no clusters on NTFS (stored in the
# file table), so only flag bigger ones.
PLACEHOLDER_MIN_SIZE = 4096


def is_junk(name: str, is_dir: bool) -> bool:
    low = name.lower()
    if low in SKIP_NAMES:
        return True
    if not is_dir and (name.startswith("~$") or low.endswith(SKIP_SUFFIXES)):
        return True
    return False


def looks_online_only(st: os.stat_result) -> bool:
    blocks = getattr(st, "st_blocks", None)
    return blocks == 0 and st.st_size >= PLACEHOLDER_MIN_SIZE


def find_ci(base: Optional[str], *parts: str) -> Optional[str]:
    """Resolve a path under base case-insensitively, like Windows would.
    Returns the real path or None. Parts may contain backslashes."""
    if not base:
        return None
    cur = base
    flat = []
    for p in parts:
        flat.extend(x for x in p.replace("\\", "/").split("/") if x and x != ".")
    for part in flat:
        cand = os.path.join(cur, part)
        if os.path.lexists(cand):
            cur = cand
            continue
        try:
            names = os.listdir(cur)
        except OSError:
            return None
        low = part.lower()
        match = next((n for n in names if n.lower() == low), None)
        if match is None:
            return None
        cur = os.path.join(cur, match)
    return cur


def walk_files(root: str, exclude: Iterable[str] = (),
               on_error: Optional[Callable[[str, OSError], None]] = None) -> Iterator[Tuple[str, str, os.stat_result, str]]:
    """Yield (abs_path, rel_path, stat, kind) for every file under root.

    kind is "file", "junk" or "online". Symlinks and junctions are never
    followed (Windows profiles are full of junction loops). Folders and files
    that can't be opened go to on_error, so nothing is skipped silently."""
    excl: Set[str] = {os.path.normpath(e) for e in exclude}
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError as e:
            if on_error:
                on_error(d, e)
            continue
        with it:
            for e in it:
                p = e.path
                if os.path.normpath(p) in excl:
                    continue
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if is_junk(e.name, True):
                            continue
                        stack.append(p)
                        continue
                    if not e.is_file(follow_symlinks=False):
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError as err:
                    if on_error:
                        on_error(p, err)
                    continue
                rel = os.path.relpath(p, root)
                if is_junk(e.name, False):
                    kind = "junk"
                elif looks_online_only(st):
                    kind = "online"
                else:
                    kind = "file"
                yield p, rel, st, kind


def tree_stats(root: Optional[str], exclude: Iterable[str] = ()) -> Stats:
    s = Stats()
    if not root or not os.path.isdir(root):
        return s
    def bad(_path: str, _err: OSError) -> None:
        s.unreadable += 1
    for _p, _r, st, kind in walk_files(root, exclude, bad):
        if kind == "file":
            s.files += 1
            s.bytes += st.st_size
        elif kind == "online":
            s.online_only += 1
        else:
            s.skipped += 1
    return s


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def is_within(path: str, parent: str) -> bool:
    path = os.path.realpath(path)
    parent = os.path.realpath(parent)
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)
