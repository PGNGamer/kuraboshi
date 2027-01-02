using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Kuraboshi
{
    /// The server answered, and said no.
    public class Refused : Exception
    {
        public int Status;
        public Refused(int status, string text) : base(text) { Status = status; }
    }

    /// Nothing answered at that address.
    public class NoAnswer : Exception { public NoAnswer() : base("The server didn't answer.") { } }

    /// Something answered, but it isn't the server this PC was connected to.
    public class WrongServer : Exception { public WrongServer() : base("Another server answered at that address.") { } }

    public class SharedDrive { public string Key, Name; public bool Edit; }

    public class ServerInfo
    {
        public string User, AwayIp, AwayName, SmbUser, Version;
        public bool NetworkDrives, HasPassword, AwayAllowed;
        public List<SharedDrive> Drives = new List<SharedDrive>();
    }

    /// Talks to Kuraboshi. The server makes its own certificate, so on the first
    /// connection we keep its fingerprint, and from then on accept nothing else.
    public class Server
    {
        readonly Store store;
        public Server(Store store) { this.store = store; }

        public static string Hash(byte[] certificate)
        {
            using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(certificate)).Replace("-", "").ToLowerInvariant();
        }

        async Task<HttpResponseMessage> Send(string ip, HttpMethod method, string path, object body, bool signed, int seconds, string pin, Action<string> saw)
        {
            var wrong = false;
            var handler = new HttpClientHandler { UseProxy = false, UseCookies = false, AllowAutoRedirect = false };
            handler.ServerCertificateCustomValidationCallback = (m, certificate, chain, errors) =>
            {
                var hash = certificate == null ? "" : Hash(certificate.GetRawCertData());
                if (saw != null) saw(hash);
                wrong = pin != null && hash != pin;
                return !wrong && hash != "";
            };
            using (var client = new HttpClient(handler) { Timeout = Timeout.InfiniteTimeSpan })        // seconds decides
            using (var stop = new CancellationTokenSource(TimeSpan.FromSeconds(seconds)))
            using (var request = new HttpRequestMessage(method, "https://" + ip + path))
            {
                request.Headers.Add("X-Kuraboshi", "1");
                if (signed) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", store.Key);
                if (method != HttpMethod.Get) request.Content = new StringContent(new JavaScriptSerializer().Serialize(body ?? new object()), Encoding.UTF8, "application/json");
                try { return await client.SendAsync(request, stop.Token); }
                catch (Exception e) when (e is HttpRequestException || e is OperationCanceledException)
                {
                    if (wrong) throw new WrongServer();
                    throw new NoAnswer();
                }
            }
        }

        async Task<Dictionary<string, object>> Ask(string ip, HttpMethod method, string path, object body = null, bool signed = true, int seconds = 20)
        {
            using (var answer = await Send(ip, method, path, body, signed, seconds, store.CertHash, null)) return await Read(answer);
        }

        static async Task<Dictionary<string, object>> Read(HttpResponseMessage answer)
        {
            var text = await answer.Content.ReadAsStringAsync();
            Dictionary<string, object> found = null;
            try { found = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(text); } catch (Exception e) when (e is ArgumentException || e is InvalidOperationException) { }
            if (answer.IsSuccessStatusCode && found != null) return found;
            throw new Refused((int)answer.StatusCode, Text(found, "detail") ?? "The server had a problem (" + (int)answer.StatusCode + ").");
        }

        static string Text(Dictionary<string, object> from, string name) { object v; return from != null && from.TryGetValue(name, out v) ? v as string : null; }
        static bool Yes(Dictionary<string, object> from, string name) { object v; return from.TryGetValue(name, out v) && v is bool && (bool)v; }

        /// The numbers behind a name, so the page and the drives go to the same place.
        public static async Task<List<string>> Find(string host)
        {
            try
            {
                var look = Dns.GetHostAddressesAsync(host);
                if (await Task.WhenAny(look, Task.Delay(5000)) != look) return new List<string>();
                return (await look).Where(a => a.AddressFamily == AddressFamily.InterNetwork).Select(a => a.ToString()).Distinct().ToList();
            }
            catch (Exception e) when (e is SocketException || e is ArgumentException) { return new List<string>(); }
        }

        /// First connection: prove who you are once, and get a key for this PC.
        public async Task Pair(string typed, string name, string password)
        {
            var host = (typed ?? "").Trim();
            var at = host.IndexOf("://", StringComparison.Ordinal);
            if (at >= 0) host = host.Substring(at + 3);
            host = host.Split('/')[0].Split(':')[0].Trim();
            if (host == "" || Uri.CheckHostName(host) == UriHostNameType.Unknown) throw new Refused(400, "Type the server's address, such as kuraboshi.local or 192.168.1.50.");
            var addresses = await Find(host);
            if (addresses.Count == 0) throw new Refused(0, "\"" + host + "\" can't be found on this network. Try the number address shown on the server's own screen.");
            string ip = null, hash = null;
            foreach (var address in addresses)
            {
                try { using (await Send(address, HttpMethod.Get, "/api/state", null, false, 6, null, h => hash = h)) { } ip = address; break; }
                catch (NoAnswer) { }
            }
            if (ip == null) throw new Refused(0, "Nothing answered at " + host + ". Is the server on, and is this PC on the same network?");
            var device = Environment.MachineName;
            Dictionary<string, object> made;
            try
            {
                using (var answer = await Send(ip, HttpMethod.Post, "/api/devices/pair", new { name = name.Trim(), password, device }, false, 30, hash, null))
                {
                    if (answer.StatusCode == HttpStatusCode.NotFound || answer.StatusCode == HttpStatusCode.MethodNotAllowed)
                        throw new Refused(404, "This server needs Kuraboshi 0.5 or newer. Open its page, choose Updates, and install the newest version.");
                    made = await Read(answer);
                }
            }
            catch (NoAnswer) { throw new Refused(0, "The server stopped answering. Try again."); }
            store.Host = host;
            store.HomeIp = ip;
            store.CertHash = hash;
            store.User = name.Trim();
            store.Device = device;
            store.Key = Text(made, "token");
            store.SmbPassword = null;
            store.Save();
        }

        public async Task<ServerInfo> Me(string ip, int seconds = 10)
        {
            var a = await Ask(ip, HttpMethod.Get, "/api/devices/me", seconds: seconds);
            var info = new ServerInfo
            {
                User = Text(a, "user"), AwayIp = Text(a, "away_ip"), AwayName = Text(a, "away_name"), SmbUser = Text(a, "smb_user"), Version = Text(a, "version"),
                NetworkDrives = Yes(a, "network_drives"), HasPassword = Yes(a, "has_password"), AwayAllowed = Yes(a, "away_allowed")
            };
            object list;
            if (a.TryGetValue("drives", out list) && list is System.Collections.IEnumerable)
                foreach (var item in ((System.Collections.IEnumerable)list).OfType<Dictionary<string, object>>())
                    info.Drives.Add(new SharedDrive { Key = Text(item, "key"), Name = Text(item, "name"), Edit = Convert.ToInt32(item["mode"]) == 2 });
            return info;
        }

        /// A long random password for this PC's network drives only.
        public async Task NewDrivePassword(string ip)
        {
            var a = await Ask(ip, HttpMethod.Post, "/api/devices/drives", seconds: 60);
            store.SmbUser = Text(a, "user");
            store.SmbPassword = Text(a, "password");
            store.Save();
        }

        /// How many files this PC has open on one drive, or null when the server can't say.
        public async Task<int?> FilesOpen(string ip, string key)
        {
            try
            {
                var a = await Ask(ip, HttpMethod.Get, "/api/devices/open", seconds: 10);
                var files = a["files"] as Dictionary<string, object>;
                object n;
                return files == null ? (int?)null : files.TryGetValue(key, out n) ? Convert.ToInt32(n) : 0;
            }
            catch (Exception e) when (e is NoAnswer || e is Refused || e is KeyNotFoundException) { return null; }      // an older server
        }

        /// Signs the page inside the app in. Gives back the cookie's value.
        public async Task<string> PageSession(string ip)
        {
            using (var answer = await Send(ip, HttpMethod.Post, "/api/devices/session", null, true, 20, store.CertHash, null))
            {
                await Read(answer);
                IEnumerable<string> cookies;
                if (answer.Headers.TryGetValues("Set-Cookie", out cookies))
                    foreach (var cookie in cookies)
                        if (cookie.StartsWith("kuraboshi=", StringComparison.Ordinal)) return cookie.Split(';')[0].Substring("kuraboshi=".Length);
                throw new NoAnswer();
            }
        }

        /// A file the server hands out to its own devices.
        public async Task<byte[]> File(string ip, string path, int seconds)
        {
            using (var answer = await Send(ip, HttpMethod.Get, path, null, true, seconds, store.CertHash, null))
            {
                if (!answer.IsSuccessStatusCode) await Read(answer);
                return await answer.Content.ReadAsByteArrayAsync();
            }
        }

        public Task Leave(string ip) { return Ask(ip, HttpMethod.Post, "/api/devices/leave", seconds: 8); }

        /// Is file sharing reachable? Some networks block it while web pages work.
        public static async Task<bool> SharingAnswers(string ip)
        {
            using (var socket = new TcpClient())
            {
                var connect = socket.ConnectAsync(ip, 445);
                if (await Task.WhenAny(connect, Task.Delay(4000)) != connect)
                {
                    var ignored = connect.ContinueWith(t => t.Exception, TaskContinuationOptions.OnlyOnFaulted);
                    return false;
                }
                try { await connect; return true; } catch (SocketException) { return false; }
            }
        }
    }
}
