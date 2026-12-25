// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Windows.Forms;

namespace Switchover
{
    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if (args.Length == 0)
                using (new Mutex(true, "Switchover-Setup", out bool only))
                {
                    if (!only) { MessageBox.Show("Switchover Setup is already open.", "Switchover Setup"); return 0; }
                    Application.Run(new MainForm());
                    return 0;
                }
            if (args[0] == "--pictures" && args.Length == 2) { MainForm.SavePictures(args[1]); return 0; }
            return Automatic(args);
        }

        /// <summary>
        /// The same without the window, for tests:
        ///   Switchover-Setup.exe --log FILE --disk N [--any-disk] [--keep] [--iso FILE | --kubuntu]
        ///       [--wifi] [--fast-startup-off] [--clock] [--room GB] [--pause-bitlocker]
        ///   Switchover-Setup.exe --log FILE --bitlocker      only says what it knows about Windows' drive
        /// It has no questions: --disk erases that drive.
        /// </summary>
        static int Automatic(string[] args)
        {
            var left = new Queue<string>(args);
            var plan = new Plan { Way = Way.StickOnly };
            string log = null;
            int disk = -1;
            bool any = false;
            Action<string> say = line => { if (log != null) File.AppendAllText(log, line + "\r\n"); };
            try
            {
                while (left.Count > 0)
                    switch (left.Dequeue())
                    {
                        case "--log": log = left.Dequeue(); break;
                        case "--disk": disk = int.Parse(left.Dequeue()); break;
                        case "--any-disk": any = true; break;
                        case "--keep": plan.Keep = true; break;
                        case "--iso": plan.IsoFile = left.Dequeue(); break;
                        case "--kubuntu": plan.Download = Kubuntu.Newest(); break;
                        case "--wifi": plan.Wifi = true; break;
                        case "--fast-startup-off": plan.FastStartupOff = true; break;
                        case "--clock": plan.Clock = true; break;
                        case "--pause-bitlocker": plan.PauseBitLocker = true; break;
                        case "--bitlocker":
                            var e = ThisPC.BitLocker();
                            say("known " + e.Known + ", encrypted " + e.Encrypted + ", on " + e.On + ", halfway " + e.Halfway + ", percent " + e.Percent + ", key " + (e.RecoveryKey ?? "none"));
                            say("room " + ThisPC.RoomForLinux() + ", unused " + ThisPC.UnusedSpace());
                            return 0;
                        case "--room": plan.RoomGB = int.Parse(left.Dequeue()); break;
                        default: throw new ArgumentException("Unknown option. See Program.cs.");
                    }
                plan.Drive = Drives.List(any).FirstOrDefault(d => d.Number == disk) ?? throw new ArgumentException("There's no USB drive with that number.");
                if (plan.Keep && plan.Drive.ExistingStick == null) throw new ArgumentException("That isn't a Switchover stick.");
                var job = new Job(plan, CancellationToken.None) { Log = say };
                job.Run();
                foreach (var d in job.Done) say("done: " + d);
                foreach (var p in job.Problems) say("problem: " + p);
                return job.Problems.Count == 0 ? 0 : 3;
            }
            catch (Exception x) { say("failed: " + x); return 1; }
        }
    }
}
