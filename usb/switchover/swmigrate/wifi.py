# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Wi-Fi networks exported on Windows (netsh wlan export profile key=clear)
-> NetworkManager connections.

Windows encrypts saved Wi-Fi passwords with a key tied to that Windows, so
they can't be read from Linux. The "Get ready" helper exports them from
inside Windows first; this module imports those files.
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from typing import Callable, List, Optional, Sequence, Tuple

from .model import WifiProfile

NS = "{http://www.microsoft.com/networking/WLAN/profile/v1}"

# Windows authentication -> NetworkManager key-mgmt (None = open network)
AUTH_TO_KEYMGMT = {
    "open": None,
    "wpapsk": "wpa-psk",
    "wpa2psk": "wpa-psk",
    "wpa3sae": "sae",
}


def _text(el: Optional[ET.Element], path: str) -> Optional[str]:
    if el is None:
        return None
    found = el.find(path)
    return found.text if found is not None and found.text is not None else None


def parse_profile(path: str) -> Optional[WifiProfile]:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    if root.tag != NS + "WLANProfile":
        return None
    name = _text(root, f"{NS}name") or ""
    ssid = _text(root, f"{NS}SSIDConfig/{NS}SSID/{NS}name")
    if ssid is None:
        hexs = _text(root, f"{NS}SSIDConfig/{NS}SSID/{NS}hex")
        try:
            ssid = bytes.fromhex(hexs).decode("utf-8") if hexs else ""
        except ValueError:
            ssid = ""
    hidden = (_text(root, f"{NS}SSIDConfig/{NS}nonBroadcast") or "").lower() == "true"
    sec = root.find(f"{NS}MSM/{NS}security")
    auth = (_text(sec, f"{NS}authEncryption/{NS}authentication") or "open").strip()
    enc = (_text(sec, f"{NS}authEncryption/{NS}encryption") or "").strip()
    key = _text(sec, f"{NS}sharedKey/{NS}keyMaterial")
    protected = (_text(sec, f"{NS}sharedKey/{NS}protected") or "false").lower() == "true"
    prof = WifiProfile(name=name or ssid, ssid=ssid or name, auth=auth, encryption=enc,
                       key=None if protected else key, hidden=hidden, source=path)
    a = auth.lower()
    if a not in AUTH_TO_KEYMGMT:
        prof.supported = False
        prof.note = f"{auth} networks (work/school sign-in) need to be set up by hand"
    elif AUTH_TO_KEYMGMT[a] and not prof.key:
        prof.supported = False
        prof.note = "the password wasn't exported; run the Get Ready helper in Windows"
    elif a == "open" and enc.lower() == "wep":
        prof.supported = False
        prof.note = "WEP networks aren't supported"
    return prof


def load_exports(folder: Optional[str]) -> List[WifiProfile]:
    if not folder or not os.path.isdir(folder):
        return []
    out = []
    for path in sorted(glob.glob(os.path.join(folder, "*.xml"))):
        p = parse_profile(path)
        if p:
            out.append(p)
    return out


def nmcli_command(p: WifiProfile) -> List[str]:
    cmd = ["nmcli", "connection", "add", "type", "wifi", "con-name", p.name, "ssid", p.ssid]
    km = AUTH_TO_KEYMGMT.get(p.auth.lower())
    if km:
        cmd += ["wifi-sec.key-mgmt", km, "wifi-sec.psk", p.key or ""]
    if p.hidden:
        cmd += ["802-11-wireless.hidden", "yes"]
    return cmd


Runner = Callable[[Sequence[str]], Tuple[int, str]]


def default_runner(cmd: Sequence[str]) -> Tuple[int, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        return 127, f"{cmd[0]} isn't installed"
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def existing_connections(run: Runner) -> List[str]:
    code, out = run(["nmcli", "-t", "-f", "NAME", "connection", "show"])
    # nmcli -t writes ":" and "\\" in names as "\\:" and "\\\\"
    return [re.sub(r"\\(.)", r"\1", line.strip()) for line in out.splitlines()] if code == 0 else []


def import_profiles(profiles: List[WifiProfile], run: Runner = default_runner) -> List[Tuple[str, bool, str]]:
    """Returns (name, ok, message) for each profile."""
    results = []
    code, _ = run(["nmcli", "--version"])
    if code == 127:
        return [(p.name, False, "NetworkManager (nmcli) isn't available here" if p.supported else p.note)
                for p in profiles]
    have = set(existing_connections(run))
    for p in profiles:
        if not p.supported:
            results.append((p.name, False, p.note))
            continue
        if p.name in have:
            results.append((p.name, True, "already set up"))
            continue
        code, out = run(nmcli_command(p))
        results.append((p.name, code == 0, "added" if code == 0 else (out or "nmcli failed")))
    return results
