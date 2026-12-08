# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Read-only parser for Windows registry hive files (the "regf" format).

Enough to read keys and values from SOFTWARE, SYSTEM and NTUSER.DAT copied
off a Windows drive. Transaction logs (.LOG1/.LOG2) are not replayed, so a
hive from a Windows that wasn't shut down cleanly may miss the very latest
changes. That's fine for what we read (folders, apps, settings).
"""

from __future__ import annotations

import mmap
import struct
from typing import Dict, Iterator, List, Optional, Union

REG_NONE = 0
REG_SZ = 1
REG_EXPAND_SZ = 2
REG_BINARY = 3
REG_DWORD = 4
REG_DWORD_BIG_ENDIAN = 5
REG_LINK = 6
REG_MULTI_SZ = 7
REG_QWORD = 11

_BASE = 4096          # hive bins start after the 4 KiB header
_BIG_DATA_MIN = 16344  # values larger than this use a "db" record (hive 1.4+)
_KEY_COMP_NAME = 0x0020
_VALUE_COMP_NAME = 0x0001

Data = Union[str, int, bytes, List[str], None]


class HiveError(Exception):
    pass


# Anything a damaged or truncated hive can raise while being read
READ_ERRORS = (HiveError, struct.error, ValueError, IndexError, OverflowError, MemoryError)


def _u16(buf, off: int) -> int:
    return struct.unpack_from("<H", buf, off)[0]


def _u32(buf, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


class Hive:
    def __init__(self, data) -> None:
        if len(data) < _BASE + 32 or bytes(data[:4]) != b"regf":
            raise HiveError("not a registry hive")
        self._data = data
        self._file = None
        self.minor = _u32(data, 0x18)
        self.root_offset = _u32(data, 0x24)

    @classmethod
    def open(cls, path: str) -> "Hive":
        f = open(path, "rb")
        try:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except (ValueError, OSError):
            data = f.read()
            f.close()
            return cls(data)
        try:
            hive = cls(mm)
        except BaseException:
            mm.close()
            f.close()
            raise
        hive._file = f
        return hive

    def close(self) -> None:
        if isinstance(self._data, mmap.mmap):
            self._data.close()
        if self._file:
            self._file.close()
            self._file = None

    def __enter__(self) -> "Hive":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- cells ---------------------------------------------------------------
    def cell(self, off: int) -> bytes:
        pos = _BASE + off
        if off == 0xFFFFFFFF or pos + 4 > len(self._data):
            raise HiveError(f"bad cell offset {off:#x}")
        size = struct.unpack_from("<i", self._data, pos)[0]
        size = -size if size < 0 else size
        if size < 4 or pos + size > len(self._data):
            raise HiveError(f"bad cell size at {off:#x}")
        return bytes(self._data[pos + 4:pos + size])

    def _subkey_offsets(self, off: int, depth: int = 0) -> List[int]:
        if depth > 8:
            raise HiveError("subkey list nested too deep")
        c = self.cell(off)
        sig, n = c[:2], _u16(c, 2)
        if sig in (b"lf", b"lh"):
            return [_u32(c, 4 + i * 8) for i in range(n)]
        if sig == b"li":
            return [_u32(c, 4 + i * 4) for i in range(n)]
        if sig == b"ri":
            out: List[int] = []
            for i in range(n):
                out.extend(self._subkey_offsets(_u32(c, 4 + i * 4), depth + 1))
            return out
        raise HiveError(f"unknown subkey list {sig!r}")

    # -- keys ----------------------------------------------------------------
    def root(self) -> "Key":
        return Key(self, self.root_offset)

    def key(self, path: str) -> Optional["Key"]:
        """Case-insensitive lookup, e.g. 'Microsoft\\Windows NT\\CurrentVersion'."""
        k: Optional[Key] = self.root()
        for part in [p for p in path.replace("/", "\\").split("\\") if p]:
            k = k.subkey(part) if k else None
            if k is None:
                return None
        return k

    def value(self, path: str, name: str, default: Data = None) -> Data:
        k = self.key(path)
        return k.value(name, default) if k else default


class Key:
    def __init__(self, hive: Hive, off: int) -> None:
        c = hive.cell(off)
        if c[:2] != b"nk":
            raise HiveError(f"expected key record at {off:#x}")
        self._hive = hive
        self._off = off
        flags = _u16(c, 2)
        self._nsub = _u32(c, 0x14)
        self._sublist = _u32(c, 0x1C)
        self._nval = _u32(c, 0x24)
        self._vallist = _u32(c, 0x28)
        namelen = _u16(c, 0x48)
        raw = c[0x4C:0x4C + namelen]
        self.name = raw.decode("latin-1") if flags & _KEY_COMP_NAME else raw.decode("utf-16-le", "replace")

    def __repr__(self) -> str:
        return f"<Key {self.name!r}>"

    def subkeys(self) -> List["Key"]:
        if not self._nsub or self._sublist == 0xFFFFFFFF:
            return []
        return [Key(self._hive, o) for o in self._hive._subkey_offsets(self._sublist)]

    def subkey(self, name: str) -> Optional["Key"]:
        want = name.lower()
        for k in self.subkeys():
            if k.name.lower() == want:
                return k
        return None

    def values(self) -> List["Value"]:
        if not self._nval or self._vallist == 0xFFFFFFFF:
            return []
        lst = self._hive.cell(self._vallist)
        return [Value(self._hive, _u32(lst, i * 4)) for i in range(self._nval)]

    def value(self, name: str, default: Data = None) -> Data:
        want = name.lower()
        for v in self.values():
            if v.name.lower() == want:
                return v.data
        return default

    def value_map(self) -> Dict[str, Data]:
        return {v.name: v.data for v in self.values()}

    def walk(self) -> Iterator["Key"]:
        yield self
        for k in self.subkeys():
            yield from k.walk()


class Value:
    def __init__(self, hive: Hive, off: int) -> None:
        c = hive.cell(off)
        if c[:2] != b"vk":
            raise HiveError(f"expected value record at {off:#x}")
        namelen = _u16(c, 2)
        dsize = _u32(c, 4)
        doff = _u32(c, 8)
        self.type = _u32(c, 0x0C)
        flags = _u16(c, 0x10)
        raw = c[0x14:0x14 + namelen]
        self.name = raw.decode("latin-1") if flags & _VALUE_COMP_NAME else raw.decode("utf-16-le", "replace")
        size = dsize & 0x7FFFFFFF
        if dsize & 0x80000000:
            self.raw = struct.pack("<I", doff)[:size]
        elif size == 0:
            self.raw = b""
        elif size > _BIG_DATA_MIN and hive.minor >= 4:
            db = hive.cell(doff)
            if db[:2] == b"db":
                nseg = _u16(db, 2)
                seglist = hive.cell(_u32(db, 4))
                parts = [hive.cell(_u32(seglist, i * 4))[:_BIG_DATA_MIN] for i in range(nseg)]
                self.raw = b"".join(parts)[:size]
            else:
                self.raw = db[:size]
        else:
            self.raw = hive.cell(doff)[:size]

    @property
    def data(self) -> Data:
        t, raw = self.type, self.raw
        if t in (REG_SZ, REG_EXPAND_SZ, REG_LINK):
            s = raw.decode("utf-16-le", "replace")
            return s.split("\x00", 1)[0]
        if t == REG_MULTI_SZ:
            s = raw.decode("utf-16-le", "replace")
            return [p for p in s.split("\x00") if p]
        if t == REG_DWORD and len(raw) >= 4:
            return struct.unpack_from("<I", raw)[0]
        if t == REG_DWORD_BIG_ENDIAN and len(raw) >= 4:
            return struct.unpack_from(">I", raw)[0]
        if t == REG_QWORD and len(raw) >= 8:
            return struct.unpack_from("<Q", raw)[0]
        return raw
