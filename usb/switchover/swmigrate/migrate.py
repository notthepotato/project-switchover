# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Copy what the user picked, into their Linux home or into a bundle.

Rules this module never breaks:
  * nothing is written to the Windows drive (it's mounted read-only anyway)
  * nothing in the destination is ever overwritten; a different file with the
    same name is kept and ours is saved as "name (from Windows).ext"
  * running it again resumes: files that are already there are skipped
  * nothing is left out silently: what couldn't be copied is counted and listed
  * it's only done when everything is really on the drive, not just in memory.
    A bundle is then read back and compared with what was read from Windows
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import __version__, apps as apps_mod, browsers, wifi as wifi_mod
from .disks import is_read_only_mount
from .fsutil import Flusher, filesystem_type, human, is_junk, is_within, physical_disks, plural, walk_files
from .linuxenv import SettingsApplier, guess_image_ext, is_live_session, xdg_dirs
from .model import (CATEGORIES, FOLDER_CATEGORIES, LABELS, BrowserProfile, Inventory, OtherFolder, Selection,
                    SteamGame, Stats, WindowsUser, inventory_from_dict)
from .windows import LOOSE_SKIP

CHUNK = 1024 * 1024
FLUSH_EVERY = 256 * CHUNK      # so that "copied" on the progress bar means about that
BUNDLE_MANIFEST = "switchover-bundle.json"
BUNDLE_CHECKSUMS = "switchover-checksums.sha256"   # sha256sum -c can read it too
FAT32_MAX = 4 * 1024 ** 3 - 1
IN_MEMORY = ("overlay", "tmpfs", "ramfs", "aufs")   # file systems of a live session itself
OTHER_WHERE = {"profile": "", "drive": "Drive", "shared": "Shared"}
BUNDLE_FORMAT = "switchover-bundle"
HOME_MARGIN = 1024 ** 3        # keep 1 GB free in the Linux home
BUNDLE_MARGIN = 50 * 1024 ** 2
SAME_DISK = ("The bundle is on the same disk as Windows. If you choose \"Erase disk\" when you install Linux, the bundle "
             "is ERASED TOO. Use a USB drive instead.")


class Cancelled(Exception):
    pass


class DriveTrouble(Exception):
    """Nothing more can be written: the drive is full, read-only or gone."""


@dataclass
class Progress:
    phase: str = "idle"           # idle, running, checking, done, failed, cancelled
    step: str = ""
    current: str = ""
    total_bytes: int = 0
    done_bytes: int = 0
    total_files: int = 0
    done_files: int = 0
    copied: int = 0
    already_there: int = 0
    renamed: int = 0
    online_only: int = 0
    links: int = 0                # links to other places, not followed
    checked: int = 0              # files read back from the bundle and found intact
    verified: Optional[bool] = None   # None: not checked (or not to the end)
    error_count: int = 0
    errors: List[str] = field(default_factory=list)
    results: List[Dict[str, Any]] = field(default_factory=list)
    keep_windows: List[str] = field(default_factory=list)   # why this bundle alone isn't enough to erase Windows
    report_dir: str = ""
    log_path: str = ""
    started: float = 0.0
    finished: float = 0.0
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# -- destinations -----------------------------------------------------------------

class HomeTarget:
    kind = "home"

    def __init__(self, home: Optional[str] = None) -> None:
        self.home = os.path.abspath(home or os.path.expanduser("~"))
        self.dirs = xdg_dirs(self.home)
        self.report_dir = os.path.join(self.dirs["documents"], "Switchover")

    @property
    def root(self) -> str:
        return self.home

    def folder(self, user: str, cat: str) -> str:
        if cat == "onedrive":
            return os.path.join(self.home, "OneDrive")
        return self.dirs[cat]


    def other(self, user: str, where: str) -> str:
        return os.path.normpath(os.path.join(self.home, "From Windows", OTHER_WHERE[where]))


class BundleTarget:
    kind = "bundle"

    def __init__(self, root: str) -> None:
        self.root = os.path.abspath(root)
        self.report_dir = os.path.join(self.root, "reports")

    def user_dir(self, user: str) -> str:
        return os.path.join(self.root, "users", _safe(user))

    def folder(self, user: str, cat: str) -> str:
        return os.path.join(self.user_dir(user), "folders", cat)

    def other(self, user: str, where: str) -> str:
        return os.path.join(self.user_dir(user), "other", where)


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_. " else "_" for c in name).strip() or "user"


def _rel(path: Optional[str], root: str) -> Optional[str]:
    if not path:
        return path
    return os.path.relpath(path, root).replace(os.sep, "/")


# -- copying ------------------------------------------------------------------------

def _same(a: os.stat_result, dst: str) -> bool:
    try:
        b = os.stat(dst)
    except OSError:
        return False
    return b.st_size == a.st_size and abs(b.st_mtime - a.st_mtime) <= 2


NAME_MAX = 255  # bytes per file name on ext4/btrfs (NTFS allows 255 characters, which can be more)


def fit_name(name: str, extra: str = "") -> str:
    """name with `extra` inserted before the extension, shortened to fit Linux's
    255-byte limit. Shortened names get a short hash, so they stay unique and
    a rerun picks the same name."""
    stem, ext = os.path.splitext(name)
    if len(ext.encode("utf-8", "surrogateescape")) > 32:
        stem, ext = name, ""
    full = stem + extra + ext
    if len(full.encode("utf-8", "surrogateescape")) <= NAME_MAX:
        return full
    tag = "~" + hashlib.sha1(name.encode("utf-8", "surrogateescape")).hexdigest()[:6]
    budget = NAME_MAX - len((tag + extra + ext).encode("utf-8", "surrogateescape"))
    while len(stem.encode("utf-8", "surrogateescape")) > budget:
        stem = stem[:-1]
    return stem + tag + extra + ext


def _alt_name(dst: str, n: int) -> str:
    extra = " (from Windows)" if n == 1 else f" (from Windows {n})"
    return os.path.join(os.path.dirname(dst), fit_name(os.path.basename(dst), extra))


def _part_name(target: str) -> str:
    h = hashlib.sha1(target.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return os.path.join(os.path.dirname(target), f".switchover-{h}.part")


def safe_component(name: str) -> str:
    """A single file or folder name from a bundle or a Windows drive: never a path."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"unsafe name: {name!r}")
    return name


class Copier:
    def __init__(self, progress: Progress, log: Callable[[str], None], cancel: threading.Event) -> None:
        self.flusher: Optional[Flusher] = None
        self.checksums: Optional["Checksums"] = None
        self.root = ""                # where everything goes, to notice if that drive disappears
        self.root_dev = -1
        self._unflushed = 0
        self.p = progress
        self.log = log
        self.cancel = cancel
        self.online_examples: List[str] = []
        self.last_target = ""

    def _err(self, msg: str) -> None:
        self.p.error_count += 1
        if len(self.p.errors) < 200:
            self.p.errors.append(msg)
        self.log("ERROR " + msg)

    def copy_file(self, src: str, dst: str, st: os.stat_result) -> str:
        """Returns copied / same / renamed / error."""
        if self.cancel.is_set():
            raise Cancelled()
        target = dst
        self.last_target = dst
        if os.path.lexists(dst):
            if _same(st, dst):
                return self._already_there(src, dst, st)
            n = 1
            while os.path.lexists(_alt_name(dst, n)):
                if _same(st, _alt_name(dst, n)):
                    self.last_target = _alt_name(dst, n)
                    return self._already_there(src, self.last_target, st)
                n += 1
            self.last_target = target = _alt_name(dst, n)
        part = _part_name(target)
        before = self.p.done_bytes
        digest = hashlib.sha256() if self.checksums else None
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(src, "rb") as fi, open(part, "wb") as fo:
                while True:
                    if self.cancel.is_set():
                        raise Cancelled()
                    buf = fi.read(CHUNK)
                    if not buf:
                        break
                    fo.write(buf)
                    if digest:
                        digest.update(buf)
                    self.p.done_bytes += len(buf)
                    self._unflushed += len(buf)
                    if self.flusher and self._unflushed >= FLUSH_EVERY:
                        fo.flush()
                        self._unflushed = 0
                        self.flusher.flush()
            if os.path.getsize(part) != st.st_size:
                raise OSError(f"size mismatch after copy ({os.path.getsize(part)} != {st.st_size})")
            # The time first: stopped in between, a rerun would see a different file and keep both.
            os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(part, target)
        except Cancelled:
            _unlink(part)
            raise
        except OSError as e:
            _unlink(part)
            self._drive_ok(e)
            self.p.done_bytes = before + st.st_size   # keep the progress bar honest
            self._err(f"{src}: {e.strerror or e}")
            return "error"
        if self.checksums:
            self.checksums.add(target, digest.hexdigest())
        if target != dst:
            self.p.renamed += 1
            self.log(f"kept your existing {dst}; saved Windows' copy as {os.path.basename(target)}")
            return "renamed"
        self.p.copied += 1
        return "copied"

    def _drive_ok(self, e: OSError) -> None:
        """One bad file is skipped; a drive that can't take any more files isn't."""
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            raise DriveTrouble("The drive is full. Free up some space, then run it again: it picks up where it stopped.")
        if e.errno == errno.EROFS:
            raise DriveTrouble("The drive can't be written to. It may be failing, or its lock switch is on.")
        if self.root_dev != -1:
            try:
                here = os.stat(self.root).st_dev == self.root_dev
            except OSError:
                here = False
            if not here:
                raise DriveTrouble(f"The drive with {self.root} was disconnected. Plug it back in, then run it again: "
                                   "it picks up where it stopped.")

    def _already_there(self, src: str, dst: str, st: os.stat_result) -> str:
        if self.checksums and not self.checksums.has(dst):
            # Copied by a run that was cut off before it noted the checksum. Take it
            # from Windows' file, so that the check at the end still means something.
            try:
                self.checksums.add(dst, file_sha256(src, self.cancel))
            except OSError as e:
                self.p.done_bytes += st.st_size
                self._err(f"{src}: {e.strerror or e}")
                return "error"
        self.p.already_there += 1
        self.p.done_bytes += st.st_size
        return "same"

    def copy_loose(self, src: str, dst: str) -> Dict[str, int]:
        """Only the files directly in src."""
        counts = {"copied": 0, "same": 0, "renamed": 0, "error": 0, "online": 0}
        for name in sorted(os.listdir(src)):
            path = os.path.join(src, name)
            try:
                st = os.lstat(path)
            except OSError as e:
                counts["error"] += 1
                self._err(f"{path}: {e.strerror or e}")
                continue
            if not stat.S_ISREG(st.st_mode) or is_junk(name, False) or LOOSE_SKIP.match(name):
                continue
            self.p.current = name
            counts[self.copy_file(path, self.route(dst, name), st)] += 1
            self.p.done_files += 1
        return counts

    def copy_tree(self, src: str, dst: str, exclude: List[str] = (), skip_names: set = frozenset()) -> Dict[str, int]:
        counts = {"copied": 0, "same": 0, "renamed": 0, "error": 0, "online": 0}

        def unreadable(path: str, err: OSError) -> None:
            counts["error"] += 1
            self._err(f"{path}: couldn't open it ({err.strerror or err}), so it was skipped")
        for path, rel, st, kind in walk_files(src, exclude, unreadable):
            if os.path.basename(path).lower() in skip_names:
                continue
            if kind == "junk":
                continue
            if kind == "blocked":
                counts["error"] += 1
                self._err(f"{path}: not copied, because Linux's NTFS driver can't open it (it's in OneDrive)")
                continue
            if kind == "link":
                self.p.links += 1
                self.log(f"didn't follow the link {path} -> {_link_target(path)}")
                continue
            if kind == "online":
                counts["online"] += 1
                self.p.online_only += 1
                if len(self.online_examples) < 20:
                    self.online_examples.append(path)
                continue
            self.p.current = rel
            r = self.copy_file(path, self.route(dst, rel), st)
            counts[r] += 1
            self.p.done_files += 1
        return counts

    def route(self, dst_root: str, rel: str) -> str:
        """Where rel goes under dst_root: every name made to fit, and a folder
        name that's taken by a file gets "(from Windows)" instead of failing."""
        parts = [p for p in rel.split(os.sep) if p]
        cur = dst_root
        for comp in parts[:-1]:
            cand = os.path.join(cur, fit_name(comp))
            n = 1
            while os.path.lexists(cand) and not os.path.isdir(cand):
                cand = _alt_name(os.path.join(cur, comp), n)
                n += 1
            cur = cand
        return os.path.join(cur, fit_name(parts[-1]))

    def copy_one(self, src: str, dst: str) -> str:
        self.p.current = os.path.basename(src)
        try:
            st = os.stat(src)
        except OSError as e:
            self._err(f"{src}: {e.strerror or e}")
            return "error"
        r = self.copy_file(src, os.path.join(os.path.dirname(dst), fit_name(os.path.basename(dst))), st)
        self.p.done_files += 1
        return r


def _link_target(path: str) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return "?"


def file_sha256(path: str, cancel: Optional[threading.Event] = None, on_read: Optional[Callable[[int], None]] = None,
                from_drive: bool = False) -> str:
    """from_drive: make sure it's read from the drive, not from memory."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if from_drive and hasattr(os, "posix_fadvise"):
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            buf = f.read(CHUNK)
            if not buf:
                return h.hexdigest()
            h.update(buf)
            if on_read:
                on_read(len(buf))


class Checksums:
    """What every file in a bundle should be, in the format sha256sum uses."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.path = os.path.join(root, BUNDLE_CHECKSUMS)
        self.sums: Dict[str, str] = {}
        try:
            with open(self.path, encoding="utf-8", errors="surrogateescape") as f:
                for line in f:
                    m = re.match(r"^([0-9a-f]{64})  (.+)\n$", line)
                    if m:   # (a line cut short by pulling the plug doesn't match)
                        self.sums[m.group(2)] = m.group(1)
        except OSError:
            pass
        self._file = None

    def _key(self, path: str) -> str:
        return "./" + os.path.relpath(path, self.root).replace(os.sep, "/")

    def has(self, path: str) -> bool:
        return self._key(path) in self.sums

    def add(self, path: str, digest: str) -> None:
        if self._file is None:
            os.makedirs(self.root, exist_ok=True)
            self._file = open(self.path, "a", encoding="utf-8", errors="surrogateescape")
            if self._file.tell():
                self._file.write("\n")   # the last line may have been cut short
        self.sums[self._key(path)] = digest
        self._file.write(f"{digest}  {self._key(path)}\n")

    def finish(self) -> None:
        """One line per file that's there, however many runs it took."""
        self.close()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as f:
            for rel in sorted(self.sums):
                if os.path.lexists(os.path.join(self.root, rel)):
                    f.write(f"{self.sums[rel]}  {rel}\n")
        os.replace(tmp, self.path)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def check_bundle(root: str, progress: Progress, cancel: threading.Event) -> List[str]:
    """Reads every file in a bundle back from the drive and compares it with what
    was read from Windows. Returns what's wrong. Raises Cancelled if stopped."""
    sums = Checksums(root).sums
    if not sums:
        raise ValueError("This bundle has no checksums (it was made by an older Switchover), so it can't be checked.")
    sizes = {}
    problems: List[str] = []
    for rel in sums:
        try:
            sizes[rel] = os.path.getsize(os.path.join(root, rel))
        except OSError:
            problems.append(f"{rel[2:]}: missing")
    progress.done_bytes, progress.total_bytes = 0, sum(sizes.values())
    progress.done_files, progress.total_files, progress.checked = 0, len(sizes), 0

    def read(n: int) -> None:
        progress.done_bytes += n
    for rel in sizes:
        progress.current = os.path.basename(rel)
        try:
            if file_sha256(os.path.join(root, rel), cancel, read, from_drive=True) == sums[rel]:
                progress.checked += 1
            else:
                problems.append(f"{rel[2:]}: damaged (it isn't what was copied)")
        except OSError as e:
            problems.append(f"{rel[2:]}: {e.strerror or e}")
        progress.done_files += 1
    progress.verified = not problems
    return problems


def _unlink(p: str) -> None:
    try:
        os.unlink(p)
    except OSError:
        pass


# -- the migration -------------------------------------------------------------------

class Migration:
    def __init__(self, inv: Inventory, sel: Selection, target, applier: Optional[SettingsApplier] = None,
                 wifi_runner: Optional[Callable] = None, firefox_running: Callable[[], bool] = browsers.firefox_running,
                 live: Optional[bool] = None) -> None:
        self.inv = inv
        self.live = is_live_session() if live is None else live
        self.sel = sel
        self.user: WindowsUser = inv.user(sel.user)
        self.target = target
        self.applier = applier or SettingsApplier()
        self.wifi_runner = wifi_runner or wifi_mod.default_runner
        self.firefox_running = firefox_running
        self.progress = Progress()
        self.cancel = threading.Event()
        self._log_lines: List[str] = []
        self.copier = Copier(self.progress, self.log, self.cancel)
        # what an export writes into the bundle manifest (paths relative to the bundle)
        self._bundle_user: Optional[WindowsUser] = None
        self._bundle_before: Optional[Dict[str, Any]] = None   # the manifest of earlier exports to it
        self._wifi_done: List[Any] = []   # exports to delete once the bundle is safe

    # -- selection helpers
    def cats(self) -> List[str]:
        return [c for c in CATEGORIES if c in self.sel.categories]

    def other(self) -> List[OtherFolder]:
        return [o for o in self.user.other if (o.suggested if self.sel.other is None else o.id in self.sel.other)]

    def browsers(self) -> List[BrowserProfile]:
        return [b for b in self.user.browsers if self.sel.browsers is None or b.id in self.sel.browsers]

    def games(self) -> List[SteamGame]:
        return [g for g in self.user.steam if self.sel.steam is None or g.appid in self.sel.steam]

    def wifi(self):
        return [w for w in self.inv.wifi if self.sel.wifi is None or w.name in self.sel.wifi]

    def log(self, msg: str) -> None:
        self._log_lines.append(time.strftime("%H:%M:%S ") + msg)

    # -- planning
    def plan(self) -> Dict[str, Any]:
        items = []
        warnings: List[str] = []
        largest = 0
        for c in self.cats():
            b = f = 0
            if c in FOLDER_CATEGORIES:
                fo = self.user.folders.get(c)
                if not fo or not fo.path:
                    if fo and fo.note:
                        warnings.append(f"{LABELS[c]}: {fo.note}")
                    continue
                b, f = fo.stats.bytes, fo.stats.files
                largest = max(largest, fo.stats.largest)
                warnings += _left_out(LABELS[c], fo.stats)
            elif c == "other":
                others = self.other()
                b = sum(o.stats.bytes for o in others)
                f = sum(o.stats.files for o in others)
                largest = max([largest] + [o.stats.largest for o in others])
                for o in others:
                    warnings += _left_out(o.windows_path, o.stats)
            elif c == "browsers":
                bs = self.browsers()
                b = sum(x.stats.bytes for x in bs)
                f = sum(x.stats.files for x in bs)
            elif c == "fonts":
                b, f = sum(x.size for x in self.user.fonts), len(self.user.fonts)
            elif c == "steam":
                gs = self.games()
                b, f = sum(g.size for g in gs), len(gs)
            elif c == "settings" and self.user.settings.wallpaper and os.path.isfile(self.user.settings.wallpaper):
                b, f = os.path.getsize(self.user.settings.wallpaper), 1
            elif c == "wifi":
                f = len(self.wifi())
                if self.target.kind == "bundle" and f:
                    warnings.append("The bundle will hold your Wi-Fi passwords until you import it. Keep it somewhere safe.")
            items.append({"category": c, "label": LABELS[c], "bytes": b, "files": f})
        # Folders found but not picked: the last chance to notice before erasing Windows.
        picked = {o.id for o in self.other()} if "other" in self.sel.categories else set()
        left = [o for o in self.user.other if o.id not in picked]
        if left:
            shown = ", ".join(f"{o.windows_path} ({human(o.stats.bytes)})" for o in left[:8])
            warnings.append(f"Not picked, so not copied: {shown}" + (f" and {len(left) - 8} more." if len(left) > 8 else "."))
        total = sum(i["bytes"] for i in items)
        free = _free_space(self.target.root)
        margin = HOME_MARGIN if self.target.kind == "home" else BUNDLE_MARGIN
        problems = self._target_problems()
        enough = free is None or total + margin <= free
        there = 0
        if not enough and os.path.isdir(self.target.root):
            there = self._already_copied()   # picking up where an earlier run stopped
            enough = total - there + margin <= free
        if filesystem_type(self.target.root) == "vfat" and largest > FAT32_MAX:
            problems.append(f"The drive at {self.target.root} is formatted as FAT32, which can't hold files over 4 GB, "
                            f"and you have some (up to {human(largest)}). Format it as exFAT, or use another drive.")
        if not enough:
            problems.append(f"Not enough space: this needs {human(total - there)} plus {human(margin)} to spare, "
                            f"but only {human(free)} is free at {self.target.root}.")
        if self._same_disk():
            warnings.append(SAME_DISK)
        if self.inv.kind == "windows" and self.inv.windows.hibernated:
            warnings.append("Windows was hibernated or shut down with Fast Startup, so the newest changes may be missing.")
        return {"items": items, "total_bytes": total, "total_files": sum(i["files"] for i in items),
                "free_bytes": free, "ok": not problems, "problems": problems, "warnings": warnings,
                "target": {"kind": self.target.kind, "root": self.target.root,
                           "report_dir": self.target.report_dir}}

    def _same_disk(self) -> bool:
        """Is the bundle going on another partition of the disk Windows is on?"""
        return (self.target.kind == "bundle" and self.inv.kind == "windows"
                and bool(physical_disks(self.target.root) & physical_disks(self.inv.root)))

    def _keep_windows(self) -> List[str]:
        out = [SAME_DISK] if self._same_disk() else []
        manifest = _read_manifest(self.target.root) or {"inventory": {}}
        saved = {u.get("name") for u in manifest["inventory"].get("users") or []} - set(_unfinished(manifest))
        others = [u.name for u in self.inv.users if u.name not in saved]
        if self.inv.kind == "windows" and others:
            out.append(f"Not in this bundle yet: the Windows account{'' if len(others) == 1 else 's'} {', '.join(others)}. "
                       "To keep those files too, run Switchover again and save them to the same folder.")
        return out

    def _already_copied(self) -> int:
        """Bytes of the picked folders and games that an earlier run already copied."""
        trees = [(fo.path, self.target.folder(self.user.name, c), fo.exclude) for c in self.cats()
                 if c in FOLDER_CATEGORIES and (fo := self.user.folders.get(c)) and fo.path]
        if "other" in self.cats():
            trees += [(o.path, self._other_dst(o), o.exclude) for o in self.other() if not o.loose]
        if "steam" in self.cats():
            trees += [(g.game_dir, os.path.join(self._steam_dir(), "steamapps", "common", fit_name(g.installdir)), [])
                      for g in self.games()]
        done = 0
        for src, dst, exclude in trees:
            if not os.path.isdir(dst):
                continue
            for _path, rel, st, kind in walk_files(src, exclude):
                if kind == "file":
                    first = self.copier.route(dst, rel)
                    if _same(st, first) or _same(st, _alt_name(first, 1)):
                        done += st.st_size
        return done

    def _target_problems(self) -> List[str]:
        problems = []
        root = self.target.root
        if self.target.kind == "home" and self.live:
            problems.append("This is a live session: its home folder only exists in memory and is wiped "
                            "when you restart. Save a bundle to a USB drive instead, or install Linux first "
                            "and run Switchover there.")
        if is_within(root, self.inv.root):
            problems.append("The destination is inside the Windows drive. Pick somewhere else.")
        elif self.target.kind == "bundle":
            probe = _existing_parent(root)
            if probe and self.live and filesystem_type(probe) in IN_MEMORY:
                problems.append(f"{probe} isn't on a drive: in a live session it only exists in memory, and is wiped "
                                "when you restart. Open a USB drive in the file manager, and use its folder.")
            elif probe and is_read_only_mount(probe):
                problems.append(f"The drive at {probe} is open read-only. Eject it, plug it in again and open it in the "
                                "file manager. If that doesn't help, have Windows check it for errors.")
            elif probe and not os.access(probe, os.W_OK):
                problems.append(f"{probe} can't be written to. If the bundle should go on another drive, open that "
                                "in the file manager first.")
            try:
                # only meaningful when Windows is its own mounted partition
                if probe and os.path.ismount(self.inv.root) and os.stat(probe).st_dev == os.stat(self.inv.root).st_dev:
                    problems.append("The bundle can't go on the Windows drive itself: it would be erased "
                                    "along with Windows. Use a USB drive or another disk.")
            except OSError:
                pass
            if os.path.isdir(root) and os.listdir(root) and not os.path.exists(os.path.join(root, BUNDLE_MANIFEST)):
                problems.append("That folder isn't empty. Pick an empty folder (or a new one) for the bundle.")
            before = _read_manifest(root)
            pc = ((before or {}).get("inventory") or {}).get("windows", {}).get("computer_name") or ""
            if pc and self.inv.windows.computer_name and pc != self.inv.windows.computer_name:
                problems.append(f"That bundle is from another PC ({pc}). Pick a new folder for this one.")
        return problems

    # -- running
    def run(self) -> Progress:
        p = self.progress
        plan = self.plan()
        p.started = time.time()
        p.report_dir = self.target.report_dir
        if not plan["ok"]:
            p.phase = "failed"
            p.message = " ".join(plan["problems"])
            return p
        p.phase = "running"
        p.total_bytes = plan["total_bytes"]
        p.total_files = plan["total_files"]
        self.log(f"Switchover {__version__}: {self.inv.kind} {self.inv.root} -> {self.target.kind} {self.target.root}")
        self.log(f"Windows user {self.user.name}; categories: {', '.join(self.cats())}")
        flusher = self.copier.flusher = Flusher(self.target.root)
        try:
            if self.target.kind == "bundle":
                # The bundle carries only what was picked; _do_* fill in their own parts.
                self._bundle_user = WindowsUser(name=self.user.name, profile="", sid=self.user.sid)
                self._bundle_before = _read_manifest(self.target.root)
                self._write_manifest(complete=False)
                self.copier.checksums = Checksums(self.target.root)
            else:
                os.makedirs(self.target.root, exist_ok=True)
            self.copier.root = self.target.root
            self.copier.root_dev = os.stat(self.target.root).st_dev
            for c in self.cats():
                p.step = LABELS[c]
                try:
                    errors_before = p.error_count
                    res = getattr(self, f"_do_{c}" if c not in FOLDER_CATEGORIES else "_do_folder")(c)
                    msg, ok = res if isinstance(res, tuple) else (res, True)
                    ok = ok and p.error_count == errors_before   # any failed file marks the category
                    if msg:
                        p.results.append({"category": c, "label": LABELS[c], "ok": ok, "message": msg})
                except (Cancelled, DriveTrouble):
                    raise
                except Exception as e:  # keep going with the other categories
                    self.log(f"ERROR in {c}: {e!r}")
                    p.error_count += 1
                    p.results.append({"category": c, "label": LABELS[c], "ok": False, "message": str(e)})
            if self.copier.online_examples:
                p.results.append({"category": "online", "label": "Online-only files", "ok": False,
                                  "message": f"{p.online_only} files were only in the cloud (OneDrive) and weren't on this PC. "
                                             "Get them from onedrive.com."})
            if p.links:
                p.results.append({"category": "links", "label": "Links", "ok": True,
                                  "message": f"{plural(p.links, 'link')} to other places weren't followed. They're listed in the log."})
            if self.target.kind == "bundle":
                self._write_manifest(complete=True)
                manifest = os.path.join(self.target.root, BUNDLE_MANIFEST)
                self.copier.checksums.add(manifest, file_sha256(manifest))
                self.copier.checksums.finish()
            p.current = ""
            p.step = "Writing the last of it to the drive (don't unplug it yet)"
            flusher.flush()
            if self.target.kind == "bundle":
                if self.sel.check:
                    self._check()
                p.keep_windows = self._keep_windows()
                if p.verified is not False:
                    self._delete_exports(self._wifi_done)
            p.phase = "done"
        except Cancelled:
            p.phase = "cancelled"
            p.message = "Stopped. Run it again any time: files already copied are skipped."
        except DriveTrouble as e:
            p.phase = "failed"
            p.message = str(e)
            self.log(f"STOPPED: {e}")
        except Exception as e:
            p.phase = "failed"
            p.message = f"Something went wrong: {e}"
            self.log(f"FAILED: {e!r}")
        finally:
            if self._bundle_user is not None and p.phase != "done":
                try:
                    self._write_manifest(complete=False)   # what did get copied can still be imported
                except OSError as e:
                    self.log(f"couldn't update the bundle's index: {e}")
            if self.copier.checksums:
                self.copier.checksums.close()
            p.finished = time.time()
            p.current = ""
            self._write_log()
            try:
                flusher.flush()   # the log, and what was copied before a stop
            except OSError as e:
                if p.phase == "done":
                    p.phase = "failed"
                    p.message = f"The drive reported an error while writing: {e.strerror or e}"
            flusher.close()
        return p

    def _check(self) -> None:
        p = self.progress
        p.phase = "checking"
        p.step = "Reading everything back to check it"
        copied = (p.done_files, p.total_files, p.done_bytes, p.total_bytes)
        try:
            problems = check_bundle(self.target.root, p, self.cancel)
        except Cancelled:
            self.log("the check was skipped")
            p.results.append({"category": "check", "label": "Check", "ok": True,
                              "message": "Skipped. Everything was copied, but not read back."})
            return
        finally:
            p.done_files, p.total_files, p.done_bytes, p.total_bytes = copied
        if not problems:
            p.results.append({"category": "check", "label": "Check", "ok": True,
                              "message": f"All {plural(p.checked, 'file')} read back from the drive are intact."})
            return
        for x in problems:
            self.copier._err("CHECK " + x)
        p.results.append({"category": "check", "label": "Check", "ok": False,
                          "message": f"{plural(len(problems), 'file')} in the bundle can't be trusted. The drive may be failing or "
                                     "fake. Don't erase Windows: save the bundle to a different drive."})
        self._forget_damaged(problems)

    def _forget_damaged(self, problems: List[str]) -> None:
        """Removes damaged copies, so that running it again copies them again
        instead of seeing them as already there."""
        for x in problems:
            rel = x.rsplit(": ", 1)[0]
            if rel == BUNDLE_MANIFEST:
                continue
            _unlink(os.path.join(self.target.root, rel))

    # -- categories
    def _do_folder(self, cat: str) -> Optional[str]:
        fo = self.user.folders.get(cat)
        if not fo or not fo.path:
            return None
        dst = self.target.folder(self.user.name, cat)
        self.log(f"{cat}: {fo.path} -> {dst}")
        if self._bundle_user is not None:   # before copying, so a stopped export can still be imported
            self._bundle_user.folders[cat] = replace(fo, path=_rel(dst, self.target.root), exclude=[])
        c = self.copier.copy_tree(fo.path, dst, fo.exclude)
        return _summary(c, dst)

    def _other_dst(self, o: OtherFolder) -> str:
        where = o.id.split(":", 1)[0]
        base = self.target.other(self.user.name, where if where in OTHER_WHERE else "profile")
        return os.path.join(base, "Loose files") if o.loose else os.path.join(base, fit_name(safe_component(o.name)))

    def _do_other(self, cat: str) -> Optional[str]:
        msgs = []
        for o in self.other():
            self.progress.step = o.windows_path or o.name
            dst = self._other_dst(o)
            self.log(f"other: {o.path} -> {dst}")
            if self._bundle_user is not None:
                self._bundle_user.other.append(replace(o, path=_rel(dst, self.target.root), suggested=True, exclude=[]))
            c = self.copier.copy_loose(o.path, dst) if o.loose else self.copier.copy_tree(o.path, dst, o.exclude)
            if self.target.kind == "home" and o.name.lower() in (".ssh", ".gnupg"):
                _make_private(dst)
            msgs.append(f"{o.windows_path or o.name}: {_summary(c, '')}")
        if not msgs:
            return None
        where = self.target.other(self.user.name, "profile")
        return "; ".join(msgs) + (f" → {where}" if self.target.kind == "home" else "")

    def _do_browsers(self, cat: str) -> Optional[str]:
        msgs = []
        for b in self.browsers():
            self.progress.step = f"{browsers.NICE.get(b.browser, b.browser)}: {b.name}"
            if b.family == "firefox":
                msgs.append(self._firefox(b))
            else:
                msgs.append(self._chromium(b))
        return " ".join(m for m in msgs if m) or "No browser profiles were picked."

    def _firefox(self, b: BrowserProfile) -> str:
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.user_dir(self.user.name), "browsers", _safe(b.id))
            self.copier.copy_tree(b.path, dst, skip_names=browsers.FIREFOX_SKIP)
            self._bundle_user.browsers.append(replace(b, path=_rel(dst, self.target.root)))
            return f"Firefox profile '{b.name}' saved."
        if self.firefox_running():
            raise RuntimeError("Firefox is open. Close it, then run Switchover again to bring your Firefox profile.")
        base = browsers.firefox_linux_base(self.target.home)
        base_name = safe_component(b.dirname)
        dirname = fit_name(base_name if base_name.endswith(".windows") else base_name + ".windows")
        dst = os.path.join(base, dirname)
        self.copier.copy_tree(b.path, dst, skip_names=browsers.FIREFOX_SKIP)
        browsers.register_firefox_profile(base, dirname, f"From Windows ({b.name})")
        return f"Firefox profile '{b.name}' moved over with bookmarks, history, passwords and add-ons, and set as your default."

    def _chromium(self, b: BrowserProfile) -> str:
        nice = browsers.NICE.get(b.browser, b.browser)
        files = [(n, p) for n, p in ((n, os.path.join(b.path, n)) for n in browsers.CHROMIUM_PORTABLE) if os.path.isfile(p)]
        html_name = f"Bookmarks - {nice} - {_safe(b.name)}.html"
        os.makedirs(self.target.report_dir, exist_ok=True)
        bm = os.path.join(b.path, "Bookmarks")
        if os.path.isfile(bm):
            try:
                with open(bm, encoding="utf-8") as f:
                    data = json.load(f)
                with open(os.path.join(self.target.report_dir, html_name), "w", encoding="utf-8") as f:
                    f.write(browsers.chromium_bookmarks_html(data, f"{nice} ({b.name})"))
            except (OSError, ValueError) as e:
                self.log(f"couldn't convert {bm}: {e}")
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.user_dir(self.user.name), "browsers", _safe(b.id))
            for n, p in files:
                self.copier.copy_one(p, os.path.join(dst, n))
            self._bundle_user.browsers.append(replace(b, path=_rel(dst, self.target.root)))
            return f"{nice} bookmarks and history saved."
        dst, safe = browsers.chromium_linux_profile_dir(b.browser, self.target.home, safe_component(b.dirname))
        if not dst:
            return (f"{nice} ({b.name}) doesn't run on Linux. Import '{html_name}' from Documents/Switchover "
                    "in the browser you'll use instead.")
        if safe:
            for n, p in files:
                self.copier.copy_one(p, os.path.join(dst, n))
            if b.browser != "opera":     # (it has just one profile)
                browsers.register_chromium_profile(os.path.dirname(dst), os.path.basename(dst), b.name)
            return (f"{nice} ({b.name}): bookmarks and history are ready for when you install {nice}. "
                    f"Saved passwords need the export from Windows.")
        return (f"{nice} has already been used here, so it was left alone. Import "
                f"'{html_name}' from Documents/Switchover in its bookmarks manager.")

    def _do_fonts(self, cat: str) -> Optional[str]:
        if not self.user.fonts:
            return None
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.user_dir(self.user.name), "fonts")
        else:
            dst = os.path.join(self.target.home, ".local", "share", "fonts", "From Windows")
        for fnt in self.user.fonts:
            safe_component(fnt.name)
            self.copier.copy_one(fnt.path, os.path.join(dst, fnt.name))
            if self._bundle_user is not None:
                self._bundle_user.fonts.append(type(fnt)(name=fnt.name, path=_rel(os.path.join(dst, fnt.name), self.target.root), size=fnt.size))
        if self.target.kind == "home":
            ok, msg = self.applier.refresh_fonts()
            n = plural(len(self.user.fonts), 'font')
            return f"{n} installed." if ok else f"{n} copied; {msg}"
        return f"{plural(len(self.user.fonts), 'font')} saved."

    def _do_settings(self, cat: str) -> Optional[str]:
        s = self.user.settings
        done: List[str] = []
        wp_dst = None
        if s.wallpaper and os.path.isfile(s.wallpaper):
            ext = guess_image_ext(s.wallpaper)
            if self.target.kind == "bundle":
                wp_dst = os.path.join(self.target.user_dir(self.user.name), "settings", "wallpaper" + ext)
            else:
                wp_dst = os.path.join(self.target.dirs["pictures"], "Wallpapers", "Windows wallpaper" + ext)
            if self.copier.copy_one(s.wallpaper, wp_dst) == "error":
                wp_dst = None
            else:
                wp_dst = self.copier.last_target
        if self.target.kind == "bundle":
            self._bundle_user.settings = replace(s, wallpaper=_rel(wp_dst, self.target.root) if wp_dst else None)
            return "Wallpaper and settings saved."
        if not self.sel.apply_settings:
            return "Settings weren't applied (you chose not to)." + (f" Wallpaper saved to {wp_dst}." if wp_dst else "")
        a = self.applier
        steps: List[Tuple[bool, str]] = []
        if wp_dst:
            steps.append(a.wallpaper(wp_dst))
        if s.dark_mode is not None:
            steps.append(a.dark_mode(s.dark_mode))
        if self.inv.windows.timezone or self.inv.windows.timezone_windows:
            steps.append(a.timezone(self.inv.windows.timezone))
        if s.keyboard_xkb:
            steps.append(a.keyboard(s.keyboard_xkb))
        for ok, msg in steps:
            self.log(("" if ok else "WARN ") + msg)
            done.append(msg if ok else f"Not done: {msg}")
        return (" · ".join(done) or "Nothing to apply."), all(ok for ok, _ in steps)

    def _do_wifi(self, cat: str) -> Optional[str]:
        profiles = self.wifi()
        if not profiles:
            return "No exported Wi-Fi networks were found. Run the Get Ready helper in Windows to export them."
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.root, "wifi")
            for w in profiles:
                self.copier.copy_one(w.source, os.path.join(dst, os.path.basename(w.source)))
                os.chmod(os.path.join(dst, os.path.basename(w.source)), stat.S_IRUSR | stat.S_IWUSR)
            if self.sel.delete_wifi_export:   # deleted at the end, once the bundle is safely written
                self._wifi_done = list(profiles)
            ok = sum(1 for w in profiles if w.supported)
            return f"{plural(len(profiles), 'Wi-Fi network')} saved; {ok} can be added when you import the bundle."
        results = wifi_mod.import_profiles(profiles, self.wifi_runner)
        added = [n for n, ok, _ in results if ok]
        by_reason: Dict[str, List[str]] = {}
        for n, ok, m in results:
            if not ok:
                by_reason.setdefault(m, []).append(n)
        failed = [f"{', '.join(names)} ({reason})" for reason, names in by_reason.items()]
        for n, ok, m in results:
            self.log(f"wifi {n}: {m}")
        if self.sel.delete_wifi_export:
            self._delete_exports([w for w in profiles if w.name in added])
        msg = f"{plural(len(added), 'Wi-Fi network')} added."
        if failed:
            msg += " Not added: " + "; ".join(failed)
        supported_failed = [n for n, ok, _ in results if not ok and any(w.name == n and w.supported for w in profiles)]
        return msg, not supported_failed

    def _delete_exports(self, profiles) -> None:
        for w in profiles:
            try:
                os.unlink(w.source)
                self.log(f"deleted exported Wi-Fi file {w.source}")
            except OSError as e:
                self.log(f"couldn't delete {w.source}: {e}")

    def _do_apps(self, cat: str) -> Optional[str]:
        shown = [a for a in self.user.apps if a.status != "ignore"]
        if self._bundle_user is not None:
            self._bundle_user.apps = list(self.user.apps)
        if not shown:
            return None
        os.makedirs(self.target.report_dir, exist_ok=True)
        report = os.path.join(self.target.report_dir, "Your Windows apps.html")
        with open(report, "w", encoding="utf-8") as f:
            f.write(apps_mod.report_html(shown))
        script = os.path.join(self.target.report_dir, "install-apps.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write(apps_mod.install_script(shown, self.sel.apps))
        os.chmod(script, 0o755)
        n = sum(1 for a in shown if apps_mod.installable(a) and (self.sel.apps is None or a.name in self.sel.apps))
        return f"{plural(len(shown), 'app')} listed in 'Your Windows apps.html'; install-apps.sh installs {n} of them."

    def _steam_dir(self) -> str:
        if self.target.kind == "bundle":
            return os.path.join(self.target.user_dir(self.user.name), "steam")
        return os.path.join(self.target.home, "SteamLibrary-from-Windows")

    def _do_steam(self, cat: str) -> Optional[str]:
        games = self.games()
        if not games:
            return None
        lib = self._steam_dir()
        apps_dir = os.path.join(lib, "steamapps")
        for g in games:
            self.progress.step = f"Steam: {g.name}"
            self.copier.copy_one(g.manifest, os.path.join(apps_dir, os.path.basename(g.manifest)))
            gdst = os.path.join(apps_dir, "common", fit_name(safe_component(g.installdir)))
            self.copier.copy_tree(g.game_dir, gdst)
            if self._bundle_user is not None:
                self._bundle_user.steam.append(SteamGame(
                    appid=g.appid, name=g.name, installdir=g.installdir, size=g.size,
                    manifest=_rel(os.path.join(apps_dir, os.path.basename(g.manifest)), self.target.root),
                    game_dir=_rel(gdst, self.target.root)))
        if self.target.kind == "home":
            with open(os.path.join(lib, "README.txt"), "w", encoding="utf-8") as f:
                f.write("Your Steam games from Windows.\n\n"
                        "In Steam: Settings > Storage > Add Drive, and pick this folder.\n"
                        "Steam finds the games here. For Windows-only games, turn on\n"
                        "Steam Play (Proton) in Settings > Compatibility.\n")
            return f"{plural(len(games), 'game')} copied to {lib}. In Steam, add that folder under Settings > Storage."
        return f"{plural(len(games), 'Steam game')} saved."

    # -- bundle manifest & log
    def _write_manifest(self, complete: bool) -> None:
        os.makedirs(self.target.root, exist_ok=True)
        win = self.inv.windows if "settings" in self.cats() else replace(
            self.inv.windows, timezone=None, timezone_windows=None)
        inv = Inventory(kind="bundle", root=".", windows=win,
                        users=[self._bundle_user] if self._bundle_user else [],
                        wifi=[replace(w, source=f"wifi/{os.path.basename(w.source)}") for w in self.wifi()]
                        if "wifi" in self.cats() else [])
        unfinished = [] if complete else [self.user.name]
        if self._bundle_before:
            # An earlier export into the same bundle: another account, or other categories.
            unfinished += [n for n in _unfinished(self._bundle_before) if n not in unfinished and
                           not (complete and n == self.user.name)]
            inv = _merge(inventory_from_dict(self._bundle_before["inventory"]), inv, self.cats())
        data = {"format": BUNDLE_FORMAT, "version": 1, "complete": not unfinished, "unfinished": unfinished,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"), "switchover": __version__,
                "inventory": inv.to_dict()}
        tmp = os.path.join(self.target.root, BUNDLE_MANIFEST + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, os.path.join(self.target.root, BUNDLE_MANIFEST))

    def _write_log(self) -> None:
        try:
            os.makedirs(self.target.report_dir, exist_ok=True)
            path = os.path.join(self.target.report_dir, "switchover-log.txt")
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(self._log_lines) + "\n\n")
            self.progress.log_path = path
        except OSError:
            pass


def _summary(c: Dict[str, int], dst: str) -> str:
    parts = [f"{c['copied']} copied"]
    if c["same"]:
        parts.append(f"{c['same']} already there")
    if c["renamed"]:
        parts.append(f"{c['renamed']} kept side by side")
    if c["online"]:
        parts.append(f"{c['online']} online-only skipped")
    if c["error"]:
        parts.append(f"{c['error']} failed")
    return ", ".join(parts) + (f" → {dst}" if dst else "")


def _left_out(what: str, s: Stats) -> List[str]:
    out = []
    if s.blocked:
        out.append(f"{what}: {plural(s.blocked, 'file or folder')} in OneDrive can't be opened with this NTFS driver "
                   "and will NOT be copied.")
    if s.unreadable:
        out.append(f"{what}: {s.unreadable} folders or files can't be read "
                   "(no permission) and will be skipped. They'll be listed when it's done.")
    if s.online_only:
        out.append(f"{what}: {s.online_only} files are online-only (in the cloud, not on this PC) and won't be copied.")
    return out


def _make_private(folder: str) -> None:
    """SSH and GPG refuse keys that other users of the PC could read."""
    for d, _folders, files in os.walk(folder):
        for path, mode in [(d, 0o700)] + [(os.path.join(d, f), 0o600) for f in files]:
            try:
                os.chmod(path, mode)
            except OSError:
                pass


def _existing_parent(path: str) -> Optional[str]:
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent
    return p


def _free_space(path: str) -> Optional[int]:
    p = _existing_parent(path)
    if not p:
        return None
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


# -- bundles as a source ---------------------------------------------------------------

def _read_manifest(root: str) -> Optional[Dict[str, Any]]:
    try:
        with open(os.path.join(root, BUNDLE_MANIFEST), encoding="utf-8") as f:
            data = json.load(f)
        return data if data.get("format") == BUNDLE_FORMAT and data.get("inventory") else None
    except (OSError, ValueError, AttributeError):
        return None


def _unfinished(manifest: Dict[str, Any]) -> List[str]:
    if "unfinished" in manifest:
        return list(manifest["unfinished"])
    if manifest.get("complete"):
        return []
    return [u.get("name", "") for u in manifest["inventory"].get("users") or []]


def _merge(old: Inventory, new: Inventory, cats: List[str]) -> Inventory:
    """new, plus whatever old has that this export didn't touch."""
    def join(before: list, after: list, key: str) -> list:
        have = {getattr(x, key) for x in after}
        return [x for x in before if getattr(x, key) not in have] + after
    if "settings" not in cats:
        new.windows = replace(new.windows, timezone=old.windows.timezone, timezone_windows=old.windows.timezone_windows)
    new.wifi = join(old.wifi, new.wifi, "source")
    for u in new.users:
        o = next((x for x in old.users if x.name == u.name), None)
        if o is None:
            continue
        u.folders = {**o.folders, **u.folders}
        u.other = join(o.other, u.other, "id")
        u.browsers = join(o.browsers, u.browsers, "id")
        u.fonts = join(o.fonts, u.fonts, "name")
        u.steam = join(o.steam, u.steam, "appid")
        if "apps" not in cats:
            u.apps = o.apps
        if "settings" not in cats:
            u.settings = o.settings
    new.users = join(old.users, new.users, "name")
    return new


def is_bundle(path: str) -> bool:
    return os.path.isfile(os.path.join(path, BUNDLE_MANIFEST))


def load_bundle(path: str) -> Inventory:
    path = os.path.abspath(path)
    with open(os.path.join(path, BUNDLE_MANIFEST), encoding="utf-8") as f:
        data = json.load(f)
    if data.get("format") != BUNDLE_FORMAT:
        raise ValueError("That folder isn't a Switchover bundle.")
    inv = inventory_from_dict(data["inventory"])
    inv.kind = "bundle"
    inv.root = path

    def absp(p: Optional[str]) -> Optional[str]:
        if not p:
            return p
        full = os.path.normpath(os.path.join(path, p))
        if not is_within(full, path):  # a bundle must never point outside itself
            raise ValueError(f"bad path in bundle: {p}")
        return full

    for u in inv.users:
        u.profile = path
        u.folders = {c: f for c, f in u.folders.items() if c in FOLDER_CATEGORIES}
        for f in u.folders.values():
            f.path = absp(f.path)
            f.exclude = []
        for name in ([b.dirname for b in u.browsers] + [x.name for x in u.fonts]
                     + [g.installdir for g in u.steam]):
            safe_component(name)
        for o in u.other:
            o.path = absp(o.path)
            o.exclude = []
            if not o.loose:
                safe_component(o.name)
        for b in u.browsers:
            b.path = absp(b.path)
        for fnt in u.fonts:
            fnt.path = absp(fnt.path)
        u.settings.wallpaper = absp(u.settings.wallpaper)
        for g in u.steam:
            g.manifest = absp(g.manifest)
            g.game_dir = absp(g.game_dir)
    for w in inv.wifi:
        w.source = absp(w.source)
    if not data.get("complete"):
        who = ", ".join(_unfinished(data))
        inv.warnings.append(f"This bundle wasn't finished{' for ' + who if who else ''} (the export was stopped or failed). "
                            "Some files may be missing.")
    return inv
