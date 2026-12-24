// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 notthepotato and contributors
using System;
using System.IO;
using System.Linq;
using System.Net;
using System.Text.RegularExpressions;
using System.Threading;

namespace Switchover
{
    /// <summary>The newest Kubuntu LTS, from Ubuntu's own server.</summary>
    public sealed class Kubuntu
    {
        const string Folder = "https://cdimage.ubuntu.com/kubuntu/releases/26.04/release/";
        public string File, Sha256;
        public long Size;
        public string Url => Folder + File;
        public string Version => Regex.Match(File, @"[0-9.]+[0-9]").Value;

        static Kubuntu() { ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12; }

        static HttpWebRequest Request(string url)
        {
            var r = (HttpWebRequest)WebRequest.Create(url);
            r.UserAgent = "Switchover-Setup";
            r.Timeout = r.ReadWriteTimeout = 30000;
            return r;
        }

        public static Kubuntu Newest()
        {
            string sums;
            using (var a = Request(Folder + "SHA256SUMS").GetResponse())
            using (var t = new StreamReader(a.GetResponseStream())) sums = t.ReadToEnd();
            var k = Pick(sums);
            var r = Request(k.Url);
            r.Method = "HEAD";
            using (var a = r.GetResponse()) k.Size = a.ContentLength;
            return k;
        }

        public static Kubuntu Pick(string sums)
        {
            var best = Regex.Matches(sums, @"(?m)^([0-9a-f]{64}) [ *](kubuntu-([0-9]+(?:\.[0-9]+)+)-desktop-amd64\.iso)\s*$").Cast<Match>()
                .OrderByDescending(m => new Version(m.Groups[3].Value)).FirstOrDefault();
            if (best == null) throw new IOException("Ubuntu's server didn't list a Kubuntu download.");
            return new Kubuntu { Sha256 = best.Groups[1].Value, File = best.Groups[2].Value };
        }

        /// <summary>Hands over the ISO piece by piece, and carries on where it was when the connection drops.</summary>
        public void Download(Action<byte[], int> block, CancellationToken stop)
        {
            var b = new byte[1 << 20];
            long at = 0;
            for (int failures = 0; at < Size;)
            {
                stop.ThrowIfCancellationRequested();
                try
                {
                    var r = Request(Url);
                    if (at > 0) r.AddRange(at);
                    using (var a = (HttpWebResponse)r.GetResponse())
                    {
                        if (at > 0 && a.StatusCode != HttpStatusCode.PartialContent) throw new InvalidDataException("The server can't continue the download. Start over, or download the ISO in your browser and choose it here.");
                        using (stop.Register(r.Abort))
                        using (var s = a.GetResponseStream())
                            while (true)
                            {
                                int n = s.Read(b, 0, b.Length);
                                if (n == 0) break;
                                try { block(b, n); }
                                catch (IOException e) { throw new StickException(e.Message, e); }   // the stick, not the network
                                at += n;
                                failures = 0;
                            }
                    }
                    if (at < Size) throw new WebException("The connection was closed early.");
                }
                catch (Exception e) when ((e is WebException || e is IOException) && !(e is StickException))
                {
                    stop.ThrowIfCancellationRequested();
                    if (++failures > 8) throw new IOException("The download keeps stopping: " + e.Message, e);
                    stop.WaitHandle.WaitOne(TimeSpan.FromSeconds(Math.Min(30, 2 * failures)));
                }
            }
        }

        sealed class StickException : IOException { public StickException(string m, Exception e) : base(m, e) { } }
    }
}
