# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Installed Windows programs -> what to use on Linux, plus the report and
the install script."""

from __future__ import annotations

import html
import json
import os
import re
import shlex
from typing import Dict, Iterable, List, Optional

from .model import App
from .regf import READ_ERRORS, Hive

UNINSTALL = "Microsoft\\Windows\\CurrentVersion\\Uninstall"
UNINSTALL_32 = "WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
SKIP_RELEASE_TYPES = {"update", "hotfix", "security update", "service pack"}
FLATHUB_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"

_MAP: Optional[List[Dict]] = None


def load_map(path: Optional[str] = None) -> List[Dict]:
    global _MAP
    if path is None and _MAP is not None:
        return _MAP
    p = path or os.path.join(os.path.dirname(__file__), "data", "app-map.json")
    with open(p, encoding="utf-8") as f:
        entries = json.load(f)["apps"]
    for e in entries:
        e["_re"] = re.compile(e["match"], re.IGNORECASE)
    if path is None:
        _MAP = entries
    return entries


def classify(app: App, entries: Optional[List[Dict]] = None) -> App:
    for e in entries if entries is not None else load_map():
        if e["_re"].search(app.name):
            app.status = e["status"]
            app.linux_name = e.get("name", app.name)
            app.flatpak = e.get("flatpak", "")
            app.apt = e.get("apt", "")
            app.url = e.get("url", "")
            app.note = e.get("note", "")
            app.alternatives = [dict(a) for a in e.get("alternatives", [])]
            return app
    app.status = "unknown"
    return app


def read_uninstall(hive: Optional[Hive], subpath: str, scope: str) -> List[App]:
    if hive is None:
        return []
    try:
        root = hive.key(subpath)
        keys = root.subkeys() if root is not None else []
    except READ_ERRORS:
        return []  # damaged hive: the other hives still give their part of the list
    out: List[App] = []
    for k in keys:
        try:
            v = {x.name.lower(): x.data for x in k.values()}
        except Exception:  # a damaged key shouldn't stop the scan
            continue
        name = v.get("displayname")
        if not isinstance(name, str) or not name.strip():
            continue
        if v.get("systemcomponent") == 1 or v.get("parentkeyname"):
            continue
        rt = v.get("releasetype")
        if isinstance(rt, str) and rt.lower() in SKIP_RELEASE_TYPES:
            continue
        out.append(App(name=name.strip(), version=str(v.get("displayversion") or ""),
                       publisher=str(v.get("publisher") or ""), scope=scope))
    return out


def collect(software: Optional[Hive], ntuser: Optional[Hive]) -> List[App]:
    apps = (read_uninstall(software, UNINSTALL, "machine")
            + read_uninstall(software, UNINSTALL_32, "machine")
            + read_uninstall(ntuser, "Software\\" + UNINSTALL, "user"))
    seen: Dict[str, App] = {}
    for a in apps:
        key = a.name.lower()
        if key not in seen:
            seen[key] = classify(a)
    return sorted(seen.values(), key=lambda a: a.name.lower())


# -- output ----------------------------------------------------------------------

def installable(app: App) -> List[Dict[str, str]]:
    """The packages this app would install: its own, or its first alternative."""
    if app.status in ("native",) and (app.flatpak or app.apt):
        return [{"name": app.linux_name or app.name, "flatpak": app.flatpak, "apt": app.apt}]
    if app.status == "alternative":
        for alt in app.alternatives:
            if alt.get("flatpak") or alt.get("apt"):
                return [{"name": alt["name"], "flatpak": alt.get("flatpak", ""), "apt": alt.get("apt", "")}]
    return []


def install_script(apps: Iterable[App], chosen: Optional[List[str]] = None) -> str:
    picks: List[Dict[str, str]] = []
    for a in apps:
        if chosen is not None and a.name not in chosen:
            continue
        for p in installable(a):
            if p not in picks:
                picks.append(p)
    flatpaks = sorted({p["flatpak"] for p in picks if p["flatpak"]})
    apts = sorted({p["apt"] for p in picks if p["apt"] and not p["flatpak"]})
    lines = [
        "#!/usr/bin/env bash",
        "# Made by Switchover: installs Linux versions of your Windows apps.",
        "# Read it first if you like; each app installs on its own, so one",
        "# failure doesn't stop the rest. Run it with:  bash install-apps.sh",
        "",
        "set -u",
        "failed=()",
        "",
    ]
    if apts:
        lines += ["echo '== Installing from Kubuntu =='",
                  "sudo apt-get update"]
        for p in apts:
            lines.append(f"sudo apt-get install -y {shlex.quote(p)} || failed+=({shlex.quote(p)})")
        lines.append("")
    if flatpaks:
        lines += ["echo '== Setting up Flathub =='",
                  "if ! command -v flatpak >/dev/null; then",
                  "  sudo apt-get update && sudo apt-get install -y flatpak plasma-discover-backend-flatpak || true",
                  "fi",
                  f"flatpak remote-add --if-not-exists --user flathub {FLATHUB_REPO}",
                  "",
                  "echo '== Installing apps from Flathub =='"]
        for p in flatpaks:
            lines.append(f"flatpak install --user -y --noninteractive flathub {shlex.quote(p)} || failed+=({shlex.quote(p)})")
        lines.append("")
    lines += [
        'if [ ${#failed[@]} -gt 0 ]; then',
        '  echo "These didn\'t install: ${failed[*]}"',
        "else",
        "  echo 'All done.'",
        "fi",
        "read -r -p 'Press Enter to close.' _",
        "",
    ]
    return "\n".join(lines)


STATUS_TEXT = {
    "native": "Has a Linux version",
    "preinstalled": "Already on your Linux",
    "alternative": "Use an alternative",
    "web": "Use it in your browser",
    "windows-only": "Windows only",
    "unknown": "Not in our list yet",
}
STATUS_ORDER = ["native", "preinstalled", "alternative", "web", "windows-only", "unknown"]


def report_html(apps: Iterable[App], title: str = "Your Windows apps on Linux") -> str:
    apps = [a for a in apps if a.status != "ignore"]
    e = html.escape
    out = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        f"<title>{e(title)}</title>",
        "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 1em;color:#1d2330}"
        "h1{font-size:1.6em}h2{margin-top:1.8em;border-bottom:2px solid #d6dbe6;padding-bottom:.2em}"
        "table{border-collapse:collapse;width:100%}td{padding:.45em .5em;border-bottom:1px solid #eceff5;vertical-align:top}"
        "td:first-child{width:38%;font-weight:600}.v{color:#6b7385;font-weight:400}code{background:#f1f3f8;padding:0 .3em;border-radius:3px}"
        ".n{color:#5b6478}</style></head><body>",
        f"<h1>{e(title)}</h1>",
        "<p>Switchover found these programs on Windows. To install the Linux versions, "
        "run <code>install-apps.sh</code> from this folder, or search for them in Discover.</p>",
    ]
    for status in STATUS_ORDER:
        group = [a for a in apps if a.status == status]
        if not group:
            continue
        out.append(f"<h2>{e(STATUS_TEXT[status])} ({len(group)})</h2><table>")
        for a in group:
            what = []
            if status == "native":
                if a.flatpak:
                    what.append(f"Flathub: <code>{e(a.flatpak)}</code>")
                if a.apt:
                    what.append(f"Kubuntu package: <code>{e(a.apt)}</code>")
                if a.url:
                    what.append(f"<a href='{e(a.url)}'>Download</a>")
            elif status == "alternative":
                for alt in a.alternatives:
                    bits = e(alt.get("name", ""))
                    if alt.get("flatpak"):
                        bits += f" (<code>{e(alt['flatpak'])}</code>)"
                    elif alt.get("apt"):
                        bits += f" (<code>{e(alt['apt'])}</code>)"
                    if alt.get("url"):
                        bits += f" <a href='{e(alt['url'])}'>link</a>"
                    what.append(bits)
            elif status == "web" and a.url:
                what.append(f"<a href='{e(a.url)}'>{e(a.url)}</a>")
            elif status == "unknown":
                q = e(a.name.replace(" ", "+"))
                what.append(f"<a href='https://flathub.org/apps/search?q={q}'>Search Flathub</a>")
            if a.note:
                what.append(f"<span class='n'>{e(a.note)}</span>")
            ver = f" <span class='v'>{e(a.version)}</span>" if a.version else ""
            out.append(f"<tr><td>{e(a.name)}{ver}</td><td>{'<br>'.join(what)}</td></tr>")
        out.append("</table>")
    out.append("</body></html>")
    return "\n".join(out)
