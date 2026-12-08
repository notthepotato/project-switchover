# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Write small but genuine regf hive files for tests.

Spec format: a dict where keys are subkey names (-> nested dict) and keys
starting with "@" are values: "@Name": (type, data). Use "@" alone for the
default (unnamed) value.
"""

import struct

REG_SZ, REG_EXPAND_SZ, REG_BINARY, REG_DWORD, REG_MULTI_SZ, REG_QWORD = 1, 2, 3, 4, 7, 11


def _encode(vtype, data):
    if vtype in (REG_SZ, REG_EXPAND_SZ):
        return (data + "\x00").encode("utf-16-le")
    if vtype == REG_MULTI_SZ:
        return ("\x00".join(data) + "\x00\x00").encode("utf-16-le")
    if vtype == REG_DWORD:
        return struct.pack("<I", data)
    if vtype == REG_QWORD:
        return struct.pack("<Q", data)
    return bytes(data)


class HiveBuilder:
    def __init__(self, compressed_names=True, list_kind="lf"):
        self.buf = bytearray(b"hbin" + b"\x00" * 28)
        self.compressed = compressed_names
        self.list_kind = list_kind  # "lf", "li" or "ri"

    def alloc(self, payload: bytes) -> int:
        size = 4 + len(payload)
        size += (-size) % 8
        off = len(self.buf)
        self.buf += struct.pack("<i", -size) + payload + b"\x00" * (size - 4 - len(payload))
        return off

    def _name(self, name):
        if self.compressed:
            try:
                return name.encode("latin-1"), True
            except UnicodeEncodeError:
                pass
        return name.encode("utf-16-le"), False

    def value(self, name, vtype, data):
        raw = _encode(vtype, data)
        nraw, comp = self._name(name)
        if len(raw) <= 4:
            dsize = len(raw) | 0x80000000
            doff = struct.unpack("<I", raw.ljust(4, b"\x00"))[0]
        elif len(raw) > 16344:
            segs = [self.alloc(raw[i:i + 16344]) for i in range(0, len(raw), 16344)]
            seglist = self.alloc(b"".join(struct.pack("<I", s) for s in segs))
            doff = self.alloc(b"db" + struct.pack("<HI", len(segs), seglist))
            dsize = len(raw)
        else:
            doff = self.alloc(raw)
            dsize = len(raw)
        payload = b"vk" + struct.pack("<HIII", len(nraw), dsize, doff, vtype)
        payload += struct.pack("<HH", 1 if comp else 0, 0) + nraw
        return self.alloc(payload)

    def key(self, name, spec, root=False):
        values = [self.value(k[1:], *v) for k, v in spec.items() if k.startswith("@")]
        subs = [self.key(k, v) for k, v in spec.items() if not k.startswith("@")]
        vallist = self.alloc(b"".join(struct.pack("<I", v) for v in values)) if values else 0xFFFFFFFF
        if not subs:
            sublist = 0xFFFFFFFF
        elif self.list_kind == "li":
            sublist = self.alloc(b"li" + struct.pack("<H", len(subs)) + b"".join(struct.pack("<I", s) for s in subs))
        elif self.list_kind == "ri":
            half = max(1, len(subs) // 2)
            parts = [subs[:half], subs[half:]] if len(subs) > 1 else [subs]
            lis = [self.alloc(b"li" + struct.pack("<H", len(p)) + b"".join(struct.pack("<I", s) for s in p)) for p in parts if p]
            sublist = self.alloc(b"ri" + struct.pack("<H", len(lis)) + b"".join(struct.pack("<I", s) for s in lis))
        else:
            sublist = self.alloc(b"lf" + struct.pack("<H", len(subs)) + b"".join(struct.pack("<I4s", s, b"hash") for s in subs))
        nraw, comp = self._name(name)
        flags = (0x20 if comp else 0) | (0x0C if root else 0)
        p = bytearray(0x4C)
        p[0:2] = b"nk"
        struct.pack_into("<H", p, 2, flags)
        struct.pack_into("<I", p, 0x14, len(subs))
        struct.pack_into("<I", p, 0x1C, sublist)
        struct.pack_into("<I", p, 0x24, len(values))
        struct.pack_into("<I", p, 0x28, vallist)
        struct.pack_into("<H", p, 0x48, len(nraw))
        return self.alloc(bytes(p) + nraw)

    def build(self, spec, root_name="ROOT"):
        root = self.key(root_name, spec, root=True)
        self.buf += b"\x00" * ((-len(self.buf)) % 4096)
        struct.pack_into("<I", self.buf, 8, len(self.buf))
        header = bytearray(4096)
        header[0:4] = b"regf"
        struct.pack_into("<I", header, 0x14, 1)   # major
        struct.pack_into("<I", header, 0x18, 5)   # minor
        struct.pack_into("<I", header, 0x24, root)
        return bytes(header) + bytes(self.buf)


def write_hive(path, spec, **kw):
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(HiveBuilder(**kw).build(spec))
