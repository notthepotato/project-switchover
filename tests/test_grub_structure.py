# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Cheap structural checks on the GRUB scripts (this is not a GRUB parser).

Catches the classic mistakes: an if without fi, a for without done, an
unbalanced { }, or a file that's missing its license header. Real testing
still means booting the stick in QEMU or on hardware.
"""

import glob
import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = sorted(glob.glob(os.path.join(REPO, "usb", "switchover", "grub", "*.cfg"))
               + [os.path.join(REPO, "esp", "EFI", "BOOT", "stub-grub.cfg")])


def code_words(path):
    words = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.lstrip().startswith("#"):
                continue
            line = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "Q", line)
            line = line.split(" #", 1)[0]
            for a, b in re.findall(r"(?<![\w-])(if|fi|for|done)(?![\w-])|([{}])", line):
                words.append(a or b)
    return words


class GrubStructure(unittest.TestCase):
    def test_files_found(self):
        self.assertGreaterEqual(len(FILES), 4)

    def test_balanced(self):
        for path in FILES:
            with self.subTest(os.path.basename(path)):
                w = code_words(path)
                self.assertEqual(w.count("if"), w.count("fi"), "if/fi")
                self.assertEqual(w.count("for"), w.count("done"), "for/done")
                self.assertEqual(w.count("{"), w.count("}"), "{ }")

    def test_license_header(self):
        for path in FILES:
            with self.subTest(os.path.basename(path)):
                with open(path, encoding="utf-8") as f:
                    self.assertIn("SPDX-License-Identifier: GPL-3.0-or-later", f.read(200))

    def test_rule_functions_match_preview_tool(self):
        with open(os.path.join(REPO, "usb", "switchover", "grub", "iso-library.cfg"), encoding="utf-8") as f:
            text = f.read()
        for name in ("alias", "label", "folder", "hide"):
            self.assertRegex(text, rf"(?m)^function {name} \{{")


if __name__ == "__main__":
    unittest.main()
