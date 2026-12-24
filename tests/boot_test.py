#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Builds a real Switchover stick and boots it, in an emulated UEFI PC.

    sudo python3 tests/boot_test.py [--work DIR] [--only NAME] [--reuse] [--shots DIR] [--image FILE]

make-stick.sh makes the stick on an image file. It gets small ISOs laid out like
Kubuntu's, Debian's, Arch's and Fedora's, each holding Ubuntu's real signed
kernel and a tiny system that reports how it was started. Then the stick is
booted in QEMU, through the real firmware, shim and GRUB, and its menus are used
through the serial console, without and with Secure Boot.

--image tests a stick that was made some other way, by Switchover-Setup.exe for
example. It's changed, so give it a copy.

Needs root (for loop devices) and, on Ubuntu:
    apt install qemu-system-x86 ovmf xorriso cpio busybox-static mtools \\
        gdisk ntfs-3g dosfstools curl sbsigntool mtools
    pip install pyte
"""

import argparse
import atexit
import glob
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

import pyte

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OVMF = "/usr/share/OVMF/"
DOWN, HOME, ENTER, ESC = "\x1b[B", "\x01", "\r", "\x1b"    # Ctrl+A is "home" in GRUB
FIRST = r"Tools  >"      # always in the menu

INIT = """#!/bin/busybox sh
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t devtmpfs dev /dev
{ /bin/busybox echo; /bin/busybox echo "LINUX-STARTED [$(/bin/busybox cat /proc/cmdline)]"
  [ -x /usr/sbin/mount.ntfs ] && /bin/busybox echo "WITH-ADDON"; } > /dev/ttyS0
/bin/busybox sleep 1
/bin/busybox poweroff -f
"""

# The ISOs that are given to make-stick.sh (or to Switchover-Setup.exe), so that
# they start with Secure Boot on. The others are just dropped in the ISO folder.
PREPARED = ["kubuntu-24.04.1-desktop-amd64.iso", "linuxmint-22-cinnamon-64bit.iso", "unsigned.iso", "archlinux-2024.12.01-x86_64.iso"]

# The "stick" is an image file, which lsblk doesn't take for a USB stick
LSBLK = """#!/bin/bash
case "$*" in
  "-dno TRAN "*) echo usb;;
  "-dno TYPE "*) echo disk;;
  *) exec {real} "$@";;
esac
"""


def sh(cmd, **kw):
    kw.setdefault("check", True)
    try:
        return subprocess.run(cmd, shell=isinstance(cmd, str), text=True, capture_output=True, **kw)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"{cmd}: {e.stderr or e.stdout}") from None


# -- the kernel and the ISOs ---------------------------------------------------------

def get_kernel(work):
    """Ubuntu's kernel, signed by Canonical, as on a Kubuntu ISO."""
    k = os.path.join(work, "kernel")
    if not glob.glob(k + "/boot/vmlinuz-*"):
        os.makedirs(k, exist_ok=True)
        name = re.search(r"Depends: (linux-image-[0-9]\S+)", sh("apt-cache depends linux-image-virtual").stdout).group(1)
        sh(f"cd {work} && apt-get download {name} && dpkg -x {name}_*.deb {k}")
    return glob.glob(k + "/boot/vmlinuz-*")[0]


def make_initrd(work):
    d = os.path.join(work, "initrd")
    for sub in ("bin", "proc", "dev", "usr/sbin"):   # usr/sbin: for keep-stick.img, as in a real initrd
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    shutil.copy(shutil.which("busybox"), os.path.join(d, "bin", "busybox"))
    with open(os.path.join(d, "init"), "w") as f:
        f.write(INIT)
    os.chmod(os.path.join(d, "init"), 0o755)
    out = os.path.join(work, "initrd.gz")
    sh(f"cd {d} && find . | cpio -o -H newc | gzip > {out}")
    return out


def make_iso(path, label, files):
    """files: path in the ISO -> a file to copy, or text"""
    with tempfile.TemporaryDirectory() as t:
        for rel, what in files.items():
            p = os.path.join(t, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if os.path.isabs(what) and os.path.exists(what):
                shutil.copy(what, p)
            else:
                with open(p, "w") as f:
                    f.write(what)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        sh(["xorriso", "-as", "mkisofs", "-J", "-r", "-V", label, "-o", path, t])


# As on Kubuntu's ISOs
LOOPBACK = """menuentry "Try or Install Kubuntu" {
	set gfxpayload=keep
	linux	/casper/vmlinuz  iso-scan/filename=${iso_path} --- quiet splash
	initrd	/casper/initrd
}
"""


def make_isos(folder, vmlinuz, unsigned, initrd):
    def iso(name, label, files):
        make_iso(os.path.join(folder, name), label, files)
    iso("kubuntu-24.04.1-desktop-amd64.iso", "Kubuntu 24.04.1 LTS amd64",
        {"casper/vmlinuz": vmlinuz, "casper/initrd": initrd, "boot/grub/loopback.cfg": LOOPBACK})
    iso("linuxmint-22-cinnamon-64bit.iso", "Linux Mint 22", {"casper/vmlinuz": vmlinuz, "casper/initrd.lz": initrd})
    iso("debian-live-13.1.0-amd64-kde.iso", "d-live 13.1.0 kde amd64",
        {"live/vmlinuz-6.12.0-amd64": vmlinuz, "live/initrd.img-6.12.0-amd64": initrd})
    iso("archlinux-2024.12.01-x86_64.iso", "ARCH_202412",
        {"arch/boot/x86_64/vmlinuz-linux": vmlinuz, "arch/boot/x86_64/initramfs-linux.img": initrd})
    iso("Fedora-KDE-Live-x86_64-41-1.4.iso", "Fedora-KDE-Live-41",
        {"boot/x86_64/loader/linux": vmlinuz, "boot/x86_64/loader/initrd": initrd})
    iso("i-renamed-this.iso", "Pop_OS 22.04 amd64 Intel", {"casper/vmlinuz": vmlinuz, "casper/initrd.gz": initrd})
    iso("unsigned.iso", "UNSIGNED", {"casper/vmlinuz": unsigned, "casper/initrd": initrd})
    iso("tools/mystery.iso", "NOTHING", {"readme.txt": "hi"})
    iso("old/kubuntu-22.04-desktop-amd64.iso", "Kubuntu 22.04 LTS amd64", {"casper/vmlinuz": vmlinuz, "casper/initrd": initrd})
    for name, text in (("._kubuntu.iso", "junk macOS leaves"), ("broken.iso", "not an ISO at all")):
        with open(os.path.join(folder, name), "w") as f:
            f.write(text)


# -- the stick --------------------------------------------------------------------------

class Stick:
    def __init__(self, work, image=None):
        self.work, self.image = work, image or os.path.join(work, "stick.img")
        self.bin = os.path.join(work, "bin")
        os.makedirs(self.bin, exist_ok=True)
        with open(os.path.join(self.bin, "lsblk"), "w") as f:
            f.write(LSBLK.replace("{real}", shutil.which("lsblk")))
        os.chmod(f.name, 0o755)

    def loop(self):
        return sh(["losetup", "-fP", "--show", self.image]).stdout.strip()

    def build(self, isos):
        with open(self.image, "wb") as f:
            f.truncate(3 * 1024 ** 3)
        dev = self.loop()
        try:
            env = dict(os.environ, PATH=self.bin + ":" + os.environ["PATH"])
            r = sh([os.path.join(REPO, "build", "make-stick.sh"), dev, *isos],
                   input=dev + "\n", env=env, check=False)
            with open(os.path.join(self.work, "make-stick.log"), "w") as f:
                f.write(r.stdout + r.stderr)
            if r.returncode or "The stick is ready" not in r.stdout:
                raise RuntimeError("make-stick.sh failed:\n" + (r.stdout + r.stderr)[-2000:])
        finally:
            sh(["losetup", "-d", dev])

    def edit(self, what):
        """Runs what(folder) on the stick's data partition."""
        dev, d = self.loop(), os.path.join(self.work, "data")
        os.makedirs(d, exist_ok=True)
        for _ in range(50):   # the partitions show up a moment later
            if os.path.exists(dev + "p1"):
                break
            sh(["partx", "-u", dev], check=False)
            time.sleep(0.1)
        try:
            sh(["mount", "-t", "ntfs-3g", dev + "p1", d])
            try:
                what(d)
            finally:
                sh(["umount", d])
                sh("sync")
        finally:
            sh(["losetup", "-d", dev])


# -- the PC -------------------------------------------------------------------------------

class Screen(pyte.Screen):
    """pyte stops at escape codes with more numbers than it expects, which GRUB and the firmware send."""


def _tolerant(name, limit):
    real = getattr(pyte.Screen, name)
    setattr(Screen, name, lambda self, *args, **kw: real(self, *args[:limit], **({} if len(args) > limit else kw)))


for _name in ("cursor_up", "cursor_down", "cursor_forward", "cursor_back", "cursor_down1", "cursor_up1", "cursor_to_column",
              "cursor_to_line", "erase_in_display", "erase_in_line", "insert_characters", "delete_characters", "erase_characters",
              "insert_lines", "delete_lines"):
    _tolerant(_name, 1)


class PC:
    """An emulated UEFI PC with the stick plugged in, used through its serial console."""

    def __init__(self, stick, secure=False, vars_file=None, shots=None):
        self.shots = shots
        self.dir = tempfile.mkdtemp(prefix="switchover-pc-")
        code = OVMF + ("OVMF_CODE_4M.ms.fd" if secure else "OVMF_CODE_4M.fd")
        self.vars = vars_file or os.path.join(self.dir, "vars.fd")
        if not os.path.exists(self.vars):
            shutil.copy(OVMF + ("OVMF_VARS_4M.ms.fd" if secure else "OVMF_VARS_4M.fd"), self.vars)
        cmd = ["qemu-system-x86_64", "-machine", "q35" + (",smm=on" if secure else ""), "-m", "1024",
               "-nodefaults", "-no-reboot",
               "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={code}",
               "-drive", f"if=pflash,format=raw,unit=1,file={self.vars}",
               "-device", "qemu-xhci", "-drive", f"if=none,id=stick,format=raw,snapshot=on,file={stick.image}",
               "-device", "usb-storage,drive=stick,removable=on", "-vga", "std", "-display", "none",
               # a pipe, not a socket: QEMU drops output when a socket's small buffer is full
               "-chardev", f"pipe,id=serial,path={self.dir}/serial", "-serial", "chardev:serial",
               "-monitor", f"unix:{self.dir}/monitor,server=on,wait=off"]
        if secure:
            cmd += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
        kvm = os.access("/dev/kvm", os.W_OK)
        cmd += ["-enable-kvm", "-cpu", "host"] if kvm else ["-cpu", "max"]
        for end in (".in", ".out"):
            os.mkfifo(os.path.join(self.dir, "serial" + end))
        self.output = os.open(os.path.join(self.dir, "serial.out"), os.O_RDWR | os.O_NONBLOCK)
        self.input = os.open(os.path.join(self.dir, "serial.in"), os.O_RDWR | os.O_NONBLOCK)
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        atexit.register(self.proc.kill)
        self.monitor = self._connect("monitor")
        self.screen = Screen(132, 50)
        self.stream = pyte.ByteStream(self.screen)
        self.log = b""

    def _connect(self, name):
        for _ in range(100):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(os.path.join(self.dir, name))
                s.setblocking(False)
                return s
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError(self.proc.stderr.read().decode())
                time.sleep(0.1)
        raise RuntimeError("QEMU didn't start")

    def pump(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            try:
                data = os.read(self.output, 65536)
                if data:
                    self.log += data
                    self.stream.feed(data)
                    continue
            except BlockingIOError:
                pass
            time.sleep(0.05)

    def text(self):
        return "\n".join(line.rstrip() for line in self.screen.display).strip()

    def wait(self, pattern, seconds=150):
        end = time.time() + seconds
        while time.time() < end:
            self.pump(0.3)
            if re.search(pattern, self.text()):
                return
            if self.proc.poll() is not None:
                break
        raise AssertionError(f"never saw {pattern!r}. The screen says:\n{self.text()}\n--- last output ---\n{self.log[-800:]!r}")

    def started_with(self, *parts):
        """Waits for Linux to start, and checks the command line it got."""
        end = time.time() + 240
        found = None
        while not found and time.time() < end:
            self.pump(0.3)
            found = re.search(rb"LINUX-STARTED \[(.*?)\]", self.log)
            if self.proc.poll() is not None and not found:
                break
        if not found:
            raise AssertionError(f"Linux didn't start. The screen says:\n{self.text()}\n--- last output ---\n{self.log[-800:]!r}")
        line = found.group(1).decode()
        for p in parts:
            assert p in line, f"{p!r} isn't on the kernel's command line: {line}"
        return line

    def key(self, k):
        os.write(self.input, k.encode())
        self.pump(0.4)

    def selected(self):
        """The highlighted line of a menu. GRUB puts a star on it; in blue MokManager it's black."""
        lines = self.screen.display
        for line in lines:
            m = re.search(r"\*\s*(\S.*?)\s*[|│]?\s*$", line)
            if m:
                return m.group(1)
        for y, line in enumerate(lines):
            x = next((i for i, c in enumerate(line) if c.isalnum()), None)
            if x is not None and self.screen.buffer[y][x].bg == "black":
                return line.strip(" │")
        return ""

    def choose(self, title, many=40):
        """Moves to a menu entry (a pattern) like a person would, and opens it."""
        self.key(HOME)
        seen = []
        for _ in range(many):
            now = self.selected()
            if re.search(title, now):
                self.key(ENTER)
                return
            seen.append(now)
            self.key(DOWN)
        raise AssertionError(f"couldn't get to {title!r}. Highlighted, in order: {seen}\n{self.text()}")

    def screenshot(self):
        path = os.path.join(self.dir, "screen.ppm")
        self.monitor.sendall(f"screendump {path}\n".encode())
        self.pump(1.5)
        with open(path, "rb") as f:
            return f.read()

    def keep_picture(self, name):
        if not self.shots:
            return
        data, path = self.screenshot(), os.path.join(self.shots, name)
        with open(path + ".ppm", "wb") as f:
            f.write(data)
        try:
            from PIL import Image
            Image.open(path + ".ppm").save(path + ".png")
            os.unlink(path + ".ppm")
        except ImportError:
            pass

    def close(self):
        self.proc.kill()
        self.proc.wait()
        self.monitor.close()
        for fd in (self.input, self.output):
            os.close(fd)


# -- the tests -----------------------------------------------------------------------------

class Tests:
    def __init__(self, stick, shots):
        self.stick, self.shots = stick, shots
        self.pcs = []

    def pc(self, menu=True, **kw):
        pc = PC(self.stick, shots=self.shots, **kw)
        self.pcs.append(pc)
        if menu:
            pc.wait(FIRST)
            pc.key(DOWN)   # stops the countdown
        return pc

    def test_menu(self):
        """Every ISO is there under its friendly name, and the tools."""
        pc = self.pc()
        seen = pc.text()
        for _ in range(18):
            pc.key(DOWN)
            seen += pc.text()
        for name in ("Kubuntu 24.04.1", "Linux Mint 22 (cinnamon)", "Debian 13.1.0 KDE (live)", "Arch Linux (2024.12.01)",
                     "Fedora 41 KDE", "Pop!_OS 22.04", "broken.iso", "Rescue and tools", "Older versions", "Tools"):
            assert name in seen, f"{name} isn't in the menu:\n{pc.text()}"
        assert "._" not in seen, "a macOS junk file is in the menu"

    def test_no_isos_yet(self):
        """Without any ISOs, the menu says how to add one."""
        def swap(a, b):
            self.stick.edit(lambda d: os.rename(os.path.join(d, a), os.path.join(d, b)))
        swap("ISO", "ISO-away")
        try:
            pc = self.pc(menu=False)
            pc.wait("No Linux on this stick yet")
            pc.key(ENTER)
            pc.wait("Copy a Linux ISO")
            self.back(pc)
            pc.wait(FIRST, 20)
            pc.close()
        finally:
            swap("ISO-away", "ISO")

    def back(self, pc):
        """The key the stick's messages name has to work."""
        key = re.search(r"Press (\w+) to go back to the menu", pc.text())
        if not key:
            pc.wait("to go back to the menu", 10)
            key = re.search(r"Press (\w+) to go back to the menu", pc.text())
        pc.key({"Esc": ESC, "Enter": ENTER}[key.group(1)])

    def boot(self, title, *parts, inner=None, addon=False):
        pc = self.pc()
        pc.choose(title)
        if inner:
            pc.wait(inner)
            pc.choose(inner)
        line = pc.started_with(*parts)
        pc.pump(1)
        assert (b"WITH-ADDON" in pc.log) == addon, "keep-stick.img: " + repr(pc.log[-300:])
        return line

    def test_kubuntu(self):
        self.boot(r"Kubuntu 24\.04\.1", "iso-scan/filename=/ISO/kubuntu-24.04.1-desktop-amd64.iso", inner="Start it", addon=True)

    def test_the_isos_own_menu(self):
        pc = self.pc()
        pc.choose(r"Kubuntu 24\.04\.1")
        pc.wait("The ISO's own menu")
        pc.choose("The ISO's own menu")
        pc.wait("Try or Install Kubuntu")
        pc.key(ENTER)
        pc.started_with("iso-scan/filename=/ISO/kubuntu-24.04.1-desktop-amd64.iso")

    def test_recipe_casper(self):
        self.boot("Linux Mint 22", "boot=casper", "iso-scan/filename=/ISO/linuxmint-22-cinnamon-64bit.iso", addon=True)

    def test_recipe_debian(self):
        self.boot(r"Debian 13\.1\.0", "boot=live", "findiso=/ISO/debian-live-13.1.0-amd64-kde.iso", "components")

    def test_recipe_arch(self):
        line = self.boot("Arch Linux", "img_loop=/ISO/archlinux-2024.12.01-x86_64.iso", "archisobasedir=arch")
        assert re.search(r"img_dev=/dev/disk/by-uuid/[0-9A-Fa-f]{16}( |$)", line), line

    def test_recipe_fedora(self):
        self.boot("Fedora 41", "root=live:CDLABEL=Fedora-KDE-Live-41", "iso-scan/filename=/ISO/Fedora-KDE-Live-x86_64-41-1.4.iso", "rd.live.image")

    def test_iso_named_by_its_label(self):
        self.boot(r"Pop!_OS 22\.04", "iso-scan/filename=/ISO/i-renamed-this.iso", addon=True)

    def test_iso_in_a_folder(self):
        self.boot("Older versions", "iso-scan/filename=/ISO/old/kubuntu-22.04-desktop-amd64.iso", inner=r"Kubuntu 22\.04", addon=True)

    def test_bad_isos_explain_themselves(self):
        pc = self.pc()
        pc.choose("broken.iso")
        pc.wait("It may be damaged, or only partly copied")
        assert "error:" not in pc.text(), pc.text()
        self.back(pc)
        pc.wait(FIRST, 20)
        pc.choose("Rescue and tools")
        pc.wait("mystery.iso")
        pc.choose("mystery.iso")
        pc.wait("no loopback.cfg and no known layout")
        assert "error:" not in pc.text(), pc.text()
        self.back(pc)
        pc.wait("mystery.iso", 20)

    def test_graphical_menu(self):
        """The menu as people see it, with its font (kept as a picture with --shots)."""
        pc = self.pc(menu=False)
        lit = 0
        for _ in range(60):
            pc.pump(3)
            data = pc.screenshot()
            pixels = data[len(data) % 1000:]
            lit = sum(1 for i in range(0, len(pixels) - 3, 3 * 7) if min(pixels[i:i + 3]) > 100)
            if lit > 1000:
                break
        assert lit > 1000, f"the screen stays empty ({lit})"
        pc.pump(2)
        pc.keep_picture("menu")

    def test_secure_boot(self):
        """Secure Boot on: it just boots, with nothing to enroll. Unsigned kernels are still refused."""
        pc = self.pc(secure=True)
        assert "Arch" not in pc.text() and "Kubuntu 24.04.1 (safe graphics)" in pc.text(), pc.text()
        pc.choose(r"Kubuntu 24\.04\.1$")
        line = pc.started_with("iso-scan/filename=/ISO/kubuntu-24.04.1-desktop-amd64.iso", "--- quiet splash")
        assert "nomodeset" not in line, line
        pc.pump(1)
        assert b"WITH-ADDON" in pc.log, pc.log[-300:]
        pc.close()

        pc = self.pc(secure=True)
        pc.choose("linuxmint.*safe graphics")
        pc.started_with("nomodeset", "boot=casper", "iso-scan/filename=/ISO/linuxmint-22-cinnamon-64bit.iso")
        pc.close()

        pc = self.pc(secure=True)
        pc.choose("Is an ISO missing here")
        pc.wait("Secure Boot is on")
        self.back(pc)
        pc.wait(FIRST, 20)
        pc.choose("unsigned$")
        pc.wait("bad shim signature|prohibited by secure boot|Press any key", 30)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))   # so that the PC is switched off too
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", help="keep the stick and downloads here")
    ap.add_argument("--only", help="run only tests with this in their name")
    ap.add_argument("--reuse", action="store_true", help="use the stick that's already in --work")
    ap.add_argument("--image", metavar="FILE", help="test this stick image instead of making one with make-stick.sh")
    ap.add_argument("--make-isos", metavar="DIR", help="only make the test ISOs")
    ap.add_argument("--shots", help="save screenshots here")
    args = ap.parse_args()
    if os.geteuid() != 0 and not args.make_isos:
        sys.exit("Run it with sudo: it needs loop devices.")
    work = os.path.abspath(args.work or tempfile.mkdtemp(prefix="switchover-boot-"))
    os.makedirs(work, exist_ok=True)
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    stick = Stick(work, args.image and os.path.abspath(args.image))
    font = os.path.join("switchover", "grub", "fonts", "unicode.pf2")
    if not args.reuse:
        kernel, initrd = get_kernel(work), make_initrd(work)
        unsigned = os.path.join(work, "vmlinuz-unsigned")
        shutil.copy(kernel, unsigned)
        sh(["sbattach", "--remove", unsigned])
        isos = os.path.abspath(args.make_isos or os.path.join(work, "isos"))
        make_isos(isos, kernel, unsigned, initrd)
        if args.make_isos:
            return
        if not args.image:
            stick.build([os.path.join(isos, n) for n in PREPARED])
            print("ok    make-stick.sh makes a stick", flush=True)
        stick.edit(lambda d: shutil.copytree(isos, os.path.join(d, "ISO"), dirs_exist_ok=True))
    tests = Tests(stick, args.shots)
    names = sorted(n for n in dir(tests) if n.startswith("test_") and (not args.only or args.only in n))

    def with_font(on):
        """With the font, GRUB draws the menu. Without it, it writes text, which the serial console shows too."""
        def change(d):
            path = os.path.join(d, font)
            if os.path.exists(path + ("" if not on else ".off")):
                os.rename(*((path + ".off", path) if on else (path, path + ".off")))
        stick.edit(change)
        if not on:
            start = int(re.search(r"First sector: (\d+)", sh(["sgdisk", "-i", "2", stick.image]).stdout).group(1))
            sh(["mdel", "-i", f"{stick.image}@@{start * 512}", "::/switchover/unicode.pf2"], check=False, env=dict(os.environ, MTOOLS_SKIP_CHECK="1"))

    failed = []
    if "test_graphical_menu" in names:
        names.remove("test_graphical_menu")
        names.insert(0, "test_graphical_menu")
        with_font(True)
    for i, name in enumerate(names):
        if i == (1 if names[0] == "test_graphical_menu" else 0):
            with_font(False)
        t = time.time()
        what = name[5:].replace("_", " ")
        try:
            getattr(tests, name)()
            print(f"ok    {what} ({time.time() - t:.0f} s)", flush=True)
        except AssertionError as e:
            failed.append(name)
            print(f"FAIL  {what}: {e}", flush=True)
        for pc in tests.pcs:
            if pc.proc.poll() is None:
                pc.close()
        tests.pcs.clear()
    if failed:
        sys.exit(f"{len(failed)} of {len(names)} boot tests failed")
    print(f"All {len(names)} boot tests passed")


if __name__ == "__main__":
    main()
