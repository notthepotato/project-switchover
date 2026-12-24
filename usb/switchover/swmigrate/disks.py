# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Find Windows partitions and open them read-only, without needing root.

Uses lsblk to list partitions and udisksctl (what the file manager uses) to
unlock BitLocker and mount. Every mount is read-only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .fsutil import onedrive_blocked
from .windows import is_windows_root

Runner = Callable[[Sequence[str]], Tuple[int, str]]
LSBLK_COLS = "NAME,PATH,FSTYPE,LABEL,UUID,SIZE,TYPE,MOUNTPOINTS,RM,MODEL,PKNAME"


def default_runner(cmd: Sequence[str]) -> Tuple[int, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout if r.returncode == 0 else (r.stderr or r.stdout)).strip()


@dataclass
class Partition:
    device: str
    size: int = 0
    fstype: str = ""
    label: str = ""
    model: str = ""
    mountpoint: Optional[str] = None
    removable: bool = False
    locked: bool = False          # BitLocker, not unlocked yet
    unlocked_as: Optional[str] = None
    windows: bool = False
    error: str = ""

    def to_dict(self) -> Dict:
        return asdict(self)


def _flatten(devs: List[Dict], parent: Optional[Dict] = None) -> List[Tuple[Dict, Optional[Dict]]]:
    out = []
    for d in devs or []:
        out.append((d, parent))
        out.extend(_flatten(d.get("children") or [], d))
    return out


def _mounts(d: Dict) -> List[str]:
    mps = d.get("mountpoints")
    if mps is None and "mountpoint" in d:
        mps = [d.get("mountpoint")]
    return [m for m in (mps or []) if m]


def list_partitions(run: Runner = default_runner) -> List[Partition]:
    code, out = run(["lsblk", "-J", "-b", "-o", LSBLK_COLS])
    if code != 0:
        code, out = run(["lsblk", "-J", "-b", "-o", LSBLK_COLS.replace("MOUNTPOINTS", "MOUNTPOINT")])
    if code != 0:
        return []
    try:
        data = json.loads(out)
    except ValueError:
        return []
    flat = _flatten(data.get("blockdevices") or [])
    by_name = {d.get("name"): d for d, _ in flat}
    parts: List[Partition] = []
    for d, parent in flat:
        fstype = (d.get("fstype") or "").lower()
        if fstype not in ("ntfs", "bitlocker"):
            continue
        disk = parent
        while disk is not None and disk.get("type") not in ("disk", None):
            disk = by_name.get(disk.get("pkname"))
        p = Partition(device=d.get("path") or f"/dev/{d.get('name')}", size=int(d.get("size") or 0),
                      fstype=fstype, label=d.get("label") or "",
                      model=((disk or {}).get("model") or "").strip(),
                      removable=str((disk or d).get("rm")).lower() in ("1", "true"))
        mps = _mounts(d)
        p.mountpoint = mps[0] if mps else None
        if fstype == "bitlocker":
            kids = [c for c in d.get("children") or [] if (c.get("fstype") or "").lower() == "ntfs"]
            if kids:
                continue  # its unlocked NTFS child is listed on its own
            p.locked = True
        if parent is not None and (parent.get("fstype") or "").lower() == "bitlocker":
            p.unlocked_as = p.device
            p.device = parent.get("path") or p.device
            p.label = p.label or parent.get("label") or ""
        parts.append(p)
    return parts


def mount_readonly(device: str, run: Runner = default_runner, fstype: str = "") -> Tuple[Optional[str], str]:
    code, out = run(["udisksctl", "mount", "-b", device, "-o", "ro"] + (["-t", fstype] if fstype else []))
    if code == 0:
        m = re.search(r"Mounted \S+ at (.+?)\.?$", out.strip().splitlines()[-1] if out.strip() else "")
        if m:
            return m.group(1), ""
    m = re.search(r"already mounted at [`'\"]?(.+?)[`'\"]?\.?$", out or "")
    if m:
        return m.group(1), ""
    hint = ""
    if re.search(r"hibernat|unclean|dirty|fast ?restart", out or "", re.IGNORECASE):
        hint = (" Windows wasn't fully shut down. Start Windows, then choose Restart (or run the "
                "Get Ready helper, which turns off Fast Startup), and try again.")
    return None, (out or "couldn't mount") + hint


def open_windows(device: str, mountpoint: Optional[str] = None,
                 run: Runner = default_runner) -> Tuple[Optional[str], str]:
    """Mounts a partition read-only, with a driver that can read OneDrive's
    files if there is one. Returns (folder, error)."""
    if not mountpoint:
        mountpoint, err = mount_readonly(device, run)
        if not mountpoint:
            return None, err
    # ntfs-3g shows everything in OneDrive as a broken link. The kernel's ntfs3
    # driver reads it. Only touch mounts that udisks made (the file manager's).
    if mountpoint.startswith(("/media/", "/run/media/")) and onedrive_blocked(mountpoint):
        code, _ = run(["udisksctl", "unmount", "-b", device])
        if code != 0:
            return mountpoint, ""  # in use; the scan explains what's missing
        better, _ = mount_readonly(device, run, fstype="ntfs3")
        if better:
            return better, ""
        return mount_readonly(device, run)
    return mountpoint, ""


def unlock_bitlocker(device: str, key: str, run: Runner = default_runner) -> Tuple[Optional[str], str]:
    """Unlock with a BitLocker recovery key (the 48-digit one) or password."""
    key = key.strip()
    if not key:
        return None, "Enter the BitLocker recovery key."
    fd, path = tempfile.mkstemp(prefix="switchover-key-")
    try:
        os.write(fd, key.encode("utf-8"))
        os.close(fd)
        code, out = run(["udisksctl", "unlock", "-b", device, "--key-file", path])
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if code == 0:
        m = re.search(r"Unlocked \S+ as (\S+?)\.?$", out.strip())
        if m:
            return m.group(1), ""
        return None, out
    m = re.search(r"already unlocked as (\S+?)\.?$", out or "", re.IGNORECASE)
    if m:
        return m.group(1), ""
    return None, out or "couldn't unlock (is the key right?)"


def find_windows(run: Runner = default_runner, mount: bool = True) -> List[Partition]:
    parts = list_partitions(run)
    for p in parts:
        if p.locked:
            continue
        dev = p.unlocked_as or p.device
        was_open = p.mountpoint is not None
        if mount:
            p.mountpoint, p.error = open_windows(dev, p.mountpoint, run)
        if p.mountpoint:
            p.windows = is_windows_root(p.mountpoint)
            if mount and not was_open and not p.windows:
                # Close it again: it may be where the bundle should go, and we opened it read-only
                if run(["udisksctl", "unmount", "-b", dev])[0] == 0:
                    p.mountpoint = None
    return parts


def media_folder(user: str) -> str:
    """Where the file manager opens drives: /media, or /run/media on newer systems."""
    for base in ("/run/media", "/media"):
        if os.path.isdir(os.path.join(base, user)):
            return os.path.join(base, user)
    return os.path.join("/run/media" if os.path.isdir("/run/media") else "/media", user)


def is_read_only_mount(path: str) -> Optional[bool]:
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    return bool(st.f_flag & os.ST_RDONLY)
