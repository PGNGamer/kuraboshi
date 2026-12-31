using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Kuraboshi
{
    public enum TailscaleState { Missing, SignedOut, Off, On }

    /// The private connection for when you're not at home. Tailscale is its own
    /// program with its own sign-in; this only looks at how it is doing.
    public static class Tailscale
    {
        static string Folder { get { return Path.Combine(Environment.GetEnvironmentVariable("ProgramW6432") ?? Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Tailscale"); } }

        public static Task<TailscaleState> Look()
        {
            return Task.Run(() =>
            {
                var tool = Path.Combine(Folder, "tailscale.exe");
                if (!File.Exists(tool)) return TailscaleState.Missing;
                try
                {
                    var start = new ProcessStartInfo(tool, "status --json") { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true };
                    using (var run = Process.Start(start))
                    {
                        var reading = run.StandardOutput.ReadToEndAsync();
                        if (!run.WaitForExit(8000)) { try { run.Kill(); } catch (InvalidOperationException) { } return TailscaleState.Off; }
                        var found = new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Deserialize<Dictionary<string, object>>(reading.Result);
                        object state;
                        if (found == null || !found.TryGetValue("BackendState", out state)) return TailscaleState.Off;
                        switch (state as string)
                        {
                            case "Running": return TailscaleState.On;
                            case "NeedsLogin": case "NoState": case "NeedsMachineAuth": return TailscaleState.SignedOut;
                            default: return TailscaleState.Off;
                        }
                    }
                }
                catch (Exception e) when (e is System.ComponentModel.Win32Exception || e is ArgumentException || e is InvalidOperationException || e is AggregateException) { return TailscaleState.Off; }
            });
        }

        public static void Open()
        {
            var window = Path.Combine(Folder, "tailscale-ipn.exe");
            if (File.Exists(window)) Process.Start(new ProcessStartInfo(window) { UseShellExecute = true });
        }
    }
}
