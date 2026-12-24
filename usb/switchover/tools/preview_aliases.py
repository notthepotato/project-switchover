#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
r"""
Preview the Switchover boot menu and check aliases.txt, without rebooting.

This mirrors the logic in switchover/grub/iso-library.cfg, so what you see
here is what the boot menu will show. If you change one, change the other.

Works on Windows, macOS and Linux with Python 3.8+ and no extra packages.

    python preview_aliases.py                 # stick = two folders up from here
    python preview_aliases.py E:\             # a specific stick
    python preview_aliases.py E:\ --labels    # also show every ISO's label
    python preview_aliases.py E:\ --check     # only check aliases.txt

Exit code: 0 = fine, 1 = aliases.txt has errors, 2 = bad arguments.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

TOOL_ENTRIES = [
    "Switch from Windows to Linux",
    "Install Linux (no migration)",
    "Try Linux without installing",
]
NO_ISOS = "No Linux on this stick yet: how to add it"
RULE_ARGS = {"alias": 2, "label": 2, "folder": 2, "hide": 1}
CAPTURE_VARS = ("m1", "m2", "m3")
SKIP_DIRS = {"System Volume Information"}


# ---------------------------------------------------------------------------
# Problems found while reading aliases.txt
# ---------------------------------------------------------------------------

@dataclass
class Problem:
    line: int
    level: str  # "error" or "warning"
    text: str

    def __str__(self) -> str:
        where = f"line {self.line}" if self.line else "aliases.txt"
        return f"{self.level:7} {where}: {self.text}"


# ---------------------------------------------------------------------------
# A tiny GRUB-script word splitter (just enough for aliases.txt)
# ---------------------------------------------------------------------------

@dataclass
class Word:
    text: str
    expanded: bool = False  # contained $ outside single quotes (GRUB expands it early)


def split_commands(source: str, problems: List[Problem]) -> List[Tuple[int, List[Word]]]:
    """Split GRUB script into commands, each a list of words.

    Handles 'single quotes' (literal), "double quotes" and bare words
    (where GRUB expands $vars immediately: we mimic that by making them empty),
    backslash escapes, # comments at the start of a word, and ; / newlines.
    """
    commands: List[Tuple[int, List[Word]]] = []
    words: List[Word] = []
    cur: Optional[List[str]] = None
    cur_expanded = False
    line = 1
    cmd_line = 1
    i = 0
    n = len(source)

    def end_word() -> None:
        nonlocal cur, cur_expanded
        if cur is not None:
            words.append(Word("".join(cur), cur_expanded))
        cur = None
        cur_expanded = False

    def end_command() -> None:
        nonlocal words
        end_word()
        if words:
            commands.append((cmd_line, words))
        words = []

    def read_var(j: int) -> Tuple[str, int]:
        """At source[j] == '$': return (expansion, next index). GRUB would
        expand now, while aliases.txt is being read, so captures are empty."""
        m = re.match(r"\$(\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[?#@*])", source[j:])
        if not m:
            return "$", j + 1
        return "", j + len(m.group(0))

    while i < n:
        c = source[i]
        if c == "\n":
            end_command()
            line += 1
            i += 1
            continue
        if c in " \t\r":
            end_word()
            i += 1
            continue
        if c == ";":
            end_command()
            i += 1
            continue
        if cur is None:
            if c == "#":
                while i < n and source[i] != "\n":
                    i += 1
                continue
            if not words:
                cmd_line = line
            cur = []
        if c == "'":
            close = source.find("'", i + 1)
            if close == -1:
                problems.append(Problem(line, "error", "a ' quote is never closed"))
                return commands
            chunk = source[i + 1:close]
            line += chunk.count("\n")
            cur.append(chunk)
            i = close + 1
        elif c == '"':
            j = i + 1
            while True:
                if j >= n:
                    problems.append(Problem(line, "error", 'a " quote is never closed'))
                    return commands
                d = source[j]
                if d == '"':
                    break
                if d == "\\" and j + 1 < n and source[j + 1] in '$"\\\n':
                    cur.append(source[j + 1])
                    j += 2
                    continue
                if d == "$":
                    cur_expanded = True
                    text, j = read_var(j)
                    cur.append(text)
                    continue
                if d == "\n":
                    line += 1
                cur.append(d)
                j += 1
            i = j + 1
        elif c == "\\" and i + 1 < n:
            if source[i + 1] == "\n":
                line += 1
            else:
                cur.append(source[i + 1])
            i += 2
        elif c == "$":
            cur_expanded = True
            text, i = read_var(i)
            cur.append(text)
        else:
            cur.append(c)
            i += 1
    end_command()
    return commands


# ---------------------------------------------------------------------------
# POSIX extended regex (what GRUB uses) -> Python regex
# ---------------------------------------------------------------------------

POSIX_CLASSES = {
    "alnum": "a-zA-Z0-9", "alpha": "a-zA-Z", "blank": " \\t", "digit": "0-9",
    "lower": "a-z", "upper": "A-Z", "space": " \\t\\n\\r\\f\\v",
    "xdigit": "0-9A-Fa-f", "punct": re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"),
    "cntrl": "\\x00-\\x1f\\x7f", "print": "\\x20-\\x7e", "graph": "\\x21-\\x7e",
}


class PatternError(Exception):
    pass


def ere_to_python(pat: str) -> Tuple[str, List[str]]:
    """Translate a GRUB (GNU POSIX ERE) pattern to Python. Returns the Python
    pattern and a list of warnings. Raises PatternError for things GRUB
    can't do the way the user probably expects."""
    out: List[str] = []
    warnings: List[str] = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "[":
            # bracket expression: backslash is literal here in POSIX
            j = i + 1
            part = ["["]
            if j < n and pat[j] == "^":
                part.append("^")
                j += 1
            if j < n and pat[j] == "]":
                part.append("\\]")
                j += 1
            closed = False
            while j < n:
                d = pat[j]
                if d == "]":
                    closed = True
                    j += 1
                    break
                if d == "[" and j + 1 < n and pat[j + 1] == ":":
                    end = pat.find(":]", j + 2)
                    if end == -1:
                        raise PatternError("a [: character class is never closed")
                    name = pat[j + 2:end]
                    if name not in POSIX_CLASSES:
                        raise PatternError(f"unknown character class [:{name}:]")
                    part.append(POSIX_CLASSES[name])
                    j = end + 2
                    continue
                if d in "\\[":
                    part.append("\\" + d)
                else:
                    part.append(d)
                j += 1
            if not closed:
                raise PatternError("a [ is never closed")
            part.append("]")
            out.append("".join(part))
            i = j
            continue
        if c == "\\":
            if i + 1 >= n:
                raise PatternError("pattern ends with a lone backslash")
            d = pat[i + 1]
            if d in "dD":
                raise PatternError(f"\\{d} doesn't work in GRUB; use [0-9] instead of \\d")
            if d in "wWsSbB":
                out.append("\\" + d)
            elif d in "<>":
                out.append("\\b")
            elif d == "`":
                out.append("\\A")
            elif d == "'":
                out.append("\\Z")
            elif d.isdigit() and d != "0":
                out.append("\\" + d)
            else:
                out.append(re.escape(d))
            i += 2
            continue
        if c == "(" and i + 1 < n and pat[i + 1] == "?":
            raise PatternError("(?...) groups are a Python/Perl feature; GRUB doesn't support them")
        if c in "*+?}" and i + 1 < n and pat[i + 1] == "?":
            warnings.append(f"'{c}?' isn't a lazy match in GRUB; it behaves differently than you might expect")
        out.append(c)
        i += 1
    return "".join(out), warnings


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

@dataclass
class Rule:
    kind: str           # alias / label / folder / hide
    pattern: str        # as written
    regex: "re.Pattern[str]"
    template: str       # menu name as written ('' for hide)
    line: int


def expand_template(template: str, caps: Dict[str, str]) -> str:
    """Mimic: eval "set sw_title=\"$2\"" with m1..m3 set from the match."""
    def sub(m: "re.Match[str]") -> str:
        name = m.group(1) or m.group(2) or ""
        return caps.get(name, "")
    return re.sub(r"\$\{([^}]*)\}|\$([A-Za-z_][A-Za-z0-9_]*|[0-9]+)", sub, template)


def check_template(template: str, ngroups: int, line: int, problems: List[Problem]) -> None:
    if template.startswith("-"):
        problems.append(Problem(line, "error", "a menu name can't start with '-' (GRUB reads it as an option and drops the entry)"))
    if '"' in template or "\\" in template:
        problems.append(Problem(line, "error", 'menu names can\'t contain " or \\'))
    for m in re.finditer(r"\$\{([^}]*)\}|\$([A-Za-z_][A-Za-z0-9_]*|[0-9]+)|\$", template):
        name = m.group(1) or m.group(2)
        if name is None:
            problems.append(Problem(line, "warning", "a lone $ in a menu name may be dropped by GRUB"))
        elif name.isdigit():
            problems.append(Problem(line, "error", f"${{{name}}} isn't available; captures are ${{m1}}, ${{m2}}, ${{m3}}"))
        elif name not in CAPTURE_VARS:
            problems.append(Problem(line, "warning", f"${{{name}}} isn't a capture and will show up empty"))
        elif int(name[1]) > ngroups:
            problems.append(Problem(line, "warning", f"${{{name}}} is used but the pattern only has {ngroups} ( ) group(s), so it'll be empty"))


def parse_rules(text: str) -> Tuple[List[Rule], List[Problem]]:
    problems: List[Problem] = []
    rules: List[Rule] = []
    for line, words in split_commands(text, problems):
        cmd = words[0].text
        args = words[1:]
        if cmd not in RULE_ARGS:
            problems.append(Problem(line, "error", f"unknown rule '{cmd}' (use alias, label, folder or hide)"))
            continue
        want = RULE_ARGS[cmd]
        if len(args) != want:
            shape = f"{cmd} 'pattern' 'Menu name'" if want == 2 else f"{cmd} 'pattern'"
            problems.append(Problem(line, "error", f"{cmd} takes {want} quoted value(s), like: {shape}"))
            continue
        if any(a.expanded for a in args):
            problems.append(Problem(line, "error", "use 'single quotes': with double quotes or no quotes, GRUB fills in $... too early"))
            continue
        pattern = args[0].text
        if pattern.startswith("-"):
            problems.append(Problem(line, "error", f"a pattern can't start with '-' (GRUB reads it as an option); write '[-]{pattern[1:]}'"))
            continue
        try:
            py, warns = ere_to_python(pattern)
            regex = re.compile(py)
        except PatternError as e:
            problems.append(Problem(line, "error", str(e)))
            continue
        except re.error as e:
            problems.append(Problem(line, "error", f"pattern doesn't work: {e}"))
            continue
        for w in warns:
            problems.append(Problem(line, "warning", w))
        template = args[1].text if want == 2 else ""
        if want == 2:
            if not template.strip():
                problems.append(Problem(line, "warning", "empty menu name; the file name will be shown instead"))
            check_template(template, regex.groups, line, problems)
        rules.append(Rule(cmd, pattern, regex, template, line))
    return rules, problems


# ---------------------------------------------------------------------------
# ISO volume labels, read the way GRUB's iso9660 driver does
# ---------------------------------------------------------------------------

def read_iso_label(path: str) -> Optional[str]:
    """Joliet volume ID (16 UCS-2 chars) if the ISO has Joliet, else the
    primary volume ID (32 bytes). Trailing spaces trimmed. None if not ISO9660."""
    try:
        with open(path, "rb") as f:
            primary = None
            joliet = None
            for sector in range(16, 16 + 64):
                f.seek(sector * 2048)
                vd = f.read(2048)
                if len(vd) < 2048 or vd[1:6] != b"CD001":
                    break
                vtype = vd[0]
                if vtype == 255:
                    break
                if vtype == 1 and primary is None:
                    primary = vd[40:72].decode("ascii", "replace")
                elif vtype == 2 and joliet is None and vd[88:91] in (b"%/@", b"%/C", b"%/E"):
                    joliet = vd[40:72].decode("utf-16-be", "replace")
    except OSError:
        return None
    label = joliet if joliet is not None else primary
    if label is None:
        return None
    return label.rstrip("\x00").rstrip(" ")


# ---------------------------------------------------------------------------
# Building the menu
# ---------------------------------------------------------------------------

@dataclass
class Item:
    name: str                    # file/folder name
    title: str                   # what the menu shows
    rule_line: Optional[int]     # rule that named it (None = no rule)
    is_folder: bool = False
    hidden_by: Optional[int] = None
    label: Optional[str] = None
    children: List["Item"] = field(default_factory=list)


def evaluate(rules: List[Rule], name: str, mode: str, label_reader) -> Item:
    """Same steps as sw_reset + source aliases.txt + sw_apply_rules."""
    title = ""
    rule_line: Optional[int] = None
    hidden_by: Optional[int] = None
    label: Optional[str] = None
    label_done = False
    for r in rules:
        if r.kind == "hide":
            if r.regex.search(name):
                hidden_by = r.line
            continue
        if title:
            continue
        if r.kind == "alias" and mode == "file":
            subject = name
        elif r.kind == "folder" and mode == "folder":
            subject = name
        elif r.kind == "label" and mode == "file":
            if not label_done:
                label_done = True
                label = label_reader()
            subject = label or ""
        else:
            continue
        m = r.regex.search(subject)
        if m:
            caps = {}
            for k, var in enumerate(CAPTURE_VARS, start=1):
                caps[var] = (m.group(k) or "") if k <= r.regex.groups else ""
            title = expand_template(r.template, caps)
            rule_line = r.line if title else None
    if not title:
        title = name
        rule_line = None
    return Item(name, title, rule_line, mode == "folder", hidden_by, label)


def list_dir(path: str, rules: List[Rule], notes: List[str], rel: str,
             show_labels: bool) -> List[Item]:
    try:
        entries = os.listdir(path)  # unsorted on purpose: GRUB uses folder order too
    except OSError as e:
        notes.append(f"can't read {rel}: {e}")
        return []
    items: List[Item] = []
    files = [e for e in entries if os.path.isfile(os.path.join(path, e))]
    dirs = [e for e in entries if os.path.isdir(os.path.join(path, e))]

    def name_notes(item: Item) -> None:
        where = f"{rel}/{item.name}" + ("/" if item.is_folder else "")
        if " " in item.name:
            notes.append(f"{where}: has a space in its name, which breaks GRUB's file listing "
                         "and some distros' ISO search; rename it")
        if item.name.startswith("-"):
            notes.append(f"{where}: starts with '-', which GRUB reads as an option; rename it")
        elif item.hidden_by is None and item.title.startswith("-"):
            notes.append(f"{where}: its menu name starts with '-', so GRUB would drop the entry")

    for ext in (".iso", ".ISO"):
        for name in files:
            if not name.endswith(ext) or name.startswith("."):
                continue
            full = os.path.join(path, name)
            item = evaluate(rules, name, "file", lambda f=full: read_iso_label(f))
            if show_labels and item.label is None:
                item.label = read_iso_label(full)
            items.append(item)
            name_notes(item)
    for name in files:
        low = name.lower()
        if low.endswith(".iso") and not name.endswith((".iso", ".ISO")) and not name.startswith("."):
            notes.append(f"{rel}/{name}: won't appear; GRUB only sees .iso or .ISO, so rename it")

    for name in dirs:
        if name.startswith(".") or name in SKIP_DIRS:
            continue
        item = evaluate(rules, name, "folder", lambda: None)
        name_notes(item)
        item.children = list_dir(os.path.join(path, name), rules, notes, f"{rel}/{name}", show_labels)
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def render(items: List[Item], depth: int, out: List[str], hidden: List[str], rel: str) -> None:
    pad = "    " * depth
    for it in items:
        path = f"{rel}/{it.name}"
        if it.hidden_by is not None:
            hidden.append(f"{path}  (hide rule on line {it.hidden_by})")
            continue
        shown = f"{it.title}  >" if it.is_folder else it.title
        source = it.name + ("/" if it.is_folder else "")
        why = f"line {it.rule_line}" if it.rule_line else "no rule"
        extra = f"  label: {it.label!r}" if it.label is not None else ""
        out.append(f"  {pad}{shown:<{max(1, 40 - len(pad))}} {source}   [{why}]{extra}")
        if it.is_folder:
            render(it.children, depth + 1, out, hidden, path)


def default_stick() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    guess = os.path.dirname(os.path.dirname(here))
    if os.path.isfile(os.path.join(guess, "aliases.txt")) or os.path.isdir(os.path.join(guess, "ISO")):
        return guess
    return os.getcwd()


def main(argv: Optional[List[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")  # Windows consoles
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="Preview the Switchover boot menu and check aliases.txt.")
    ap.add_argument("stick", nargs="?", help="root of the stick (default: two folders up from this script)")
    ap.add_argument("--aliases", help="rules file (default: <stick>/aliases.txt)")
    ap.add_argument("--iso-dir", default="ISO", help="ISO folder name (default: ISO)")
    ap.add_argument("--labels", action="store_true", help="read and show every ISO's volume label")
    ap.add_argument("--check", action="store_true", help="only check the rules file")
    args = ap.parse_args(argv)

    stick = os.path.abspath(args.stick or default_stick())
    if not os.path.isdir(stick):
        print(f"Not a folder: {stick}")
        return 2
    aliases = args.aliases or os.path.join(stick, "aliases.txt")

    rules: List[Rule] = []
    problems: List[Problem] = []
    if os.path.isfile(aliases):
        with open(aliases, "r", encoding="utf-8-sig", errors="replace") as f:
            rules, problems = parse_rules(f.read())
    else:
        print(f"(no rules file at {aliases}; ISOs will show their file names)")

    errors = [p for p in problems if p.level == "error"]
    print(f"Rules: {aliases}  ({len(rules)} working, {len(errors)} with errors)")

    if not args.check:
        iso_dir = os.path.join(stick, args.iso_dir)
        notes: List[str] = []
        out: List[str] = []
        hidden: List[str] = []
        print(f"Stick: {stick}\n")
        if os.path.isfile(os.path.join(stick, "switchover", "live", "vmlinuz")):
            for entry in TOOL_ENTRIES:
                print(f"  {entry}")
        if os.path.isdir(iso_dir):
            items = list_dir(iso_dir, rules, notes, args.iso_dir, args.labels)
            render(items, 0, out, hidden, args.iso_dir)
        else:
            notes.append(f"there's no {args.iso_dir} folder on this stick")
        print("\n".join(out) if out else f"  {NO_ISOS}")
        print("  Tools  >")
        if hidden:
            print("\nHidden:")
            for h in hidden:
                print(f"  {h}")
        if notes:
            print("\nHeads-up:")
            for n in notes:
                print(f"  {n}")

    if problems:
        print("\nProblems in aliases.txt:")
        for p in problems:
            print(f"  {p}")
    elif os.path.isfile(aliases):
        print("\naliases.txt looks good.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
