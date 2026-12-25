# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""File helpers shared by the scanner and the copier."""

from __future__ import annotations

import ctypes
import os
import re
import stat as stat_mod
from typing import Callable, Iterable, Iterator, Optional, Set, Tuple

from .model import Stats

# Never copied: Windows-only clutter and Office lock files.
SKIP_NAMES = {
    "desktop.ini", "thumbs.db", "ehthumbs.db", "ehthumbs_vista.db",
    "$recycle.bin", "system volume information", ".ds_store",
}
SKIP_SUFFIXES = (".lnk",)      # Windows shortcuts don't work on Linux
# What the copier calls a file it's still writing. One is left in a bundle when its drive is unplugged.
UNFINISHED = re.compile(r"^\.switchover-[0-9a-f]{12}\.part$")

# Cloud "online-only" placeholders (OneDrive Files On-Demand) take no disk
# space. Tiny files can legitimately take no clusters on NTFS (stored in the
# file table), so those need a closer look.
PLACEHOLDER_MIN_SIZE = 4096
# Windows marks files whose contents are still in the cloud (offline, recall on
# open, recall on data access). Linux's NTFS drivers show these attributes.
CLOUD_ATTRIBUTES = 0x1000 | 0x40000 | 0x400000

# Links Windows makes for old programs ("My Music" in Documents, and so on, in
# any language): they lead to folders that are copied anyway.
USUAL_LINK = re.compile(r"(^|[/\\])(Users|Documents and Settings)([/\\][^/\\]+([/\\](Music|Pictures|Videos|Documents|Desktop|Downloads|"
                        r"Favorites|AppData|OneDrive[^/\\\\]*)([/\\].*)?)?)?[/\\]?$", re.IGNORECASE)


def is_junk(name: str, is_dir: bool) -> bool:
    low = name.lower()
    if low in SKIP_NAMES:
        return True
    if not is_dir and (name.startswith("~$") or low.endswith(SKIP_SUFFIXES) or UNFINISHED.match(name)):
        return True
    return False


def windows_attributes(path: str) -> Optional[int]:
    try:
        raw = os.getxattr(path, "system.ntfs_attrib_be", follow_symlinks=False)
    except (OSError, AttributeError):
        return None
    return int.from_bytes(raw, "big") if len(raw) == 4 else None


def looks_online_only(path: str, st: os.stat_result) -> bool:
    """Is this file only in the cloud? Copying it would give a file full of zeros."""
    blocks = getattr(st, "st_blocks", None)
    if blocks is None or st.st_size == 0 or blocks * 512 >= st.st_size:
        return False  # its contents are here
    attrs = windows_attributes(path)
    if attrs is not None and attrs & CLOUD_ATTRIBUTES:
        return True
    if blocks:
        return False
    if st.st_size >= PLACEHOLDER_MIN_SIZE:
        return True
    try:
        with open(path, "rb") as f:
            return not any(f.read(PLACEHOLDER_MIN_SIZE))
    except OSError:
        return False  # copying it will report the problem


def link_kind(path: str) -> str:
    """What Linux shows as a symlink on a Windows drive:
    "blocked"  a file or folder this NTFS driver can't open. With ntfs-3g that's
               everything in OneDrive, even files that are fully on this PC.
    "usual"    one of Windows' own compatibility links
    "link"     a link somebody made to another place"""
    try:
        target = os.readlink(path)
    except OSError:
        return "blocked"
    if target.lower().startswith("unsupported reparse"):
        return "blocked"
    full = os.path.normpath(os.path.join(os.path.dirname(path), target))
    return "usual" if USUAL_LINK.search(target) or USUAL_LINK.search(full) else "link"


def onedrive_blocked(windows_root: str) -> bool:
    """Is this drive opened with a driver that can't read OneDrive's files?"""
    users = find_ci(windows_root, "Users")
    try:
        profiles = [e.path for e in os.scandir(users)] if users else []
    except OSError:
        return False
    for profile in profiles:
        try:
            names = [n for n in os.listdir(profile) if n.lower().startswith("onedrive")]
        except OSError:
            continue
        for name in names:
            top = os.path.join(profile, name)
            if os.path.islink(top):
                if link_kind(top) == "blocked":
                    return True
                continue
            looked = 0
            for d, folders, files in os.walk(top):
                for n in folders + files:
                    p = os.path.join(d, n)
                    if os.path.islink(p) and link_kind(p) == "blocked":
                        return True
                looked += 1 + len(files)
                if looked > 500:
                    break
    return False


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

    kind is "file", "junk", "online" (only in the cloud), "blocked" (this
    driver can't open it) or "link". Symlinks and junctions are never followed
    (Windows profiles are full of junction loops). Folders and files that can't
    be opened go to on_error, so nothing is skipped silently."""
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
            while True:
                try:
                    e = next(it, None)
                except OSError as err:     # a failing drive can stop in the middle of a folder
                    if on_error:
                        on_error(d, err)
                    break
                if e is None:
                    break
                p = e.path
                if os.path.normpath(p) in excl:
                    continue
                try:
                    # Not e.is_symlink(): some versions of the ntfs3 driver list
                    # junctions as plain folders, and only stat tells the truth.
                    st = os.lstat(p)
                    if stat_mod.S_ISLNK(st.st_mode):
                        kind = link_kind(p)
                        if kind != "usual" and not is_junk(e.name, False):
                            yield p, os.path.relpath(p, root), st, kind
                        continue
                    if stat_mod.S_ISDIR(st.st_mode):
                        if is_junk(e.name, True):
                            continue
                        stack.append(p)
                        continue
                    if not stat_mod.S_ISREG(st.st_mode):
                        continue
                except OSError as err:
                    if on_error:
                        on_error(p, err)
                    continue
                rel = os.path.relpath(p, root)
                if is_junk(e.name, False):
                    kind = "junk"
                elif looks_online_only(p, st):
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
            s.largest = max(s.largest, st.st_size)
        elif kind == "online":
            s.online_only += 1
        elif kind == "blocked":
            s.blocked += 1
        elif kind == "link":
            s.links += 1
        else:
            s.skipped += 1
    return s


def _mount_of(path: str) -> Tuple[str, str]:
    """(type, device) of the file system path is (or will be) on. Empty if unknown."""
    path = os.path.realpath(path)
    best, fstype, device = "", "", ""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                left, _, right = line.partition(" - ")
                fields = left.split()
                if len(fields) < 5 or not right:
                    continue
                mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
                if (path == mp or path.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
                    best, (fstype, device) = mp, right.split()[:2]
    except OSError:
        return "", ""
    return fstype, device


def filesystem_type(path: str) -> str:
    """The type of the file system path is (or will be) on, e.g. "vfat". "" if unknown."""
    return _mount_of(path)[0]


def physical_disks(path: str, sys_block: str = "/sys/class/block") -> Set[str]:
    """The names of the disks path is on, e.g. {"nvme0n1"}, also through BitLocker.
    Empty if unknown."""
    device = _mount_of(path)[1]
    if not device.startswith("/dev/"):
        return set()
    found: Set[str] = set()
    todo = [os.path.basename(os.path.realpath(device))]
    while todo:
        folder = os.path.realpath(os.path.join(sys_block, todo.pop()))
        try:
            below = os.listdir(os.path.join(folder, "slaves"))
        except OSError:
            below = []
        if below:
            todo += below
        elif os.path.exists(os.path.join(folder, "partition")):
            found.add(os.path.basename(os.path.dirname(folder)))
        elif os.path.isdir(folder):
            found.add(os.path.basename(folder))
    return found


class Flusher:
    """Makes sure what was copied is really on the drive, not just in memory.

    Linux keeps gigabytes of writes in memory and trickles them out to a slow
    USB drive long after a copy looks finished. Open this before writing: the
    kernel only reports write errors that happened after that."""

    def __init__(self, folder: str) -> None:
        self.fd = -1
        while folder and not os.path.isdir(folder):
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
        try:
            self.fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        except OSError:
            pass

    def flush(self) -> None:
        """Blocks until everything is written. Raises OSError if some of it couldn't be."""
        try:
            syncfs = ctypes.CDLL(None, use_errno=True).syncfs
        except (OSError, AttributeError):
            os.sync()
            return
        if self.fd < 0:
            os.sync()
        elif syncfs(self.fd) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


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
