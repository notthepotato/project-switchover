# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Copy what the user picked, into their Linux home or into a bundle.

Rules this module never breaks:
  * nothing is written to the Windows drive (it's mounted read-only anyway)
  * nothing in the destination is ever overwritten; a different file with the
    same name is kept and ours is saved as "name (from Windows).ext"
  * running it again resumes: files that are already there are skipped
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import __version__, apps as apps_mod, browsers, wifi as wifi_mod
from .fsutil import human, is_within, plural, walk_files
from .linuxenv import SettingsApplier, guess_image_ext, is_live_session, xdg_dirs
from .model import (CATEGORIES, FOLDER_CATEGORIES, LABELS, BrowserProfile, Inventory, Selection,
                    SteamGame, WindowsUser, inventory_from_dict)

CHUNK = 1024 * 1024
BUNDLE_MANIFEST = "switchover-bundle.json"
BUNDLE_FORMAT = "switchover-bundle"
HOME_MARGIN = 1024 ** 3        # keep 1 GB free in the Linux home
BUNDLE_MARGIN = 50 * 1024 ** 2


class Cancelled(Exception):
    pass


@dataclass
class Progress:
    phase: str = "idle"           # idle, running, done, failed, cancelled
    step: str = ""
    current: str = ""
    total_bytes: int = 0
    done_bytes: int = 0
    total_files: int = 0
    done_files: int = 0
    copied: int = 0
    already_there: int = 0
    renamed: int = 0
    online_only: int = 0
    error_count: int = 0
    errors: List[str] = field(default_factory=list)
    results: List[Dict[str, Any]] = field(default_factory=list)
    report_dir: str = ""
    log_path: str = ""
    started: float = 0.0
    finished: float = 0.0
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# -- destinations -----------------------------------------------------------------

class HomeTarget:
    kind = "home"

    def __init__(self, home: Optional[str] = None) -> None:
        self.home = os.path.abspath(home or os.path.expanduser("~"))
        self.dirs = xdg_dirs(self.home)
        self.report_dir = os.path.join(self.dirs["documents"], "Switchover")

    @property
    def root(self) -> str:
        return self.home

    def folder(self, user: str, cat: str) -> str:
        if cat == "onedrive":
            return os.path.join(self.home, "OneDrive")
        return self.dirs[cat]


class BundleTarget:
    kind = "bundle"

    def __init__(self, root: str) -> None:
        self.root = os.path.abspath(root)
        self.report_dir = os.path.join(self.root, "reports")

    def user_dir(self, user: str) -> str:
        return os.path.join(self.root, "users", _safe(user))

    def folder(self, user: str, cat: str) -> str:
        return os.path.join(self.user_dir(user), "folders", cat)


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_. " else "_" for c in name).strip() or "user"


def _rel(path: Optional[str], root: str) -> Optional[str]:
    if not path:
        return path
    return os.path.relpath(path, root).replace(os.sep, "/")


# -- copying ------------------------------------------------------------------------

def _same(a: os.stat_result, dst: str) -> bool:
    try:
        b = os.stat(dst)
    except OSError:
        return False
    return b.st_size == a.st_size and abs(b.st_mtime - a.st_mtime) <= 2


NAME_MAX = 255  # bytes per file name on ext4/btrfs (NTFS allows 255 characters, which can be more)


def fit_name(name: str, extra: str = "") -> str:
    """name with `extra` inserted before the extension, shortened to fit Linux's
    255-byte limit. Shortened names get a short hash, so they stay unique and
    a rerun picks the same name."""
    stem, ext = os.path.splitext(name)
    if len(ext.encode("utf-8", "surrogateescape")) > 32:
        stem, ext = name, ""
    full = stem + extra + ext
    if len(full.encode("utf-8", "surrogateescape")) <= NAME_MAX:
        return full
    tag = "~" + hashlib.sha1(name.encode("utf-8", "surrogateescape")).hexdigest()[:6]
    budget = NAME_MAX - len((tag + extra + ext).encode("utf-8", "surrogateescape"))
    while len(stem.encode("utf-8", "surrogateescape")) > budget:
        stem = stem[:-1]
    return stem + tag + extra + ext


def _alt_name(dst: str, n: int) -> str:
    extra = " (from Windows)" if n == 1 else f" (from Windows {n})"
    return os.path.join(os.path.dirname(dst), fit_name(os.path.basename(dst), extra))


def _part_name(target: str) -> str:
    h = hashlib.sha1(target.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return os.path.join(os.path.dirname(target), f".switchover-{h}.part")


def safe_component(name: str) -> str:
    """A single file or folder name from a bundle or a Windows drive: never a path."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"unsafe name: {name!r}")
    return name


class Copier:
    def __init__(self, progress: Progress, log: Callable[[str], None], cancel: threading.Event) -> None:
        self.p = progress
        self.log = log
        self.cancel = cancel
        self.online_examples: List[str] = []
        self.last_target = ""

    def _err(self, msg: str) -> None:
        self.p.error_count += 1
        if len(self.p.errors) < 200:
            self.p.errors.append(msg)
        self.log("ERROR " + msg)

    def copy_file(self, src: str, dst: str, st: os.stat_result) -> str:
        """Returns copied / same / renamed / error."""
        if self.cancel.is_set():
            raise Cancelled()
        target = dst
        self.last_target = dst
        if os.path.lexists(dst):
            if _same(st, dst):
                self.p.already_there += 1
                self.p.done_bytes += st.st_size
                return "same"
            n = 1
            while os.path.lexists(_alt_name(dst, n)):
                if _same(st, _alt_name(dst, n)):
                    self.last_target = _alt_name(dst, n)
                    self.p.already_there += 1
                    self.p.done_bytes += st.st_size
                    return "same"
                n += 1
            self.last_target = target = _alt_name(dst, n)
        part = _part_name(target)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(src, "rb") as fi, open(part, "wb") as fo:
                while True:
                    if self.cancel.is_set():
                        raise Cancelled()
                    buf = fi.read(CHUNK)
                    if not buf:
                        break
                    fo.write(buf)
                    self.p.done_bytes += len(buf)
            if os.path.getsize(part) != st.st_size:
                raise OSError(f"size mismatch after copy ({os.path.getsize(part)} != {st.st_size})")
            os.replace(part, target)
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
        except Cancelled:
            _unlink(part)
            raise
        except OSError as e:
            _unlink(part)
            self._err(f"{src}: {e.strerror or e}")
            return "error"
        if target != dst:
            self.p.renamed += 1
            self.log(f"kept your existing {dst}; saved Windows' copy as {os.path.basename(target)}")
            return "renamed"
        self.p.copied += 1
        return "copied"

    def copy_tree(self, src: str, dst: str, exclude: List[str] = (), skip_names: set = frozenset()) -> Dict[str, int]:
        counts = {"copied": 0, "same": 0, "renamed": 0, "error": 0, "online": 0}

        def unreadable(path: str, err: OSError) -> None:
            counts["error"] += 1
            self._err(f"{path}: couldn't open it ({err.strerror or err}), so it was skipped")
        for path, rel, st, kind in walk_files(src, exclude, unreadable):
            if os.path.basename(path).lower() in skip_names:
                continue
            if kind == "junk":
                continue
            if kind == "online":
                counts["online"] += 1
                self.p.online_only += 1
                if len(self.online_examples) < 20:
                    self.online_examples.append(path)
                continue
            self.p.current = rel
            r = self.copy_file(path, self.route(dst, rel), st)
            counts[r] += 1
            self.p.done_files += 1
        return counts

    def route(self, dst_root: str, rel: str) -> str:
        """Where rel goes under dst_root: every name made to fit, and a folder
        name that's taken by a file gets "(from Windows)" instead of failing."""
        parts = [p for p in rel.split(os.sep) if p]
        cur = dst_root
        for comp in parts[:-1]:
            cand = os.path.join(cur, fit_name(comp))
            n = 1
            while os.path.lexists(cand) and not os.path.isdir(cand):
                cand = _alt_name(os.path.join(cur, comp), n)
                n += 1
            cur = cand
        return os.path.join(cur, fit_name(parts[-1]))

    def copy_one(self, src: str, dst: str) -> str:
        st = os.stat(src)
        self.p.current = os.path.basename(src)
        r = self.copy_file(src, os.path.join(os.path.dirname(dst), fit_name(os.path.basename(dst))), st)
        self.p.done_files += 1
        return r


def _unlink(p: str) -> None:
    try:
        os.unlink(p)
    except OSError:
        pass


# -- the migration -------------------------------------------------------------------

class Migration:
    def __init__(self, inv: Inventory, sel: Selection, target, applier: Optional[SettingsApplier] = None,
                 wifi_runner: Optional[Callable] = None, firefox_running: Callable[[], bool] = browsers.firefox_running,
                 live: Optional[bool] = None) -> None:
        self.inv = inv
        self.live = is_live_session() if live is None else live
        self.sel = sel
        self.user: WindowsUser = inv.user(sel.user)
        self.target = target
        self.applier = applier or SettingsApplier()
        self.wifi_runner = wifi_runner or wifi_mod.default_runner
        self.firefox_running = firefox_running
        self.progress = Progress()
        self.cancel = threading.Event()
        self._log_lines: List[str] = []
        self.copier = Copier(self.progress, self.log, self.cancel)
        # what an export writes into the bundle manifest (paths relative to the bundle)
        self._bundle_user: Optional[WindowsUser] = None

    # -- selection helpers
    def cats(self) -> List[str]:
        return [c for c in CATEGORIES if c in self.sel.categories]

    def browsers(self) -> List[BrowserProfile]:
        return [b for b in self.user.browsers if self.sel.browsers is None or b.id in self.sel.browsers]

    def games(self) -> List[SteamGame]:
        return [g for g in self.user.steam if self.sel.steam is None or g.appid in self.sel.steam]

    def wifi(self):
        return [w for w in self.inv.wifi if self.sel.wifi is None or w.name in self.sel.wifi]

    def log(self, msg: str) -> None:
        self._log_lines.append(time.strftime("%H:%M:%S ") + msg)

    # -- planning
    def plan(self) -> Dict[str, Any]:
        items = []
        warnings: List[str] = []
        for c in self.cats():
            b = f = 0
            if c in FOLDER_CATEGORIES:
                fo = self.user.folders.get(c)
                if not fo or not fo.path:
                    if fo and fo.note:
                        warnings.append(f"{LABELS[c]}: {fo.note}")
                    continue
                b, f = fo.stats.bytes, fo.stats.files
                if fo.stats.unreadable:
                    warnings.append(f"{LABELS[c]}: {fo.stats.unreadable} folders or files can't be read "
                                    "(no permission) and will be skipped. They'll be listed when it's done.")
                if fo.stats.online_only:
                    warnings.append(f"{LABELS[c]}: {fo.stats.online_only} files are online-only (in the cloud, not on this PC) and won't be copied.")
            elif c == "browsers":
                bs = self.browsers()
                b = sum(x.stats.bytes for x in bs)
                f = sum(x.stats.files for x in bs)
            elif c == "fonts":
                b, f = sum(x.size for x in self.user.fonts), len(self.user.fonts)
            elif c == "steam":
                gs = self.games()
                b, f = sum(g.size for g in gs), len(gs)
            elif c == "settings" and self.user.settings.wallpaper and os.path.isfile(self.user.settings.wallpaper):
                b, f = os.path.getsize(self.user.settings.wallpaper), 1
            elif c == "wifi":
                f = len(self.wifi())
                if self.target.kind == "bundle" and f:
                    warnings.append("The bundle will hold your Wi-Fi passwords until you import it. Keep it somewhere safe.")
            items.append({"category": c, "label": LABELS[c], "bytes": b, "files": f})
        total = sum(i["bytes"] for i in items)
        free = _free_space(self.target.root)
        margin = HOME_MARGIN if self.target.kind == "home" else BUNDLE_MARGIN
        problems = self._target_problems()
        enough = free is None or total + margin <= free
        if not enough:
            problems.append(f"Not enough space: this needs {human(total)} plus {human(margin)} to spare, "
                            f"but only {human(free)} is free at {self.target.root}.")
        if self.inv.kind == "windows" and self.inv.windows.hibernated:
            warnings.append("Windows was hibernated or shut down with Fast Startup, so the newest changes may be missing.")
        return {"items": items, "total_bytes": total, "total_files": sum(i["files"] for i in items),
                "free_bytes": free, "ok": not problems, "problems": problems, "warnings": warnings,
                "target": {"kind": self.target.kind, "root": self.target.root,
                           "report_dir": self.target.report_dir}}

    def _target_problems(self) -> List[str]:
        problems = []
        root = self.target.root
        if self.target.kind == "home" and self.live:
            problems.append("This is a live session: its home folder only exists in memory and is wiped "
                            "when you restart. Save a bundle to a USB drive instead, or install Linux first "
                            "and run Switchover there.")
        if is_within(root, self.inv.root):
            problems.append("The destination is inside the Windows drive. Pick somewhere else.")
        elif self.target.kind == "bundle":
            probe = _existing_parent(root)
            try:
                # only meaningful when Windows is its own mounted partition
                if probe and os.path.ismount(self.inv.root) and os.stat(probe).st_dev == os.stat(self.inv.root).st_dev:
                    problems.append("The bundle can't go on the Windows drive itself: it would be erased "
                                    "along with Windows. Use a USB drive or another disk.")
            except OSError:
                pass
            if os.path.isdir(root) and os.listdir(root) and not os.path.exists(os.path.join(root, BUNDLE_MANIFEST)):
                problems.append("That folder isn't empty. Pick an empty folder (or a new one) for the bundle.")
        return problems

    # -- running
    def run(self) -> Progress:
        p = self.progress
        plan = self.plan()
        p.started = time.time()
        p.report_dir = self.target.report_dir
        if not plan["ok"]:
            p.phase = "failed"
            p.message = " ".join(plan["problems"])
            return p
        p.phase = "running"
        p.total_bytes = plan["total_bytes"]
        p.total_files = plan["total_files"]
        self.log(f"Switchover {__version__}: {self.inv.kind} {self.inv.root} -> {self.target.kind} {self.target.root}")
        self.log(f"Windows user {self.user.name}; categories: {', '.join(self.cats())}")
        try:
            if self.target.kind == "bundle":
                # The bundle carries only what was picked; _do_* fill in their own parts.
                self._bundle_user = WindowsUser(name=self.user.name, profile="", sid=self.user.sid)
                self._write_manifest(complete=False)
            for c in self.cats():
                p.step = LABELS[c]
                try:
                    errors_before = p.error_count
                    res = getattr(self, f"_do_{c}" if c not in FOLDER_CATEGORIES else "_do_folder")(c)
                    msg, ok = res if isinstance(res, tuple) else (res, True)
                    ok = ok and p.error_count == errors_before   # any failed file marks the category
                    if msg:
                        p.results.append({"category": c, "label": LABELS[c], "ok": ok, "message": msg})
                except Cancelled:
                    raise
                except Exception as e:  # keep going with the other categories
                    self.log(f"ERROR in {c}: {e!r}")
                    p.error_count += 1
                    p.results.append({"category": c, "label": LABELS[c], "ok": False, "message": str(e)})
            if self.copier.online_examples:
                p.results.append({"category": "online", "label": "Online-only files", "ok": False,
                                  "message": f"{p.online_only} files were only in the cloud (OneDrive) and weren't on this PC. "
                                             "Get them from onedrive.com."})
            if self.target.kind == "bundle":
                self._write_manifest(complete=True)
            p.phase = "done"
        except Cancelled:
            p.phase = "cancelled"
            p.message = "Stopped. Run it again any time: files already copied are skipped."
        except Exception as e:
            p.phase = "failed"
            p.message = f"Something went wrong: {e}"
            self.log(f"FAILED: {e!r}")
        finally:
            p.finished = time.time()
            p.current = ""
            self._write_log()
        return p

    # -- categories
    def _do_folder(self, cat: str) -> Optional[str]:
        fo = self.user.folders.get(cat)
        if not fo or not fo.path:
            return None
        dst = self.target.folder(self.user.name, cat)
        self.log(f"{cat}: {fo.path} -> {dst}")
        c = self.copier.copy_tree(fo.path, dst, fo.exclude)
        if self._bundle_user is not None:
            self._bundle_user.folders[cat] = replace(fo, path=_rel(dst, self.target.root), exclude=[])
        return _summary(c, dst)

    def _do_browsers(self, cat: str) -> Optional[str]:
        msgs = []
        for b in self.browsers():
            self.progress.step = f"{browsers.NICE.get(b.browser, b.browser)}: {b.name}"
            if b.family == "firefox":
                msgs.append(self._firefox(b))
            else:
                msgs.append(self._chromium(b))
        return " ".join(m for m in msgs if m) or "No browser profiles were picked."

    def _firefox(self, b: BrowserProfile) -> str:
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.user_dir(self.user.name), "browsers", _safe(b.id))
            self.copier.copy_tree(b.path, dst, skip_names=browsers.FIREFOX_SKIP)
            self._bundle_user.browsers.append(replace(b, path=_rel(dst, self.target.root)))
            return f"Firefox profile '{b.name}' saved."
        if self.firefox_running():
            raise RuntimeError("Firefox is open. Close it, then run Switchover again to bring your Firefox profile.")
        base = browsers.firefox_linux_base(self.target.home)
        base_name = safe_component(b.dirname)
        dirname = fit_name(base_name if base_name.endswith(".windows") else base_name + ".windows")
        dst = os.path.join(base, dirname)
        self.copier.copy_tree(b.path, dst, skip_names=browsers.FIREFOX_SKIP)
        browsers.register_firefox_profile(base, dirname, f"From Windows ({b.name})")
        return f"Firefox profile '{b.name}' moved over with bookmarks, history, passwords and add-ons, and set as your default."

    def _chromium(self, b: BrowserProfile) -> str:
        nice = browsers.NICE.get(b.browser, b.browser)
        files = [(n, p) for n, p in ((n, os.path.join(b.path, n)) for n in browsers.CHROMIUM_PORTABLE) if os.path.isfile(p)]
        html_name = f"Bookmarks - {nice} - {_safe(b.name)}.html"
        os.makedirs(self.target.report_dir, exist_ok=True)
        bm = os.path.join(b.path, "Bookmarks")
        if os.path.isfile(bm):
            try:
                with open(bm, encoding="utf-8") as f:
                    data = json.load(f)
                with open(os.path.join(self.target.report_dir, html_name), "w", encoding="utf-8") as f:
                    f.write(browsers.chromium_bookmarks_html(data, f"{nice} ({b.name})"))
            except (OSError, ValueError) as e:
                self.log(f"couldn't convert {bm}: {e}")
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.user_dir(self.user.name), "browsers", _safe(b.id))
            for n, p in files:
                self.copier.copy_one(p, os.path.join(dst, n))
            self._bundle_user.browsers.append(replace(b, path=_rel(dst, self.target.root)))
            return f"{nice} bookmarks and history saved."
        dst, safe = browsers.chromium_linux_profile_dir(b.browser, self.target.home, safe_component(b.dirname))
        if dst and safe:
            for n, p in files:
                self.copier.copy_one(p, os.path.join(dst, n))
            return (f"{nice} ({b.name}): bookmarks and history are ready for when you install {nice}. "
                    f"Saved passwords need the export from Windows.")
        return (f"{nice} already has a profile here, so it was left alone. Import "
                f"'{html_name}' from Documents/Switchover in its bookmarks manager.")

    def _do_fonts(self, cat: str) -> Optional[str]:
        if not self.user.fonts:
            return None
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.user_dir(self.user.name), "fonts")
        else:
            dst = os.path.join(self.target.home, ".local", "share", "fonts", "From Windows")
        for fnt in self.user.fonts:
            safe_component(fnt.name)
            self.copier.copy_one(fnt.path, os.path.join(dst, fnt.name))
            if self._bundle_user is not None:
                self._bundle_user.fonts.append(type(fnt)(name=fnt.name, path=_rel(os.path.join(dst, fnt.name), self.target.root), size=fnt.size))
        if self.target.kind == "home":
            ok, msg = self.applier.refresh_fonts()
            n = plural(len(self.user.fonts), 'font')
            return f"{n} installed." if ok else f"{n} copied; {msg}"
        return f"{plural(len(self.user.fonts), 'font')} saved."

    def _do_settings(self, cat: str) -> Optional[str]:
        s = self.user.settings
        done: List[str] = []
        wp_dst = None
        if s.wallpaper and os.path.isfile(s.wallpaper):
            ext = guess_image_ext(s.wallpaper)
            if self.target.kind == "bundle":
                wp_dst = os.path.join(self.target.user_dir(self.user.name), "settings", "wallpaper" + ext)
            else:
                wp_dst = os.path.join(self.target.dirs["pictures"], "Wallpapers", "Windows wallpaper" + ext)
            if self.copier.copy_one(s.wallpaper, wp_dst) == "error":
                wp_dst = None
            else:
                wp_dst = self.copier.last_target
        if self.target.kind == "bundle":
            self._bundle_user.settings = replace(s, wallpaper=_rel(wp_dst, self.target.root) if wp_dst else None)
            return "Wallpaper and settings saved."
        if not self.sel.apply_settings:
            return "Settings weren't applied (you chose not to)." + (f" Wallpaper saved to {wp_dst}." if wp_dst else "")
        a = self.applier
        steps: List[Tuple[bool, str]] = []
        if wp_dst:
            steps.append(a.wallpaper(wp_dst))
        if s.dark_mode is not None:
            steps.append(a.dark_mode(s.dark_mode))
        if self.inv.windows.timezone or self.inv.windows.timezone_windows:
            steps.append(a.timezone(self.inv.windows.timezone))
        if s.keyboard_xkb:
            steps.append(a.keyboard(s.keyboard_xkb))
        for ok, msg in steps:
            self.log(("" if ok else "WARN ") + msg)
            done.append(msg if ok else f"Not done: {msg}")
        return (" · ".join(done) or "Nothing to apply."), all(ok for ok, _ in steps)

    def _do_wifi(self, cat: str) -> Optional[str]:
        profiles = self.wifi()
        if not profiles:
            return "No exported Wi-Fi networks were found. Run the Get Ready helper in Windows to export them."
        if self.target.kind == "bundle":
            dst = os.path.join(self.target.root, "wifi")
            for w in profiles:
                self.copier.copy_one(w.source, os.path.join(dst, os.path.basename(w.source)))
                os.chmod(os.path.join(dst, os.path.basename(w.source)), stat.S_IRUSR | stat.S_IWUSR)
            if self.sel.delete_wifi_export:
                self._delete_exports(profiles)
            ok = sum(1 for w in profiles if w.supported)
            return f"{plural(len(profiles), 'Wi-Fi network')} saved; {ok} can be added when you import the bundle."
        results = wifi_mod.import_profiles(profiles, self.wifi_runner)
        added = [n for n, ok, _ in results if ok]
        by_reason: Dict[str, List[str]] = {}
        for n, ok, m in results:
            if not ok:
                by_reason.setdefault(m, []).append(n)
        failed = [f"{', '.join(names)} ({reason})" for reason, names in by_reason.items()]
        for n, ok, m in results:
            self.log(f"wifi {n}: {m}")
        if self.sel.delete_wifi_export:
            self._delete_exports([w for w in profiles if w.name in added])
        msg = f"{plural(len(added), 'Wi-Fi network')} added."
        if failed:
            msg += " Not added: " + "; ".join(failed)
        supported_failed = [n for n, ok, _ in results if not ok and any(w.name == n and w.supported for w in profiles)]
        return msg, not supported_failed

    def _delete_exports(self, profiles) -> None:
        for w in profiles:
            try:
                os.unlink(w.source)
                self.log(f"deleted exported Wi-Fi file {w.source}")
            except OSError as e:
                self.log(f"couldn't delete {w.source}: {e}")

    def _do_apps(self, cat: str) -> Optional[str]:
        shown = [a for a in self.user.apps if a.status != "ignore"]
        if self._bundle_user is not None:
            self._bundle_user.apps = list(self.user.apps)
        if not shown:
            return None
        os.makedirs(self.target.report_dir, exist_ok=True)
        report = os.path.join(self.target.report_dir, "Your Windows apps.html")
        with open(report, "w", encoding="utf-8") as f:
            f.write(apps_mod.report_html(shown))
        script = os.path.join(self.target.report_dir, "install-apps.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write(apps_mod.install_script(shown, self.sel.apps))
        os.chmod(script, 0o755)
        n = sum(1 for a in shown if apps_mod.installable(a) and (self.sel.apps is None or a.name in self.sel.apps))
        return f"{plural(len(shown), 'app')} listed in 'Your Windows apps.html'; install-apps.sh installs {n} of them."

    def _do_steam(self, cat: str) -> Optional[str]:
        games = self.games()
        if not games:
            return None
        if self.target.kind == "bundle":
            lib = os.path.join(self.target.user_dir(self.user.name), "steam")
        else:
            lib = os.path.join(self.target.home, "SteamLibrary-from-Windows")
        apps_dir = os.path.join(lib, "steamapps")
        for g in games:
            self.progress.step = f"Steam: {g.name}"
            self.copier.copy_one(g.manifest, os.path.join(apps_dir, os.path.basename(g.manifest)))
            gdst = os.path.join(apps_dir, "common", fit_name(safe_component(g.installdir)))
            self.copier.copy_tree(g.game_dir, gdst)
            if self._bundle_user is not None:
                self._bundle_user.steam.append(SteamGame(
                    appid=g.appid, name=g.name, installdir=g.installdir, size=g.size,
                    manifest=_rel(os.path.join(apps_dir, os.path.basename(g.manifest)), self.target.root),
                    game_dir=_rel(gdst, self.target.root)))
        if self.target.kind == "home":
            with open(os.path.join(lib, "README.txt"), "w", encoding="utf-8") as f:
                f.write("Your Steam games from Windows.\n\n"
                        "In Steam: Settings > Storage > Add Drive, and pick this folder.\n"
                        "Steam finds the games here. For Windows-only games, turn on\n"
                        "Steam Play (Proton) in Settings > Compatibility.\n")
            return f"{plural(len(games), 'game')} copied to {lib}. In Steam, add that folder under Settings > Storage."
        return f"{plural(len(games), 'Steam game')} saved."

    # -- bundle manifest & log
    def _write_manifest(self, complete: bool) -> None:
        os.makedirs(self.target.root, exist_ok=True)
        win = self.inv.windows if "settings" in self.cats() else replace(
            self.inv.windows, timezone=None, timezone_windows=None)
        inv = Inventory(kind="bundle", root=".", windows=win,
                        users=[self._bundle_user] if self._bundle_user else [],
                        wifi=[replace(w, source=f"wifi/{os.path.basename(w.source)}") for w in self.wifi()]
                        if "wifi" in self.cats() else [])
        data = {"format": BUNDLE_FORMAT, "version": 1, "complete": complete,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"), "switchover": __version__,
                "inventory": inv.to_dict()}
        tmp = os.path.join(self.target.root, BUNDLE_MANIFEST + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, os.path.join(self.target.root, BUNDLE_MANIFEST))

    def _write_log(self) -> None:
        try:
            os.makedirs(self.target.report_dir, exist_ok=True)
            path = os.path.join(self.target.report_dir, "switchover-log.txt")
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(self._log_lines) + "\n\n")
            self.progress.log_path = path
        except OSError:
            pass


def _summary(c: Dict[str, int], dst: str) -> str:
    parts = [f"{c['copied']} copied"]
    if c["same"]:
        parts.append(f"{c['same']} already there")
    if c["renamed"]:
        parts.append(f"{c['renamed']} kept side by side")
    if c["online"]:
        parts.append(f"{c['online']} online-only skipped")
    if c["error"]:
        parts.append(f"{c['error']} failed")
    return f"{', '.join(parts)} → {dst}"


def _existing_parent(path: str) -> Optional[str]:
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent
    return p


def _free_space(path: str) -> Optional[int]:
    p = _existing_parent(path)
    if not p:
        return None
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


# -- bundles as a source ---------------------------------------------------------------

def is_bundle(path: str) -> bool:
    return os.path.isfile(os.path.join(path, BUNDLE_MANIFEST))


def load_bundle(path: str) -> Inventory:
    path = os.path.abspath(path)
    with open(os.path.join(path, BUNDLE_MANIFEST), encoding="utf-8") as f:
        data = json.load(f)
    if data.get("format") != BUNDLE_FORMAT:
        raise ValueError("That folder isn't a Switchover bundle.")
    inv = inventory_from_dict(data["inventory"])
    inv.kind = "bundle"
    inv.root = path

    def absp(p: Optional[str]) -> Optional[str]:
        if not p:
            return p
        full = os.path.normpath(os.path.join(path, p))
        if not is_within(full, path):  # a bundle must never point outside itself
            raise ValueError(f"bad path in bundle: {p}")
        return full

    for u in inv.users:
        u.profile = path
        u.folders = {c: f for c, f in u.folders.items() if c in FOLDER_CATEGORIES}
        for f in u.folders.values():
            f.path = absp(f.path)
            f.exclude = []
        for name in ([b.dirname for b in u.browsers] + [x.name for x in u.fonts]
                     + [g.installdir for g in u.steam]):
            safe_component(name)
        for b in u.browsers:
            b.path = absp(b.path)
        for fnt in u.fonts:
            fnt.path = absp(fnt.path)
        u.settings.wallpaper = absp(u.settings.wallpaper)
        for g in u.steam:
            g.manifest = absp(g.manifest)
            g.game_dir = absp(g.game_dir)
    for w in inv.wifi:
        w.source = absp(w.source)
    if not data.get("complete"):
        inv.warnings.append("This bundle wasn't finished (the export was stopped or failed). Some files may be missing.")
    return inv
