# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Dual-boot check for an installed Linux next to Windows.

Looks for the two classic problems and can fix them:
  * Windows missing from the boot menu (os-prober off), or the menu hidden
  * the clock jumping by hours, because Windows and Linux read the PC's
    hardware clock differently
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .linuxenv import is_live_session

DROPIN = "/etc/default/grub.d/99-switchover.cfg"
Runner = Callable[[Sequence[str]], Tuple[int, str]]


def default_runner(cmd: Sequence[str]) -> Tuple[int, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


@dataclass
class BootCheck:
    applicable: bool = False      # installed system with GRUB
    live: bool = False
    os_prober_installed: bool = False
    os_prober_enabled: bool = False
    windows_in_menu: Optional[bool] = None
    timeout: Optional[str] = None
    timeout_style: Optional[str] = None
    linux_local_rtc: Optional[bool] = None
    windows_rtc_utc: Optional[bool] = None
    issues: List[str] = field(default_factory=list)
    can_fix_menu: bool = False
    can_fix_clock: bool = False

    def to_dict(self) -> Dict:
        return asdict(self)


def read_grub_defaults(main: str = "/etc/default/grub", dropin_dir: str = "/etc/default/grub.d") -> Dict[str, str]:
    values: Dict[str, str] = {}
    files = [main] + sorted(glob.glob(os.path.join(dropin_dir, "*.cfg")))
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = re.match(r"^\s*(?:export\s+)?(GRUB_\w+)=(.*)$", line)
                    if m:
                        v = m.group(2).strip()
                        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                            v = v[1:-1]
                        values[m.group(1)] = v
        except OSError:
            continue
    return values


def check(run: Runner = default_runner, grub_default: str = "/etc/default/grub",
          dropin_dir: str = "/etc/default/grub.d", grub_cfg: str = "/boot/grub/grub.cfg",
          windows_rtc_utc: Optional[bool] = None, live: Optional[bool] = None,
          has_os_prober: Optional[bool] = None) -> BootCheck:
    bc = BootCheck(windows_rtc_utc=windows_rtc_utc)
    bc.live = is_live_session() if live is None else live
    if bc.live or not os.path.exists(grub_default):
        return bc
    bc.applicable = True
    vals = read_grub_defaults(grub_default, dropin_dir)
    bc.os_prober_enabled = vals.get("GRUB_DISABLE_OS_PROBER", "").lower() == "false"
    bc.timeout = vals.get("GRUB_TIMEOUT")
    bc.timeout_style = vals.get("GRUB_TIMEOUT_STYLE")
    if has_os_prober is None:
        has_os_prober = any(os.path.exists(os.path.join(d, "os-prober")) for d in ("/usr/bin", "/usr/sbin", "/bin", "/sbin"))
    bc.os_prober_installed = has_os_prober
    try:
        with open(grub_cfg, encoding="utf-8", errors="replace") as f:
            bc.windows_in_menu = bool(re.search(r"menuentry ['\"][^'\"]*Windows", f.read()))
    except OSError:
        bc.windows_in_menu = None

    # (Ubuntu's GRUB shows its menu by itself once Windows is in it, even with
    # GRUB_TIMEOUT_STYLE=hidden, so the menu entry is the thing to check.)
    if bc.windows_in_menu is not True and (bc.windows_in_menu is False or not bc.os_prober_enabled
                                           or not bc.os_prober_installed):
        bc.issues.append("Windows isn't in the boot menu yet, so you can't pick it when the PC starts.")
        bc.can_fix_menu = True

    code, out = run(["timedatectl", "show", "-p", "LocalRTC", "--value"])
    if code == 0 and out.strip() in ("yes", "no"):
        bc.linux_local_rtc = out.strip() == "yes"
    if bc.linux_local_rtc is not None and windows_rtc_utc is not None:
        windows_local = not windows_rtc_utc
        if windows_local != bc.linux_local_rtc:
            bc.issues.append("Windows and Linux read the PC's clock differently, so the time will "
                             "be off by hours after switching between them.")
            bc.can_fix_clock = True
    return bc


def dropin_content(timeout: int) -> str:
    return ("# Added by Switchover: show the boot menu so you can pick Windows or Linux.\n"
            "# Delete this file and run 'sudo update-grub' to undo.\n"
            "GRUB_DISABLE_OS_PROBER=false\n"
            "GRUB_TIMEOUT_STYLE=menu\n"
            f"GRUB_TIMEOUT={int(timeout)}\n")


FIX_SCRIPT = (
    "set -e\n"
    "mkdir -p /etc/default/grub.d\n"
    f"cat > {DROPIN}\n"
    "command -v os-prober >/dev/null 2>&1 || apt-get install -y os-prober\n"
    "update-grub\n"
)


def fix_menu(timeout: int = 10, run_with_input: Optional[Callable] = None) -> Tuple[bool, str]:
    """Writes the drop-in and regenerates the menu. Asks for your password once."""
    timeout = max(1, min(int(timeout), 60))
    content = dropin_content(timeout)
    cmd = ["pkexec", "/bin/sh", "-c", FIX_SCRIPT]
    if run_with_input is None:
        try:
            r = subprocess.run(cmd, input=content, capture_output=True, text=True, timeout=600)
            code, out = r.returncode, (r.stdout + r.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            code, out = 127, str(e)
    else:
        code, out = run_with_input(cmd, content)
    if code == 0:
        return True, f"Boot menu fixed: it now shows Windows and waits {timeout} seconds."
    if code in (126, 127) and "dismissed" in (out or "").lower():
        return False, "Cancelled."
    return False, f"Couldn't update the boot menu: {out or code}"


def fix_clock(run: Runner = default_runner) -> Tuple[bool, str]:
    """Make Linux use local time for the hardware clock, like Windows does."""
    code, out = run(["timedatectl", "set-local-rtc", "1", "--adjust-system-clock"])
    if code == 0:
        return True, "Clock fixed: Linux now reads the hardware clock the way Windows does."
    return False, f"Couldn't change the clock setting: {out or code}"
