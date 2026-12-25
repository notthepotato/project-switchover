// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

namespace Switchover
{
    public enum Way { DualBoot, Replace, StickOnly }

    /// <summary>Everything the person picked.</summary>
    public sealed class Plan
    {
        public Way Way = Way.DualBoot;
        public UsbDrive Drive;
        public bool Keep;                 // the drive already is a Switchover stick: update it, erase nothing
        public Kubuntu Download;
        public string IsoFile;
        public bool Wifi, FastStartupOff, Clock, PauseBitLocker, SaveKey;
        public int RoomGB;
        public string RecoveryKey;

        public Plan Copy() { return (Plan)MemberwiseClone(); }
    }

    /// <summary>Carries out a plan. Everything that can go wrong with the stick comes before any change to Windows.</summary>
    public sealed class Job
    {
        readonly Plan plan;
        readonly CancellationToken stop;
        /// <summary>What it's doing now, and how far that is (0 to 1, or -1 when unknown).</summary>
        public Action<string, double> Progress = (what, part) => { };
        public Action<string> Log = line => { };
        public readonly List<string> Done = new List<string>(), Problems = new List<string>();
        public string Stick;
        /// <summary>It's changing Windows now, which isn't stopped halfway.</summary>
        public volatile bool ChangingWindows;
        public bool MadeRoom;
        string efi;

        public Job(Plan plan, CancellationToken stop) { this.plan = plan; this.stop = stop; }

        static Stream Carried(string name) { return typeof(Job).Assembly.GetManifestResourceStream(name); }

        static byte[] EfiImage()
        {
            using (var z = new GZipStream(Carried("efi.img.gz"), CompressionMode.Decompress))
            using (var m = new MemoryStream()) { z.CopyTo(m); return m.ToArray(); }
        }

        void Step(string what, double part = -1)
        {
            stop.ThrowIfCancellationRequested();
            Log(what);
            Progress(what, part);
        }

        /// <summary>Why the plan can't work, found before anything is erased. Null when it can.</summary>
        public static string Obstacle(Plan plan)
        {
            long iso = plan.Download != null ? plan.Download.Size : 0;
            if (plan.IsoFile != null)
            {
                if (!File.Exists(plan.IsoFile)) return "The ISO file isn't there any more: " + plan.IsoFile;
                iso = new FileInfo(plan.IsoFile).Length;
            }
            if (plan.Keep) return null;
            if (plan.IsoFile != null && Drives.NumberOf(plan.IsoFile) == plan.Drive.Number)
                return "The ISO file is on the drive that would be erased. Copy it to this PC first, and choose it there.";
            if (Drives.NumberOf(typeof(Job).Assembly.Location) == plan.Drive.Number)
                return "Setup itself is on the drive that would be erased. Copy it to this PC and start it from there.";
            // NTFS and Switchover take a little themselves
            long need = iso + StickLayout.EfiBytes + (160 << 20);
            if (plan.Drive.Size < need) return "The stick is too small. This needs one of at least " + Text.Size(need) + ".";
            return null;
        }

        public void Run()
        {
            string obstacle = Obstacle(plan);
            if (obstacle != null) throw new IOException(obstacle);
            if (plan.Keep)
            {
                Stick = plan.Drive.ExistingStick;
                Step("Updating the stick");
            }
            else
            {
                Step("Erasing " + plan.Drive.Name);
                var volume = Drives.Partition(plan.Drive, EfiImage(), Log);
                Step("Formatting the stick");
                Stick = Drives.Format(volume, "SWITCHOVER");
                Done.Add("Made the Switchover stick (" + Stick.TrimEnd('\\') + ")");
            }
            efi = Drives.EfiFolder(Stick);
            Step("Copying Switchover");
            CopyTool();
            using (var a = Carried("keep-stick.img")) using (var b = File.Create(Path.Combine(efi, "switchover", "keep-stick.img"))) a.CopyTo(b);
            BootMenu.Refresh(efi, Path.Combine(Stick, "ISO"));
            if (plan.Keep) Done.Add("Updated Switchover on the stick (" + Stick.TrimEnd('\\') + ")");
            Iso();
            Handoff();
            Step("Finishing writing to the stick");
            Drives.Flush(Stick);
            Drives.Flush(efi);
            stop.ThrowIfCancellationRequested();
            ChangingWindows = true;
            Windows();
        }

        void CopyTool()
        {
            using (var zip = new ZipArchive(Carried("usb.zip")))
                foreach (var e in zip.Entries)
                {
                    stop.ThrowIfCancellationRequested();
                    string to = Path.Combine(Stick, e.FullName.Replace('/', '\\'));
                    if (e.FullName.EndsWith("/")) { Directory.CreateDirectory(to); continue; }
                    // These are the person's to edit
                    if (plan.Keep && e.FullName == "aliases.txt" && File.Exists(to)) continue;
                    Directory.CreateDirectory(Path.GetDirectoryName(to));
                    using (var a = e.Open()) using (var b = File.Create(to)) a.CopyTo(b);
                }
        }

        /// <summary>The menu can't handle spaces in names, or a "-" in front.</summary>
        public static string SafeName(string name)
        {
            var s = new StringBuilder();
            foreach (char c in Path.GetFileNameWithoutExtension(name))
                s.Append(c < 128 && (char.IsLetterOrDigit(c) || "._-+".IndexOf(c) >= 0) ? c : '-');
            string t = s.ToString().TrimStart('-', '.');
            return (t == "" ? "linux" : t) + ".iso";
        }

        void Iso()
        {
            if (plan.Download == null && plan.IsoFile == null) return;
            string name = plan.Download != null ? plan.Download.File : SafeName(plan.IsoFile);
            string folder = Path.Combine(Stick, "ISO"), to = Path.Combine(folder, name), part = to + ".part";
            Directory.CreateDirectory(folder);
            long size = plan.Download != null ? plan.Download.Size : new FileInfo(plan.IsoFile).Length;
            if (File.Exists(part)) File.Delete(part);      // from a time the stick was pulled out
            if (plan.IsoFile != null && string.Equals(Path.GetFullPath(plan.IsoFile), Path.GetFullPath(to), StringComparison.OrdinalIgnoreCase))
            {
                Menu(name, to);      // it's the one on the stick
                return;
            }
            if (plan.Download != null && File.Exists(to) && new FileInfo(to).Length == size)
            {
                if (HashOnStick(to, size) == plan.Download.Sha256)
                {
                    Done.Add(name + " was already on the stick, and is intact");
                    Menu(name, to);
                    return;
                }
                File.Delete(to);     // damaged
            }
            if (new DriveInfo(Stick).AvailableFreeSpace < size + (64 << 20)) throw new IOException("There isn't enough space on the stick for " + name + " (" + Text.Size(size) + ").");

            string what = (plan.Download != null ? "Downloading " : "Copying ") + name;
            Step(what, 0);
            byte[] sum;
            try
            {
                using (var hash = SHA256.Create())
                {
                    using (var f = File.Create(part))
                    {
                        long done = 0;
                        var clock = System.Diagnostics.Stopwatch.StartNew();
                        Action<byte[], int> block = (b, n) =>
                        {
                            stop.ThrowIfCancellationRequested();
                            f.Write(b, 0, n);
                            hash.TransformBlock(b, 0, n, null, 0);
                            done += n;
                            double left = clock.Elapsed.TotalSeconds / done * (size - done);
                            Progress(what + "\n" + Text.Size(done) + " of " + Text.Size(size)
                                + (clock.Elapsed.TotalSeconds < 10 ? "" : left > 90 ? ", about " + Math.Round(left / 60) + " minutes left" : ", about a minute left"), (double)done / size);
                        };
                        if (plan.Download != null) plan.Download.Download(block, stop);
                        else
                            using (var from = File.OpenRead(plan.IsoFile))
                            {
                                var b = new byte[4 << 20];
                                for (int n; (n = from.Read(b, 0, b.Length)) > 0;) block(b, n);
                            }
                        Progress("Finishing writing " + name + " to the stick\nThis can take a few minutes on a slow stick", -1);
                        f.Flush(true);
                    }
                    hash.TransformFinalBlock(new byte[0], 0, 0);
                    sum = hash.Hash;
                }
                if (plan.Download != null && Hex(sum) != plan.Download.Sha256)
                    throw new IOException("The download doesn't match Ubuntu's checksum, so it's damaged. Try again.");

                // Bad and fake sticks take everything and give back something else
                if (HashOnStick(part, size) != Hex(sum)) throw new IOException("The stick didn't keep what was written to it. It's broken, or smaller than it claims. Use another one.");
                if (File.Exists(to)) File.Delete(to);
                File.Move(part, to);
            }
            catch
            {
                try { File.Delete(part); } catch (Exception) { }
                throw;
            }
            Done.Add((plan.Download != null ? "Downloaded " : "Copied ") + name + " and checked it");
            Menu(name, to);
        }

        string HashOnStick(string file, long size)
        {
            string check = "Checking what's on the stick";
            Step(check, 0);
            using (var hash = SHA256.Create())
            {
                long done = 0;
                Drives.ReadUncached(file, (b, n) =>
                {
                    stop.ThrowIfCancellationRequested();
                    hash.TransformBlock(b, 0, n, null, 0);
                    Progress(check, (double)(done += n) / size);
                });
                hash.TransformFinalBlock(new byte[0], 0, 0);
                return Hex(hash.Hash);
            }
        }

        void Menu(string name, string to)
        {
            Step("Adding " + name + " to the boot menu");
            if (!BootMenu.Prepare(to, efi))
                Problems.Add(name + " only starts with Secure Boot turned off in the PC's firmware settings.");
        }

        static string Hex(byte[] b) { return BitConverter.ToString(b).Replace("-", "").ToLowerInvariant(); }

        void Try(string what, string done, Action act)
        {
            Log(what);
            Progress(what, -1);
            try { act(); if (done != null) Done.Add(done); }
            catch (Exception e) when (!(e is OperationCanceledException))
            {
                Problems.Add(what + " didn't work: " + e.Message);
                Log(e.ToString());
            }
        }

        string HandoffFolder => Path.Combine(Stick, @"switchover\handoff");

        /// <summary>From here on it can't be stopped halfway.</summary>
        void Windows()
        {
            if (plan.FastStartupOff) Try("Turning off Fast Startup", "Turned off Fast Startup", () => ThisPC.FastStartup = false);
            if (plan.Clock) Try("Setting the clock to work with Linux", "Set Windows to keep the clock like Linux does", () => ThisPC.ClockInUtc = true);
            if (plan.RoomGB > 0) Try("Making room for Linux", "Made " + plan.RoomGB + " GB of room for Linux", () => { ThisPC.MakeRoom(plan.RoomGB); MadeRoom = true; });
            if (plan.PauseBitLocker) Try("Pausing BitLocker", "Paused BitLocker until Windows next starts", ThisPC.PauseBitLocker);
        }

        void Handoff()
        {
            if (plan.Wifi)
                Try("Saving Wi-Fi networks", null, () =>
                {
                    int n = ThisPC.ExportWifi(Path.Combine(HandoffFolder, "wifi"));
                    if (n > 0) Done.Add("Saved " + n + " Wi-Fi network" + (n == 1 ? "" : "s") + " to the stick");
                    else Problems.Add("No Wi-Fi networks were found on this PC.");
                });
            if (plan.SaveKey && plan.RecoveryKey != null)
                Try("Saving the BitLocker key", "Saved the BitLocker recovery key to the stick", () =>
                {
                    Directory.CreateDirectory(HandoffFolder);
                    File.WriteAllText(Path.Combine(HandoffFolder, "bitlocker-recovery-key.txt"),
                        Environment.MachineName + " drive " + ThisPC.SystemDrive + "\r\n" + plan.RecoveryKey + "\r\n", Encoding.ASCII);
                });
            Directory.CreateDirectory(HandoffFolder);
            File.WriteAllLines(Path.Combine(HandoffFolder, "README.txt"), new[]
            {
                "Prepared by Switchover Setup on " + Environment.MachineName + ", " + DateTime.Now.ToString("yyyy-MM-dd HH:mm") + ".",
                "Switchover reads this folder when you run it on Linux.",
                "The wifi folder (if any) holds Wi-Fi passwords in plain text: delete it once imported.",
            });
        }
    }
}
