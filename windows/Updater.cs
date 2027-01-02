using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Kuraboshi
{
    /// New versions of this app come from the server this PC is connected to, which gets them with its own.
    public static class Updater
    {
        const string Source = "/api/apps/";
        public static Version Now { get { var v = Assembly.GetExecutingAssembly().GetName().Version; return new Version(v.Major, v.Minor, v.Build); } }

        public class Release { public Version Version; public string File, Sha256; }

        /// The newer version, or null if this is the newest.
        public static async Task<Release> Look(Server server, string ip)
        {
            var found = new JavaScriptSerializer().Deserialize<Dictionary<string, string>>(Encoding.UTF8.GetString(await Get(server, ip, "windows.json", 20)));
            var release = new Release { Version = new Version(found["version"]), File = found["file"], Sha256 = found["sha256"] };
            if (!Regex.IsMatch(release.File, "^[A-Za-z0-9._-]+\\.exe$") || !Regex.IsMatch(release.Sha256, "^[0-9a-f]{64}$")) throw new FormatException("The server's answer couldn't be read.");
            return release.Version > Now ? release : null;
        }

        static async Task<byte[]> Get(Server server, string ip, string file, int seconds)
        {
            if (ip == null) throw new NoAnswer();
            try { return await server.File(ip, Source + file, seconds); }
            catch (Refused e) when (e.Status == 404 && e.Message == "Not Found") { throw new Refused(404, "The server needs a newer Kuraboshi first. Open its page and choose Updates."); }
        }

        /// Download it, check it is complete, and start it. The app closes after this.
        public static async Task Install(Release release, Server server, string ip)
        {
            var data = await Get(server, ip, release.File, 300);
            if (Server.Hash(data) != release.Sha256) throw new InvalidDataException("The download is damaged, so it wasn't used.");
            var folder = Path.Combine(Store.Folder, "update");
            Directory.CreateDirectory(folder);
            var file = Path.Combine(folder, release.File);
            File.WriteAllBytes(file, data);
            Process.Start(new ProcessStartInfo(file, "/SILENT /SUPPRESSMSGBOXES /NORESTART") { UseShellExecute = true });
        }
    }
}
