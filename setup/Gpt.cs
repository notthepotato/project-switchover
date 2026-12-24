// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.IO;
using System.Text;

namespace Switchover
{
    /// <summary>
    /// The stick's partition table: one big partition for files, then a small EFI partition.
    /// It's written directly because Windows' own tools refuse to make an EFI partition on
    /// a removable drive.
    /// </summary>
    public sealed class StickLayout
    {
        public const int Sector = 512;
        const long MiB = 1024 * 1024;
        /// <summary>Room for the kernels of several ISOs. build/boot-files.sh makes the file system for this size.</summary>
        public const long EfiBytes = 1024 * MiB;
        static readonly Guid BasicData = new Guid("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7");
        static readonly Guid EfiSystem = new Guid("C12A7328-F81F-11D2-BA4B-00A0C93EC93B");
        const ulong NoDriveLetter = 0x8000000000000000;

        public readonly long DiskSize, DataStart, DataSize, EfiStart, EfiSize;
        readonly Guid disk = Guid.NewGuid(), data = Guid.NewGuid(), efi = Guid.NewGuid();

        public StickLayout(long diskSize, long efiSize = EfiBytes)
        {
            DiskSize = diskSize / Sector * Sector;
            EfiSize = efiSize;
            EfiStart = (DiskSize - MiB - efiSize) / MiB * MiB;
            DataStart = MiB;
            DataSize = EfiStart - DataStart;
            if (DataSize < 64 * MiB) throw new InvalidOperationException("This drive is too small.");
        }

        /// <summary>The first megabyte: protective MBR, header and entries.</summary>
        public byte[] Head()
        {
            var b = new byte[MiB];
            // protective MBR
            b[446 + 2] = 2;
            b[446 + 4] = 0xEE;
            b[446 + 5] = b[446 + 6] = b[446 + 7] = 0xFF;
            Put(b, 446 + 8, 1u);
            Put(b, 446 + 12, (uint)Math.Min(DiskSize / Sector - 1, uint.MaxValue));
            b[510] = 0x55; b[511] = 0xAA;
            var entries = Entries();
            Header(entries, 1, DiskSize / Sector - 1, 2).CopyTo(b, Sector);
            entries.CopyTo(b, 2 * Sector);
            return b;
        }

        /// <summary>The backup copy: the drive's last 33 sectors.</summary>
        public byte[] Tail()
        {
            var b = new byte[33 * Sector];
            var entries = Entries();
            entries.CopyTo(b, 0);
            long last = DiskSize / Sector - 1;
            Header(entries, last, 1, last - 32).CopyTo(b, 32 * Sector);
            return b;
        }

        byte[] Entries()
        {
            var b = new byte[128 * 128];
            Entry(b, 0, BasicData, data, DataStart, DataSize, 0, "SWITCHOVER");
            Entry(b, 128, EfiSystem, efi, EfiStart, EfiSize, NoDriveLetter, "SW-EFI");
            return b;
        }

        static void Entry(byte[] b, int at, Guid type, Guid id, long start, long size, ulong flags, string name)
        {
            type.ToByteArray().CopyTo(b, at);
            id.ToByteArray().CopyTo(b, at + 16);
            Put(b, at + 32, (ulong)(start / Sector));
            Put(b, at + 40, (ulong)((start + size) / Sector - 1));
            Put(b, at + 48, flags);
            Encoding.Unicode.GetBytes(name).CopyTo(b, at + 56);
        }

        byte[] Header(byte[] entries, long here, long other, long entriesAt)
        {
            var b = new byte[Sector];
            Encoding.ASCII.GetBytes("EFI PART").CopyTo(b, 0);
            Put(b, 8, 0x00010000u);
            Put(b, 12, 92u);
            Put(b, 24, (ulong)here);
            Put(b, 32, (ulong)other);
            Put(b, 40, 34ul);
            Put(b, 48, (ulong)(DiskSize / Sector - 34));
            disk.ToByteArray().CopyTo(b, 56);
            Put(b, 72, (ulong)entriesAt);
            Put(b, 80, 128u);
            Put(b, 84, 128u);
            Put(b, 88, Crc32(entries, entries.Length));
            Put(b, 16, Crc32(b, 92));
            return b;
        }

        static void Put(byte[] b, int at, uint v) { BitConverter.GetBytes(v).CopyTo(b, at); }
        static void Put(byte[] b, int at, ulong v) { BitConverter.GetBytes(v).CopyTo(b, at); }

        static uint Crc32(byte[] b, int n)
        {
            uint c = 0xFFFFFFFF;
            for (int i = 0; i < n; i++)
            {
                c ^= b[i];
                for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320 & (uint)-(int)(c & 1));
            }
            return ~c;
        }

        /// <summary>
        /// Writes everything but the file system on the big partition. efiImage is the start of the
        /// EFI partition; the rest of that is free space. The table goes last, so
        /// a drive that's pulled out halfway has none instead of a wrong one.
        /// </summary>
        public void Write(Stream s, byte[] efiImage)
        {
            if (efiImage.Length > EfiSize) throw new ArgumentException("efiImage");
            var empty = new byte[MiB];
            WriteAt(s, 0, empty);
            WriteAt(s, DataStart, empty);          // what was here before must not look like a file system
            WriteAt(s, EfiStart, efiImage);
            WriteAt(s, DiskSize - 33 * Sector, Tail());
            WriteAt(s, 0, Head());
            s.Flush();
        }

        static void WriteAt(Stream s, long at, byte[] b)
        {
            s.Position = at;
            for (int i = 0; i < b.Length; i += (int)MiB) s.Write(b, i, (int)Math.Min(MiB, b.Length - i));
        }
    }
}
