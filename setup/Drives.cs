// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Management;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Win32.SafeHandles;

namespace Switchover
{
    public sealed class UsbDrive
    {
        public int Number;
        public string Name = "", Serial = "";
        public long Size;
        public int SectorSize = 512;
        public bool System, Usb;
        /// <summary>The Switchover stick already on it, as a folder, or null.</summary>
        public string ExistingStick;
        public string Letters = "", Labels = "";
        /// <summary>What's on it now, as far as Windows can tell.</summary>
        public long Used;

        /// <summary>There's something on it that Windows can't show: encrypted, or from a Mac or Linux PC.</summary>
        public bool Unreadable;

        /// <summary>More likely somebody's backup drive than a stick to erase.</summary>
        public bool Precious => Unreadable || Used > 16000000000 || (ExistingStick == null && Size > 300000000000);

        public override string ToString()
        {
            return Name + "  (" + Text.Size(Size) + (Letters == "" ? "" : ", " + Letters) + ")";
        }

        /// <summary>Still the same drive? Numbers get reused when drives are swapped.</summary>
        public bool Same(UsbDrive other)
        {
            return other != null && Number == other.Number && Size == other.Size && Name == other.Name && Serial == other.Serial;
        }
    }

    /// <summary>What Windows knows about drives, and raw access to them.</summary>
    public static class Drives
    {
        const int BusUsb = 7;

        /// <param name="any">also drives that aren't USB (for tests on virtual disks)</param>
        public static List<UsbDrive> List(bool any = false)
        {
            var found = new List<UsbDrive>();
            var volumes = Volumes();
            using (var q = new ManagementObjectSearcher(@"root\Microsoft\Windows\Storage", "SELECT * FROM MSFT_Disk"))
            using (var all = q.Get())
                foreach (ManagementObject d in all)
                    using (d)
                    {
                        var u = new UsbDrive
                        {
                            Number = Convert.ToInt32(d["Number"]),
                            Name = (d["FriendlyName"] as string ?? "USB drive").Trim(),
                            Serial = (d["SerialNumber"] as string ?? "").Trim(),
                            Size = Convert.ToInt64(d["Size"]),
                            SectorSize = Convert.ToInt32(d["LogicalSectorSize"] ?? 512),
                            System = Equals(d["IsBoot"], true) || Equals(d["IsSystem"], true),
                            Usb = Convert.ToInt32(d["BusType"]) == BusUsb,
                        };
                        // An empty card reader is a drive of size 0. The drive Windows runs from is never offered.
                        if (u.Size <= 0 || u.System || !(u.Usb || any)) continue;
                        long readable = 0;
                        foreach (var v in volumes.Where(v => v.Disk == u.Number && v.Folder != null))
                        {
                            u.Letters += (u.Letters == "" ? "" : " ") + v.Folder.TrimEnd('\\');
                            try
                            {
                                var i = new DriveInfo(v.Folder);
                                readable += i.TotalSize;
                                u.Used += i.TotalSize - i.TotalFreeSpace;
                                if (i.VolumeLabel != "") u.Labels += (u.Labels == "" ? "" : ", ") + i.VolumeLabel;
                            }
                            catch (IOException) { u.Unreadable = true; }                    // not formatted, or locked with BitLocker
                            catch (UnauthorizedAccessException) { u.Unreadable = true; }
                            catch (ArgumentException) { u.Unreadable = true; }              // it shows up as a folder, not a drive letter
                            if (File.Exists(Path.Combine(v.Folder, @"switchover\grub\grub.cfg")) && FormatOf(v.Folder) == "NTFS")
                                u.ExistingStick = v.Folder;
                        }
                        // Partitions without a drive letter. (A small one is normal: an EFI partition.)
                        if (Convert.ToInt64(d["AllocatedSize"] ?? 0) - readable > 2000000000 + u.Size / 50) u.Unreadable = true;
                        found.Add(u);
                    }
            return found.OrderBy(u => u.Number).ToList();
        }

        /// <summary>The number of the drive a file or folder is on, or -1.</summary>
        public static int NumberOf(string path)
        {
            string root = Path.GetPathRoot(Path.GetFullPath(path));
            return Volumes().FirstOrDefault(v => string.Equals(v.Folder, root, StringComparison.OrdinalIgnoreCase))?.Disk ?? -1;
        }

        /// <summary>
        /// The last look before erasing, at the drive that was really opened: Windows gives a number
        /// to another drive when one is unplugged.
        /// </summary>
        static void CheckOpened(SafeFileHandle h, UsbDrive drive)
        {
            var length = new byte[8];
            if (!DeviceIoControl(h, 0x7405C, null, 0, length, length.Length, out _, IntPtr.Zero)) throw Error("Couldn't check the drive");    // IOCTL_DISK_GET_LENGTH_INFO
            var about = new byte[1024];      // STORAGE_DEVICE_DESCRIPTOR
            if (!DeviceIoControl(h, 0x2D1400, new byte[12], 12, about, about.Length, out _, IntPtr.Zero)) throw Error("Couldn't check the drive");    // IOCTL_STORAGE_QUERY_PROPERTY
            if (Math.Abs(BitConverter.ToInt64(length, 0) - drive.Size) > 16 << 20 || (BitConverter.ToInt32(about, 28) == BusUsb) != drive.Usb)
                throw new IOException("The drives changed. Nothing was erased. Go back and pick the stick again.");
        }

        static string FormatOf(string folder)
        {
            try { return new DriveInfo(folder).DriveFormat; } catch (Exception) { return ""; }
        }

        public sealed class Volume
        {
            public string Path;      // \\?\Volume{...}\
            public string Folder;    // E:\, or null
            public int Disk;
            public long Start, Length;
        }

        public static List<Volume> Volumes()
        {
            var list = new List<Volume>();
            var name = new StringBuilder(1024);
            IntPtr find = FindFirstVolume(name, name.Capacity);
            if (find == new IntPtr(-1)) return list;
            do
            {
                var v = new Volume { Path = name.ToString(), Disk = -1 };
                using (var h = CreateFile(v.Path.TrimEnd('\\'), 0, 3, IntPtr.Zero, 3, 0, IntPtr.Zero))
                {
                    // VOLUME_DISK_EXTENTS: count, then disk number, start and length of each
                    var b = new byte[32];
                    if (!h.IsInvalid && DeviceIoControl(h, 0x560000, null, 0, b, b.Length, out _, IntPtr.Zero) && BitConverter.ToInt32(b, 0) == 1)
                    {
                        v.Disk = BitConverter.ToInt32(b, 8);
                        v.Start = BitConverter.ToInt64(b, 16);
                        v.Length = BitConverter.ToInt64(b, 24);
                    }
                }
                var paths = new char[1024];
                if (GetVolumePathNamesForVolumeName(v.Path, paths, paths.Length, out _))
                {
                    string first = new string(paths).Split('\0')[0];
                    if (first != "") v.Folder = first;
                }
                list.Add(v);
            } while (FindNextVolume(find, name, name.Capacity));
            FindVolumeClose(find);
            return list;
        }

        /// <summary>Erases the drive and gives it the stick's partitions. Returns the big one's volume, not yet formatted.</summary>
        public static Volume Partition(UsbDrive drive, byte[] efiImage, Action<string> log)
        {
            if (drive.System) throw new InvalidOperationException("That's the drive Windows runs from.");
            if (drive.SectorSize != StickLayout.Sector) throw new InvalidOperationException("This drive has an unusual sector size (" + drive.SectorSize + "), which PCs can't start from. Use another one.");
            if (NumberOf(ThisPC.SystemDrive + "\\") == drive.Number) throw new InvalidOperationException("That's the drive Windows is on.");
            var layout = new StickLayout(drive.Size);
            var locks = new List<SafeFileHandle>();
            try
            {
                foreach (var v in Volumes().Where(v => v.Disk == drive.Number))
                {
                    var h = CreateFile(v.Path.TrimEnd('\\'), 0xC0000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero);
                    if (h.IsInvalid) throw Error("Windows won't let go of the drive");
                    locks.Add(h);
                    bool locked = false;
                    for (int i = 0; i < 20 && !(locked = Control(h, 0x90018)); i++) Thread.Sleep(250);   // FSCTL_LOCK_VOLUME
                    if (!locked) throw new IOException("Another program is using " + (v.Folder ?? "the drive") + ". Close any windows and programs that have files on it open, and try again.");
                    Control(h, 0x90020);                                                                  // FSCTL_DISMOUNT_VOLUME
                }
                using (var h = CreateFile(@"\\.\PhysicalDrive" + drive.Number, 0xC0000000, 3, IntPtr.Zero, 3, 0x80000000, IntPtr.Zero))
                {
                    if (h.IsInvalid) throw Error("Couldn't open the drive for writing");
                    CheckOpened(h, drive);
                    log("Writing the partitions");
                    Control(h, 0x7C100);    // IOCTL_DISK_DELETE_DRIVE_LAYOUT; fails if there was none
                    using (var s = new RawStream(h)) layout.Write(s, efiImage);
                    if (!Control(h, 0x70140)) throw Error("Windows didn't accept the new partitions");    // IOCTL_DISK_UPDATE_PROPERTIES
                }
            }
            finally { foreach (var h in locks) h.Dispose(); }

            for (int i = 0; i < 120; i++)
            {
                // The size too: another stick plugged in now could get the same number, and most start at the same place
                var v = Volumes().FirstOrDefault(x => x.Disk == drive.Number && x.Start == layout.DataStart && x.Length == layout.DataSize);
                if (v != null) return v;
                Thread.Sleep(500);
            }
            throw new IOException("Windows doesn't show the new partition. Unplug the stick, plug it in again and start over.");
        }

        /// <summary>The EFI partition of a Switchover stick, as a folder. It has no drive letter, but Windows can open it by its volume name.</summary>
        public static string EfiFolder(string stick)
        {
            for (int i = 0; i < 40; i++)
            {
                var all = Volumes();
                var data = all.FirstOrDefault(v => string.Equals(v.Folder, stick, StringComparison.OrdinalIgnoreCase));
                if (data == null) throw new IOException("The stick was unplugged.");
                foreach (var v in all.Where(v => v.Disk == data.Disk && v.Path != data.Path))
                    if (File.Exists(v.Path + @"switchover\menu.cfg")) return v.Path;
                Thread.Sleep(500);
            }
            throw new IOException("The stick's EFI partition can't be opened. Make the stick again from scratch.");
        }

        /// <summary>Formats the volume and makes sure it has a drive letter. Returns its folder.</summary>
        public static string Format(Volume v, string label)
        {
            // Just after it appears, Windows can still be looking at it
            uint result = 0;
            for (int i = 0; i < 5; i++)
            {
                using (var q = new ManagementObjectSearcher("SELECT * FROM Win32_Volume"))
                using (var all = q.Get())
                {
                    var o = all.Cast<ManagementObject>().FirstOrDefault(x => string.Equals(x["DeviceID"] as string, v.Path, StringComparison.OrdinalIgnoreCase));
                    if (o == null) result = 9;
                    else using (o) result = Convert.ToUInt32(o.InvokeMethod("Format", new object[] { "NTFS", true, 4096u, label, false }));
                }
                if (result == 0) break;
                Thread.Sleep(2000);
            }
            if (result != 0) throw new IOException("Windows couldn't format the stick (error " + result + "). It may be broken or write-protected.");
            for (int i = 0; i < 20; i++)
            {
                string folder = Volumes().FirstOrDefault(x => x.Path == v.Path)?.Folder;
                if (folder != null && Directory.Exists(folder)) return folder;
                if (i == 6)
                {
                    var used = Directory.GetLogicalDrives().Select(x => char.ToUpperInvariant(x[0])).ToList();
                    char free = "SUVWXYZTRQPONMLKJIHGFED".FirstOrDefault(c => !used.Contains(c));
                    if (free != 0) SetVolumeMountPoint(free + @":\", v.Path);
                }
                Thread.Sleep(500);
            }
            throw new IOException("Windows didn't give the stick a drive letter.");
        }

        /// <summary>Reads a file from the drive itself, not from Windows' memory of what was written.</summary>
        public static void ReadUncached(string path, Action<byte[], int> block)
        {
            const int size = 4 << 20;
            using (var h = CreateFile(path, 0x80000000, 1, IntPtr.Zero, 3, 0x20000000 | 0x08000000, IntPtr.Zero))
            {
                if (h.IsInvalid) throw Error("Couldn't read back " + path);
                IntPtr mem = VirtualAlloc(IntPtr.Zero, new UIntPtr(size), 0x3000, 4);
                if (mem == IntPtr.Zero) throw new OutOfMemoryException();
                try
                {
                    var b = new byte[size];
                    while (true)
                    {
                        if (!ReadFile(h, mem, size, out int n, IntPtr.Zero)) throw Error("Couldn't read back " + path);
                        if (n == 0) return;
                        Marshal.Copy(mem, b, 0, n);
                        block(b, n);
                    }
                }
                finally { VirtualFree(mem, UIntPtr.Zero, 0x8000); }
            }
        }

        /// <summary>Waits until everything written to the volume is really on it.</summary>
        public static void Flush(string folder)
        {
            string path = Volumes().FirstOrDefault(v => string.Equals(v.Folder ?? v.Path, folder, StringComparison.OrdinalIgnoreCase) || v.Path == folder)?.Path;
            if (path == null) throw new IOException("The stick was unplugged.");
            using (var h = CreateFile(path.TrimEnd('\\'), 0xC0000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero))
                if (h.IsInvalid || !FlushFileBuffers(h)) throw Error("Couldn't finish writing to the stick");
        }

        static Exception Error(string what)
        {
            return new IOException(what + ": " + new Win32Exception(Marshal.GetLastWin32Error()).Message);
        }

        static bool Control(SafeFileHandle h, uint code)
        {
            return DeviceIoControl(h, code, null, 0, null, 0, out _, IntPtr.Zero);
        }

        /// <summary>FileStream doesn't open devices, so this does the little that's needed.</summary>
        sealed class RawStream : Stream
        {
            readonly SafeFileHandle h;
            long at;
            public RawStream(SafeFileHandle h) { this.h = h; }
            public override bool CanRead => false;
            public override bool CanSeek => true;
            public override bool CanWrite => true;
            public override long Length => throw new NotSupportedException();
            public override long Position { get => at; set => at = value; }
            public override void Flush() { FlushFileBuffers(h); }
            public override int Read(byte[] b, int o, int n) { throw new NotSupportedException(); }
            public override long Seek(long o, SeekOrigin from) { throw new NotSupportedException(); }
            public override void SetLength(long n) { throw new NotSupportedException(); }
            public override void Write(byte[] b, int offset, int n)
            {
                var part = new byte[n];
                Buffer.BlockCopy(b, offset, part, 0, n);
                if (!SetFilePointerEx(h, at, out _, 0) || !WriteFile(h, part, n, out int done, IntPtr.Zero) || done != n)
                    throw Error("Couldn't write to the stick. It may be broken or write-protected");
                at += n;
            }
        }

        [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr security, uint how, uint flags, IntPtr template);
        [DllImport("kernel32", SetLastError = true)]
        static extern bool DeviceIoControl(SafeFileHandle h, uint code, byte[] input, int inSize, [Out] byte[] output, int outSize, out int done, IntPtr overlapped);
        [DllImport("kernel32", SetLastError = true)]
        static extern bool SetFilePointerEx(SafeFileHandle h, long distance, out long position, int method);
        [DllImport("kernel32", SetLastError = true)]
        static extern bool WriteFile(SafeFileHandle h, byte[] b, int n, out int done, IntPtr overlapped);
        [DllImport("kernel32", SetLastError = true)]
        static extern bool ReadFile(SafeFileHandle h, IntPtr b, int n, out int done, IntPtr overlapped);
        [DllImport("kernel32", SetLastError = true)]
        static extern bool FlushFileBuffers(SafeFileHandle h);
        [DllImport("kernel32", SetLastError = true)]
        static extern IntPtr VirtualAlloc(IntPtr at, UIntPtr size, uint type, uint protect);
        [DllImport("kernel32")]
        static extern bool VirtualFree(IntPtr at, UIntPtr size, uint type);
        [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr FindFirstVolume(StringBuilder name, int size);
        [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool FindNextVolume(IntPtr find, StringBuilder name, int size);
        [DllImport("kernel32")]
        static extern bool FindVolumeClose(IntPtr find);
        [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool GetVolumePathNamesForVolumeName(string volume, char[] names, int size, out int needed);
        [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool SetVolumeMountPoint(string folder, string volume);
    }

    public static class Text
    {
        public static string Size(long bytes)
        {
            var inv = global::System.Globalization.CultureInfo.InvariantCulture;
            if (bytes >= 1000000000) return (bytes / 1e9).ToString(bytes >= 10000000000 ? "0" : "0.0", inv) + " GB";
            return (bytes / 1e6).ToString("0", inv) + " MB";
        }
    }
}
