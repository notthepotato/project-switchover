// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;

namespace Switchover
{
    /// <summary>Just enough of ISO 9660 to take a few files out of a Linux ISO.</summary>
    public sealed class IsoReader : IDisposable
    {
        const int Block = 2048;
        readonly Stream s;
        readonly long rootAt, rootSize;

        public IsoReader(string path)
        {
            s = File.OpenRead(path);
            var b = Read(16L * Block, Block);
            if (b.Length < Block || b[0] != 1 || Encoding.ASCII.GetString(b, 1, 5) != "CD001") { s.Dispose(); throw new InvalidDataException("This isn't an ISO file, or it's damaged."); }
            rootAt = BitConverter.ToUInt32(b, 156 + 2) * (long)Block;
            rootSize = BitConverter.ToUInt32(b, 156 + 10);
        }

        byte[] Read(long at, long size)
        {
            if (size > 64 << 20) throw new InvalidDataException("This ISO is damaged.");
            var b = new byte[size];
            s.Position = at;
            int n = 0;
            while (n < b.Length) { int k = s.Read(b, n, b.Length - n); if (k == 0) throw new InvalidDataException("This ISO is incomplete. Download it again."); n += k; }
            return b;
        }

        sealed class Item { public string Name; public long At, Size; public bool Folder; }

        IEnumerable<Item> List(long at, long size)
        {
            var b = Read(at, size);
            for (int i = 0; i < b.Length;)
            {
                int n = b[i];
                if (n < 34) { i = (i / Block + 1) * Block; continue; }   // the rest of a block is empty
                if (i + n > b.Length || 33 + b[i + 32] > n) yield break;
                int length = b[i + 32];
                string name = Encoding.ASCII.GetString(b, i + 33, length).Split(';')[0].TrimEnd('.');
                // Rock Ridge has the real name, in NM fields
                var real = new StringBuilder();
                for (int k = i + 33 + length + (length % 2 == 0 ? 1 : 0); k + 4 <= i + n && b[k + 2] >= 4; k += b[k + 2])
                    if (b[k] == 'N' && b[k + 1] == 'M' && b[k + 2] > 5 && k + b[k + 2] <= i + n) real.Append(Encoding.UTF8.GetString(b, k + 5, b[k + 2] - 5));
                yield return new Item
                {
                    Name = real.Length > 0 ? real.ToString() : name,
                    At = BitConverter.ToUInt32(b, i + 2) * (long)Block,
                    Size = BitConverter.ToUInt32(b, i + 10),
                    Folder = (b[i + 25] & 2) != 0,
                };
                i += n;
            }
        }

        Item Find(string path)
        {
            var here = new Item { At = rootAt, Size = rootSize, Folder = true };
            foreach (var part in path.Split('/'))
            {
                here = here.Folder ? List(here.At, here.Size).FirstOrDefault(x => string.Equals(x.Name, part, StringComparison.OrdinalIgnoreCase)) : null;
                if (here == null) return null;
            }
            return here;
        }

        public string Text(string path)
        {
            var f = Find(path);
            return f == null || f.Size > 1 << 20 ? null : Encoding.UTF8.GetString(Read(f.At, f.Size));
        }

        /// <summary>The first file in a folder whose name starts like this.</summary>
        public string First(string folder, string start)
        {
            var d = Find(folder);
            return d == null ? null : List(d.At, d.Size).Where(x => !x.Folder && x.Name.StartsWith(start, StringComparison.OrdinalIgnoreCase)).Select(x => folder + "/" + x.Name).FirstOrDefault();
        }

        public void Extract(string path, string to)
        {
            var f = Find(path) ?? throw new FileNotFoundException(path);
            using (var o = File.Create(to))
            {
                var b = new byte[1 << 20];
                s.Position = f.At;
                for (long left = f.Size; left > 0;)
                {
                    int n = s.Read(b, 0, (int)Math.Min(b.Length, left));
                    if (n == 0) throw new InvalidDataException("This ISO is incomplete. Download it again.");
                    o.Write(b, 0, n);
                    left -= n;
                }
                o.Flush(true);
            }
        }

        public void Dispose() { s.Dispose(); }
    }

    /// <summary>
    /// The menu for PCs with Secure Boot on. GRUB can't read the ISO folder there, so the kernel of
    /// each ISO is put on the EFI partition. (See esp/EFI/ubuntu/grub.cfg.)
    /// </summary>
    public static class BootMenu
    {
        static string Folder(string efi) { return efi.TrimEnd('\\', '/') + Sep + "switchover" + Sep + "isos"; }
        static readonly string Sep = Path.DirectorySeparatorChar.ToString();

        /// <summary>False if it's an ISO that Secure Boot wouldn't start anyway: not from the Ubuntu family.</summary>
        public static bool Prepare(string iso, string efi)
        {
            string file = Path.GetFileName(iso), folder = Folder(efi) + Sep + Path.GetFileNameWithoutExtension(iso);
            if (Directory.Exists(folder)) Directory.Delete(folder, true);
            using (var r = new IsoReader(iso))
            {
                string kernel = r.First("casper", "vmlinuz"), initrd = r.First("casper", "initrd");
                if (kernel == null || initrd == null) return false;
                Directory.CreateDirectory(folder);
                try
                {
                    r.Extract(kernel, folder + Sep + "vmlinuz");
                    r.Extract(initrd, folder + Sep + "initrd");
                    WriteEntries(folder, file, r);     // last: without it, Refresh knows the rest may be incomplete
                }
                catch
                {
                    try { Directory.Delete(folder, true); } catch (Exception) { }
                    throw;
                }
            }
            return true;
        }

        /// <summary>Removes kernels of ISOs that aren't on the stick any more, and writes the menu entries of the others anew.</summary>
        public static void Refresh(string efi, string isos)
        {
            if (!Directory.Exists(Folder(efi))) return;
            foreach (var d in Directory.GetDirectories(Folder(efi)))
            {
                string iso = Path.Combine(isos, Path.GetFileName(d) + ".iso");
                if (!File.Exists(iso)) { Directory.Delete(d, true); continue; }
                try
                {
                    // Cut off halfway last time: half a kernel must not get into the menu
                    if (!File.Exists(d + Sep + "entry.cfg")) { Prepare(iso, efi); continue; }
                    using (var r = new IsoReader(iso)) WriteEntries(d, Path.GetFileName(iso), r);
                }
                catch (InvalidDataException) { }   // damaged: leave it as it was
            }
        }

        static void WriteEntries(string folder, string file, IsoReader r)
        {
            File.WriteAllText(folder + Sep + "entry.cfg", Entries(file, r.Text("boot/grub/loopback.cfg")), new UTF8Encoding(false));
        }

        public static string Title(string file)
        {
            var m = Regex.Match(file, @"^(kubuntu|xubuntu|lubuntu|ubuntu)-([0-9.]+[0-9])", RegexOptions.IgnoreCase);
            return m.Success ? char.ToUpperInvariant(file[0]) + m.Groups[1].Value.Substring(1).ToLowerInvariant() + " " + m.Groups[2].Value
                : Path.GetFileNameWithoutExtension(file);
        }

        /// <param name="loopback">the ISO's own menu for being started from a file, or null</param>
        public static string Entries(string file, string loopback)
        {
            // What the ISO itself says its kernel wants to be told
            string options = null;
            if (loopback != null)
            {
                var m = Regex.Match(loopback, @"(?m)^\s*linux(?:efi)?\s+\S*vmlinuz\S*\s+(.*\$\{?iso_path\}?.*)$");
                if (m.Success) options = Regex.Replace(m.Groups[1].Value.Trim(), @"\$\{iso_path\}|\$iso_path|""", x => x.Value == "\"" ? "" : "/ISO/" + file);
            }
            if (options == null || !Regex.IsMatch(options, @"^[A-Za-z0-9 ._/=:,+\-]*$")) options = "boot=casper iso-scan/filename=/ISO/" + file + " --- quiet splash";
            var s = new StringBuilder("# Made by Switchover Setup for /ISO/" + file + "\n");
            foreach (var safe in new[] { false, true })
                s.Append("menuentry \"" + Title(file) + (safe ? " (safe graphics)" : "") + "\" --class iso {\n"
                    + "  set gfxpayload=keep\n"
                    + "  linux ($sw_boot)/switchover/isos/" + Path.GetFileNameWithoutExtension(file) + "/vmlinuz " + (safe ? "nomodeset " : "") + options + "\n"
                    + "  initrd ($sw_boot)/switchover/isos/" + Path.GetFileNameWithoutExtension(file) + "/initrd ($sw_boot)/switchover/keep-stick.img\n}\n");
            return s.ToString();
        }
    }
}
