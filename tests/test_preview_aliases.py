# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Tests for usb/switchover/tools/preview_aliases.py.  Run:  python -m unittest -v"""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "usb", "switchover", "tools"))

import preview_aliases as pa  # noqa: E402


def make_iso(path, label=None, joliet=None):
    """Write a tiny file with ISO9660 volume descriptors (enough for labels)."""
    def vd(vtype, ident=b"", escape=b""):
        s = bytearray(2048)
        s[0] = vtype
        s[1:6] = b"CD001"
        s[6] = 1
        s[40:40 + len(ident)] = ident
        s[88:88 + len(escape)] = escape
        return bytes(s)

    data = bytearray(16 * 2048)
    if label is not None:
        data += vd(1, label.encode("ascii").ljust(32, b" "))
        if joliet is not None:
            data += vd(2, joliet.encode("utf-16-be").ljust(32, b"\x00")[:32], b"%/E")
        data += vd(255)
    with open(path, "wb") as f:
        f.write(data)


def titles(items):
    """{name: title} for visible items, recursing into folders."""
    out = {}
    for it in items:
        if it.hidden_by is None:
            out[it.name] = it.title
            out.update({f"{it.name}/{k}": v for k, v in titles(it.children).items()})
    return out


class RuleParsing(unittest.TestCase):
    def errors(self, text):
        _, problems = pa.parse_rules(text)
        return [p for p in problems if p.level == "error"]

    def warnings(self, text):
        _, problems = pa.parse_rules(text)
        return [p for p in problems if p.level == "warning"]

    def test_shipped_aliases_file_is_clean(self):
        with open(os.path.join(REPO, "usb", "aliases.txt"), encoding="utf-8") as f:
            rules, problems = pa.parse_rules(f.read())
        self.assertEqual(problems, [])
        self.assertGreater(len(rules), 5)

    def test_comments_blank_lines_and_semicolons(self):
        rules, problems = pa.parse_rules("# hi\n\nalias 'a' 'A' ; hide 'b'   # trailing\n")
        self.assertEqual(problems, [])
        self.assertEqual([r.kind for r in rules], ["alias", "hide"])

    def test_unknown_rule(self):
        self.assertIn("unknown rule", self.errors("aliass 'a' 'A'")[0].text)

    def test_wrong_arg_count(self):
        self.assertTrue(self.errors("alias 'only-one'"))
        self.assertTrue(self.errors("hide 'a' 'b'"))

    def test_unclosed_quote_reports_line(self):
        errs = self.errors("alias 'a' 'A'\nalias 'b 'B'\n")
        self.assertEqual(errs[0].line, 2)

    def test_double_quotes_with_capture_rejected(self):
        self.assertIn("single quotes", self.errors('alias "x(.*)" "X ${m1}"')[0].text)

    def test_double_quotes_without_dollar_are_fine(self):
        self.assertEqual(self.errors('alias "kubuntu" "Kubuntu"'), [])

    def test_backslash_d_rejected(self):
        self.assertIn("[0-9]", self.errors(r"alias 'ubuntu-\d+' 'U'")[0].text)

    def test_perl_group_rejected(self):
        self.assertTrue(self.errors("alias '(?i)ubuntu' 'U'"))

    def test_leading_dash_rejected(self):
        self.assertIn("[-]", self.errors("hide '-beta'")[0].text)

    def test_bad_regex(self):
        self.assertTrue(self.errors("alias 'a(b' 'A'"))

    def test_capture_beyond_groups_warns(self):
        self.assertTrue(any("only has 1" in w.text for w in self.warnings("alias 'a(b)' '${m1} ${m2}'")))

    def test_positional_var_is_error(self):
        self.assertTrue(self.errors("alias 'a(b)' 'A ${1}'"))

    def test_quote_char_in_name_is_error(self):
        self.assertTrue(self.errors("alias 'a' 'say \"hi\"'"))

    def test_posix_classes(self):
        rules, problems = pa.parse_rules("alias '^x-([[:digit:]]+)[[:space:]]?$' 'X ${m1}'")
        self.assertEqual(problems, [])
        self.assertEqual(rules[0].regex.search("x-42").group(1), "42")

    def test_backslash_inside_brackets_is_literal(self):
        rules, _ = pa.parse_rules(r"alias '[\]' 'B'")
        self.assertTrue(rules[0].regex.search("a\\b"))


class MenuBuilding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.iso = os.path.join(self.tmp.name, "ISO")
        os.makedirs(self.iso)

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, rules_text):
        rules, problems = pa.parse_rules(rules_text)
        self.assertEqual([p for p in problems if p.level == "error"], [])
        notes = []
        items = pa.list_dir(self.iso, rules, notes, "ISO", False)
        return items, notes

    def touch(self, *parts, **kw):
        path = os.path.join(self.iso, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        make_iso(path, **kw)
        return path

    def test_capture_into_name(self):
        self.touch("kubuntu-24.04.1-desktop-amd64.iso")
        items, _ = self.build("alias '^kubuntu-([0-9.]+)-desktop' 'Kubuntu ${m1}'")
        self.assertEqual(titles(items), {"kubuntu-24.04.1-desktop-amd64.iso": "Kubuntu 24.04.1"})

    def test_two_captures(self):
        self.touch("linuxmint-22.1-xfce-64bit.iso")
        items, _ = self.build("alias '^linuxmint-([0-9.]+)-(cinnamon|mate|xfce)' 'Mint ${m1} (${m2})'")
        self.assertEqual(list(titles(items).values()), ["Mint 22.1 (xfce)"])

    def test_first_match_wins(self):
        self.touch("ubuntu-24.04-desktop-amd64.iso")
        items, _ = self.build("alias 'ubuntu' 'First'\nalias 'desktop' 'Second'")
        self.assertEqual(list(titles(items).values()), ["First"])

    def test_no_rule_shows_file_name(self):
        self.touch("mystery.iso")
        items, _ = self.build("alias 'ubuntu' 'U'")
        self.assertEqual(titles(items), {"mystery.iso": "mystery.iso"})
        self.assertIsNone(items[0].rule_line)

    def test_empty_expansion_falls_through_to_next_rule(self):
        # 'X ${m1}' with an empty capture is still non-empty, so use a bare capture
        self.touch("abc.iso")
        items, _ = self.build("alias 'abc()' '${m1}'\nalias 'abc' 'Next'")
        self.assertEqual(list(titles(items).values()), ["Next"])

    def test_case_sensitive(self):
        self.touch("Ubuntu.iso")
        items, _ = self.build("alias 'ubuntu' 'lower'\nalias '[Uu]buntu' 'either'")
        self.assertEqual(list(titles(items).values()), ["either"])

    def test_uppercase_extension_listed_mixed_case_warned(self):
        self.touch("A.ISO")
        self.touch("B.Iso")
        items, notes = self.build("")
        self.assertEqual(set(titles(items)), {"A.ISO"})
        self.assertTrue(any("B.Iso" in n for n in notes))

    def test_hide_files_and_folders(self):
        self.touch("test-build.iso")
        self.touch("keep.iso")
        self.touch("junk", "x.iso")
        items, _ = self.build("hide '^test-'\nhide '^junk$'")
        self.assertEqual(set(titles(items)), {"keep.iso"})

    def test_hide_wins_even_after_alias(self):
        self.touch("beta-thing.iso")
        items, _ = self.build("alias 'beta' 'Beta'\nhide 'beta'")
        self.assertEqual(titles(items), {})

    def test_folder_rules_only_apply_to_folders(self):
        self.touch("tools", "gparted-live-1.6.0-3-amd64.iso")
        items, _ = self.build("folder '^tools$' 'Rescue'\nalias 'tools' 'WRONG'\nalias '[Gg]parted' 'GParted'")
        self.assertEqual(titles(items), {
            "tools": "Rescue",
            "tools/gparted-live-1.6.0-3-amd64.iso": "GParted",
        })

    def test_nested_folders(self):
        self.touch("a", "b", "deep.iso")
        items, _ = self.build("")
        self.assertIn("a/b/deep.iso", titles(items))

    def test_label_rule(self):
        self.touch("renamed.iso", label="Pop_OS 24.04 amd64 Intel")
        items, _ = self.build("label '^Pop_OS ([0-9.]+)' 'Pop!_OS ${m1}'")
        self.assertEqual(list(titles(items).values()), ["Pop!_OS 24.04"])

    def test_label_prefers_joliet_like_grub(self):
        self.touch("x.iso", label="PRIMARY_LABEL", joliet="Joliet Label That Is Long")
        items, _ = self.build("label '^Joliet Label Tha$' 'J'\nlabel 'PRIMARY' 'P'")
        # Joliet IDs hold 16 characters, so GRUB sees the truncated Joliet label
        self.assertEqual(list(titles(items).values()), ["J"])

    def test_label_only_read_when_needed(self):
        self.touch("ubuntu.iso", label="Ubuntu")
        items, _ = self.build("alias 'ubuntu' 'U'\nlabel 'Ubuntu' 'L'")
        self.assertIsNone(items[0].label)

    def test_non_iso_file_has_no_label(self):
        path = os.path.join(self.iso, "fake.iso")
        with open(path, "wb") as f:
            f.write(b"not an iso")
        self.assertIsNone(pa.read_iso_label(path))

    def test_dotfiles_and_system_folder_skipped(self):
        self.touch("._ubuntu.iso")
        self.touch("System Volume Information", "x.iso")
        items, _ = self.build("")
        self.assertEqual(titles(items), {})

    def test_space_in_name_noted(self):
        self.touch("my distro.iso")
        _, notes = self.build("")
        self.assertTrue(any("space" in n for n in notes))

    def test_space_in_folder_name_noted(self):
        self.touch("My Linux", "a.iso")
        _, notes = self.build("")
        self.assertTrue(any("My Linux/" in n and "space" in n for n in notes))

    def test_leading_dash_in_file_name_noted(self):
        self.touch("-weird.iso")
        _, notes = self.build("")
        self.assertTrue(any("-weird.iso" in n and "option" in n for n in notes))

    def test_menu_name_with_leading_dash_is_error(self):
        _, problems = pa.parse_rules("alias 'x' '-X-'")
        self.assertTrue(any(p.level == "error" and "start with '-'" in p.text for p in problems))


class MatchesGrubConfig(unittest.TestCase):
    """The preview hard-codes some menu text; make sure it matches grub.cfg."""

    def setUp(self):
        with open(os.path.join(REPO, "usb", "switchover", "grub", "grub.cfg"), encoding="utf-8") as f:
            self.cfg = f.read()

    def test_tool_entries_and_separator(self):
        for title in pa.TOOL_ENTRIES + [pa.SEPARATOR]:
            self.assertIn(f'menuentry "{title}"', self.cfg)

    def test_no_title_starts_with_dash(self):
        import re
        for title in re.findall(r'(?:menuentry|submenu) "([^"]*)"', self.cfg):
            self.assertFalse(title.startswith("-"), title)


class CommandLine(unittest.TestCase):
    def test_main_runs_on_shipped_usb_folder(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = pa.main([os.path.join(REPO, "usb")])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("Switch from Windows to Linux", buf.getvalue())
        self.assertIn("looks good", buf.getvalue())

    def test_main_returns_1_on_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "aliases.txt"), "w") as f:
                f.write("alias 'x\\d' 'X'\n")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(pa.main([tmp, "--check"]), 1)


if __name__ == "__main__":
    unittest.main()
