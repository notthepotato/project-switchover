# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Click through the picker UI in a real (headless) browser.

Skipped when Playwright or Chrome isn't installed. Set SWITCHOVER_SHOTS=dir
to save screenshots of each screen.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "usb", "switchover")]

from winfixture import make_wifi_exports, make_windows, put  # noqa: E402
from swmigrate import migrate, webui  # noqa: E402
from swmigrate.linuxenv import SettingsApplier  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


def fake_cmd(cmd):
    if cmd and cmd[0] == "nmcli" and "-t" in cmd:
        return 0, ""
    return 0, ""


@unittest.skipUnless(sync_playwright and CHROME, "needs Playwright and Chrome")
class PickerUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.win = make_windows(os.path.join(self.tmp.name, "win"))
        self.wifi = make_wifi_exports(os.path.join(self.tmp.name, "wifi"))
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.home)
        win = self.win
        lsblk = {"blockdevices": [{"name": "nvme0n1", "path": "/dev/nvme0n1", "type": "disk", "model": "Fake SSD 1TB",
                                   "rm": False, "size": 1000204886016, "children": [
            {"name": "nvme0n1p3", "path": "/dev/nvme0n1p3", "type": "part", "fstype": "ntfs", "label": "Windows",
             "size": 499000000000, "mountpoints": [win], "pkname": "nvme0n1", "rm": False},
            {"name": "nvme0n1p4", "path": "/dev/nvme0n1p4", "type": "part", "fstype": "BitLocker", "label": "",
             "size": 400000000000, "mountpoints": [None], "pkname": "nvme0n1", "rm": False}]}]}

        def disks_runner(cmd):
            if cmd[0] == "lsblk":
                return 0, json.dumps(lsblk)
            if cmd[:2] == ["udisksctl", "unlock"]:
                return 1, "Error unlocking /dev/nvme0n1p4: wrong passphrase"
            return 1, "not in test"

        applier = SettingsApplier(desktop="kde", run=fake_cmd, which=lambda *n: n[0])
        self.state = webui.AppState(self.wifi, disks_runner=disks_runner, home=self.home, live=False,
                                    opener=lambda p: None,
                                    migration_kwargs={"applier": applier, "wifi_runner": fake_cmd,
                                                      "firefox_running": lambda: False})
        self.srv = webui.make_server(self.state)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/#t={self.state.token}"
        self.shots = os.environ.get("SWITCHOVER_SHOTS")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def shot(self, page, name):
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            page.screenshot(path=os.path.join(self.shots, name + ".png"), full_page=True)

    def test_full_flow(self):
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1000, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.goto(self.url)

            page.get_by_text("Use this").wait_for()
            self.assertIn("Locked", page.content())
            # a wrong BitLocker key shows the error
            page.get_by_placeholder("BitLocker recovery key (48 digits)").fill("111111-222222")
            page.get_by_role("button", name="Unlock").click()
            page.get_by_text("That isn't this drive's key").wait_for()
            self.shot(page, "1-find")

            page.get_by_role("button", name="Use this").click()
            page.get_by_text("Whose stuff?").wait_for(timeout=20000)
            self.shot(page, "2-users")
            page.get_by_text("Alex", exact=True).click()
            page.get_by_text("What should come along?").wait_for()
            self.assertIn("Windows 11 Pro on GAMING-PC", page.content())
            self.assertIn("This folder is on drive D:", page.content())
            self.assertIn("HomeNet", page.content())
            self.shot(page, "3-choose")
            # bring Steam games too
            page.locator(".cat", has_text="Steam games").locator("input").first.check()
            page.get_by_role("button", name="Next").click()

            page.get_by_text("Where should it go?").wait_for()
            page.get_by_text("free there").wait_for()
            self.shot(page, "4-where")
            page.get_by_role("button", name="Start copying").click()
            page.get_by_text("All done").wait_for(timeout=30000)
            self.shot(page, "5-done")
            content = page.content()
            self.assertIn("Firefox profile", content)
            self.assertIn("Install my apps", content)
            browser.close()
        self.assertEqual(errors, [])
        self.assertTrue(os.path.exists(os.path.join(self.home, "Documents", "essay.docx")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "SteamLibrary-from-Windows", "steamapps",
                                                    "common", "Portal 2", "portal2.exe")))

    def test_live_session_forces_bundle(self):
        self.state.live = True
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
            page = browser.new_page()
            page.goto(self.url)
            page.get_by_text("without installing it").wait_for()
            page.get_by_role("button", name="Use this").click()
            page.get_by_text("Whose stuff?").wait_for(timeout=20000)
            page.get_by_text("Alex", exact=True).click()
            page.get_by_role("button", name="Next").click()
            page.get_by_text("Not available in a live session").wait_for()
            bundle = os.path.join(self.tmp.name, "usb", "bundle")
            page.locator("input[type=text]").fill(bundle)
            page.get_by_text("free there").wait_for()
            page.get_by_role("button", name="Start copying").click()
            page.get_by_text("All done").wait_for(timeout=30000)
            self.assertIn("read back and is intact", page.content())
            self.shot(page, "6-bundle-done")
            browser.close()
        self.assertTrue(os.path.exists(os.path.join(bundle, "switchover-bundle.json")))

    def test_problems_are_impossible_to_miss(self):
        """OneDrive that can't be opened, folders nobody asked about, and a drive that loses files."""
        put(self.win, "Projects/app/main.c", "int main;")
        put(self.win, "Games/big.pak", b"g" * 5000)
        essay = os.path.join(self.win, "Users", "Alex", "OneDrive", "Documents", "essay.docx")
        os.unlink(essay)
        os.symlink("unsupported reparse tag 0x9000701a", essay)
        bundle = os.path.join(self.tmp.name, "usb")
        real = migrate.check_bundle

        def lose_a_file(root, *a):
            os.unlink(os.path.join(root, "users", "Alex", "folders", "desktop", "todo.txt"))
            return real(root, *a)
        with sync_playwright() as p, mock.patch.object(migrate, "check_bundle", lose_a_file):
            browser = p.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1000, "height": 900})
            page.goto(self.url)
            page.get_by_role("button", name="Use this").click()
            page.get_by_text("Whose stuff?").wait_for(timeout=20000)
            page.get_by_text("Alex", exact=True).click()
            page.get_by_text("They will NOT be copied").first.wait_for()
            row = page.locator(".cat", has_text="Other folders")
            self.assertTrue(row.locator("li", has_text="Projects").locator("input").is_checked())
            self.assertFalse(row.locator("li", has_text="Games").locator("input").is_checked())
            self.shot(page, "7-choose-problems")
            page.get_by_role("button", name="Next").click()
            page.get_by_text("Save a bundle").click()
            page.locator("input[type=text]").fill(bundle)
            page.get_by_text("free there").wait_for()
            page.get_by_text("Not picked, so not copied").wait_for()
            self.shot(page, "8-where-problems")
            page.get_by_role("button", name="Start copying").click()
            page.get_by_text("The bundle isn't safe").wait_for(timeout=30000)
            self.assertIn("Don't erase Windows yet", page.content())
            self.assertIn("todo.txt: missing", page.content())
            self.shot(page, "9-done-problems")
            page.get_by_role("button", name="Try again").click()
            page.get_by_text("Where should it go?").wait_for()
            browser.close()

    def test_api_rejects_missing_token_and_bad_host(self):
        import http.client
        port = self.srv.server_address[1]
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("GET", "/api/env")
        self.assertEqual(c.getresponse().status, 403)
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("GET", "/api/env", headers={"X-Switchover-Token": self.state.token, "Host": "evil.example:80"})
        self.assertEqual(c.getresponse().status, 403)
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("GET", "/api/env", headers={"X-Switchover-Token": self.state.token})
        self.assertEqual(c.getresponse().status, 200)
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("POST", "/api/open-path", body=json.dumps({"path": "/etc/passwd"}),
                  headers={"X-Switchover-Token": self.state.token, "Content-Type": "application/json"})
        self.assertFalse(json.loads(c.getresponse().read())["ok"])


if __name__ == "__main__":
    unittest.main()
