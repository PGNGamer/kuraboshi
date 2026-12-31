using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Kuraboshi
{
    /// New versions of this app come from the same GitHub releases as the server's.
    public static class Updater
    {
        const string Source = "https://github.com/PGNGamer/kuraboshi/releases/latest/download/";
        public static Version Now { get { var v = Assembly.GetExecutingAssembly().GetName().Version; return new Version(v.Major, v.Minor, v.Build); } }

        public class Release { public Version Version; public string File, Sha256; }

        /// The newer version, or null if this is the newest.
        public static async Task<Release> Look()
        {
            using (var client = new HttpClient { Timeout = TimeSpan.FromSeconds(20) })
            {
                var found = new JavaScriptSerializer().Deserialize<Dictionary<string, string>>(await client.GetStringAsync(Source + "windows.json"));
                var release = new Release { Version = new Version(found["version"]), File = found["file"], Sha256 = found["sha256"] };
                if (!Regex.IsMatch(release.File, "^[A-Za-z0-9._-]+\\.exe$") || !Regex.IsMatch(release.Sha256, "^[0-9a-f]{64}$")) throw new FormatException("The update server's answer couldn't be read.");
                return release.Version > Now ? release : null;
            }
        }

        /// Download it, check it is complete, and start it. The app closes after this.
        public static async Task Install(Release release)
        {
            using (var client = new HttpClient { Timeout = TimeSpan.FromMinutes(5) })
            {
                var data = await client.GetByteArrayAsync(Source + release.File);
                if (Server.Hash(data) != release.Sha256) throw new InvalidDataException("The download is damaged, so it wasn't used.");
                var folder = Path.Combine(Store.Folder, "update");
                Directory.CreateDirectory(folder);
                var file = Path.Combine(folder, release.File);
                File.WriteAllBytes(file, data);
                Process.Start(new ProcessStartInfo(file, "/SILENT /SUPPRESSMSGBOXES /NORESTART") { UseShellExecute = true });
            }
        }
    }
}
