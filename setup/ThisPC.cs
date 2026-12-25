// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Management;
using Microsoft.Win32;

namespace Switchover
{
    /// <summary>Getting Windows itself ready: the same steps as tools\Get-ReadyToSwitch.ps1.</summary>
    public static class ThisPC
    {
        const string Power = @"SYSTEM\CurrentControlSet\Control\Session Manager\Power";
        const string Zone = @"SYSTEM\CurrentControlSet\Control\TimeZoneInformation";
        public static readonly string SystemDrive = (Environment.GetEnvironmentVariable("SystemDrive") ?? "C:").TrimEnd('\\');

        // -- settings ---------------------------------------------------------------

        public static bool FastStartup
        {
            get => Get(Power, "HiberbootEnabled") == 1;
            set => Set(Power, "HiberbootEnabled", value ? 1 : 0);
        }

        public static bool ClockInUtc
        {
            get => Get(Zone, "RealTimeIsUniversal") == 1;
            set => Set(Zone, "RealTimeIsUniversal", value ? 1 : 0);
        }

        static int Get(string key, string name)
        {
            using (var k = Registry.LocalMachine.OpenSubKey(key)) return k?.GetValue(name) is int i ? i : 0;
        }

        static void Set(string key, string name, int value)
        {
            using (var k = Registry.LocalMachine.OpenSubKey(key, true)) k.SetValue(name, value, RegistryValueKind.DWord);
        }

        /// <summary>False on old PCs that start the BIOS way, which this stick can't start.</summary>
        public static bool Uefi => !GetFirmwareType(out uint type) || type != 1;

        [System.Runtime.InteropServices.DllImport("kernel32")]
        static extern bool GetFirmwareType(out uint type);

        // -- BitLocker ----------------------------------------------------------------

        public sealed class Encryption { public bool Known, Encrypted, On;
            /// <summary>Windows is encrypting or decrypting the drive now, or stopped halfway. Linux can't read it then.</summary>
            public bool Halfway; public int Percent;
            public string RecoveryKey; }

        static ManagementObject BitLockerVolume()
        {
            var q = new ManagementObjectSearcher(@"root\CIMV2\Security\MicrosoftVolumeEncryption",
                "SELECT * FROM Win32_EncryptableVolume WHERE DriveLetter='" + SystemDrive + "'");
            using (q) return q.Get().Cast<ManagementObject>().FirstOrDefault();
        }

        public static Encryption BitLocker()
        {
            var e = new Encryption();
            try
            {
                using (var v = BitLockerVolume())
                {
                    if (v == null) return e;
                    using (var r = v.InvokeMethod("GetConversionStatus", null, null))
                    {
                        uint status = Convert.ToUInt32(r["ConversionStatus"]);   // 0 and 1: not encrypted and encrypted
                        e.Encrypted = status != 0;
                        e.Halfway = status > 1;
                        e.Percent = (int)Convert.ToUInt32(r["EncryptionPercentage"]);
                    }
                    using (var r = v.InvokeMethod("GetProtectionStatus", null, null)) e.On = Convert.ToUInt32(r["ProtectionStatus"]) == 1;
                    e.Known = true;
                    using (var p = v.GetMethodParameters("GetKeyProtectors"))
                    {
                        p["KeyProtectorType"] = 3u;    // a recovery password
                        using (var r = v.InvokeMethod("GetKeyProtectors", p, null))
                            foreach (var id in r["VolumeKeyProtectorID"] as string[] ?? new string[0])
                                using (var p2 = v.GetMethodParameters("GetKeyProtectorNumericalPassword"))
                                {
                                    p2["VolumeKeyProtectorID"] = id;
                                    using (var r2 = v.InvokeMethod("GetKeyProtectorNumericalPassword", p2, null))
                                        e.RecoveryKey = e.RecoveryKey ?? r2["NumericalPassword"] as string;
                                }
                    }
                }
            }
            catch (ManagementException) { }           // not in this edition of Windows
            catch (UnauthorizedAccessException) { }
            return e;
        }

        /// <summary>Until Windows starts again. A changed boot menu then doesn't make it ask for the key.</summary>
        public static void PauseBitLocker()
        {
            using (var v = BitLockerVolume())
            using (var p = v.GetMethodParameters("DisableKeyProtectors"))
            {
                p["DisableCount"] = 1u;
                using (var r = v.InvokeMethod("DisableKeyProtectors", p, null))
                    if (Convert.ToUInt32(r["ReturnValue"]) != 0) throw new IOException("Windows refused (error 0x" + Convert.ToUInt32(r["ReturnValue"]).ToString("X") + "). Have the recovery key ready: Windows may ask for it once.");
            }
        }

        // -- room for Linux ---------------------------------------------------------------

        static ManagementObject WindowsPartition(char letter)
        {
            using (var q = new ManagementObjectSearcher(@"root\Microsoft\Windows\Storage", "SELECT * FROM MSFT_Partition"))
                return q.Get().Cast<ManagementObject>().First(p => Convert.ToChar(p["DriveLetter"]) == letter);
        }

        const long GB = 1L << 30;
        const long KeepFree = 20 * GB;   // Windows needs room for its updates

        /// <summary>How much Windows' drive can give away, in GB. Slow: Windows looks at every file it can't move.</summary>
        public static int RoomForLinux(char? drive = null, long keepFree = KeepFree)
        {
            char letter = drive ?? SystemDrive[0];
            using (var p = WindowsPartition(letter))
            using (var r = p.InvokeMethod("GetSupportedSize", null, null))
            {
                if (Convert.ToUInt32(r["ReturnValue"]) != 0) return 0;
                long give = Convert.ToInt64(p["Size"]) - Convert.ToInt64(r["SizeMin"]);
                long free = new DriveInfo(letter + ":").AvailableFreeSpace - keepFree;
                return (int)Math.Max(0, Math.Min(give, free) / GB);
            }
        }

        /// <summary>The biggest piece of Windows' disk that no partition uses, in GB.</summary>
        public static int UnusedSpace()
        {
            using (var p = WindowsPartition(SystemDrive[0]))
            using (var q = new ManagementObjectSearcher(@"root\Microsoft\Windows\Storage", "SELECT * FROM MSFT_Disk WHERE Number=" + p["DiskNumber"]))
            using (var d = q.Get().Cast<ManagementObject>().First())
                return (int)(Convert.ToInt64(d["LargestFreeExtent"]) / GB);
        }

        public static void MakeRoom(int gb, char? drive = null)
        {
            char letter = drive ?? SystemDrive[0];
            var power = System.Windows.Forms.SystemInformation.PowerStatus;
            if (power.PowerLineStatus == System.Windows.Forms.PowerLineStatus.Offline && power.BatteryLifePercent < 0.3f)
                throw new IOException("the battery is low, and this must not be cut off halfway. Drive " + letter + ": wasn't changed. Plug in the charger and run Setup again.");
            // Windows can have started on it since Setup looked
            if (BitLocker().Halfway) throw new IOException("Windows is encrypting or decrypting its drive now. Its size wasn't changed. Run Setup again when that's done.");
            // Making the stick can take an hour, and the drive may have filled up since
            int room = RoomForLinux(letter);
            if (room < gb) throw new IOException("drive " + letter + ": can only give up " + room + " GB now. Its size wasn't changed.");
            using (var p = WindowsPartition(letter))
            using (var a = p.GetMethodParameters("Resize"))
            {
                long size = (Convert.ToInt64(p["Size"]) - gb * GB) / (1 << 20) * (1 << 20);
                a["Size"] = (ulong)size;
                using (var r = p.InvokeMethod("Resize", a, null))
                {
                    uint code = Convert.ToUInt32(r["ReturnValue"]);
                    if (code != 0)
                    {
                        long now;
                        using (var after = WindowsPartition(letter)) now = Convert.ToInt64(after["Size"]);
                        throw new IOException("Windows couldn't make its drive smaller (error " + code + "). "
                            + (now == Convert.ToInt64(p["Size"]) ? "Its size wasn't changed." : "It's now " + Text.Size(now) + "."));
                    }
                }
            }
        }

        // -- Wi-Fi -------------------------------------------------------------------------

        /// <summary>Saves this PC's Wi-Fi networks, with passwords, for Linux. Returns how many.</summary>
        public static int ExportWifi(string folder)
        {
            Directory.CreateDirectory(folder);
            // Windows names files after the network, so the ones from last time would stay
            foreach (var f in Directory.GetFiles(folder, "*.xml")) File.Delete(f);
            Run("netsh.exe", "wlan export profile key=clear folder=\"" + folder.TrimEnd('\\') + "\"");
            return Directory.GetFiles(folder, "*.xml").Length;
        }

        public static int Run(string exe, string args)
        {
            var i = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, exe), args) { UseShellExecute = false, CreateNoWindow = true };
            using (var p = Process.Start(i)) { p.WaitForExit(); return p.ExitCode; }
        }

        /// <summary>Windows' own "choose an option" screen, where "Use a device" lists the stick.</summary>
        public static void RestartToDevices() { Run("shutdown.exe", "/r /o /t 0"); }
    }
}
