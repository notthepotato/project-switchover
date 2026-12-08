# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Awkward real-world cases: odd names, damaged hives, hostile bundles."""

import builtins
import errno
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "usb", "switchover")]

from winfixture import make_windows, put, wifi_xml  # noqa: E402
from swmigrate import migrate, wifi, windows  # noqa: E402
from swmigrate.linuxenv import SettingsApplier  # noqa: E402
from swmigrate.model import CATEGORIES, Selection  # noqa: E402


def quiet(cmd):
    return 0, ""


class Stress(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="stress ")   # a space in every path
        self.tmp = self._tmp.name
        self.win = make_windows(os.path.join(self.tmp, "win"))
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)

    def tearDown(self):
        self._tmp.cleanup()

    def run_mig(self, inv, cats=None, user="Alex", target=None):
        sel = Selection(user=user, categories=cats or list(CATEGORIES))
        m = migrate.Migration(inv, sel, target or migrate.HomeTarget(self.home),
                              applier=SettingsApplier(desktop="kde", run=quiet, which=lambda *n: n[0]),
                              wifi_runner=quiet, firefox_running=lambda: False, live=False)
        return m.run()

    # -- names -----------------------------------------------------------------
    def test_long_unicode_and_deep_names(self):
        d = "Users/Alex/Desktop"
        ascii_long = "L" * 250 + ".txt"                 # fits, but not with the old ".switchover-part"
        deep = "/".join(f"level{i:02d}" for i in range(40))
        names = ["Résumé 2024.docx", "日本語フォルダ/ファイル.txt", "party 🎉.png", ascii_long,
                 f"{deep}/bottom.txt"]
        for n in names:
            put(self.win, f"{d}/{n}", n)
        with open(os.path.join(self.win, d, "big.bin"), "wb") as f:
            f.write(os.urandom(3 * 1024 * 1024 + 17))   # several copy chunks, odd size
        p = self.run_mig(windows.scan(self.win), ["desktop"])
        self.assertEqual((p.phase, p.errors), ("done", []))
        got = sorted(os.listdir(os.path.join(self.home, "Desktop")))
        for n in ("Résumé 2024.docx", "party 🎉.png", "big.bin"):
            self.assertIn(n, got)
        self.assertTrue(os.path.exists(os.path.join(self.home, "Desktop", "日本語フォルダ", "ファイル.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "Desktop", deep, "bottom.txt")))
        self.assertIn(ascii_long, got)
        # a rerun finds the shortened copy again instead of making another one
        p2 = self.run_mig(windows.scan(self.win), ["desktop"])
        self.assertEqual((p2.copied, p2.renamed), (0, 0))

    def test_names_too_long_for_linux_are_shortened(self):
        # NTFS allows 255 characters; Linux allows 255 bytes, and CJK takes 3 bytes each
        cjk = "日本語" * 30 + ".txt"
        self.assertGreater(len(cjk.encode()), 255)
        short = migrate.fit_name(cjk)
        self.assertLessEqual(len(short.encode()), 255)
        self.assertTrue(short.endswith(".txt") and "~" in short)
        self.assertEqual(short, migrate.fit_name(cjk))            # same name on every run
        self.assertNotEqual(short, migrate.fit_name("日本語" * 31 + ".txt"))
        alt = migrate.fit_name(cjk, " (from Windows)")
        self.assertLessEqual(len(alt.encode()), 255)
        self.assertIn("(from Windows).txt", alt)
        self.assertEqual(migrate.fit_name("short.txt"), "short.txt")
        # the copier routes long folder names the same way
        c = migrate.Copier(migrate.Progress(), lambda m: None, __import__("threading").Event())
        dst = c.route(self.home, os.path.join("日本語" * 40, cjk))
        self.assertTrue(all(len(part.encode()) <= 255 for part in dst.split(os.sep)))

    def test_long_name_collision_still_fits(self):
        long = "L" * 250 + ".txt"
        put(self.win, f"Users/Alex/Desktop/{long}", "windows")
        put(self.home, f"Desktop/{long}", "mine, different")
        p = self.run_mig(windows.scan(self.win), ["desktop"])
        self.assertEqual((p.renamed, p.errors), (1, []))
        self.assertTrue(all(len(g.encode()) <= 255 for g in os.listdir(os.path.join(self.home, "Desktop"))))

    def test_user_with_space_and_accent(self):
        win = make_windows(os.path.join(self.tmp, "win2"), user="José María", second_user=False)
        inv = windows.scan(win)
        self.assertEqual(inv.users[0].name, "José María")
        p = self.run_mig(inv, ["desktop", "documents"], user="josé maría")
        self.assertEqual((p.phase, p.errors), ("done", []))

    # -- things going wrong ------------------------------------------------------------
    def test_read_error_skips_one_file(self):
        put(self.win, "Users/Alex/Desktop/broken.txt", "x")
        inv = windows.scan(self.win)
        real = builtins.open

        def bad_open(path, *a, **k):
            if str(path).endswith("broken.txt") and "r" in (a[0] if a else k.get("mode", "r")):
                raise OSError(errno.EIO, "Input/output error")
            return real(path, *a, **k)
        with mock.patch("builtins.open", bad_open):
            p = self.run_mig(inv, ["desktop"])
        self.assertEqual((p.phase, p.copied, p.error_count), ("done", 1, 1))
        self.assertIn("Input/output error", p.errors[0])
        self.assertFalse([f for _, _, fs in os.walk(self.home) for f in fs if f.endswith(".part")])

    def test_unreadable_folder_is_reported_not_skipped_silently(self):
        put(self.win, "Users/Alex/Pictures/private/secret.jpg", "x")
        blocked = os.path.join(self.win, "Users", "Alex", "Pictures", "private")
        real = os.scandir

        def scandir(path="."):
            if os.path.normpath(path) == os.path.normpath(blocked):
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return real(path)
        with mock.patch("os.scandir", scandir):
            inv = windows.scan(self.win)
            self.assertEqual(inv.user("Alex").folders["pictures"].stats.unreadable, 1)
            m = migrate.Migration(inv, Selection(user="Alex", categories=["pictures"]), migrate.HomeTarget(self.home),
                                  applier=SettingsApplier(desktop="kde", run=quiet, which=lambda *n: n[0]),
                                  wifi_runner=quiet, firefox_running=lambda: False, live=False)
            self.assertTrue(any("can't be read" in w for w in m.plan()["warnings"]))
            p = m.run()
        self.assertTrue(any("private" in e and "skipped" in e for e in p.errors))
        self.assertFalse([r for r in p.results if r["category"] == "pictures"][0]["ok"])

    def test_write_failure_marks_category_not_ok(self):
        real = os.replace

        def failing_replace(a, b):
            if b.endswith("todo.txt"):
                raise PermissionError(errno.EACCES, "Permission denied", b)
            return real(a, b)
        with mock.patch("os.replace", failing_replace):
            p = self.run_mig(windows.scan(self.win), ["desktop", "videos"])
        res = {r["category"]: r["ok"] for r in p.results}
        self.assertEqual(res, {"desktop": False, "videos": True})
        self.assertFalse([f for _, _, fs in os.walk(self.home) for f in fs if f.endswith(".part")])

    def test_file_in_the_way_of_a_folder(self):
        put(self.home, "Documents/School", "a file where a folder should go")
        os.makedirs(os.path.join(self.home, "Desktop", "todo.txt"))
        p = self.run_mig(windows.scan(self.win), ["desktop", "documents"])
        self.assertEqual(p.errors, [])
        self.assertTrue(os.path.exists(os.path.join(self.home, "Documents", "School (from Windows)", "notes.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "Desktop", "todo (from Windows).txt")))

    def test_truncated_and_garbage_hives(self):
        nt = os.path.join(self.win, "Users/Alex/NTUSER.DAT")
        with open(nt, "rb") as f:
            data = f.read()
        with open(nt, "wb") as f:
            f.write(data[:4096 + 200])
        with open(os.path.join(self.win, "Windows/System32/config/SOFTWARE"), "wb") as f:
            f.write(b"garbage" * 10)
        inv = windows.scan(self.win)
        self.assertEqual([u.name for u in inv.users], ["Alex", "Sam"])
        self.assertTrue(any("SOFTWARE" in w for w in inv.warnings))
        alex = inv.user("Alex")
        self.assertTrue(any("damaged" in n for n in alex.notes))
        self.assertIsNotNone(alex.folders["desktop"].path)          # files still found
        self.assertEqual(self.run_mig(inv, ["desktop"]).phase, "done")

    def test_scribbled_hive_keeps_other_hives(self):
        nt = os.path.join(self.win, "Users/Alex/NTUSER.DAT")
        with open(nt, "rb") as f:
            data = bytearray(f.read())
        data[4096 + 600:4096 + 1400] = b"\xff" * 800
        with open(nt, "wb") as f:
            f.write(bytes(data))
        alex = windows.scan(self.win).user("Alex")
        self.assertIn("Discord", [a.name for a in alex.apps])    # from the intact SOFTWARE hive
        self.assertEqual(len([n for n in alex.notes if "damaged" in n]), 1)

    def test_changed_between_runs_keeps_both(self):
        self.run_mig(windows.scan(self.win), ["desktop"])
        put(self.win, "Users/Alex/Desktop/todo.txt", "buy milk AND eggs")
        p = self.run_mig(windows.scan(self.win), ["desktop"])
        self.assertEqual(p.renamed, 1)
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "Desktop"))), ["todo (from Windows).txt", "todo.txt"])

    def test_nearly_empty_account(self):
        p = self.run_mig(windows.scan(self.win), user="Sam")
        self.assertEqual(p.phase, "done")
        self.assertTrue(all(r["ok"] for r in p.results))

    def test_wifi_export_encodings(self):
        d = os.path.join(self.tmp, "wifi")
        os.makedirs(d)
        x = wifi_xml("Ünïcode Net")
        with open(os.path.join(d, "a.xml"), "wb") as f:
            f.write(b"\xef\xbb\xbf" + x.encode("utf-8"))
        with open(os.path.join(d, "b.xml"), "wb") as f:
            f.write(x.replace('<?xml version="1.0"?>', '<?xml version="1.0" encoding="UTF-16"?>').encode("utf-16"))
        self.assertEqual([p.ssid for p in wifi.load_exports(d)], ["Ünïcode Net", "Ünïcode Net"])

    # -- bundles -------------------------------------------------------------------------
    def test_bundle_moved_and_export_resumed(self):
        b1 = os.path.join(self.tmp, "usb one", "my bundle")
        inv = windows.scan(self.win)
        self.assertEqual(self.run_mig(inv, target=migrate.BundleTarget(b1)).phase, "done")
        again = self.run_mig(inv, target=migrate.BundleTarget(b1))
        self.assertEqual((again.phase, again.copied), ("done", 0))
        b2 = os.path.join(self.tmp, "usb two", "renamed")
        os.makedirs(os.path.dirname(b2))
        shutil.move(b1, b2)
        p = self.run_mig(migrate.load_bundle(b2), user=None)
        self.assertEqual((p.phase, p.errors), ("done", []))

    def _evil(self, mutate):
        b = os.path.join(self.tmp, "evil")
        self.run_mig(windows.scan(self.win), target=migrate.BundleTarget(b))
        path = os.path.join(b, migrate.BUNDLE_MANIFEST)
        with open(path) as f:
            man = json.load(f)
        mutate(man["inventory"]["users"][0])
        with open(path, "w") as f:
            json.dump(man, f)
        return b

    def test_hostile_bundle_names_are_refused(self):
        cases = {
            "font": lambda u: u["fonts"][0].update(name="../../../x.ttf"),
            "steam": lambda u: u["steam"][0].update(installdir="../../../x"),
            "firefox": lambda u: u["browsers"][0].update(dirname="../../../x"),
            "chrome": lambda u: u["browsers"][1].update(dirname="/etc"),
            "folder path": lambda u: u["folders"]["desktop"].update(path="../../.."),
            "wallpaper": lambda u: u["settings"].update(wallpaper="/etc/shadow"),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                b = self._evil(mutate)
                with self.assertRaises(ValueError):
                    migrate.load_bundle(b)
                shutil.rmtree(b)

    def test_unknown_folder_category_ignored(self):
        def add(u):
            u["folders"]["sneaky"] = dict(u["folders"]["desktop"])
        inv = migrate.load_bundle(self._evil(add))
        self.assertNotIn("sneaky", inv.users[0].folders)


if __name__ == "__main__":
    unittest.main()
