#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Run every piece of Switchover on its own, each in a fresh Python process,
so nothing can pass only because something else ran first.

    python3 tests/isolation_check.py            # everything
    python3 tests/isolation_check.py tests      # just one section

Sections:
  tests       every test alone, every test file alone, the suite shuffled
  modules     every module imported by itself
  categories  each thing Switchover brings, migrated / exported / imported alone
  commands    every command and script alone, in a bare environment
"""

import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_PARENT = os.path.join(REPO, "usb", "switchover")
TESTS = os.path.join(REPO, "tests")
PY = sys.executable
WORKERS = max(2, min(8, os.cpu_count() or 2))


def bare_env(home, **extra):
    """No inherited environment: only what a fresh login would have."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "LANG": "C", "PYTHONDONTWRITEBYTECODE": "1"}
    env.update(extra)
    return env


def run(cmd, cwd=REPO, env=None, timeout=300, stdin=None):
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, input=stdin)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return 124, "timed out"


class Report:
    def __init__(self):
        self.rows = []

    def add(self, section, name, ok, detail=""):
        self.rows.append((section, name, ok, detail))
        mark = "ok  " if ok else "FAIL"
        print(f"  [{mark}] {name}" + ("" if ok else f"\n         {detail.strip()[-600:]}"), flush=True)

    def summary(self):
        print("\n" + "=" * 60)
        by = {}
        for sec, _n, ok, _d in self.rows:
            p, f = by.get(sec, (0, 0))
            by[sec] = (p + ok, f + (not ok))
        for sec, (p, f) in by.items():
            print(f"  {sec:12} {p:4} passed  {f:3} failed")
        failed = [r for r in self.rows if not r[2]]
        print("=" * 60)
        print("ALL PASSED" if not failed else f"{len(failed)} FAILED")
        return 0 if not failed else 1


# -- 1. tests ------------------------------------------------------------------------

def test_ids():
    suite = unittest.defaultTestLoader.discover(TESTS, top_level_dir=TESTS)
    out = []

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                out.append("tests." + t.id())
    walk(suite)
    return out


SHUFFLE = """
import random, sys, unittest
seed = int(sys.argv[1])
suite = unittest.defaultTestLoader.discover("tests")
flat = []
def walk(s):
    for t in s:
        walk(t) if isinstance(t, unittest.TestSuite) else flat.append(t)
walk(suite)
random.Random(seed).shuffle(flat)
r = unittest.TextTestRunner(verbosity=0).run(unittest.TestSuite(flat))
sys.exit(0 if r.wasSuccessful() else 1)
"""


def section_tests(rep):
    print("\n== Each test alone, in its own process")
    ids = test_ids()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

    def one(tid):
        code, out = run([PY, "-m", "unittest", tid], env=env)
        return tid, code == 0 and ("OK" in out), out
    with ThreadPoolExecutor(WORKERS) as ex:
        for tid, ok, out in ex.map(one, ids):
            rep.add("tests", tid.replace("tests.", ""), ok, out)

    print("\n== Each test file alone")
    for f in sorted(os.listdir(TESTS)):
        if f.startswith("test_") and f.endswith(".py"):
            code, out = run([PY, "-m", "unittest", "tests." + f[:-3]], env=env)
            rep.add("test files", f, code == 0, out)

    print("\n== Whole suite in shuffled order")
    for seed in (1, 2, 3, 20261130):
        code, out = run([PY, "-c", SHUFFLE, str(seed)], env=env, timeout=900)
        rep.add("shuffled", f"seed {seed}", code == 0, out)


# -- 2. modules -----------------------------------------------------------------------

def section_modules(rep):
    print("\n== Every module imported by itself (fresh process, from /)")
    mods = sorted(f[:-3] for f in os.listdir(os.path.join(PKG_PARENT, "swmigrate")) if f.endswith(".py"))
    with tempfile.TemporaryDirectory() as home:
        env = bare_env(home, PYTHONPATH=PKG_PARENT)
        for m in mods:
            if m == "__main__":
                code, out = run([PY, "-m", "swmigrate", "--version"], cwd="/", env=env)
            else:
                code, out = run([PY, "-c", f"import swmigrate.{m}"], cwd="/", env=env)
            rep.add("modules", f"swmigrate.{m}", code == 0, out)
        tools = os.path.join(REPO, "usb", "switchover", "tools")
        code, out = run([PY, "-c", "import preview_aliases"], cwd="/", env=bare_env(home, PYTHONPATH=tools))
        rep.add("modules", "preview_aliases", code == 0, out)


# -- 3. categories -------------------------------------------------------------------------

CATEGORY_RUN = r"""
import json, os, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from winfixture import make_windows, make_wifi_exports
from swmigrate import windows, migrate
from swmigrate.model import Selection
from swmigrate.linuxenv import SettingsApplier

cat, mode, base = sys.argv[3], sys.argv[4], sys.argv[5]
cmds = []
def fake(cmd):
    cmds.append(list(cmd))
    return 0, ""
def make(inv, cats, target):
    return migrate.Migration(inv, Selection(user="Alex" if inv.kind == "windows" else None, categories=cats),
        target, applier=SettingsApplier(desktop="kde", run=fake, which=lambda *n: n[0]),
        wifi_runner=fake, firefox_running=lambda: False, live=False)

win = make_windows(os.path.join(base, "win"))
inv = windows.scan(win, wifi_dir=make_wifi_exports(os.path.join(base, "wifi")))
home = os.path.join(base, "home"); os.makedirs(home)
if mode == "migrate":
    p = make(inv, [cat], migrate.HomeTarget(home)).run()
    steps = [p]
else:
    bundle = os.path.join(base, "usb", "bundle")
    p1 = make(inv, [cat], migrate.BundleTarget(bundle)).run()
    steps = [p1]
    if p1.phase == "done":
        binv = migrate.load_bundle(bundle)
        steps.append(make(binv, list(migrate.CATEGORIES), migrate.HomeTarget(home)).run())
made = sorted(os.path.relpath(os.path.join(d, f), home) for d, _, fs in os.walk(home) for f in fs)
print(json.dumps({"phases": [s.phase for s in steps], "messages": [s.message for s in steps],
                  "errors": [e for s in steps for e in s.errors],
                  "bad": [r for s in steps for r in s.results if not r["ok"]],
                  "files": made, "cmds": [" ".join(c) for c in cmds]}))
"""

# what each category may create in the home folder (regexes on paths), and what it must create
EXPECT = {
    "desktop": ([r"^Desktop/"], ["Desktop/todo.txt"]),
    "documents": ([r"^Documents/(?!Switchover/)"], ["Documents/essay.docx", "Documents/School/notes.txt"]),
    "downloads": ([r"^Downloads/"], ["Downloads/setup.exe"]),
    "music": ([], []),                                       # on drive D: in the fixture: nothing to copy
    "pictures": ([r"^Pictures/(?!Wallpapers/)"], ["Pictures/Trips/beach.jpg"]),
    "videos": ([r"^Videos/"], ["Videos/clip.mp4"]),
    "onedrive": ([r"^OneDrive/Shared/"], ["OneDrive/Shared/photo.png"]),
    "browsers": ([r"^\.mozilla/firefox/", r"^\.config/google-chrome/(Default/|Local State$)"],
                 [".mozilla/firefox/profiles.ini", ".mozilla/firefox/abc123.default-release.windows/places.sqlite",
                  ".config/google-chrome/Default/Bookmarks", ".config/google-chrome/Default/History",
                  ".config/google-chrome/Local State",
                  "Documents/Switchover/Bookmarks - Google Chrome - Personal.html"]),
    "settings": ([r"^Pictures/Wallpapers/"], ["Pictures/Wallpapers/Windows wallpaper.jpg"]),
    "fonts": ([r"^\.local/share/fonts/From Windows/"], [".local/share/fonts/From Windows/CoolFont.ttf"]),
    "wifi": ([], []),
    "apps": ([], ["Documents/Switchover/install-apps.sh", "Documents/Switchover/Your Windows apps.html"]),
    "steam": ([r"^SteamLibrary-from-Windows/"], ["SteamLibrary-from-Windows/steamapps/common/Portal 2/portal2.exe",
                                                 "SteamLibrary-from-Windows/steamapps/appmanifest_620.acf"]),
}
ALWAYS_ALLOWED = [r"^Documents/Switchover/(switchover-log\.txt|Bookmarks - .*\.html)$"]
EXPECT_CMDS = {
    "settings": ["plasma-apply-wallpaperimage", "plasma-apply-colorscheme BreezeDark",
                 "timedatectl set-timezone America/Los_Angeles", "kwriteconfig6 --file kxkbrc"],
    "fonts": ["fc-cache -f"],
    "wifi": ["con-name HomeNet", "con-name Cafe", "con-name New6E"],
}


def section_categories(rep):
    print("\n== Each category alone: migrate, and export -> import (fresh folders each time)")
    from_cat = [c for c in EXPECT]

    def one(args):
        cat, mode = args
        with tempfile.TemporaryDirectory(prefix=f"iso {cat} ") as base:
            code, out = run([PY, "-c", CATEGORY_RUN, TESTS, PKG_PARENT, cat, mode, base],
                            env=bare_env(base), cwd="/")
        if code != 0:
            return cat, mode, False, out
        try:
            res = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return cat, mode, False, out
        problems = []
        if any(ph != "done" for ph in res["phases"]):
            problems.append(f"phases {res['phases']} {res['messages']}")
        if res["errors"]:
            problems.append(f"errors {res['errors'][:3]}")
        if res["bad"]:
            problems.append(f"not ok: {res['bad']}")
        allowed, must = EXPECT[cat]
        for m in must:
            if m not in res["files"]:
                problems.append(f"missing {m}")
        for f in res["files"]:
            if not any(re.search(p, f) for p in allowed + ALWAYS_ALLOWED + (EXPECT["apps"][0] if cat == "apps" else [])):
                if not (cat == "apps" and f.startswith("Documents/Switchover/")):
                    problems.append(f"touched something outside {cat}: {f}")
        for c in EXPECT_CMDS.get(cat, []):
            if not any(x.startswith(c) or c in x for x in res["cmds"]):
                problems.append(f"didn't run {c}")
        if cat not in EXPECT_CMDS and res["cmds"]:
            problems.append(f"ran commands it shouldn't: {res['cmds']}")
        return cat, mode, not problems, "; ".join(problems)

    jobs = [(c, m) for c in from_cat for m in ("migrate", "bundle")]
    with ThreadPoolExecutor(WORKERS) as ex:
        for cat, mode, ok, detail in ex.map(one, jobs):
            rep.add("categories", f"{cat:10} {'migrate' if mode == 'migrate' else 'export -> import'}", ok, detail)


# -- 4. commands ------------------------------------------------------------------------------

def section_commands(rep):
    print("\n== Every command and script alone, bare environment (LANG=C, minimal PATH), run from /")
    with tempfile.TemporaryDirectory(prefix="iso cmd ") as base:
        sys.path[:0] = [TESTS]
        from winfixture import make_windows, put  # noqa: E402
        win = make_windows(os.path.join(base, "Windows drive"))
        home = os.path.join(base, "home dir")
        os.makedirs(home)
        launcher = os.path.join(REPO, "usb", "Run-Switchover.sh")
        env = bare_env(home)
        sw = ["bash", launcher]
        checks = [
            ("--version", sw + ["--version"], lambda c, o: c == 0 and "Switchover" in o),
            ("--help", sw + ["--help"], lambda c, o: c == 0 and "migrate" in o),
            ("scan", sw + ["scan", win], lambda c, o: c == 0 and "User: Alex" in o),
            ("scan (not Windows)", sw + ["scan", home], lambda c, o: c != 0 and "doesn't look like a Windows drive" in o),
            ("migrate --dry-run", sw + ["migrate", win, "--user", "Alex", "--dry-run"], lambda c, o: c == 0 and "Total" in o),
            ("migrate (answer no)", sw + ["migrate", win, "--user", "Alex", "--only", "desktop"],
             lambda c, o: c == 1 and not os.path.exists(os.path.join(home, "Desktop", "todo.txt"))),
            ("migrate -y", sw + ["migrate", win, "--user", "Alex", "--only", "desktop,pictures", "-y"],
             lambda c, o: c == 0 and os.path.exists(os.path.join(home, "Desktop", "todo.txt"))),
            ("export", sw + ["export", win, os.path.join(base, "usb", "bundle"), "--user", "Alex", "--only", "videos", "-y"],
             lambda c, o: c == 0 and "DONE" in o),
            ("import", sw + ["import", os.path.join(base, "usb", "bundle"), "-y"],
             lambda c, o: c == 0 and os.path.exists(os.path.join(home, "Videos", "clip.mp4"))),
            ("import (not a bundle)", sw + ["import", home], lambda c, o: c != 0 and "isn't a Switchover bundle" in o),
            ("bad category", sw + ["migrate", win, "--only", "nope"], lambda c, o: c != 0 and "Unknown categories" in o),
            ("bootcheck", sw + ["bootcheck"], lambda c, o: c == 0),
            ("disks", sw + ["disks"], lambda c, o: c == 0),
            ("preview_aliases", [PY, os.path.join(REPO, "usb", "switchover", "tools", "preview_aliases.py"),
                                 os.path.join(REPO, "usb"), "--check"], lambda c, o: c == 0 and "looks good" in o),
            ("make-stick.sh (no device)", ["bash", os.path.join(REPO, "build", "make-stick.sh")],
             lambda c, o: c != 0 and "say which stick" in o),
            ("make-stick.sh (refuses non-disk)", ["bash", os.path.join(REPO, "build", "make-stick.sh"), "/dev/null", "--dry-run"],
             lambda c, o: c != 0 and "isn't a block device" in o),
        ]
        for name, cmd, ok in checks:
            code, out = run(cmd, cwd="/", env=env, stdin="n\n")
            rep.add("commands", name, ok(code, out), f"exit {code}: {out}")

        # preview with a unicode ISO name in a C locale
        stick = os.path.join(base, "stick")
        put(stick, "ISO/Ubuntu-日本語.iso", b"x")
        put(stick, "aliases.txt", "alias 'Ubuntu' 'Ubuntu (日本語)'\n")
        code, out = run([PY, os.path.join(REPO, "usb", "switchover", "tools", "preview_aliases.py"), stick],
                        cwd="/", env=env)
        rep.add("commands", "preview_aliases (unicode, LANG=C)", code == 0 and "Ubuntu" in out, out)

        # the picker's web server alone: start, talk to it, stop it
        # no PYTHONUNBUFFERED on purpose: the address must arrive even through a pipe
        log = open(os.path.join(base, "ui.log"), "w+")
        p = subprocess.Popen(sw + ["ui", "--no-browser"], cwd="/", env=env, stdout=log, stderr=subprocess.STDOUT)
        url, ok, detail = None, False, ""
        try:
            deadline = time.time() + 20
            while time.time() < deadline and url is None:
                time.sleep(0.2)
                log.seek(0)
                m = re.search(r"(http://127\.0\.0\.1:\d+)/#t=(\S+)", log.read())
                if m:
                    url, token = m.group(1), m.group(2)
            if url:
                def call(path, body=None):
                    req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                                 headers={"X-Switchover-Token": token, "Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return json.loads(r.read())
                envj = call("/api/env")
                opened = call("/api/open", {"path": win})
                for _ in range(100):
                    st = call("/api/scan")
                    if st["phase"] != "running":
                        break
                    time.sleep(0.1)
                plan = call("/api/plan", {"selection": {"user": "Alex", "categories": ["videos"]}, "target": {"kind": "home"}})
                call("/api/quit", {})
                p.wait(timeout=10)
                ok = envj.get("version") and opened.get("ok") and st.get("phase") == "done" and plan.get("ok") and p.returncode == 0
                detail = json.dumps({"env": bool(envj), "open": opened, "scan": st.get("phase"), "plan_ok": plan.get("ok")})
            else:
                detail = "server never printed its address"
        except Exception as e:
            detail = repr(e)
        finally:
            if p.poll() is None:
                p.kill()
            log.close()
        rep.add("commands", "ui server (start, scan, plan, quit)", bool(ok), detail)


def main():
    want = set(sys.argv[1:]) or {"tests", "modules", "categories", "commands"}
    rep = Report()
    t0 = time.time()
    if "modules" in want:
        section_modules(rep)
    if "categories" in want:
        section_categories(rep)
    if "commands" in want:
        section_commands(rep)
    if "tests" in want:
        section_tests(rep)
    print(f"\n({time.time() - t0:.0f}s, running as uid {os.getuid()})")
    return rep.summary()


if __name__ == "__main__":
    sys.exit(main())
