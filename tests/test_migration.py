# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Tests for the migration tool (usb/switchover/swmigrate)."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "usb", "switchover")]

from hivebuilder import REG_BINARY, REG_DWORD, REG_MULTI_SZ, REG_QWORD, REG_SZ, write_hive  # noqa: E402
from winfixture import make_wifi_exports, make_windows, put, wifi_xml  # noqa: E402

from swmigrate import (apps, bootcheck, browsers, cli, disks, fsutil, maps, migrate,  # noqa: E402
                       regf, steam, wifi, windows)
from swmigrate.linuxenv import SettingsApplier, xdg_dirs  # noqa: E402
from swmigrate.model import CATEGORIES, App, Selection  # noqa: E402


class Recorder:
    """Stands in for subprocess: records commands, answers like nmcli/timedatectl."""

    def __init__(self, answers=None):
        self.cmds = []
        self.answers = answers or {}

    def __call__(self, cmd):
        self.cmds.append(list(cmd))
        for prefix, ans in self.answers.items():
            if " ".join(cmd).startswith(prefix):
                return ans
        return 0, ""


def applier(rec):
    return SettingsApplier(desktop="kde", run=rec, which=lambda *n: n[0])


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.win = make_windows(os.path.join(self.tmp, "win"))
        self.wifi_dir = make_wifi_exports(os.path.join(self.tmp, "stick", "switchover", "handoff", "wifi"))
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self, **kw):
        return windows.scan(self.win, wifi_dir=self.wifi_dir, **kw)

    def migration(self, inv, sel=None, target=None, rec=None, **kw):
        rec = rec or Recorder()
        sel = sel or Selection(user="Alex", categories=list(CATEGORIES))
        target = target or migrate.HomeTarget(self.home)
        kw.setdefault("live", False)
        kw.setdefault("firefox_running", lambda: False)
        return migrate.Migration(inv, sel, target, applier=applier(rec), wifi_runner=rec, **kw)


# ---------------------------------------------------------------------------------

class Registry(unittest.TestCase):
    def test_values_and_lists(self):
        spec = {"A": {"B": {"@s": (REG_SZ, "hi"), "@d": (REG_DWORD, 0xDEADBEEF), "@q": (REG_QWORD, 1 << 40),
                            "@m": (REG_MULTI_SZ, ["x", "y"]), "@b": (REG_BINARY, b"\x01\x02"),
                            "@big": (REG_BINARY, bytes(range(256)) * 100), "@": (REG_SZ, "default")}},
                "Ünicode": {"Ключ": {"@v": (REG_SZ, "ok")}}}
        for kind in ("lf", "li", "ri"):
            with self.subTest(kind):
                path = os.path.join(tempfile.mkdtemp(), "hive")
                write_hive(path, spec, list_kind=kind)
                with regf.Hive.open(path) as h:
                    vals = h.key("a\\b").value_map()
                    self.assertEqual(vals["s"], "hi")
                    self.assertEqual(vals["d"], 0xDEADBEEF)
                    self.assertEqual(vals["q"], 1 << 40)
                    self.assertEqual(vals["m"], ["x", "y"])
                    self.assertEqual(vals["b"], b"\x01\x02")
                    self.assertEqual(vals["big"], bytes(range(256)) * 100)
                    self.assertEqual(vals[""], "default")
                    self.assertEqual(h.value("ünicode\\ключ", "v"), "ok")
                    self.assertIsNone(h.key("A\\nope"))

    def test_not_a_hive(self):
        path = os.path.join(tempfile.mkdtemp(), "x")
        with open(path, "wb") as f:
            f.write(b"nope" * 2000)
        with self.assertRaises(regf.HiveError):
            regf.Hive.open(path)


class Maps(unittest.TestCase):
    def test_every_time_zone_exists(self):
        import zoneinfo
        for win, iana in maps.WINDOWS_TO_IANA.items():
            with self.subTest(win):
                zoneinfo.ZoneInfo(iana)

    def test_keyboards(self):
        self.assertEqual(maps.klids_to_xkb(["00000409", "00020409", "00000407", "00000409"]), ["us", "us(intl)", "de"])
        self.assertEqual(maps.klid_to_xkb("d0010407"), "de")   # substitute ID falls back to language
        self.assertIsNone(maps.klid_to_xkb("bogus"))
        self.assertEqual(maps.split_xkb("us(intl)"), ("us", "intl"))


class Scanner(Base):
    def test_windows_info(self):
        w = self.scan().windows
        self.assertEqual(w.product, "Windows 11 Pro")
        self.assertEqual((w.computer_name, w.timezone, w.system_drive), ("GAMING-PC", "America/Los_Angeles", "C"))
        self.assertTrue(w.fast_startup)
        self.assertFalse(w.hibernated)
        self.assertFalse(w.rtc_is_utc)

    def test_hibernated_warns(self):
        put(self.win, "hiberfil.sys", b"HIBR" + b"\x00" * 100)
        inv = self.scan(with_sizes=False)
        self.assertTrue(inv.windows.hibernated)
        self.assertTrue(any("Fast Startup" in w for w in inv.warnings))

    def test_users_and_folders(self):
        inv = self.scan()
        self.assertEqual([u.name for u in inv.users], ["Alex", "Sam"])   # Public/Default skipped
        alex = inv.user("alex")
        docs = alex.folders["documents"]
        self.assertTrue(docs.path.endswith(os.path.join("OneDrive", "Documents")))   # followed redirection
        self.assertEqual((docs.stats.files, docs.stats.skipped), (2, 1))              # ~$ lock file skipped
        self.assertIsNone(alex.folders["music"].path)
        self.assertIn("drive D:", alex.folders["music"].note)
        self.assertEqual(alex.folders["desktop"].stats.skipped, 2)                     # desktop.ini + .lnk
        od = alex.folders["onedrive"]
        self.assertEqual(od.exclude, [docs.path])
        self.assertEqual(od.stats.files, 1)                                            # Documents not counted twice
        with self.assertRaises(LookupError):
            inv.user(None)

    def test_settings_browsers_fonts(self):
        alex = self.scan().user("Alex")
        s = alex.settings
        self.assertTrue(s.wallpaper.endswith("wall.jpg"))
        self.assertTrue(s.dark_mode)
        self.assertEqual(s.keyboard_xkb, ["us", "de"])
        self.assertEqual(s.locale, "en-US")
        ids = {b.id: b for b in alex.browsers}
        self.assertEqual(set(ids), {"firefox:abc123.default-release", "chrome:Default"})
        self.assertEqual(ids["chrome:Default"].name, "Personal")
        self.assertEqual(ids["chrome:Default"].bookmarks, 2)
        self.assertEqual([f.name for f in alex.fonts], ["CoolFont.ttf"])

    def test_steam_and_apps(self):
        alex = self.scan().user("Alex")
        self.assertEqual([(g.appid, g.name) for g in alex.steam], [("620", "Portal 2")])
        by = {a.name: a for a in alex.apps}
        self.assertNotIn("Hidden thing", by)
        self.assertNotIn("Security Update for X", by)
        self.assertEqual(by["Discord"].status, "native")
        self.assertEqual(by["Discord"].flatpak, "com.discordapp.Discord")
        self.assertEqual(by["Adobe Photoshop 2025"].status, "alternative")
        self.assertEqual(by["Microsoft Visual C++ 2022 X64 Minimum Runtime"].status, "ignore")
        self.assertEqual(by["Some Obscure Tool"].status, "unknown")
        self.assertEqual(by["Microsoft Visual Studio Code (User)"].scope, "user")
        self.assertEqual(sum(1 for a in alex.apps if a.name == "Discord"), 1)

    def test_wifi_exports(self):
        nets = {p.name: p for p in self.scan(with_sizes=False).wifi}
        self.assertTrue(nets["HomeNet"].supported)
        self.assertEqual(nets["HomeNet"].key, "hunter22")
        self.assertTrue(nets["Cafe"].supported)
        self.assertFalse(nets["Work"].supported)
        self.assertFalse(nets["NoKey"].supported)
        self.assertEqual(wifi.nmcli_command(nets["New6E"])[-2:], ["wifi-sec.psk", "s3cret!!"])
        self.assertIn("sae", wifi.nmcli_command(nets["New6E"]))

    def test_not_windows(self):
        with self.assertRaises(ValueError):
            windows.scan(self.home)

    def test_inventory_is_json(self):
        json.dumps(self.scan().to_dict())


class Copying(Base):
    def test_full_migration_to_home(self):
        put(self.home, "Desktop/todo.txt", "mine")
        rec = Recorder({"nmcli -t": (0, "HomeNet\n")})
        m = self.migration(self.scan(), rec=rec)
        p = m.run()
        self.assertEqual(p.phase, "done", p.message)
        self.assertEqual(p.errors, [])
        H = lambda *a: os.path.join(self.home, *a)  # noqa: E731
        with open(H("Desktop", "todo.txt")) as f:
            self.assertEqual(f.read(), "mine")                       # never overwritten
        with open(H("Desktop", "todo (from Windows).txt")) as f:
            self.assertEqual(f.read(), "buy milk")
        self.assertFalse(os.path.exists(H("Desktop", "desktop.ini")))
        self.assertFalse(os.path.exists(H("Desktop", "Game.lnk")))
        self.assertTrue(os.path.exists(H("Documents", "School", "notes.txt")))
        self.assertFalse(os.path.exists(H("Documents", "~$essay.docx")))
        self.assertFalse(os.path.exists(H("Documents", "old-local.txt")))   # Documents was redirected
        self.assertTrue(os.path.exists(H("OneDrive", "Shared", "photo.png")))
        self.assertFalse(os.path.exists(H("OneDrive", "Documents")))         # not copied twice
        self.assertTrue(os.path.exists(H(".local", "share", "fonts", "From Windows", "CoolFont.ttf")))
        # Firefox profile moved, locks skipped, registered as default
        ff = H(".mozilla", "firefox")
        prof = os.path.join(ff, "abc123.default-release.windows")
        self.assertTrue(os.path.exists(os.path.join(prof, "logins.json")))
        self.assertFalse(os.path.exists(os.path.join(prof, "parent.lock")))
        self.assertFalse(os.path.exists(os.path.join(prof, "compatibility.ini")))
        with open(os.path.join(ff, "profiles.ini")) as f:
            ini = f.read()
        self.assertIn("Path=abc123.default-release.windows", ini)
        self.assertIn("Default=1", ini)
        # Chrome: portable files only, bookmarks exported as HTML
        self.assertTrue(os.path.exists(H(".config", "google-chrome", "Default", "History")))
        self.assertFalse(os.path.exists(H(".config", "google-chrome", "Default", "Login Data")))
        with open(H("Documents", "Switchover", "Bookmarks - Google Chrome - Personal.html")) as f:
            html = f.read()
        self.assertIn('HREF="https://example.com/?a=1&amp;b=2"', html)
        self.assertIn("Example &amp; Co", html)
        # wallpaper, settings, Wi-Fi commands
        self.assertTrue(os.path.exists(H("Pictures", "Wallpapers", "Windows wallpaper.jpg")))
        flat = [" ".join(c) for c in rec.cmds]
        self.assertIn("plasma-apply-colorscheme BreezeDark", flat)
        self.assertIn("timedatectl set-timezone America/Los_Angeles", flat)
        self.assertTrue(any(c.startswith("kwriteconfig6 --file kxkbrc --group Layout --key LayoutList us,de") for c in flat))
        self.assertFalse(any("con-name HomeNet" in c for c in flat))          # already existed
        self.assertTrue(any("con-name New6E" in c for c in flat))
        # apps report and script
        script = H("Documents", "Switchover", "install-apps.sh")
        self.assertTrue(os.access(script, os.X_OK))
        with open(script) as f:
            sh = f.read()
        self.assertIn("flathub com.discordapp.Discord", sh)
        self.assertIn("flathub org.gimp.GIMP", sh)                            # Photoshop -> first alternative
        self.assertNotIn("Visual C++", sh)
        self.assertTrue(os.path.exists(H("SteamLibrary-from-Windows", "steamapps", "common", "Portal 2", "portal2.exe")))
        self.assertTrue(os.path.exists(H("Documents", "Switchover", "switchover-log.txt")))

    def test_rerun_resumes(self):
        inv = self.scan()
        self.migration(inv).run()
        p = self.migration(inv).run()
        self.assertEqual(p.phase, "done")
        self.assertEqual((p.copied, p.renamed), (0, 0))
        self.assertGreater(p.already_there, 10)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Desktop", "todo (from Windows 2).txt")))

    def test_firefox_open_is_reported_not_fatal(self):
        m = self.migration(self.scan(), Selection(user="Alex", categories=["browsers", "desktop"]),
                           firefox_running=lambda: True)
        p = m.run()
        self.assertEqual(p.phase, "done")
        res = {r["category"]: r for r in p.results}
        self.assertFalse(res["browsers"]["ok"])
        self.assertIn("Close it", res["browsers"]["message"])
        self.assertTrue(res["desktop"]["ok"])

    def test_cancel(self):
        m = self.migration(self.scan())
        m.cancel.set()
        p = m.run()
        self.assertEqual(p.phase, "cancelled")
        self.assertFalse(any(f.startswith(".switchover-") and f.endswith(".part") for _, _, fs in os.walk(self.home) for f in fs))

    def test_online_only_files_skipped(self):
        real = fsutil.looks_online_only
        with mock.patch.object(fsutil, "looks_online_only", lambda st: st.st_size == 5002 or real(st)):
            inv = self.scan()
            self.assertEqual(inv.user("Alex").folders["documents"].stats.online_only, 1)
            p = self.migration(inv, Selection(user="Alex", categories=["documents"])).run()
        self.assertEqual(p.online_only, 1)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Documents", "essay.docx")))
        self.assertTrue(any(r["category"] == "online" for r in p.results))

    def test_symlinks_not_followed(self):
        inv = self.scan()
        files = [rel for _, rel, _, _ in fsutil.walk_files(inv.user("Alex").profile)]
        self.assertFalse(any(rel.startswith("My Documents") for rel in files))

    def test_live_session_blocks_home(self):
        plan = self.migration(self.scan(), live=True).plan()
        self.assertFalse(plan["ok"])
        self.assertIn("live session", plan["problems"][0])

    def test_destination_inside_windows_refused(self):
        m = self.migration(self.scan(), target=migrate.BundleTarget(os.path.join(self.win, "bundle")))
        self.assertFalse(m.plan()["ok"])

    def test_not_enough_space(self):
        with mock.patch.object(migrate, "_free_space", lambda p: 10):
            plan = self.migration(self.scan()).plan()
        self.assertFalse(plan["ok"])
        self.assertIn("Not enough space", plan["problems"][-1])

    def test_settings_not_applied_when_asked(self):
        rec = Recorder()
        sel = Selection(user="Alex", categories=["settings"], apply_settings=False)
        self.migration(self.scan(), sel, rec=rec).run()
        self.assertEqual(rec.cmds, [])
        self.assertTrue(os.path.exists(os.path.join(self.home, "Pictures", "Wallpapers", "Windows wallpaper.jpg")))

    def test_delete_wifi_exports_after_import(self):
        sel = Selection(user="Alex", categories=["wifi"], delete_wifi_export=True)
        self.migration(self.scan(), sel).run()
        left = sorted(os.listdir(self.wifi_dir))
        self.assertEqual(left, ["Wi-Fi-NoKey.xml", "Wi-Fi-Work.xml"])   # only unsupported ones remain

    def test_xdg_dirs(self):
        put(self.home, ".config/user-dirs.dirs", 'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\nXDG_MUSIC_DIR="$HOME"\n')
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}):
            d = xdg_dirs(self.home)
        self.assertEqual(d["documents"], os.path.join(self.home, "Dokumente"))
        self.assertEqual(d["music"], os.path.join(self.home, "Music"))   # never straight into home


class Bundles(Base):
    def test_export_then_import(self):
        inv = self.scan()
        bundle = os.path.join(self.tmp, "usb", "bundle")
        p = self.migration(inv, target=migrate.BundleTarget(bundle)).run()
        self.assertEqual(p.phase, "done", p.message)
        with open(os.path.join(bundle, migrate.BUNDLE_MANIFEST)) as f:
            man = json.load(f)
        self.assertTrue(man["complete"])
        self.assertNotIn(self.win, json.dumps(man))         # no absolute paths from the source
        self.assertEqual(oct(os.stat(os.path.join(bundle, "wifi", "Wi-Fi-HomeNet.xml")).st_mode & 0o777), "0o600")

        binv = migrate.load_bundle(bundle)
        self.assertEqual(binv.kind, "bundle")
        self.assertEqual(binv.windows.timezone, "America/Los_Angeles")
        rec = Recorder()
        p2 = self.migration(binv, Selection(categories=list(CATEGORIES)), rec=rec).run()
        self.assertEqual(p2.phase, "done", p2.message)
        self.assertEqual(p2.errors, [])
        H = lambda *a: os.path.join(self.home, *a)  # noqa: E731
        for rel in [("Documents", "essay.docx"), ("Desktop", "todo.txt"), ("OneDrive", "Shared", "photo.png"),
                    (".mozilla", "firefox", "abc123.default-release.windows", "places.sqlite"),
                    (".config", "google-chrome", "Default", "Bookmarks"),
                    (".local", "share", "fonts", "From Windows", "CoolFont.ttf"),
                    ("SteamLibrary-from-Windows", "steamapps", "common", "Portal 2", "portal2.exe"),
                    ("Pictures", "Wallpapers", "Windows wallpaper.jpg")]:
            self.assertTrue(os.path.exists(H(*rel)), rel)
        self.assertTrue(any("con-name HomeNet" in " ".join(c) for c in rec.cmds))

    def test_bundle_holds_only_what_was_picked(self):
        bundle = os.path.join(self.tmp, "only-pictures")
        self.migration(self.scan(), Selection(user="Alex", categories=["pictures"]),
                       target=migrate.BundleTarget(bundle)).run()
        binv = migrate.load_bundle(bundle)
        u = binv.users[0]
        self.assertEqual(set(u.folders), {"pictures"})
        self.assertEqual((u.apps, u.fonts, u.browsers, u.steam, binv.wifi), ([], [], [], [], []))
        self.assertIsNone(u.settings.dark_mode)
        self.assertIsNone(binv.windows.timezone)
        rec = Recorder()
        p = self.migration(binv, Selection(categories=list(CATEGORIES)), rec=rec).run()   # import "everything"
        self.assertEqual(p.phase, "done")
        self.assertEqual(rec.cmds, [])                       # no theme, time zone, keyboard or Wi-Fi changes
        self.assertFalse(os.path.exists(os.path.join(self.home, "Documents", "Switchover", "install-apps.sh")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "Pictures", "Trips", "beach.jpg")))

    def test_bundle_must_be_empty_folder(self):
        put(self.tmp, "full/something.txt", "x")
        m = self.migration(self.scan(), target=migrate.BundleTarget(os.path.join(self.tmp, "full")))
        self.assertFalse(m.plan()["ok"])

    def test_bundle_paths_cannot_escape(self):
        b = os.path.join(self.tmp, "evil")
        os.makedirs(b)
        inv = {"kind": "bundle", "root": ".", "users": [{"name": "x", "profile": "", "folders": {
            "documents": {"category": "documents", "path": "../../etc", "stats": {}}}}]}
        with open(os.path.join(b, migrate.BUNDLE_MANIFEST), "w") as f:
            json.dump({"format": migrate.BUNDLE_FORMAT, "complete": True, "inventory": inv}, f)
        with self.assertRaises(ValueError):
            migrate.load_bundle(b)

    def test_incomplete_bundle_warns(self):
        b = os.path.join(self.tmp, "half")
        m = self.migration(self.scan(), Selection(user="Alex", categories=["desktop"]), target=migrate.BundleTarget(b))
        m.cancel.set()
        m.run()
        self.assertTrue(any("wasn't finished" in w for w in migrate.load_bundle(b).warnings))


class Pieces(unittest.TestCase):
    def test_vdf(self):
        d = steam.parse_vdf('"a"\n{\n "b" "c\\\\d"\n "e" { "f" "\\"q\\"" }\n}')
        self.assertEqual(d, {"a": {"b": "c\\d", "e": {"f": '"q"'}}})

    def test_install_script_and_report(self):
        items = [apps.classify(App(name=n)) for n in ("Discord", "Git", "LTspice XVII", "Totally Unknown", "Steam")]
        sh = apps.install_script(items)
        self.assertIn("sudo apt-get install -y git", sh)
        self.assertIn("flathub com.valvesoftware.Steam", sh)
        self.assertNotIn("LTspice", sh)
        only = apps.install_script(items, chosen=["Discord"])
        self.assertNotIn("Steam", only.split("Flathub ==")[-1])
        html = apps.report_html(items + [apps.classify(App(name="<script>x</script>"))])
        self.assertNotIn("<script>x", html)
        self.assertIn("Windows only", html)

    def test_app_map_is_valid(self):
        import re
        entries = apps.load_map()
        statuses = {"native", "preinstalled", "alternative", "web", "windows-only", "ignore"}
        for e in entries:
            with self.subTest(e["match"]):
                self.assertIn(e["status"], statuses)
                re.compile(e["match"])
                if e.get("flatpak"):
                    self.assertRegex(e["flatpak"], r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$")
                for a in e.get("alternatives", []):
                    self.assertIn("name", a)

    def test_bookmarks_html_structure(self):
        html = browsers.chromium_bookmarks_html({"roots": {"bookmark_bar": {"type": "folder", "name": "Bar", "children": [
            {"type": "url", "name": "A", "url": "https://a.example", "date_added": "13300000000000000"}]}}})
        self.assertIn("<!DOCTYPE NETSCAPE-Bookmark-file-1>", html)
        self.assertIn('ADD_DATE="1655526400"', html)

    def test_firefox_register_keeps_existing_profiles(self):
        base = tempfile.mkdtemp()
        put(base, "profiles.ini", "[Install123]\nDefault=old.default\nLocked=1\n\n[Profile0]\nName=default\n"
                                  "IsRelative=1\nPath=old.default\nDefault=1\n\n[General]\nStartWithLastProfile=1\n")
        put(base, "installs.ini", "[123]\nDefault=old.default\nLocked=1\n")
        browsers.register_firefox_profile(base, "new.windows", "From Windows")
        browsers.register_firefox_profile(base, "new.windows", "From Windows")   # twice: no duplicates
        import configparser
        cp = configparser.RawConfigParser()
        cp.read(os.path.join(base, "profiles.ini"))
        profiles = [s for s in cp.sections() if s.startswith("Profile")]
        self.assertEqual(len(profiles), 2)
        self.assertEqual(cp.get("Install123", "Default"), "new.windows")
        self.assertFalse(cp.has_option("Profile0", "Default"))
        ic = configparser.RawConfigParser()
        ic.read(os.path.join(base, "installs.ini"))
        self.assertEqual(ic.get("123", "Default"), "new.windows")
        self.assertTrue(os.path.exists(os.path.join(base, "profiles.ini.before-switchover")))
        with open(os.path.join(base, "profiles.ini.before-switchover")) as f:
            self.assertIn("Path=old.default\nDefault=1", f.read())

    def test_wifi_hex_ssid_and_bad_files(self):
        d = tempfile.mkdtemp()
        put(d, "a.xml", wifi_xml("Café").replace("<name>Café</name></SSID>", "</SSID>"))
        put(d, "b.xml", "not xml")
        put(d, "c.txt", "ignored")
        nets = wifi.load_exports(d)
        self.assertEqual([n.ssid for n in nets], ["Café"])


class Disks(unittest.TestCase):
    LSBLK = {"blockdevices": [{"name": "sda", "path": "/dev/sda", "type": "disk", "model": "Samsung SSD ", "rm": "0",
                               "children": [
        {"name": "sda1", "path": "/dev/sda1", "type": "part", "fstype": "vfat", "pkname": "sda"},
        {"name": "sda3", "path": "/dev/sda3", "type": "part", "fstype": "ntfs", "label": "OS", "size": 100,
         "mountpoints": [None], "pkname": "sda"},
        {"name": "sda4", "path": "/dev/sda4", "type": "part", "fstype": "BitLocker", "size": 200, "pkname": "sda",
         "children": [{"name": "dm-0", "path": "/dev/dm-0", "type": "crypt", "fstype": "ntfs", "label": "Data",
                       "mountpoints": ["/media/u/Data"], "pkname": "sda4"}]},
        {"name": "sda5", "path": "/dev/sda5", "type": "part", "fstype": "BitLocker", "size": 300, "pkname": "sda"}]}]}

    def runner(self, cmd):
        if cmd[0] == "lsblk":
            return 0, json.dumps(self.LSBLK)
        if cmd[:2] == ["udisksctl", "mount"]:
            return 0, f"Mounted {cmd[3]} at /media/u/OS"
        return 1, "?"

    def test_list(self):
        parts = {p.device: p for p in disks.list_partitions(self.runner)}
        self.assertEqual(set(parts), {"/dev/sda3", "/dev/sda4", "/dev/sda5"})
        self.assertEqual(parts["/dev/sda3"].model, "Samsung SSD")
        self.assertIsNone(parts["/dev/sda3"].mountpoint)
        self.assertEqual(parts["/dev/sda4"].unlocked_as, "/dev/dm-0")
        self.assertEqual(parts["/dev/sda4"].mountpoint, "/media/u/Data")
        self.assertTrue(parts["/dev/sda5"].locked)

    def test_mount_messages(self):
        self.assertEqual(disks.mount_readonly("/dev/x", lambda c: (0, "Mounted /dev/x at /media/u/W.\n")), ("/media/u/W", ""))
        self.assertEqual(disks.mount_readonly("/dev/x", lambda c: (1, "Error: Device /dev/x is already mounted at `/mnt/w'.")), ("/mnt/w", ""))
        mp, err = disks.mount_readonly("/dev/x", lambda c: (1, "The disk contains an unclean file system (0, 0). Metadata kept in Windows cache, hibernated"))
        self.assertIsNone(mp)
        self.assertIn("Restart", err)

    def test_unlock_key_file_is_removed(self):
        seen = {}

        def run(cmd):
            kf = cmd[cmd.index("--key-file") + 1]
            with open(kf) as f:
                seen["key"] = f.read()
            seen["path"] = kf
            return 0, "Unlocked /dev/sda5 as /dev/dm-1."
        self.assertEqual(disks.unlock_bitlocker("/dev/sda5", " 1234-5678 \n", run), ("/dev/dm-1", ""))
        self.assertEqual(seen["key"], "1234-5678")
        self.assertFalse(os.path.exists(seen["path"]))
        self.assertIsNone(disks.unlock_bitlocker("/dev/sda5", "", run)[0])


class BootCheck(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.default = put(self.d, "grub", 'GRUB_DEFAULT=0\nGRUB_TIMEOUT_STYLE=hidden\nGRUB_TIMEOUT=0\n')
        self.dropins = os.path.join(self.d, "grub.d")
        os.makedirs(self.dropins)
        self.cfg = put(self.d, "grub.cfg", "menuentry 'Ubuntu' {\n}\n")

    def check(self, **kw):
        kw.setdefault("run", lambda c: (0, "no"))
        return bootcheck.check(grub_default=self.default, dropin_dir=self.dropins, grub_cfg=self.cfg,
                               live=False, has_os_prober=True, **kw)

    def test_windows_missing(self):
        r = self.check()
        self.assertTrue(r.applicable)
        self.assertTrue(r.can_fix_menu)
        self.assertIn("isn't in the boot menu", r.issues[0])

    def test_all_good_after_fix(self):
        put(self.dropins, "99-switchover.cfg", bootcheck.dropin_content(10))
        put(self.d, "grub.cfg", "menuentry 'Ubuntu' {}\nmenuentry 'Windows Boot Manager (on /dev/sda1)' {}\n")
        r = self.check(windows_rtc_utc=False, run=lambda c: (0, "yes"))
        self.assertEqual(r.issues, [])
        self.assertEqual(r.timeout, "10")

    def test_clock_mismatch(self):
        r = self.check(windows_rtc_utc=False, run=lambda c: (0, "no"))
        self.assertTrue(r.can_fix_clock)
        r = self.check(windows_rtc_utc=True, run=lambda c: (0, "no"))
        self.assertFalse(r.can_fix_clock)

    def test_live_not_applicable(self):
        self.assertFalse(bootcheck.check(live=True).applicable)

    def test_fix_menu_command(self):
        got = {}

        def run(cmd, stdin):
            got["cmd"], got["stdin"] = cmd, stdin
            return 0, ""
        ok, msg = bootcheck.fix_menu(99, run_with_input=run)
        self.assertTrue(ok)
        self.assertEqual(got["cmd"][:3], ["pkexec", "/bin/sh", "-c"])
        self.assertIn("update-grub", got["cmd"][3])
        self.assertIn("GRUB_TIMEOUT=60", got["stdin"])          # clamped
        self.assertIn("GRUB_DISABLE_OS_PROBER=false", got["stdin"])


class CommandLine(Base):
    def run_cli(self, *args, stdin=""):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("builtins.input", lambda *_: stdin), \
                mock.patch.object(migrate.Migration, "__init__", _patched_init(migrate.Migration.__init__)):
            try:
                code = cli.main(list(args))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def test_scan(self):
        code, out = self.run_cli("scan", self.win)
        self.assertEqual(code, 0)
        self.assertIn("Windows 11 Pro", out)
        self.assertIn("User: Alex", out)
        self.assertIn("Browser: chrome 'Personal'", out)

    def test_migrate_needs_user_when_several(self):
        code, out = self.run_cli("migrate", self.win, "--dry-run")
        self.assertIn("pick a user", str(code) + out)

    def test_dry_run_and_decline(self):
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            code, out = self.run_cli("migrate", self.win, "--user", "Alex", "--only", "desktop,documents", "--dry-run")
            self.assertEqual(code, 0, out)
            self.assertIn("Desktop", out)
            code, out = self.run_cli("migrate", self.win, "--user", "Alex", "--only", "desktop", stdin="n")
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(os.path.join(self.home, "Desktop", "todo.txt")))

    def test_export_import(self):
        bundle = os.path.join(self.tmp, "b")
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            code, out = self.run_cli("export", self.win, bundle, "--user", "Alex", "--only", "desktop,pictures", "-y")
            self.assertEqual(code, 0, out)
            code, out = self.run_cli("import", bundle, "--only", "desktop,pictures", "-y")
            self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(os.path.join(self.home, "Pictures", "Trips", "beach.jpg")))

    def test_bad_category(self):
        code, out = self.run_cli("migrate", self.win, "--only", "desktop,nonsense")
        self.assertIn("Unknown categories", str(code))


def _patched_init(orig):
    """CLI runs use fakes for system commands, and never think they're live."""
    def init(self, inv, sel, target, applier=None, wifi_runner=None, firefox_running=None, live=None):
        rec = Recorder()
        orig(self, inv, sel, target, applier=SettingsApplier(desktop="kde", run=rec, which=lambda *n: n[0]),
             wifi_runner=rec, firefox_running=lambda: False, live=False)
    return init


if __name__ == "__main__":
    unittest.main()
