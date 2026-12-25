# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Command line for Switchover. With no arguments it opens the picker UI."""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

from . import __version__, bootcheck, disks, migrate, windows
from .fsutil import human, plural
from .model import CATEGORIES, DEFAULT_OFF, LABELS, Inventory, Selection

PKG_DIR = os.path.dirname(os.path.abspath(__file__))


def default_wifi_dir() -> str:
    """The Get Ready helper exports Wi-Fi networks to <stick>/switchover/handoff/wifi."""
    return os.path.join(os.path.dirname(PKG_DIR), "handoff", "wifi")


def open_source(source: str, wifi_dir: Optional[str] = None, progress=None) -> Inventory:
    """A Windows drive (mounted folder or /dev/... device) or a bundle folder."""
    if source.startswith("/dev/"):
        mp, err = disks.open_windows(source)
        if not mp:
            raise SystemExit(f"Couldn't open {source} read-only: {err}")
        source = mp
    if migrate.is_bundle(source):
        return migrate.load_bundle(source)
    return windows.scan(source, progress=progress, wifi_dir=wifi_dir or default_wifi_dir())


def _cats(only: Optional[str], skip: Optional[str]) -> List[str]:
    def parse(s: str) -> List[str]:
        items = [x.strip() for x in s.split(",") if x.strip()]
        bad = [x for x in items if x not in CATEGORIES]
        if bad:
            raise SystemExit(f"Unknown categories: {', '.join(bad)}. Choose from: {', '.join(CATEGORIES)}")
        return items
    cats = parse(only) if only else [c for c in CATEGORIES if c not in DEFAULT_OFF]
    if skip:
        cats = [c for c in cats if c not in parse(skip)]
    return cats


def _other(text: str, user) -> List[str]:
    if text in ("all", "none"):
        return [o.id for o in user.other] if text == "all" else []
    out = []
    for want in (x.strip().rstrip("\\").lower() for x in text.split(",") if x.strip()):
        o = next((o for o in user.other if want in (o.windows_path.lower(), o.name.lower())), None)
        if o is None:
            raise SystemExit(f"No other folder called {want}. There are: {', '.join(o.windows_path for o in user.other) or 'none'}")
        out.append(o.id)
    return out


def print_inventory(inv: Inventory) -> None:
    w = inv.windows
    if inv.kind == "windows":
        print(f"{w.product or 'Windows'} {w.version} (build {w.build}) on {w.computer_name or 'this PC'}")
        print(f"  Time zone: {w.timezone_windows} -> {w.timezone or 'unknown'}")
    else:
        print(f"Switchover bundle at {inv.root}")
    for warn in inv.warnings:
        print(f"  ! {warn}")
    for u in inv.users:
        print(f"\nUser: {u.name}")
        for cat, f in u.folders.items():
            if f.path:
                extra = f", {f.stats.online_only} online-only" if f.stats.online_only else ""
                print(f"  {LABELS[cat]:36} {human(f.stats.bytes):>10}  {plural(f.stats.files, 'file')}{extra}")
            elif f.note:
                print(f"  {LABELS[cat]:36} {'-':>10}  {f.note}")
        for b in u.browsers:
            print(f"  Browser: {b.browser} '{b.name}'" + (f", {b.bookmarks} bookmarks" if b.bookmarks else ""))
        if u.fonts:
            print(f"  Fonts: {len(u.fonts)}")
        s = u.settings
        bits = []
        if s.wallpaper:
            bits.append("wallpaper")
        if s.dark_mode is not None:
            bits.append("dark mode" if s.dark_mode else "light mode")
        if s.keyboard_xkb:
            bits.append("keyboard " + "+".join(s.keyboard_xkb))
        if bits:
            print(f"  Settings: {', '.join(bits)}")
        if u.steam:
            print(f"  Steam: {plural(len(u.steam), 'game')}, {human(sum(g.size for g in u.steam))}")
        shown = [a for a in u.apps if a.status != "ignore"]
        if shown:
            native = sum(1 for a in shown if a.status in ("native", "preinstalled"))
            print(f"  Apps: {len(shown)} ({native} have Linux versions)")
        for n in u.notes:
            print(f"  ! {n}")
        for o in u.other:
            print(f"  Other: {o.windows_path:34} {human(o.stats.bytes):>10}  {plural(o.stats.files, 'file')}"
                  + ("" if o.suggested else "  (only if you pick it: --other)"))
    if inv.wifi:
        ok = sum(1 for p in inv.wifi if p.supported)
        print(f"\nWi-Fi networks exported from Windows: {len(inv.wifi)} ({ok} can be imported)")


def run_migration(args, inv: Inventory, target) -> int:
    sel = Selection(user=args.user, categories=_cats(args.only, args.skip),
                    apply_settings=not args.no_settings, delete_wifi_export=args.delete_wifi_export,
                    check=not args.no_check)
    if args.other:
        sel.other = _other(args.other, inv.user(args.user))
    try:
        m = migrate.Migration(inv, sel, target)
    except LookupError as e:
        raise SystemExit(str(e))
    plan = m.plan()
    print(f"From: {inv.root} (Windows user {m.user.name})")
    print(f"To:   {target.root}\n")
    for it in plan["items"]:
        print(f"  {it['label']:44} {human(it['bytes']):>10}")
    print(f"\n  Total {human(plan['total_bytes'])}; free space {human(plan['free_bytes'] or 0)}")
    for w in plan["warnings"]:
        print(f"  ! {w}")
    if not plan["ok"]:
        for pr in plan["problems"]:
            print(f"  X {pr}")
        return 2
    if args.dry_run:
        return 0
    if not args.yes:
        if input("\nStart? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing copied.")
            return 1

    import threading
    t = threading.Thread(target=m.run, daemon=True)
    t.start()
    tty = sys.stdout.isatty()
    last_step = None
    try:
        while t.is_alive():
            p = m.progress
            pct = (100 * p.done_bytes / p.total_bytes) if p.total_bytes else 0
            if tty:
                sys.stdout.write(f"\r{pct:5.1f}%  {p.step[:28]:28}  {p.current[-38:]:38}")
                sys.stdout.flush()
            elif p.step and p.step != last_step:
                print(f"{pct:5.1f}%  {p.step}")
                last_step = p.step
            t.join(0.5)
    except KeyboardInterrupt:
        m.cancel.set()
        t.join()
    p = m.progress
    if tty:
        print("\r" + " " * 79 + "\r", end="")
    print(f"{p.phase.upper()}: {p.copied} copied, {p.already_there} already there, "
          f"{p.renamed} kept side by side, {p.error_count} errors.")
    if p.message:
        print(p.message)
    for r in p.results:
        print(f"  {'OK' if r['ok'] else '!!'} {r['label']}: {r['message']}")
    for w in p.keep_windows:
        print(f"  !! Before you erase Windows: {w}")
    if p.log_path:
        print(f"\nLog: {p.log_path}")
    return 0 if p.phase == "done" and not p.error_count else 1


def check_bundle(root: str) -> int:
    import threading
    if not migrate.is_bundle(root):
        raise SystemExit(f"{root} isn't a Switchover bundle.")
    p, cancel = migrate.Progress(), threading.Event()
    result: List[str] = []

    def work() -> None:
        try:
            result.extend(migrate.check_bundle(os.path.abspath(root), p, cancel))
        except ValueError as e:
            result.append(str(e))
    t = threading.Thread(target=work, daemon=True)
    t.start()
    try:
        while t.is_alive():
            if sys.stdout.isatty() and p.total_bytes:
                sys.stdout.write(f"\r{100 * p.done_bytes / p.total_bytes:5.1f}%  {p.current[-60:]:60}")
                sys.stdout.flush()
            t.join(0.5)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 1
    if sys.stdout.isatty():
        print("\r" + " " * 70 + "\r", end="")
    for x in result:
        print("  X " + x)
    if result:
        print("Don't rely on this bundle: save it again, to a different drive if you can.")
        return 1
    print(f"All {plural(p.checked, 'file')} are intact.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="switchover", description="Bring your stuff from Windows to Linux.")
    ap.add_argument("--version", action="version", version=f"Switchover {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    ui = sub.add_parser("ui", help="open the picker in your browser (the default)")
    ui.add_argument("--no-browser", action="store_true", help="just print the address")
    ui.add_argument("--port", type=int, default=0)

    sub.add_parser("disks", help="find Windows partitions and open them read-only")

    sc = sub.add_parser("scan", help="show what's on a Windows drive or in a bundle")
    sc.add_argument("source", help="mounted Windows folder, /dev/... partition, or bundle folder")

    def common(p):
        p.add_argument("--user", help="Windows user name (needed if there's more than one)")
        p.add_argument("--only", help="comma-separated categories: " + ",".join(CATEGORIES))
        p.add_argument("--skip", help="comma-separated categories to leave out")
        p.add_argument("--no-settings", action="store_true", help="don't change wallpaper, theme, time zone or keyboard")
        p.add_argument("--delete-wifi-export", action="store_true", help="delete exported Wi-Fi password files afterwards")
        p.add_argument("--other", help="which other folders to bring: all, none, or Windows paths separated by commas "
                                       "(default: the ones that look like yours)")
        p.add_argument("--no-check", action="store_true", help="don't read a new bundle back to check it")
        p.add_argument("--dry-run", action="store_true", help="only show the plan")
        p.add_argument("-y", "--yes", action="store_true", help="don't ask before starting")
        p.add_argument("--wifi-dir", help="folder with Wi-Fi exports (default: the stick's handoff/wifi)")

    mg = sub.add_parser("migrate", help="copy from Windows (or a bundle) into this Linux account")
    mg.add_argument("source")
    common(mg)
    ex = sub.add_parser("export", help="save a bundle before replacing Windows")
    ex.add_argument("source")
    ex.add_argument("bundle", help="new or empty folder, e.g. on a USB drive")
    common(ex)
    im = sub.add_parser("import", help="bring a bundle into this Linux account")
    im.add_argument("bundle")
    common(im)

    ck = sub.add_parser("check", help="read a bundle back and make sure every file in it is intact")
    ck.add_argument("bundle")

    bc = sub.add_parser("bootcheck", help="check (and fix) the Windows/Linux boot menu and clock")
    bc.add_argument("--fix", action="store_true")
    bc.add_argument("--timeout", type=int, default=10, help="seconds the boot menu waits (default 10)")
    bc.add_argument("--windows", help="mounted Windows folder, to compare clock settings")

    args = ap.parse_args(argv)

    if args.cmd in (None, "ui"):
        from . import webui
        return webui.serve(port=getattr(args, "port", 0), open_browser=not getattr(args, "no_browser", False),
                           wifi_dir=default_wifi_dir())

    if args.cmd == "disks":
        parts = disks.find_windows()
        if not parts:
            print("No NTFS or BitLocker partitions found.")
        for p in parts:
            state = "Windows" if p.windows else "locked (BitLocker)" if p.locked else p.error or "not Windows"
            print(f"{p.device:16} {human(p.size):>9}  {p.label or '-':16} {p.model[:24]:24} {state}"
                  + (f"  at {p.mountpoint}" if p.mountpoint else ""))
        return 0

    if args.cmd == "scan":
        inv = open_source(args.source, progress=lambda m: print(f"  {m}...", file=sys.stderr))
        print_inventory(inv)
        return 0

    if args.cmd == "migrate":
        inv = open_source(args.source, args.wifi_dir)
        return run_migration(args, inv, migrate.HomeTarget())

    if args.cmd == "export":
        inv = open_source(args.source, args.wifi_dir)
        return run_migration(args, inv, migrate.BundleTarget(args.bundle))

    if args.cmd == "import":
        if not migrate.is_bundle(args.bundle):
            raise SystemExit(f"{args.bundle} isn't a Switchover bundle.")
        inv = migrate.load_bundle(args.bundle)
        for w in inv.warnings:
            print(f"! {w}")
        return run_migration(args, inv, migrate.HomeTarget())

    if args.cmd == "check":
        return check_bundle(args.bundle)

    if args.cmd == "bootcheck":
        utc = None
        if args.windows:
            utc = windows.scan(args.windows, with_sizes=False).windows.rtc_is_utc
        r = bootcheck.check(windows_rtc_utc=utc)
        if not r.applicable:
            print("Nothing to check: run this on an installed Linux system (not a live session).")
            return 0
        print("Boot menu: " + ("Windows is listed" if r.windows_in_menu else "Windows is NOT listed"
                               if r.windows_in_menu is False else "couldn't read the menu"))
        if r.linux_local_rtc is not None:
            print("Linux clock: " + ("local time" if r.linux_local_rtc else "UTC"))
        for i in r.issues:
            print(f"  ! {i}")
        if not r.issues:
            print("All good.")
            return 0
        if args.fix:
            if r.can_fix_menu:
                print(bootcheck.fix_menu(args.timeout)[1])
            if r.can_fix_clock:
                print(bootcheck.fix_clock()[1])
        else:
            print("\nRun again with --fix to fix these (asks for your password).")
        return 0
    return 0
