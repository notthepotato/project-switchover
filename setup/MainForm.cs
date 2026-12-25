// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace Switchover
{
    /// <summary>The window: a few pages with Back and Next, then the work.</summary>
    public sealed class MainForm : Form
    {
        static readonly Color Dark = Color.FromArgb(24, 32, 44), Accent = Color.FromArgb(0, 122, 135), Soft = Color.FromArgb(95, 105, 118),
            Warn = Color.FromArgb(176, 84, 0), Page = Color.White;
        static readonly string[] StepNames = { "Start", "USB stick", "Linux", "This PC", "Check", "Go" };

        readonly Plan plan = new Plan();
        readonly Panel body = new Panel { Dock = DockStyle.Fill, BackColor = Page, Padding = new Padding(28, 22, 28, 8), AutoScroll = true };
        readonly Label[] steps;
        readonly Button back = MakeButton("Back", false), next = MakeButton("Next", true);
        int page;
        bool busy, finished;
        readonly bool preview;            // only for pictures: look at nothing on this PC
        CancellationTokenSource stop;
        Job job;

        // what was found out about this PC, in the background
        List<UsbDrive> drives = new List<UsbDrive>();
        Kubuntu kubuntu;
        string kubuntuProblem;
        ThisPC.Encryption bitlocker;
        int room = -1;                    // -1: still looking
        bool suggested;
        int unused;                       // GB on Windows' disk that no partition uses
        bool? fastStartup, clockUtc;
        bool keyNoted;
        UsbDrive agreed;                  // the drive that may be erased: a yes for one is never a yes for another
        int linux;                        // 0 download, 1 file, 2 none
        // what's ticked on the "This PC" page
        bool wantWifi = true, wantFast = true, wantClock = true, wantPause = true, wantKey, wantRoom;
        int wantGB = 60;

        public MainForm(bool preview = false)
        {
            this.preview = preview;
            Text = "Switchover Setup";
            Font = new Font("Segoe UI", 10f);
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96, 96);
            ClientSize = new Size(880, 620);
            MinimumSize = new Size(760, 540);
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Page;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }

            var side = new FlowLayoutPanel { Dock = DockStyle.Left, Width = 176, BackColor = Dark, FlowDirection = FlowDirection.TopDown, Padding = new Padding(18, 22, 0, 0), WrapContents = false };
            side.Controls.Add(new Label { Text = "Switchover", ForeColor = Color.White, Font = new Font("Segoe UI Semibold", 15f), AutoSize = true, Margin = new Padding(0, 0, 0, 22) });
            steps = StepNames.Select((n, i) => new Label { Text = (i + 1) + "   " + n, AutoSize = true, Margin = new Padding(3, 0, 0, 14) }).ToArray();
            side.Controls.AddRange(steps);

            var bar = new TableLayoutPanel { Dock = DockStyle.Bottom, Height = 62, ColumnCount = 3, RowCount = 1, Padding = new Padding(20, 10, 20, 10), BackColor = Color.FromArgb(244, 246, 248) };
            bar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bar.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            bar.Controls.Add(back, 1, 0);
            bar.Controls.Add(next, 2, 0);
            Controls.Add(body);
            Controls.Add(bar);
            Controls.Add(side);
            AcceptButton = next;

            back.Click += (s, e) => { if (busy) AskToStop(); else { agreed = null; Show(page - 1); } };
            next.Click += (s, e) => Next();
            FormClosing += (s, e) =>
            {
                if (!busy) return;
                e.Cancel = true;
                AskToStop();
            };
            Load += (s, e) => { if (!preview) LookAround(); };
            Show(0);
        }

        // -- finding things out ------------------------------------------------------------

        void InBackground<T>(Func<T> find, Action<T> found, Action<Exception> failed = null)
        {
            Task.Run(find).ContinueWith(t =>
            {
                if (IsDisposed) return;
                if (t.IsFaulted) failed?.Invoke(t.Exception.GetBaseException());
                else found(t.Result);
                if (!busy && page != 5) Show(page);      // the last page says how it went: leave it
            }, TaskScheduler.FromCurrentSynchronizationContext());
        }

        void LookAround()
        {
            FindDrives();
            FindKubuntu();
            FindBitLocker();
            InBackground(() => new[] { ThisPC.FastStartup, ThisPC.ClockInUtc }, r => { fastStartup = r[0]; clockUtc = r[1]; }, e => { fastStartup = clockUtc = null; });
            InBackground(() => new[] { ThisPC.RoomForLinux(), ThisPC.UnusedSpace() }, r => { room = r[0]; unused = r[1]; wantGB = Math.Max(25, Math.Min(wantGB, room)); SuggestRoom(); }, e => room = 0);
        }

        /// <summary>An encrypted drive has to be made smaller here, but not again when that was done before.</summary>
        void SuggestRoom()
        {
            if (suggested || bitlocker == null || room < 0) return;
            suggested = true;     // once: after that it's up to them
            wantRoom = Encrypted && unused < 25;
        }

        void FindBitLocker()
        {
            bitlocker = null;
            InBackground(ThisPC.BitLocker, b => { bitlocker = b; SuggestRoom(); }, e => bitlocker = new ThisPC.Encryption());
        }

        void FindDrives()
        {
            InBackground(() => Drives.List(), d =>
            {
                drives = d;
                // Pick it for them only at first, and never what could be a backup drive
                bool first = plan.Drive == null && page < 2;
                plan.Drive = d.FirstOrDefault(x => x.Same(plan.Drive));
                plan.Keep = plan.Keep && plan.Drive?.ExistingStick != null;
                if (first && d.Count == 1 && (d[0].ExistingStick != null || !d[0].Precious))
                {
                    plan.Drive = d[0];
                    plan.Keep = d[0].ExistingStick != null;
                }
            }, e => drives = new List<UsbDrive>());
        }

        void FindKubuntu()
        {
            kubuntuProblem = null;
            InBackground(Kubuntu.Newest, k => kubuntu = k, e => kubuntuProblem = "Couldn't reach Ubuntu's server. Check the internet connection.");
        }

        // -- moving between pages ----------------------------------------------------------------

        void Next()
        {
            if (finished) { Close(); return; }
            if (page == 4) { Start(); return; }
            Show(page + 1);
        }

        void Show(int to)
        {
            // Pages are made again when something was found out. Keep the place in a long one.
            if (to > 1 && to < 5 && plan.Drive == null) to = 1;      // it was unplugged
            var scroll = to == page ? new Point(-body.AutoScrollPosition.X, -body.AutoScrollPosition.Y) : Point.Empty;
            page = to;
            for (int i = 0; i < steps.Length; i++)
            {
                steps[i].ForeColor = i == page ? Color.White : i < page ? Color.FromArgb(120, 200, 208) : Color.FromArgb(130, 142, 158);
                steps[i].Font = new Font(Font, i == page ? FontStyle.Bold : FontStyle.Regular);
            }
            back.Visible = page > 0;
            back.Text = "Back";
            next.Text = page == 4 ? (plan.Keep ? "Update the stick" : "Erase and start") : "Next";
            next.Enabled = true;
            var old = body.Controls.Cast<Control>().ToList();
            body.SuspendLayout();
            body.Controls.Clear();
            foreach (var c in old) c.Dispose();
            var f = new Flow(body);
            new Action<Flow>[] { StartPage, DrivePage, LinuxPage, PCPage, CheckPage, f2 => { } }[page](f);
            body.Controls.Add(f);
            body.ResumeLayout(true);
            body.AutoScrollPosition = scroll;
        }

        // -- the pages -------------------------------------------------------------------------------

        void StartPage(Flow f)
        {
            f.Title("Move this PC to Linux, without losing your stuff");
            f.Text("This makes a USB stick that starts Linux and brings over your files, browsers, Wi-Fi, settings and games. It also gets Windows ready for it. Nothing changes until the last page.");
            f.Gap();
            f.Heading("How are you switching?");
            f.Radio("Keep Windows and add Linux", "You pick one each time the PC starts (dual boot).", plan.Way == Way.DualBoot, () => PickWay(Way.DualBoot));
            f.Radio("Replace Windows with Linux", "You save your files to another USB drive first. This doesn't erase Windows by itself.", plan.Way == Way.Replace, () => PickWay(Way.Replace));
            f.Radio("Just make the stick", "For another PC. This PC isn't changed.", plan.Way == Way.StickOnly, () => PickWay(Way.StickOnly));
            if (!preview && !ThisPC.Uefi)
            {
                f.Note("This PC starts in the old BIOS way, and the stick only starts PCs that use UEFI. You can make one for another PC.");
                next.Enabled = plan.Way == Way.StickOnly;
            }
        }

        void PickWay(Way way)
        {
            if (plan.Way == way) return;
            plan.Way = way;
            BeginInvoke(new Action(() => Show(page)));
        }

        void DrivePage(Flow f)
        {
            f.Title("Which USB stick?");
            f.Text("8 GB or bigger. Plug it in now if you haven't yet.");
            f.Gap();
            foreach (var d in drives)
                f.Radio(d.Name + (d.Labels == "" ? "" : " \"" + d.Labels + "\""), Switchover.Text.Size(d.Size) + (d.Letters == "" ? "" : ", drive " + d.Letters) + (d.Used > 100000000 ? ", holds " + Switchover.Text.Size(d.Used) : "") + (d.Unreadable ? ", has something Windows can't read" : "") + (d.ExistingStick != null ? ", already a Switchover stick" : ""),
                    d.Same(plan.Drive), () => { if (d.Same(plan.Drive)) return; plan.Drive = d; plan.Keep = d.ExistingStick != null; BeginInvoke(new Action(() => Show(page))); });
            if (drives.Count == 0) f.Text("No USB drives found.", Soft);
            f.Link("Look again", FindDrives);
            if (plan.Drive != null && plan.Drive.ExistingStick != null)
            {
                f.Gap();
                f.Check("Keep what's on it", "Only update Switchover and add the Linux you pick next.", plan.Keep, v => { plan.Keep = v; BeginInvoke(new Action(() => Show(page))); });
            }
            if (plan.Drive != null && !plan.Keep)
                f.Note((plan.Drive.Precious ? Why(plan.Drive) + " " : "") + "Everything on this drive will be erased.");
            if (plan.Drive != null && !plan.Keep && plan.Drive.Size < 7000000000) { f.Note("This one is too small for Kubuntu."); }
            next.Enabled = plan.Drive != null && plan.Drive.Size > 3000000000;
        }

        static string Why(UsbDrive d)
        {
            return d.Unreadable ? "Windows can't read everything on this drive. It may be encrypted, or from a Mac or Linux PC, and hold somebody's files."
                : "This looks like a drive for backups or files, not an empty stick.";
        }

        void LinuxPage(Flow f)
        {
            f.Title("Which Linux?");
            f.Text("Switchover is made for Kubuntu, which is easy to get used to after Windows.");
            f.Gap();
            f.Radio(kubuntu == null ? "Download Kubuntu" : "Download Kubuntu " + kubuntu.Version + " (" + Switchover.Text.Size(kubuntu.Size) + ")",
                kubuntuProblem ?? (kubuntu == null ? "Looking for the newest version..." : "From Ubuntu's own server. It's checked after the download."), linux == 0, () => PickLinux(0));
            if (kubuntuProblem != null) f.Link("Try again", FindKubuntu);
            f.Radio("Use an ISO file I have", plan.IsoFile ?? "Kubuntu, or another Linux.", linux == 1, () => { if (linux != 1) { PickLinux(1); if (plan.IsoFile == null) PickIso(); } });
            if (linux == 1) f.Link("Choose the file...", PickIso);
            f.Radio(plan.Keep ? "Nothing new" : "None for now", plan.Keep ? "The ones on the stick stay." : "You can add one later by running this again.", linux == 2, () => PickLinux(2));
            next.Enabled = linux == 0 ? kubuntu != null : linux == 2 || plan.IsoFile != null;
        }

        void PickLinux(int which)
        {
            if (linux == which) return;
            linux = which;
            BeginInvoke(new Action(() => Show(page)));
        }

        void PickIso()
        {
            using (var d = new OpenFileDialog { Filter = "Linux ISO files (*.iso)|*.iso", Title = "Choose a Linux ISO" })
                if (d.ShowDialog(this) == DialogResult.OK)
                {
                    try { using (new IsoReader(d.FileName)) { } plan.IsoFile = d.FileName; }
                    catch (Exception e) { MessageBox.Show(this, e.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Warning); }
                }
            BeginInvoke(new Action(() => Show(page)));
        }

        bool Encrypted => bitlocker != null && bitlocker.Encrypted;
        bool ForThisPC => plan.Way != Way.StickOnly;

        /// <summary>Nobody goes past the "This PC" page without having seen what it says about the encryption.</summary>
        bool PCReady => bitlocker != null && (!Encrypted || (keyNoted || (bitlocker.RecoveryKey == null && !bitlocker.On))
            && (plan.Way != Way.DualBoot || bitlocker.Halfway || room >= 0));

        void PCPage(Flow f)
        {
            if (!ForThisPC)
            {
                f.Title("Nothing to do on this PC");
                f.Text("You're only making the stick. On the PC you want to switch, run this again and choose how you're switching: you can keep what's on the stick.");
                return;
            }
            next.Enabled = PCReady;
            f.Title("Get Windows ready");
            f.Text("Untick anything you don't want.");
            f.Gap();
            if (bitlocker == null) f.Text("Checking whether the drive is encrypted...", Soft);
            else if (Encrypted)
            {
                f.Heading("Windows' drive is encrypted (BitLocker)");
                if (bitlocker.Halfway) f.Note("Windows hasn't finished encrypting or decrypting it (" + bitlocker.Percent + "% encrypted). Linux can't read your files until it has. Leave the PC on, and start Setup again when Windows is done.");
                if (bitlocker.RecoveryKey != null)
                {
                    f.Text("Linux needs this key to read your files. Windows may ask for it too. Write it down or take a photo of it:");
                    f.Key(bitlocker.RecoveryKey);
                    f.Check("I've saved the key", "Not on this PC: you need it when Windows isn't running.", keyNoted, v => { keyNoted = v; next.Enabled = PCReady; });
                    f.Check("Also save it to the stick", "Anyone who has the stick could then read this PC's drive.", wantKey, v => wantKey = v);
                }
                else if (!bitlocker.On && !bitlocker.Halfway) f.Text("But it isn't locked: it has no recovery key yet, usually because Windows is waiting for you to sign in with a Microsoft account. Until it locks the drive, Linux can open it without a key.");
                else if (!bitlocker.On) { }
                else
                {
                    f.Note("No recovery key was found. Linux needs one to read your files, and if Windows ever asks for one, nothing else opens the drive. Make one first: right-click the Start button, choose Terminal (Admin) or Command Prompt (Admin), and run this. Write down the 48 digits it shows, then click Look again.");
                    f.Key("manage-bde -protectors -add " + ThisPC.SystemDrive + " -RecoveryPassword");
                    f.Link("Look again", () => { keyNoted = false; FindBitLocker(); BeginInvoke(new Action(() => Show(page))); });
                    f.Check("Go on without a key", "Only if everything on this drive is backed up somewhere else.", keyNoted, v => { keyNoted = v; next.Enabled = PCReady; });
                }
                if (bitlocker.On) f.Check("Pause BitLocker until Windows next starts", "So a changed boot menu doesn't make Windows ask for the key.", wantPause, v => wantPause = v);
                f.Gap();
            }
            else if (!bitlocker.Known) f.Note("Couldn't check whether Windows' drive is encrypted. Look in Settings for \"Device encryption\" or \"BitLocker\". If it's on, get the recovery key from aka.ms/myrecoverykey before you go on.");
            f.Check("Bring my Wi-Fi networks", "The passwords are readable on the stick until Switchover has brought them to Linux.", wantWifi, v => wantWifi = v);
            if (fastStartup == false) f.Text("\u2713  Fast Startup is already off.", Soft);
            else f.Check("Turn off Fast Startup", "With it on, Windows never quite shuts down, and Linux can't read its drive properly.", wantFast, v => wantFast = v);
            if (plan.Way == Way.DualBoot)
            {
                if (clockUtc == true) f.Text("\u2713  The clock already works with Linux.", Soft);
                else f.Check("Keep the clock right in both", "Windows and Linux read the PC's clock differently. Without this the time jumps by hours.", wantClock, v => wantClock = v);
                if (unused >= 25) f.Text("\u2713  Windows' disk already has " + unused + " GB of free space for Linux.", Soft);
                if (room < 0 || bitlocker == null) f.Text("Checking how much room there is for Linux...", Soft);
                else if (bitlocker.Halfway) f.Text("Room for Linux can be made when Windows is done with the encryption.", Soft);
                else if (room < 25 && unused >= 25) { }
                else if (room < 25)
                    f.Note("Drive " + ThisPC.SystemDrive + " can't give up enough space for Linux (" + room + " GB; it needs 25 or more). Free up some space, or install Linux on another drive.");
                else
                {
                    // An encrypted drive can only be made smaller by Windows
                    f.Check(unused >= 25 ? "Make more room for Linux" : "Make room for Linux now", (unused >= 25 ? "Not needed." : Encrypted ? "Needed here: Linux can't make an encrypted drive smaller." : "Or leave it to Kubuntu's installer, which can do it too.")
                        + " Windows' drive gets smaller; your files stay.", wantRoom, v => wantRoom = v);
                    f.Number("GB for Linux (up to " + room + ")", wantGB, 25, room, v => { wantGB = v; });
                }
            }
        }

        void Collect()
        {
            bool pc = ForThisPC;
            plan.Download = linux == 0 ? kubuntu : null;
            if (linux != 1) plan.IsoFile = null;
            plan.Wifi = pc && wantWifi;
            plan.FastStartupOff = pc && wantFast && fastStartup != false;
            plan.Clock = plan.Way == Way.DualBoot && wantClock && clockUtc != true;
            plan.PauseBitLocker = pc && Encrypted && bitlocker.On && wantPause;
            plan.RecoveryKey = bitlocker?.RecoveryKey;
            plan.SaveKey = pc && Encrypted && wantKey;
            plan.RoomGB = plan.Way == Way.DualBoot && !(bitlocker != null && bitlocker.Halfway) && wantRoom && room >= 25 ? Math.Min(wantGB, room) : 0;
        }

        void CheckPage(Flow f)
        {
            Collect();
            f.Title("Ready?");
            f.Heading("The stick");
            f.Bullet(plan.Keep ? "Update Switchover on " + plan.Drive : "Erase " + plan.Drive + " and make it a Switchover stick");
            if (plan.Download != null) f.Bullet("Download Kubuntu " + plan.Download.Version + " (" + Switchover.Text.Size(plan.Download.Size) + ") onto it");
            if (plan.IsoFile != null) f.Bullet("Copy " + Path.GetFileName(plan.IsoFile) + " onto it");
            if (plan.Wifi) f.Bullet("Save this PC's Wi-Fi networks on it");
            if (plan.SaveKey) f.Bullet("Save the BitLocker key on it");
            if (plan.FastStartupOff || plan.Clock || plan.RoomGB > 0 || plan.PauseBitLocker)
            {
                f.Gap();
                f.Heading("Windows, after the stick is done");
                if (plan.FastStartupOff) f.Bullet("Turn off Fast Startup");
                if (plan.Clock) f.Bullet("Set the clock to work with Linux");
                if (plan.RoomGB > 0) f.Bullet("Make drive " + ThisPC.SystemDrive + " " + plan.RoomGB + " GB smaller, to leave room for Linux");
                if (plan.PauseBitLocker) f.Bullet("Pause BitLocker until Windows next starts");
            }
            if ((plan.RoomGB > 0 || plan.Way == Way.Replace) && SystemInformation.PowerStatus.PowerLineStatus == PowerLineStatus.Offline)
                f.Note("This PC runs on its battery. Plug in the charger first.");
            string obstacle = preview ? null : Job.Obstacle(plan);
            if (obstacle != null) { f.Note(obstacle); next.Enabled = false; }
            else if (!plan.Keep)
            {
                f.Gap();
                var drive = plan.Drive;
                f.Check("Erase everything on " + drive.Name + (drive.Letters == "" ? "" : " (" + drive.Letters + ")"),
                    (drive.Used > 100000000 ? "It holds " + Switchover.Text.Size(drive.Used) + " now. " : "") + "This can't be undone.", drive.Same(agreed), v => { agreed = v ? drive : null; next.Enabled = v; });
                next.Enabled = drive.Same(agreed);
            }
        }

        // -- the work ---------------------------------------------------------------------------------

        void Start()
        {
            // A copy: a search for drives that's still going must not change what was agreed to
            var plan = this.plan.Copy();
            if (plan.Drive == null || !plan.Keep && !plan.Drive.Same(agreed)) { Show(4); return; }
            if (!plan.Keep && plan.Drive.Precious && MessageBox.Show(this, "Really erase " + plan.Drive + "?\n\n" + Why(plan.Drive) + " Everything on it will be gone.",
                Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
            Show(5);
            busy = true;
            stop = new CancellationTokenSource();
            next.Enabled = false;
            back.Text = "Stop";
            var f = (Flow)body.Controls[0];
            f.Title("Working");
            var what = f.Text("");
            var bar = f.Bar();
            f.Text("Leave the stick plugged in. You can keep using the PC.", Soft);
            job = new Job(plan, stop.Token);
            string logFile = Path.Combine(Path.GetTempPath(), "Switchover-Setup.log");
            try { File.WriteAllText(logFile, "Switchover Setup " + Application.ProductVersion + "\r\n"); } catch (Exception) { }
            job.Log = line => { try { File.AppendAllText(logFile, DateTime.Now.ToString("HH:mm:ss ") + line + "\r\n"); } catch (Exception) { } };
            // The work reports many times a second; the window looks at it four times a second
            string text = ""; double part = -1;
            job.Progress = (t, p) => { text = t; part = p; };
            var timer = new System.Windows.Forms.Timer { Interval = 250 };
            timer.Tick += (s, e) =>
            {
                if (what.Text != text) what.Text = text;
                if (job.ChangingWindows) back.Visible = false;
                bar.Style = part < 0 ? ProgressBarStyle.Marquee : ProgressBarStyle.Continuous;
                if (part >= 0) bar.Value = Math.Max(0, Math.Min(1000, (int)(part * 1000)));
            };
            timer.Start();
            Awake(true);
            Task.Run(() =>
            {
                var now = Drives.List().FirstOrDefault(d => d.Same(plan.Drive));
                if (now == null) throw new IOException("The stick isn't there any more. Plug it in again, go back and pick it.");
                plan.Drive = now;
                if (plan.Keep && now.ExistingStick == null) throw new IOException("The stick changed. Go back and pick it again.");
                job.Run();
            }).ContinueWith(t =>
            {
                timer.Dispose();
                Awake(false);
                busy = false;
                var error = t.Exception?.GetBaseException();
                if (error != null) job.Log("failed: " + error);
                if (error is OperationCanceledException) { agreed = null; Show(4); FindDrives(); return; }
                if (error != null) FailedPage(error, logFile);
                else DonePage(job);
            }, TaskScheduler.FromCurrentSynchronizationContext());
        }

        void AskToStop()
        {
            if (stop.IsCancellationRequested || job.ChangingWindows) return;
            if (MessageBox.Show(this, "Stop? The stick won't be finished.", Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes && busy)
            {
                stop.Cancel();
                back.Enabled = false;
                Task.Delay(2000).ContinueWith(_ => back.Enabled = true, TaskScheduler.FromCurrentSynchronizationContext());
            }
        }

        void FailedPage(Exception error, string logFile)
        {
            var f = Fresh();
            f.Title("That didn't work");
            f.Text(error.Message);
            f.Text("Windows itself wasn't changed. You can go back and try again.");
            f.Link("Show the log", () => System.Diagnostics.Process.Start("notepad.exe", logFile));
            agreed = null;
            page = 5;
            back.Visible = true;
            back.Text = "Back";
            next.Enabled = false;
            if (!preview) FindDrives();
        }

        void DonePage(Job job)
        {
            finished = true;
            var f = Fresh();
            f.Title(job.Problems.Count == 0 ? "The stick is ready" : "The stick is ready, but look at this first");
            foreach (var p in job.Problems) f.Note(p);
            foreach (var d in job.Done) f.Bullet(d, "\u2713");
            f.Gap();
            f.Heading(ForThisPC ? "What's next (take a photo of this: it's gone after the restart)" : "What's next");
            int n = 1;
            if (ForThisPC)
            {
                f.Bullet("Chrome, Edge and Brave don't let Linux read saved passwords. To bring them, export them in the browser's password settings.", n++ + ".");
                f.Bullet("Restart to the stick with the button below. On the blue screen choose \"Use a device\", then the USB stick. If it isn't listed, press F12, F11, F8 or Esc while the PC starts.", n++ + ".");
            }
            else f.Bullet("Plug the stick into the other PC and press F12, F11, F8 or Esc while it starts, then pick the USB stick.", n++ + ".");
            if (plan.Way == Way.Replace)
                f.Bullet("Start Kubuntu without installing it, open the SWITCHOVER drive, run Run-Switchover.sh, and save a bundle to another USB drive. Unplug that drive, and only then install Kubuntu over Windows. That erases the whole disk, also other drives on it, such as D:.", n++ + ".");
            else if (plan.Way == Way.DualBoot)
            {
                bool space = job.MadeRoom || unused >= 25;
                if (!space && Encrypted)
                    f.Note("Don't install Linux yet: there's no room for it, and its installer can't make an encrypted drive smaller. Run Setup again and make room" + (bitlocker.Halfway ? " when Windows is done with the encryption" : "") + ".");
                f.Bullet((space ? "In Kubuntu's installer choose \"Replace a partition\" and click the grey free space, never one of Windows' partitions." : Encrypted ? "Once there's free space, install Kubuntu into it." : "Install Kubuntu alongside Windows.")
                    + " Don't pick \"Erase disk\": that deletes Windows. Then start your new Linux, open the SWITCHOVER drive and run Run-Switchover.sh.", n++ + ".");
            }
            f.Bullet("The whole guide is in START HERE.txt on the stick.", n + ".");
            if (ForThisPC)
            {
                var b = MakeButton("Restart to the stick...", false);
                b.Margin = new Padding(0, 10, 0, 0);
                b.Click += (s, e) =>
                {
                    if (MessageBox.Show(this, "Restart now? Save your work in other programs first.", Text, MessageBoxButtons.OKCancel, MessageBoxIcon.Question) == DialogResult.OK) ThisPC.RestartToDevices();
                };
                f.Controls.Add(b);
            }
            back.Visible = false;
            next.Text = "Close";
            next.Enabled = true;
        }

        Flow Fresh()
        {
            Show(5);
            return (Flow)body.Controls[0];
        }

        [System.Runtime.InteropServices.DllImport("kernel32")]
        static extern uint SetThreadExecutionState(uint what);
        void Awake(bool on)
        {
            if (!preview) try { SetThreadExecutionState(on ? 0x80000001 : 0x80000000); } catch (EntryPointNotFoundException) { }
        }

        // -- the look -------------------------------------------------------------------------------------

        static Button MakeButton(string text, bool main)
        {
            var b = new Button
            {
                Text = text, AutoSize = true, MinimumSize = new Size(110, 36), Padding = new Padding(10, 0, 10, 0), Margin = new Padding(8, 0, 0, 0),
                FlatStyle = FlatStyle.Flat, BackColor = main ? Accent : Color.White, ForeColor = main ? Color.White : Dark, UseVisualStyleBackColor = false,
            };
            b.FlatAppearance.BorderColor = main ? Accent : Color.FromArgb(190, 198, 206);
            if (main) b.EnabledChanged += (s, e) => { b.BackColor = b.Enabled ? Accent : Color.FromArgb(205, 212, 218); b.FlatAppearance.BorderColor = b.BackColor; };
            return b;
        }

        /// <summary>Things under each other, as wide as the page.</summary>
        sealed class Flow : TableLayoutPanel
        {
            // Text wraps at the width of the page, less what's in front of it
            readonly Panel page;
            readonly Dictionary<Label, int> wraps = new Dictionary<Label, int>();

            Label Wrap(Label l, int indent)
            {
                wraps[l] = indent;
                l.AutoSize = true;
                Fit(l);
                return l;
            }

            void Fit(Label l)
            {
                using (var g = page.CreateGraphics())
                    l.MaximumSize = new Size(Math.Max(200, page.Width - page.Padding.Horizontal - SystemInformation.VerticalScrollBarWidth - (int)(wraps[l] * g.DpiX / 96)), 0);
            }

            void PageResized(object s, EventArgs e) { foreach (var l in wraps.Keys) Fit(l); }

            protected override void Dispose(bool all)
            {
                page.Resize -= PageResized;
                base.Dispose(all);
            }

            public Flow(Panel page)
            {
                this.page = page;
                page.Resize += PageResized;
                ColumnCount = 1;
                ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
                AutoSize = true;
                AutoSizeMode = AutoSizeMode.GrowAndShrink;
                Dock = DockStyle.Top;
                Font = page.Font;
            }

            Label Add(string text, Color color, Font font, Padding margin)
            {
                var l = new Label { Text = text, ForeColor = color, Font = font ?? page.Font, Margin = margin, UseMnemonic = false };
                Wrap(l, margin.Left + 6);
                Controls.Add(l);
                return l;
            }

            public Label Title(string t) { return Add(t, Dark, new Font("Segoe UI Semibold", 16f), new Padding(0, 0, 0, 10)); }
            public Label Heading(string t) { return Add(t, Dark, new Font("Segoe UI Semibold", 11f), new Padding(0, 4, 0, 6)); }
            public new Label Text(string t, Color? c = null) { return Add(t, c ?? Dark, null, new Padding(0, 0, 0, 8)); }
            public void Note(string t) { Add("!  " + t, Warn, null, new Padding(0, 6, 0, 8)); }
            public void Gap() { Controls.Add(new Panel { Height = 10, Margin = Padding.Empty }); }

            public void Bullet(string t, string mark = "\u2022")
            {
                var row = new TableLayoutPanel { ColumnCount = 2, AutoSize = true, Dock = DockStyle.Fill, Margin = new Padding(4, 0, 0, 6) };
                row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
                row.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
                row.Controls.Add(new Label { Text = mark, AutoSize = true, ForeColor = Accent, Margin = new Padding(0, 0, 4, 0) }, 0, 0);
                row.Controls.Add(Wrap(new Label { Text = t, ForeColor = Dark, Font = page.Font, Margin = Padding.Empty, UseMnemonic = false }, 36), 1, 0);
                Controls.Add(row);
            }

            void Explain(string t)
            {
                if (!string.IsNullOrEmpty(t)) Add(t, Soft, new Font("Segoe UI", 9f), new Padding(20, 0, 0, 10));
            }

            public void Radio(string t, string more, bool on, Action picked)
            {
                var r = new RadioButton { Text = t, AutoSize = true, Checked = on, ForeColor = Dark, Margin = new Padding(3, 2, 0, 1), UseMnemonic = false };
                r.CheckedChanged += (s, e) => { if (r.Checked) picked(); };
                Controls.Add(r);
                Explain(more);
            }

            public void Check(string t, string more, bool on, Action<bool> set)
            {
                var c = new CheckBox { Text = t, AutoSize = true, Checked = on, ForeColor = Dark, Margin = new Padding(3, 2, 0, 1), UseMnemonic = false };
                c.CheckedChanged += (s, e) => set(c.Checked);
                Controls.Add(c);
                Explain(more);
            }

            public void Link(string t, Action click)
            {
                var l = new LinkLabel { Text = t, AutoSize = true, LinkColor = Accent, Margin = new Padding(20, 0, 0, 10) };
                l.LinkClicked += (s, e) => click();
                Controls.Add(l);
            }

            public void Key(string key)
            {
                Controls.Add(new TextBox { Text = key, ReadOnly = true, BorderStyle = BorderStyle.FixedSingle, Font = new Font("Consolas", 11.5f), Dock = DockStyle.Fill, BackColor = Color.FromArgb(244, 246, 248), Margin = new Padding(3, 0, 0, 10) });
            }

            public void Number(string t, int value, int min, int max, Action<int> set)
            {
                var row = new FlowLayoutPanel { AutoSize = true, Margin = new Padding(20, 0, 0, 10), WrapContents = false };
                var n = new NumericUpDown { Minimum = min, Maximum = max, Value = Math.Max(min, Math.Min(max, value)), Width = 80, Increment = 5 };
                n.ValueChanged += (s, e) => set((int)n.Value);
                row.Controls.Add(n);
                row.Controls.Add(new Label { Text = t, AutoSize = true, ForeColor = Dark, Margin = new Padding(6, 5, 0, 0) });
                Controls.Add(row);
            }

            public ProgressBar Bar()
            {
                var b = new ProgressBar { Dock = DockStyle.Fill, Height = 14, Maximum = 1000, Margin = new Padding(0, 4, 0, 14), Style = ProgressBarStyle.Marquee };
                Controls.Add(b);
                return b;
            }
        }

        // -- pictures of every page, for tests and the guide --------------------------------------------------

        public static void SavePictures(string folder)
        {
            Directory.CreateDirectory(folder);
            using (var f = new MainForm(true) { ShowInTaskbar = false })
            {
                f.Show();
                f.drives = new List<UsbDrive>
                {
                    new UsbDrive { Number = 1, Name = "SanDisk Ultra USB 3.0", Size = 30752000000, Letters = "E:", Labels = "PHOTOS", Used = 3100000000, Usb = true },
                    new UsbDrive { Number = 2, Name = "WD Elements 2620", Size = 1000170586112, Letters = "F:", Labels = "Backup", Used = 412000000000, Usb = true },
                };
                f.kubuntu = Kubuntu.Pick(new string('a', 64) + " *kubuntu-26.04.1-desktop-amd64.iso\n");
                f.kubuntu.Size = 5072990208;
                f.plan.Drive = f.drives[0];
                f.bitlocker = new ThisPC.Encryption { Known = true, Encrypted = true, On = true, RecoveryKey = "111111-222222-333333-444444-555555-666666-777777-888888" };
                f.keyNoted = f.wantRoom = true;
                f.agreed = f.plan.Drive;
                f.room = 180;
                for (int i = 0; i < 5; i++) { f.Show(i); f.Picture(folder, StepNames[i]); }
                f.bitlocker = new ThisPC.Encryption { Known = true, Encrypted = true, Halfway = true, Percent = 42 };
                f.Show(3);
                f.Picture(folder, StepNames[3] + ", still encrypting");
                f.bitlocker = new ThisPC.Encryption { Known = true, Encrypted = true };
                f.Show(3);
                f.Picture(folder, StepNames[3] + ", encrypted but not locked");
                f.bitlocker = new ThisPC.Encryption { Known = true, Encrypted = true, On = true };
                f.keyNoted = false;
                f.Show(3);
                f.Picture(folder, StepNames[3] + ", no key");
                var job = new Job(f.plan, CancellationToken.None) { MadeRoom = true };
                job.Done.AddRange(new[] { "Made the Switchover stick (E:)", "Downloaded kubuntu-26.04.1-desktop-amd64.iso and checked it", "Saved 7 Wi-Fi networks to the stick", "Turned off Fast Startup", "Made 60 GB of room for Linux" });
                f.DonePage(job);
                f.Picture(folder, "Done");
                f.FailedPage(new IOException("Another program is using E:\\. Close any windows and programs that have files on it open, and try again."), "");
                f.Picture(folder, "Failed");
            }
        }

        /// <summary>Fails when some text doesn't fit where it is.</summary>
        static void CheckText(Control c, string name)
        {
            foreach (Control x in c.Controls) CheckText(x, name);
            if (!(c is Label || c is ButtonBase) || !c.Visible || c.Text == "") return;
            var need = c.GetPreferredSize(new Size(c.Width, 0));
            if (c.Height < need.Height || c.Width < need.Width || c.Right > c.Parent.ClientSize.Width)
                throw new InvalidOperationException("On the page \"" + name + "\" this doesn't fit: " + c.Text + " (" + c.Bounds + " in " + c.Parent.ClientSize + ", needs " + need + ")");
        }

        void Picture(string folder, string name)
        {
            Application.DoEvents();
            CheckText(this, name);
            using (var b = new Bitmap(Width, Height))
            {
                DrawToBitmap(b, new Rectangle(0, 0, Width, Height));
                b.Save(Path.Combine(folder, name.Replace(" ", "-").ToLowerInvariant() + ".png"), System.Drawing.Imaging.ImageFormat.Png);
            }
        }
    }
}
