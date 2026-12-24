# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""The migration tool against a real NTFS file system, with the reparse points
OneDrive and Windows make, opened by Linux's real NTFS drivers.

Needs root (to mount), ntfs-3g and mkntfs; skipped without them. The ntfs3 part
also needs a kernel with that driver.
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "usb", "switchover")]

from winfixture import make_windows, put  # noqa: E402
from swmigrate import fsutil, migrate, windows  # noqa: E402
from swmigrate.model import Selection  # noqa: E402

TOOLS = all(shutil.which(t) for t in ("ntfs-3g", "mkntfs", "umount"))
CLOUD_FILE, CLOUD_FOLDER, JUNCTION = 0x9000701A, 0x9000601A, 0xA0000003
OFFLINE = 0x00501620     # what Windows gives a file that's only in the cloud


def run(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", "not installed")


def reparse(path, tag, data=b"\0" * 16):
    os.setxattr(path, "system.ntfs_reparse_data", struct.pack("<IHH", tag, len(data), 0) + data)


def junction(path, target):
    os.mkdir(path)
    sub, shown = ("\\??\\" + target).encode("utf-16le"), target.encode("utf-16le")
    reparse(path, JUNCTION, struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(shown)) + sub + b"\0\0" + shown + b"\0\0")


@unittest.skipUnless(TOOLS and hasattr(os, "geteuid") and os.geteuid() == 0, "needs root, ntfs-3g and mkntfs")
class RealNTFS(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.image, self.mnt = os.path.join(self.tmp, "win.img"), os.path.join(self.tmp, "mnt")
        self.home = os.path.join(self.tmp, "home")
        os.mkdir(self.mnt)
        os.mkdir(self.home)
        with open(self.image, "wb") as f:
            f.truncate(64 * 1024 * 1024)
        run("mkntfs", "-Q", "-F", "-q", self.image)
        self.mounted = False
        self.mount("ntfs-3g", "rw")
        make_windows(self.mnt)
        alex = os.path.join(self.mnt, "Users", "Alex")
        put(self.mnt, "Projects/main.c", "int main;")
        put(alex, "OneDrive/Documents/in-the-cloud.txt", b"\0" * 300)
        os.setxattr(os.path.join(alex, "OneDrive", "Documents", "in-the-cloud.txt"), "system.ntfs_attrib_be", struct.pack(">I", OFFLINE))
        for d, _dirs, files in os.walk(os.path.join(alex, "OneDrive")):
            for f in files:
                reparse(os.path.join(d, f), CLOUD_FILE)
        junction(os.path.join(alex, "Pictures", "Holiday"), "C:\\Projects")
        junction(os.path.join(alex, "Videos", "My Music"), "C:\\Users\\Alex\\Music")

    def tearDown(self):
        self.unmount()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mount(self, driver, mode="ro"):
        self.unmount()
        r = run("ntfs-3g", self.image, self.mnt, "-o", mode) if driver == "ntfs-3g" else \
            run("mount", "-t", driver, "-o", mode + ",loop", self.image, self.mnt)
        self.mounted = r.returncode == 0
        return self.mounted

    def unmount(self):
        if self.mounted:
            run("umount", self.mnt)
            self.mounted = False
            for _ in range(50):   # ntfs-3g finishes writing after umount returns
                if run("pgrep", "-f", "ntfs-3g " + self.image).returncode != 0:
                    break
                time.sleep(0.1)

    def migrate(self):
        inv = windows.scan(self.mnt)
        m = migrate.Migration(inv, Selection(user="Alex", categories=["desktop", "documents", "pictures", "videos", "onedrive", "other"]),
                              migrate.HomeTarget(self.home), live=False)
        return inv, m.run()

    def common(self, p):
        self.assertEqual(p.phase, "done")
        for rel in ("Desktop/todo.txt", "Pictures/Trips/beach.jpg", "Videos/clip.mp4", "From Windows/Drive/Projects/main.c"):
            self.assertTrue(os.path.isfile(os.path.join(self.home, rel)), rel)
        self.assertFalse(os.path.lexists(os.path.join(self.home, "Pictures", "Holiday")))   # not followed...
        self.assertEqual(p.links, 1)                                                        # ... but mentioned

    def test_ntfs3g_reports_every_onedrive_file(self):
        self.assertTrue(self.mount("ntfs-3g"))
        self.assertTrue(fsutil.onedrive_blocked(self.mnt))
        inv, p = self.migrate()
        self.common(p)
        self.assertTrue(any("NOT be copied" in w for w in inv.warnings))
        for name in ("essay.docx", "notes.txt", "photo.png", "in-the-cloud.txt"):
            self.assertTrue(any(name in e for e in p.errors), (name, p.errors))
        self.assertEqual(p.error_count, 4)

    def test_onedrive_folder_itself(self):
        reparse(os.path.join(self.mnt, "Users", "Alex", "OneDrive"), CLOUD_FOLDER)
        self.mount("ntfs-3g")
        inv = windows.scan(self.mnt)
        for cat in ("onedrive", "documents"):
            self.assertTrue(inv.user("Alex").folders[cat].blocked, cat)

    def test_ntfs3_reads_onedrive(self):
        run("modprobe", "ntfs3")
        if not self.mount("ntfs3"):
            self.skipTest("this kernel has no ntfs3 driver")
        self.assertFalse(fsutil.onedrive_blocked(self.mnt))
        _inv, p = self.migrate()
        self.common(p)
        self.assertEqual(p.errors, [])
        for rel, size in (("Documents/essay.docx", 5002), ("Documents/School/notes.txt", 5), ("OneDrive/Shared/photo.png", 104)):
            self.assertEqual(os.path.getsize(os.path.join(self.home, rel)), size)
        self.assertEqual(p.online_only, 1)      # the one that's only in the cloud isn't copied as 300 zeros
        self.assertFalse(os.path.exists(os.path.join(self.home, "Documents", "in-the-cloud.txt")))


if __name__ == "__main__":
    unittest.main()
