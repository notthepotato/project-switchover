# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""The picker UI: a tiny web server on 127.0.0.1 that only this browser tab
can talk to (random token + Host check), so it works on any Linux desktop
with nothing to install."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from . import __version__, bootcheck, disks, migrate, windows
from .fsutil import is_within
from .linuxenv import detect_desktop, is_live_session
from .model import CATEGORIES, DEFAULT_OFF, LABELS, Selection
from .wifi import load_exports

UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "index.html")
MAX_BODY = 1024 * 1024


class AppState:
    def __init__(self, wifi_dir: Optional[str], disks_runner=disks.default_runner,
                 home: Optional[str] = None, live: Optional[bool] = None,
                 opener: Optional[Callable[[str], None]] = None,
                 migration_kwargs: Optional[Dict[str, Any]] = None) -> None:
        self.token = secrets.token_urlsafe(24)
        self.wifi_dir = wifi_dir
        self.disks_runner = disks_runner
        self.home = home or os.path.expanduser("~")
        self.live = is_live_session() if live is None else live
        self.opener = opener or _xdg_open
        self.migration_kwargs = migration_kwargs or {}
        self.lock = threading.Lock()
        self.inv = None
        self.scan = {"phase": "idle", "message": "", "error": ""}
        self.migration: Optional[migrate.Migration] = None
        self.thread: Optional[threading.Thread] = None
        self.allowed_open = {self.home}

    # -- actions -------------------------------------------------------------
    def env(self) -> Dict[str, Any]:
        exports = load_exports(self.wifi_dir)
        return {"version": __version__, "user": os.environ.get("USER", ""), "home": self.home,
                "media": disks.media_folder(os.environ.get("USER") or "you"),
                "desktop": detect_desktop(), "live": self.live, "wifi_dir": self.wifi_dir,
                "wifi_exports": len(exports), "categories": CATEGORIES, "labels": LABELS,
                "default_off": sorted(DEFAULT_OFF)}

    def list_disks(self) -> Dict[str, Any]:
        parts = disks.find_windows(self.disks_runner, mount=True)
        return {"partitions": [p.to_dict() for p in parts]}

    def unlock(self, device: str, key: str) -> Dict[str, Any]:
        dev, err = disks.unlock_bitlocker(device, key, self.disks_runner)
        if not dev:
            return {"ok": False, "error": err}
        return {"ok": True, **self.list_disks()}

    def open(self, path: str) -> Dict[str, Any]:
        path = os.path.abspath(os.path.expanduser(path or ""))
        if not os.path.isdir(path):
            return {"ok": False, "error": "That folder doesn't exist."}
        if not migrate.is_bundle(path) and not windows.is_windows_root(path):
            return {"ok": False, "error": "That folder isn't a Windows drive or a Switchover bundle."}
        with self.lock:
            if self.scan["phase"] == "running":
                return {"ok": False, "error": "Already reading a drive."}
            self.scan = {"phase": "running", "message": "Starting", "error": ""}
            self.inv = None
        threading.Thread(target=self._scan, args=(path,), daemon=True).start()
        return {"ok": True}

    def _scan(self, path: str) -> None:
        def progress(msg: str) -> None:
            self.scan["message"] = msg
        try:
            if migrate.is_bundle(path):
                inv = migrate.load_bundle(path)
            else:
                inv = windows.scan(path, progress=progress, wifi_dir=self.wifi_dir)
            self.inv = inv
            self.allowed_open.add(inv.root)
            self.scan = {"phase": "done", "message": "", "error": ""}
        except Exception as e:
            self.scan = {"phase": "failed", "message": "", "error": str(e)}

    def scan_status(self) -> Dict[str, Any]:
        out = dict(self.scan)
        if self.scan["phase"] == "done" and self.inv is not None:
            out["inventory"] = self.inv.to_dict()
        return out

    def _make(self, body: Dict[str, Any]) -> Tuple[migrate.Migration, Any]:
        if self.inv is None:
            raise ValueError("Open a Windows drive or a bundle first.")
        sel = Selection.from_dict(body.get("selection") or {})
        t = body.get("target") or {}
        if t.get("kind") == "bundle":
            p = (t.get("path") or "").strip()
            if not p:
                raise ValueError("Choose a folder for the bundle.")
            target = migrate.BundleTarget(os.path.expanduser(p))
        else:
            target = migrate.HomeTarget(self.home)
        m = migrate.Migration(self.inv, sel, target, live=self.live, **self.migration_kwargs)
        return m, target

    def plan(self, body: Dict[str, Any]) -> Dict[str, Any]:
        m, _ = self._make(body)
        return m.plan()

    def start(self, body: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            if self.thread and self.thread.is_alive():
                return {"ok": False, "error": "Already copying."}
            m, target = self._make(body)
            plan = m.plan()
            if not plan["ok"]:
                return {"ok": False, "error": " ".join(plan["problems"])}
            self.migration = m
            self.allowed_open.add(target.root)
            self.allowed_open.add(target.report_dir)
            self.thread = threading.Thread(target=m.run, daemon=True)
            self.thread.start()
        return {"ok": True}

    def progress(self) -> Dict[str, Any]:
        if not self.migration:
            return {"phase": "idle"}
        return self.migration.progress.to_dict()

    def cancel(self) -> Dict[str, Any]:
        if self.migration:
            self.migration.cancel.set()
        return {"ok": True}

    def open_path(self, path: str) -> Dict[str, Any]:
        if not path or not any(is_within(path, a) for a in self.allowed_open):
            return {"ok": False, "error": "Not allowed."}
        if not os.path.exists(path):
            return {"ok": False, "error": "It isn't there."}
        self.opener(path)
        return {"ok": True}

    def run_installer(self) -> Dict[str, Any]:
        m = self.migration
        if not m or m.target.kind != "home":
            return {"ok": False, "error": "Nothing to install yet."}
        script = os.path.join(m.target.report_dir, "install-apps.sh")
        if not os.path.isfile(script):
            return {"ok": False, "error": "The app list wasn't made."}
        for term in (["konsole", "-e"], ["gnome-terminal", "--"], ["x-terminal-emulator", "-e"], ["xterm", "-e"]):
            if shutil.which(term[0]):
                subprocess.Popen(term + ["bash", script], start_new_session=True)
                return {"ok": True}
        return {"ok": False, "error": f"No terminal found. Run: bash '{script}'"}

    def boot_status(self) -> Dict[str, Any]:
        utc = self.inv.windows.rtc_is_utc if (self.inv is not None and self.inv.kind == "windows") else None
        return bootcheck.check(windows_rtc_utc=utc, live=self.live).to_dict()

    def boot_fix(self, body: Dict[str, Any]) -> Dict[str, Any]:
        out = []
        ok = True
        if body.get("menu"):
            r = bootcheck.fix_menu(int(body.get("timeout") or 10))
            ok &= r[0]
            out.append(r[1])
        if body.get("clock"):
            r = bootcheck.fix_clock()
            ok &= r[0]
            out.append(r[1])
        return {"ok": ok, "message": " ".join(out), "status": self.boot_status()}


def _xdg_open(path: str) -> None:
    subprocess.Popen(["xdg-open", path], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Switchover"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: Any) -> None:
            self._send(code, json.dumps(data).encode("utf-8"), "application/json")

        def _host_ok(self) -> bool:
            port = self.server.server_address[1]
            return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _authed(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Switchover-Token", ""), state.token)

        def do_GET(self) -> None:
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                try:
                    with open(UI_FILE, "rb") as f:
                        return self._send(200, f.read(), "text/html; charset=utf-8")
                except OSError:
                    return self._send(500, b"UI file missing", "text/plain")
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if not path.startswith("/api/"):
                return self._send(404, b"not found", "text/plain")
            if not self._authed():
                return self._json(403, {"error": "bad token"})
            routes = {"/api/env": state.env, "/api/scan": state.scan_status,
                      "/api/progress": state.progress, "/api/bootcheck": state.boot_status}
            fn = routes.get(path)
            if not fn:
                return self._json(404, {"error": "unknown"})
            try:
                self._json(200, fn())
            except Exception as e:
                self._json(500, {"error": str(e)})

        def do_POST(self) -> None:
            if not self._host_ok() or not self._authed():
                return self._json(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    return self._json(413, {"error": "too big"})
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad request"})
            path = urlparse(self.path).path
            try:
                if path == "/api/disks":
                    return self._json(200, state.list_disks())
                if path == "/api/unlock":
                    return self._json(200, state.unlock(body.get("device", ""), body.get("key", "")))
                if path == "/api/open":
                    return self._json(200, state.open(body.get("path", "")))
                if path == "/api/plan":
                    return self._json(200, state.plan(body))
                if path == "/api/start":
                    return self._json(200, state.start(body))
                if path == "/api/cancel":
                    return self._json(200, state.cancel())
                if path == "/api/open-path":
                    return self._json(200, state.open_path(body.get("path", "")))
                if path == "/api/run-installer":
                    return self._json(200, state.run_installer())
                if path == "/api/bootcheck/fix":
                    return self._json(200, state.boot_fix(body))
                if path == "/api/quit":
                    self._json(200, {"ok": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                return self._json(404, {"error": "unknown"})
            except (ValueError, LookupError) as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(500, {"error": str(e)})

    return Handler


def make_server(state: AppState, port: int = 0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    srv.daemon_threads = True
    return srv


def serve(port: int = 0, open_browser: bool = True, wifi_dir: Optional[str] = None) -> int:
    state = AppState(wifi_dir)
    srv = make_server(state, port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/#t={state.token}"
    # flush: when started from a desktop shortcut, output goes to a log, not a terminal
    print("Switchover is running. If your browser doesn't open, go to:", flush=True)
    print(f"  {url}", flush=True)
    print("Press Ctrl+C here to stop.", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if state.migration:
            state.migration.cancel.set()
        srv.server_close()
    return 0
