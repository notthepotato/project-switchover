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
from swmigrate.linuxenv import SettingsApplier, is_live_session, xdg_dirs  # noqa: E402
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
        try:
            import zoneinfo
        except ImportError:
            self.skipTest("needs Python 3.9")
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
        with mock.patch.object(fsutil, "looks_online_only", lambda p, st: st.st_size == 5002 or real(p, st)):
            inv = self.scan()
            self.assertEqual(inv.user("Alex").folders["documents"].stats.online_only, 1)
            p = self.migration(inv, Selection(user="Alex", categories=["documents"])).run()
        self.assertEqual(p.online_only, 1)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Documents", "essay.docx")))
        self.assertTrue(any(r["category"] == "online" for r in p.results))

    def test_symlinks_not_followed(self):
        inv = self.scan()
        files = [rel for _, rel, _, _ in fsutil.walk_files(inv.user("Alex").profile)]
        self.assertFalse(any(rel.startswith("My Documents") for rel in files))   # Windows' own link: not even mentioned
        # a link somebody made themselves isn't followed either, but it is mentioned
        os.symlink("/mnt/d/Projects", os.path.join(self.win, "Users", "Alex", "Desktop", "Projects"))
        p = self.migration(self.scan(), Selection(user="Alex", categories=["desktop"])).run()
        self.assertEqual((p.phase, p.links, p.error_count), ("done", 1, 0))
        self.assertIn("weren't followed", next(r["message"] for r in p.results if r["category"] == "links"))

    def test_live_session_is_noticed(self):
        with tempfile.TemporaryDirectory() as d:
            mark, cmdline = os.path.join(d, "mark"), os.path.join(d, "cmdline")
            for text, live in (("BOOT_IMAGE=/boot/vmlinuz root=UUID=1 ro quiet splash", False),
                               ("BOOT_IMAGE=/vmlinuz iso-scan/filename=/ISO/kubuntu.iso --- quiet splash", True),
                               ("boot=casper quiet", True), ("boot=live findiso=/ISO/debian.iso", True)):
                with open(cmdline, "w") as f:
                    f.write(text)
                self.assertEqual(is_live_session(cmdline, mark), live, text)
            with open(cmdline, "w") as f:
                f.write("BOOT_IMAGE=/casper/vmlinuz --- quiet splash")
            open(mark, "w").close()
            self.assertTrue(is_live_session(cmdline, mark))

    def test_live_session_blocks_home(self):
        plan = self.migration(self.scan(), live=True).plan()
        self.assertFalse(plan["ok"])
        self.assertIn("live session", plan["problems"][0])

    def test_bundle_in_memory_or_on_read_only_drive_refused(self):
        def plan(live):
            return self.migration(self.scan(), target=migrate.BundleTarget(os.path.join(self.tmp, "b")), live=live).plan()
        for kind in ("overlay", "tmpfs"):
            with mock.patch.object(migrate, "filesystem_type", lambda p: kind):
                self.assertIn("only exists in memory", " ".join(plan(True)["problems"]))
                self.assertTrue(plan(False)["ok"])
        with mock.patch.object(migrate, "filesystem_type", lambda p: "ntfs"):
            self.assertTrue(plan(True)["ok"])
            with mock.patch.object(migrate, "is_read_only_mount", lambda p: True):
                self.assertIn("read-only", " ".join(plan(True)["problems"]))

    def test_bundle_on_the_disk_of_windows_warns(self):
        disks_of = {"win": {"nvme0n1"}, "b": {"nvme0n1"}, "usb": {"sda"}}
        with mock.patch.object(migrate, "physical_disks", lambda p: disks_of[os.path.basename(p)]):
            for name, same in (("b", True), ("usb", False)):
                m = self.migration(self.scan(), Selection(user="Alex", categories=["desktop"]),
                                   target=migrate.BundleTarget(os.path.join(self.tmp, name)))
                self.assertEqual(migrate.SAME_DISK in m.plan()["warnings"], same)
                p = m.run()
                self.assertEqual((p.phase, migrate.SAME_DISK in p.keep_windows), ("done", same))

    def test_physical_disks(self):
        block = os.path.join(self.tmp, "block")
        dev = os.path.join(self.tmp, "devices")
        put(dev, "nvme0n1/nvme0n1p3/partition", "3")
        os.makedirs(os.path.join(dev, "dm-0", "slaves", "nvme0n1p3"))
        os.makedirs(os.path.join(dev, "sda"))
        os.makedirs(block)
        for name, to in (("nvme0n1p3", "nvme0n1/nvme0n1p3"), ("dm-0", "dm-0"), ("sda", "sda")):
            os.symlink(os.path.join(dev, to), os.path.join(block, name))
        for source, want in (("/dev/nvme0n1p3", {"nvme0n1"}), ("/dev/dm-0", {"nvme0n1"}), ("/dev/sda", {"sda"}),
                             ("tmpfs", set()), ("/dev/gone", set())):
            with mock.patch.object(fsutil, "_mount_of", lambda p: ("ntfs", source)):
                self.assertEqual(fsutil.physical_disks("/x", block), want, source)

    @mock.patch.object(migrate, "physical_disks", lambda p: set())
    def test_bundle_names_the_accounts_it_lacks(self):
        put(self.win, "Users/Sam/Desktop/plans.txt", "x")
        inv = self.scan()
        self.assertEqual({u.name for u in inv.users}, {"Alex", "Sam"})
        target = migrate.BundleTarget(os.path.join(self.tmp, "b"))
        first = self.migration(inv, Selection(user="Alex", categories=["desktop"]), target=target).run()
        self.assertIn("Sam", " ".join(first.keep_windows))
        self.assertNotIn("Alex", " ".join(first.keep_windows))
        second = self.migration(inv, Selection(user="Sam", categories=["desktop"]), target=target).run()
        self.assertEqual((second.phase, second.keep_windows), ("done", []))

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

    def test_chrome_shows_every_profile(self):
        ud = "Users/Alex/AppData/Local/Google/Chrome/User Data"
        put(self.win, f"{ud}/Profile 1/Bookmarks", '{"roots": {}}')
        put(self.win, f"{ud}/Local State", json.dumps({"profile": {"info_cache": {
            "Default": {"name": "Personal"}, "Profile 1": {"name": "School"}}}}))
        chrome = os.path.join(self.home, ".config", "google-chrome")
        put(chrome, "Default/Bookmarks", "")              # an earlier run was stopped here
        sel = Selection(user="Alex", categories=["browsers"])
        self.assertEqual(self.migration(self.scan(), sel).run().phase, "done")
        self.assertTrue(os.path.isfile(os.path.join(chrome, "Default", "History")))
        with open(os.path.join(chrome, "Local State")) as f:
            profile = json.load(f)["profile"]
        self.assertEqual({k: v["name"] for k, v in profile["info_cache"].items()}, {"Default": "Personal", "Profile 1": "School"})
        self.assertEqual(profile["last_used"], "Default")

    def test_a_used_chrome_is_left_alone(self):
        chrome = os.path.join(self.home, ".config", "google-chrome")
        put(chrome, "Profile 3/Preferences", "{}")
        put(chrome, "Local State", "{}")
        p = self.migration(self.scan(), Selection(user="Alex", categories=["browsers"])).run()
        self.assertIn("already been used here", p.results[0]["message"])
        self.assertEqual(sorted(os.listdir(chrome)), ["Local State", "Profile 3"])
        with open(os.path.join(chrome, "Local State")) as f:
            self.assertEqual(f.read(), "{}")

    def test_opera_new_layout_and_gx(self):
        top = "Users/Alex/AppData/Roaming/Opera Software"
        bm = json.dumps({"roots": {"bookmark_bar": {"children": [{"type": "url", "name": "x", "url": "https://x.example"}]}}})
        put(self.win, f"{top}/Opera Stable/Default/Bookmarks", bm)
        put(self.win, f"{top}/Opera GX Stable/Bookmarks", bm)
        inv = self.scan()
        ids = {b.id: b for b in inv.user("Alex").browsers}
        self.assertEqual(ids["opera:Opera Stable"].bookmarks, 1)
        self.assertEqual(ids["operagx:Opera GX Stable"].bookmarks, 1)
        p = self.migration(inv, Selection(user="Alex", categories=["browsers"], browsers=list(ids))).run()
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".config", "opera", "Bookmarks")))
        self.assertIn("doesn't run on Linux", p.results[0]["message"])
        self.assertTrue(os.path.isfile(os.path.join(p.report_dir, "Bookmarks - Opera GX - Opera GX.html")))

    def test_one_damaged_program_does_not_stop_the_scan(self):
        put(self.win, "Users/Alex/AppData/Local/Google/Chrome/User Data/Local State", "[1]")
        u = self.scan().user("Alex")
        self.assertEqual(u.browsers, [])
        self.assertTrue(any("browsers couldn't be read" in n for n in u.notes), u.notes)
        self.assertTrue(u.steam and u.fonts and u.folders["documents"].stats.files)

    def test_a_drive_that_fails_inside_a_folder(self):
        docs = os.path.join(self.win, "Users", "Alex", "OneDrive", "Documents")
        real = os.scandir

        class Failing:
            def __init__(self, path):
                self.it = real(path)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.it.close()

            def __next__(self):
                raise OSError(5, "Input/output error")

        errors = []
        with mock.patch.object(fsutil.os, "scandir", lambda p: Failing(p) if p == docs else real(p)):
            files = [rel for _p, rel, _s, kind in fsutil.walk_files(os.path.dirname(docs), (), lambda p, e: errors.append(p))
                     if kind == "file"]
        self.assertEqual(errors, [docs])
        self.assertIn("Shared/photo.png", files)

    def test_a_font_that_disappears_does_not_stop_the_others(self):
        put(self.win, "Users/Alex/AppData/Local/Microsoft/Windows/Fonts/Another.ttf", b"\x00\x01\x00\x00")
        inv = self.scan()
        os.unlink(os.path.join(self.win, "Users/Alex/AppData/Local/Microsoft/Windows/Fonts/Another.ttf"))
        p = self.migration(inv, Selection(user="Alex", categories=["fonts"])).run()
        self.assertEqual((p.phase, p.error_count), ("done", 1))
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".local/share/fonts/From Windows/CoolFont.ttf")))

    def test_unfinished_files_in_a_bundle_are_not_imported(self):
        bundle = os.path.join(self.tmp, "cut-off")
        self.migration(self.scan(), Selection(user="Alex", categories=["pictures"]), target=migrate.BundleTarget(bundle)).run()
        put(bundle, "users/Alex/folders/pictures/.switchover-0123456789ab.part", b"half a picture")
        self.migration(migrate.load_bundle(bundle), Selection(categories=["pictures"])).run()
        self.assertTrue(os.path.isfile(os.path.join(self.home, "Pictures", "Trips", "beach.jpg")))
        self.assertEqual([n for n in os.listdir(os.path.join(self.home, "Pictures")) if n.startswith(".")], [])

    def test_stopped_right_after_a_rename(self):
        """The file has its final name and time at once, so a rerun doesn't keep it twice."""
        sel = Selection(user="Alex", categories=["videos"])
        real, seen = os.replace, []

        def replace(a, b):
            if b.endswith("clip.mp4"):
                seen.append(os.stat(a).st_mtime)
            real(a, b)
        src = os.path.join(self.win, "Users", "Alex", "Videos", "clip.mp4")
        os.utime(src, (1e9, 1e9))
        with mock.patch.object(migrate.os, "replace", replace):
            self.migration(self.scan(), sel).run()
        self.assertEqual(seen, [1e9])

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


class NothingLeftBehind(Base):
    """Everything here could cost someone their files if they erased Windows afterwards."""

    def block(self, rel):
        """Makes a file or folder look like OneDrive's do with the ntfs-3g driver."""
        path = os.path.join(self.win, *rel.split("/"))
        if os.path.isdir(path):
            os.rename(path, os.path.join(self.tmp, "gone-" + os.path.basename(path)))
        elif os.path.exists(path):
            os.unlink(path)
        os.symlink("unsupported reparse tag 0x9000701a", path)

    def test_blocked_onedrive_folder(self):
        self.block("Users/Alex/OneDrive")
        inv = self.scan()
        u = inv.user("Alex")
        self.assertTrue(any("NOT be copied" in w for w in inv.warnings))
        for cat in ("onedrive", "documents"):   # Documents is inside OneDrive here
            self.assertTrue(u.folders[cat].blocked, cat)
            self.assertIsNone(u.folders[cat].path)
            self.assertIn("NOT be copied", u.folders[cat].note)
        self.assertFalse(u.folders["desktop"].blocked)
        plan = self.migration(inv).plan()
        self.assertTrue(any(w.startswith("Documents") and "NOT be copied" in w for w in plan["warnings"]))

    def test_blocked_onedrive_files(self):
        self.block("Users/Alex/OneDrive/Documents/essay.docx")
        inv = self.scan()
        self.assertEqual(inv.user("Alex").folders["documents"].stats.blocked, 1)
        self.assertTrue(fsutil.onedrive_blocked(self.win))
        m = self.migration(inv, Selection(user="Alex", categories=["documents"]))
        self.assertTrue(any("NOT be copied" in w for w in m.plan()["warnings"]))
        p = m.run()
        self.assertFalse(p.results[0]["ok"])
        self.assertTrue(any("essay.docx" in e for e in p.errors))
        self.assertTrue(os.path.exists(os.path.join(self.home, "Documents", "School", "notes.txt")))

    def test_drive_is_reopened_with_a_driver_that_reads_onedrive(self):
        calls = []

        def run(answers):
            def r(cmd):
                calls.append(" ".join(cmd))
                return answers.get(cmd[1] + ("+ntfs3" if "ntfs3" in cmd else ""), (0, ""))
            return r
        mounted = (0, "Mounted /dev/sda3 at /media/me/Windows")
        with mock.patch.object(disks, "onedrive_blocked", lambda p: p == "/media/me/Windows"):
            got = disks.open_windows("/dev/sda3", None, run({"mount": mounted, "mount+ntfs3": (0, "Mounted /dev/sda3 at /media/me/Windows1")}))
            self.assertEqual(got, ("/media/me/Windows1", ""))
            self.assertEqual([c.split()[1] for c in calls], ["mount", "unmount", "mount"])
            self.assertTrue(all("-o ro" in c for c in calls if c.split()[1] == "mount"))   # always read-only
            # no ntfs3 on this Linux: back to how it was, rather than not opened at all
            self.assertEqual(disks.open_windows("/dev/sda3", None, run({"mount": mounted, "mount+ntfs3": (1, "unknown filesystem")}))[0],
                             "/media/me/Windows")
            # in use: left alone
            self.assertEqual(disks.open_windows("/dev/sda3", "/media/me/Windows", run({"unmount": (1, "busy")}))[0], "/media/me/Windows")
        calls.clear()
        with mock.patch.object(disks, "onedrive_blocked", lambda p: True):   # a mount from /etc/fstab: not ours to touch
            self.assertEqual(disks.open_windows("/dev/sda3", "/mnt/windows", run({}))[0], "/mnt/windows")
        self.assertEqual(calls, [])

    def test_cloud_only_files_are_recognized(self):
        def stat_of(size, blocks):
            return mock.Mock(st_size=size, st_blocks=blocks)
        zeros = put(self.tmp, "zeros.txt", b"\x00" * 200)
        text = put(self.tmp, "text.txt", b"tiny but real")
        look = fsutil.looks_online_only
        self.assertFalse(look(text, stat_of(13, 0)))         # small files can live in NTFS' file table
        self.assertTrue(look(zeros, stat_of(200, 0)))        # a small placeholder reads as zeros
        self.assertTrue(look(text, stat_of(50000, 0)))
        self.assertFalse(look(text, stat_of(50000, 100)))
        self.assertFalse(look(text, stat_of(0, 0)))
        # partly downloaded: only Windows' own attributes tell
        with mock.patch.object(fsutil, "windows_attributes", lambda p: 0x00501620):
            self.assertTrue(look(text, stat_of(50000, 8)))
        with mock.patch.object(fsutil, "windows_attributes", lambda p: 0x00080420):
            self.assertFalse(look(text, stat_of(50000, 8)))

    def test_other_folders(self):
        put(self.win, "Projects/app/main.c", "int main;")
        put(self.win, "Users/Alex/Saved Games/slot1.sav", b"s" * 300)
        put(self.win, "Users/Alex/.ssh/id_ed25519", "PRIVATE")
        put(self.win, "Users/Alex/.gradle/caches/x.jar", b"j" * 50)
        put(self.win, "Users/Alex/readme.txt", "loose")
        put(self.win, "Games/big.pak", b"g" * 5000)
        put(self.win, "pagefile.sys", b"p" * 100)
        put(self.win, "Program Files/App/app.exe", b"MZ")
        os.makedirs(os.path.join(self.win, "Empty"))
        inv = self.scan()
        found = {o.id: o for o in inv.user("Alex").other}
        self.assertEqual(set(found), {"drive:Projects", "drive:Games", "profile:Saved Games", "profile:.ssh", "profile:.gradle",
                                      "profile:Documents", "profile:*", "shared:Public"})   # (Documents: the old place, before OneDrive)
        self.assertEqual({i for i, o in found.items() if not o.suggested}, {"drive:Games", "profile:.gradle"})
        self.assertEqual(found["profile:*"].stats.files, 1)            # not NTUSER.DAT
        plan = self.migration(inv, Selection(user="Alex", categories=["other"])).plan()
        self.assertTrue(any("Not picked" in w and "C:\\Games" in w for w in plan["warnings"]))

        # straight into Linux, and through a bundle: the same result
        bundle = os.path.join(self.tmp, "b")
        self.migration(inv, Selection(user="Alex", categories=["other"], other=list(found)),
                       target=migrate.BundleTarget(bundle)).run()
        home2 = os.path.join(self.tmp, "home2")
        os.makedirs(home2)
        self.migration(inv, Selection(user="Alex", categories=["other"], other=list(found))).run()
        p = self.migration(migrate.load_bundle(bundle), Selection(categories=["other"]), target=migrate.HomeTarget(home2)).run()
        self.assertEqual((p.phase, p.errors), ("done", []))
        for home in (self.home, home2):
            base = os.path.join(home, "From Windows")
            for rel in ("Drive/Projects/app/main.c", "Saved Games/slot1.sav", ".ssh/id_ed25519", "Loose files/readme.txt",
                        "Documents/old-local.txt", "Shared/Public/Documents/shared.txt", "Drive/Games/big.pak", ".gradle/caches/x.jar"):
                self.assertTrue(os.path.isfile(os.path.join(base, rel)), rel)
            self.assertEqual(os.stat(os.path.join(base, ".ssh", "id_ed25519")).st_mode & 0o777, 0o600)
            self.assertFalse(os.path.exists(os.path.join(base, "Loose files", "NTUSER.DAT")))

    def test_two_accounts_in_one_bundle(self):
        bundle = migrate.BundleTarget(os.path.join(self.tmp, "b"))
        inv = self.scan()
        self.migration(inv, Selection(user="Alex", categories=["desktop", "wifi", "settings"]), target=bundle).run()
        self.migration(inv, Selection(user="Sam", categories=["documents"]), target=bundle).run()
        self.migration(inv, Selection(user="Alex", categories=["pictures"]), target=bundle).run()   # and some more for the first
        b = migrate.load_bundle(bundle.root)
        self.assertEqual({u.name: set(u.folders) for u in b.users}, {"Alex": {"desktop", "pictures"}, "Sam": {"documents"}})
        self.assertEqual(b.warnings, [])
        self.assertEqual(len(b.wifi), len(inv.wifi))
        self.assertEqual(b.windows.timezone, "America/Los_Angeles")
        self.assertTrue(b.user("Alex").settings.dark_mode)
        for who, rel in (("Alex", "Desktop/todo.txt"), ("Alex", "Pictures/Trips/beach.jpg"), ("Sam", "Documents/sam.txt")):
            home = os.path.join(self.tmp, "home-" + who)
            os.makedirs(home, exist_ok=True)
            self.migration(migrate.load_bundle(bundle.root), Selection(user=who, categories=["desktop", "documents", "pictures"]),
                           target=migrate.HomeTarget(home)).run()
            self.assertTrue(os.path.isfile(os.path.join(home, rel)), rel)

    def test_unfinished_account_is_named(self):
        bundle = migrate.BundleTarget(os.path.join(self.tmp, "b"))
        inv = self.scan()
        m = self.migration(inv, Selection(user="Alex", categories=["desktop"]), target=bundle)
        m.cancel.set()
        m.run()
        self.migration(inv, Selection(user="Sam", categories=["documents"]), target=bundle).run()
        self.assertIn("for Alex", migrate.load_bundle(bundle.root).warnings[0])
        self.migration(inv, Selection(user="Alex", categories=["desktop"]), target=bundle).run()
        self.assertEqual(migrate.load_bundle(bundle.root).warnings, [])

    def test_bundle_of_another_pc_refused(self):
        bundle = migrate.BundleTarget(os.path.join(self.tmp, "b"))
        inv = self.scan()
        self.migration(inv, Selection(user="Alex", categories=["desktop"]), target=bundle).run()
        inv.windows.computer_name = "LAPTOP"
        self.assertIn("another PC", " ".join(self.migration(inv, target=bundle).plan()["problems"]))

    def test_stopped_export_can_still_be_imported(self):
        bundle = migrate.BundleTarget(os.path.join(self.tmp, "b"))
        m = self.migration(self.scan(), Selection(user="Alex", categories=["desktop", "pictures", "videos"]), target=bundle)
        real = m.copier.copy_file

        def stop_at_clip(src, dst, st):
            if src.endswith("clip.mp4"):
                m.cancel.set()
            return real(src, dst, st)
        m.copier.copy_file = stop_at_clip
        self.assertEqual(m.run().phase, "cancelled")
        self.migration(migrate.load_bundle(bundle.root), Selection(categories=["desktop", "pictures", "videos"])).run()
        self.assertTrue(os.path.isfile(os.path.join(self.home, "Desktop", "todo.txt")))
        self.assertTrue(os.path.isfile(os.path.join(self.home, "Pictures", "Trips", "beach.jpg")))

    def export(self, cats=("desktop", "documents", "pictures"), spoil=None, **sel):
        """Exports, with `spoil(root)` run between the copying and the check."""
        root = os.path.join(self.tmp, "b")
        m = self.migration(self.scan(), Selection(user="Alex", categories=list(cats), **sel), target=migrate.BundleTarget(root))
        real = migrate.check_bundle

        def check(*a):
            if spoil:
                spoil(root)
            return real(*a)
        with mock.patch.object(migrate, "check_bundle", check):
            return m.run(), root

    def test_bundle_is_read_back(self):
        p, root = self.export()
        self.assertTrue(p.verified)
        self.assertGreater(p.checked, 4)
        self.assertEqual(p.done_bytes, p.total_bytes)
        import shutil
        import subprocess
        if shutil.which("sha256sum"):   # anyone can check it, without Switchover
            r = subprocess.run(["sha256sum", "-c", "--quiet", migrate.BUNDLE_CHECKSUMS], cwd=root, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_fake_or_failing_drive_is_caught(self):
        def spoil(root):   # what a fake 1 TB stick does: takes everything, gives back something else
            base = os.path.join(root, "users", "Alex", "folders")
            essay = os.path.join(base, "documents", "essay.docx")
            st = os.stat(essay)
            with open(essay, "r+b") as f:
                f.seek(3000)
                f.write(b"\x00" * 100)
            os.utime(essay, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.unlink(os.path.join(base, "desktop", "todo.txt"))
        p, root = self.export(cats=("desktop", "documents", "pictures", "wifi"), spoil=spoil, delete_wifi_export=True)
        self.assertIs(p.verified, False)
        check = next(r for r in p.results if r["category"] == "check")
        self.assertFalse(check["ok"])
        self.assertIn("Don't erase Windows", check["message"])
        self.assertEqual(p.error_count, 2)
        self.assertEqual(len(os.listdir(self.wifi_dir)), 5)      # the only good copy of the passwords is kept
        # Running it again replaces just the damaged ones, and then it's fine.
        p, root = self.export()
        self.assertTrue(p.verified)
        self.assertEqual(p.copied, 2)

    def test_check_can_be_skipped(self):
        p, _ = self.export(check=False)
        self.assertEqual((p.phase, p.verified), ("done", None))

    def test_check_command(self):
        _, root = self.export()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["check", root]), 0)
            os.unlink(os.path.join(root, "users", "Alex", "folders", "desktop", "todo.txt"))
            self.assertEqual(cli.main(["check", root]), 1)
        self.assertIn("todo.txt: missing", out.getvalue())

    def test_flushed_before_done(self):
        order = []
        real = fsutil.Flusher.flush

        def flush(f):
            order.append("flush")
            real(f)
        p = None
        with mock.patch.object(fsutil.Flusher, "flush", flush), \
                mock.patch.object(migrate, "check_bundle", lambda *a: order.append("check") or []):
            p, _ = self.export()
        self.assertEqual(order[:2], ["flush", "check"])
        self.assertEqual(p.phase, "done")

        def broken(f):
            raise OSError(5, "Input/output error")
        with mock.patch.object(fsutil.Flusher, "flush", broken):
            p = self.migration(self.scan(), Selection(user="Alex", categories=["desktop"])).run()
        self.assertEqual(p.phase, "failed")                      # never "done" if the drive says otherwise
        self.assertIn("Input/output error", p.message)

    def test_resume_when_the_rest_fits(self):
        inv = self.scan()
        cats = ["desktop", "documents", "downloads", "videos"]
        self.migration(inv, Selection(user="Alex", categories=["documents", "videos"])).run()
        need = self.migration(inv, Selection(user="Alex", categories=cats)).plan()["total_bytes"]
        # Less free space than everything together, but enough for what's left.
        with mock.patch.object(migrate, "_free_space", lambda p: migrate.HOME_MARGIN + need - 6000):
            self.assertTrue(self.migration(inv, Selection(user="Alex", categories=cats)).plan()["ok"])
        with mock.patch.object(migrate, "_free_space", lambda p: migrate.HOME_MARGIN + 100):
            self.assertFalse(self.migration(inv, Selection(user="Alex", categories=cats)).plan()["ok"])

    def test_full_drive_stops(self):
        m = self.migration(self.scan(), Selection(user="Alex", categories=["desktop", "pictures"]))
        with mock.patch.object(migrate.os, "replace", side_effect=OSError(28, "No space left on device")):
            p = m.run()
        self.assertEqual(p.phase, "failed")
        self.assertIn("full", p.message)
        self.assertLess(p.done_files, 2)                         # not one error per file

    def test_unplugged_drive_stops(self):
        m = self.migration(self.scan(), Selection(user="Alex", categories=["desktop", "pictures"]))
        real = migrate.os.replace

        def unplug(a, b):
            m.copier.root_dev = -2    # the mount point now belongs to another drive
            raise OSError(5, "Input/output error")
        with mock.patch.object(migrate.os, "replace", unplug):
            p = m.run()
        self.assertIsNotNone(real)
        self.assertEqual(p.phase, "failed")
        self.assertIn("disconnected", p.message)

    def test_fat32_and_big_files(self):
        inv = self.scan()
        inv.user("Alex").folders["videos"].stats.largest = 5 * 1024 ** 3
        target = migrate.BundleTarget(os.path.join(self.tmp, "b"))
        with mock.patch.object(migrate, "filesystem_type", lambda p: "vfat"):
            self.assertIn("exFAT", " ".join(self.migration(inv, target=target).plan()["problems"]))
            self.assertTrue(self.migration(inv, Selection(user="Alex", categories=["desktop"]), target=target).plan()["ok"])
        with mock.patch.object(migrate, "filesystem_type", lambda p: "exfat"):
            self.assertTrue(self.migration(inv, target=target).plan()["ok"])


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

    def test_firefox_goes_where_firefox_looks(self):
        home = tempfile.mkdtemp()
        with mock.patch.dict(os.environ), mock.patch.object(browsers.os.path, "exists",
                                                            lambda p, real=os.path.exists: p != "/snap/bin/firefox" and real(p)):
            os.environ.pop("XDG_CONFIG_HOME", None)
            self.assertEqual(browsers.firefox_linux_base(home), os.path.join(home, ".mozilla", "firefox"))
            os.makedirs(os.path.join(home, ".mozilla", "extensions"))    # Firefox 147 makes this one anyway
            new = os.path.join(home, ".config", "mozilla", "firefox")
            put(new, "profiles.ini", "[Profile0]\n")
            self.assertEqual(browsers.firefox_linux_base(home), new)
            old = os.path.join(home, ".mozilla", "firefox")
            put(old, "profiles.ini", "[Profile0]\n")
            self.assertEqual(browsers.firefox_linux_base(home), old)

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

    def test_other_drives_are_closed_again(self):
        """A drive that isn't Windows may be where the bundle goes, so it can't stay open read-only."""
        calls = []

        def run(cmd):
            calls.append(cmd)
            return (0, "Unmounted") if cmd[:2] == ["udisksctl", "unmount"] else self.runner(cmd)
        with mock.patch.object(disks, "is_windows_root", lambda p: False):
            parts = {p.device: p for p in disks.find_windows(run)}
        self.assertEqual([c for c in calls if "unmount" in c], [["udisksctl", "unmount", "-b", "/dev/sda3"]])
        self.assertIsNone(parts["/dev/sda3"].mountpoint)
        self.assertEqual(parts["/dev/sda4"].mountpoint, "/media/u/Data")   # it was open already
        calls.clear()
        with mock.patch.object(disks, "is_windows_root", lambda p: True):
            disks.find_windows(run)
        self.assertFalse([c for c in calls if "unmount" in c])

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

    def test_recovery_key_however_it_is_typed(self):
        want = "235818-357951-253979-013365-241120-245575-342914-591910"
        for typed in (want, want.replace("-", ""), want.replace("-", " "), " " + want.replace("-", " - ") + "\n",
                      want.replace("-", "\u2013")):
            self.assertEqual(disks.recovery_key(typed), (want, ""), typed)
        self.assertIn("group 2", disks.recovery_key(want.replace("357951", "357952"))[1])
        self.assertIn("has 47", disks.recovery_key(want[:-1])[1])
        self.assertEqual(disks.recovery_key(" my pass-word 1 "), ("my pass-word 1", ""))
        self.assertEqual(disks.recovery_key("12345678"), ("12345678", ""))

    def test_unlock_problems_are_explained(self):
        def fails(msg):
            return lambda cmd: (1, "Error unlocking /dev/x: GDBus.Error:org.freedesktop.UDisks2.Error.Failed: "
                                   "Error unlocking /dev/x: Failed to activate device: " + msg)
        self.assertIn("still encrypting", disks.unlock_bitlocker("/dev/x", "secret", fails("Operation not supported"))[1])
        self.assertIn("isn't this drive's key", disks.unlock_bitlocker("/dev/x", "secret", fails("Incorrect passphrase."))[1])
        self.assertIn("needs its BitLocker recovery key", disks.unlock_bitlocker("/dev/x", "", fails("Incorrect passphrase."))[1])
        # BitLocker is paused: any key opens it
        self.assertEqual(disks.unlock_bitlocker("/dev/x", "", lambda c: (0, "Unlocked /dev/x as /dev/dm-1.")), ("/dev/dm-1", ""))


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
