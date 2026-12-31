using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Threading;

namespace Kuraboshi
{
    public enum Link { NotSetUp, Looking, Home, Away, Offline, WrongServer, Removed, HomeOnly }

    public class DriveNow { public string Key, Name, Letter, Problem; public bool Edit, On, Connected; }

    /// Finds the server, at home first and then through Tailscale, and keeps the
    /// network drives pointed at whichever address works.
    public class Engine
    {
        public readonly Store Store;
        public readonly Server Server;
        public Link Link { get; private set; }
        public string Ip { get; private set; }
        public ServerInfo Info { get; private set; }
        public HashSet<string> Working { get; private set; } = new HashSet<string>();
        public List<DriveNow> List { get; private set; } = new List<DriveNow>();
        public string DriveProblem { get; private set; }
        public event Action Changed;

        readonly SemaphoreSlim one = new SemaphoreSlim(1, 1);
        readonly DispatcherTimer timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(15) };
        readonly Dispatcher window;
        // One slow answer during a big copy means nothing. Only what keeps being so counts.
        const int Sure = 3;
        int missed, off;
        readonly Dictionary<string, int> gone = new Dictionary<string, int>(), dead = new Dictionary<string, int>(), idle = new Dictionary<string, int>();

        public Engine(Store store, Dispatcher window)
        {
            Store = store;
            Server = new Server(store);
            this.window = window;
            Link = store.Connected ? Link.Looking : Link.NotSetUp;
            timer.Tick += async (s, e) => await Refresh();
            NetworkChange.NetworkAddressChanged += (s, e) => window.BeginInvoke(new Action(async () => await Refresh()));
            Microsoft.Win32.SystemEvents.PowerModeChanged += (s, e) =>
            {
                if (e.Mode == Microsoft.Win32.PowerModes.Resume) window.BeginInvoke(new Action(async () => await Refresh()));
            };
        }

        public async Task Start() { timer.Start(); await Refresh(); }

        void Tell() { if (Changed != null) Changed(); }

        public static bool IsAway(string ip)
        {
            IPAddress address;
            if (!IPAddress.TryParse(ip ?? "", out address)) return false;
            var b = address.GetAddressBytes();
            return b.Length == 4 && b[0] == 100 && b[1] >= 64 && b[1] < 128;
        }

        /// Look for the server and put the drives right. A second call while one is busy is skipped.
        public async Task Refresh(bool wait = false)
        {
            if (!await one.WaitAsync(wait ? -1 : 0)) return;
            try
            {
                await Look();
                if (Link == Link.Home || Link == Link.Away) await PutDrivesRight();
                if (Link == Link.Removed) foreach (var choice in Store.Drives) await Drop(choice, true);
            }
            catch (Exception e) when (e is NoAnswer || e is WrongServer || e is Refused) { DriveProblem = e.Message; }
            catch (Exception e) { App.Note(e); DriveProblem = e.Message; }
            finally { one.Release(); Tell(); }
        }

        async Task Look()
        {
            if (!Store.Connected) { Link = Link.NotSetUp; Ip = null; Info = null; return; }
            var tries = new List<string>();
            tries.AddRange(await Server.Find(Store.Host));
            if (Store.HomeIp != null) tries.Add(Store.HomeIp);
            if (Store.AwayIp != null) tries.Add(Store.AwayIp);
            tries = tries.Distinct().OrderBy(a => a == Store.AwayIp || IsAway(a) ? 1 : 0).ToList();
            var asked = tries.Select(a => Try(a)).ToList();
            await Task.WhenAll(asked);
            var answers = asked.Select(t => t.Result).ToList();
            Working = new HashSet<string>(answers.Where(a => a.Info != null).Select(a => a.Ip));
            var best = answers.FirstOrDefault(a => a.Info != null);
            var last = Ip == null ? null : answers.FirstOrDefault(a => a.Ip == Ip);
            if (Ip != null && Info != null && best != null && best.Ip == Ip) missed = 0;
            else if (Ip != null && Info != null && (last == null || (last.Info == null && last.Link == Link.Offline)) && missed < Sure - 1 && await Server.SharingAnswers(Ip))
            {
                // The server is only too busy to answer: its drives still work, so stay with it.
                missed++;
                Working.Add(Ip);
                return;
            }
            missed = 0;
            if (best == null)
            {
                Ip = null;
                Link = answers.Any(a => a.Link == Link.Removed) ? Link.Removed : answers.Any(a => a.Link == Link.HomeOnly) ? Link.HomeOnly
                    : answers.Any(a => a.Link == Link.WrongServer) ? Link.WrongServer : Link.Offline;
                foreach (var d in List) d.Connected = false;
                return;
            }
            Ip = best.Ip;
            Info = best.Info;
            var away = Ip == Store.AwayIp || IsAway(Ip);
            Link = away ? Link.Away : Link.Home;
            var before = Store.HomeIp + Store.AwayIp + Store.AwayName;
            if (!away) Store.HomeIp = Ip;
            if (Info.AwayIp != null) { Store.AwayIp = Info.AwayIp; Store.AwayName = Info.AwayName; }
            if (before != Store.HomeIp + Store.AwayIp + Store.AwayName) Store.Save();
        }

        class Answer { public string Ip; public ServerInfo Info; public Link Link = Link.Offline; }

        async Task<Answer> Try(string ip)
        {
            var answer = new Answer { Ip = ip };
            try { answer.Info = await Server.Me(ip); }
            catch (NoAnswer) { }
            catch (WrongServer) { answer.Link = Link.WrongServer; }
            catch (Refused e) { answer.Link = e.Status == 401 ? Link.Removed : e.Status == 403 ? Link.HomeOnly : Link.Offline; }
            return answer;
        }

        async Task PutDrivesRight()
        {
            // A drive this account may no longer open goes away.
            foreach (var here in Info.Drives) gone.Remove(here.Key);
            foreach (var old in Store.Drives.Where(c => Info.Drives.All(d => d.Key != c.Key)).ToList())
            {
                var times = Count(gone, old.Key);
                if (times < Sure || (await Drop(old, times > 2 * Sure) != null && times <= 2 * Sure)) continue;
                gone.Remove(old.Key);
                Store.Drives.Remove(old);
            }
            foreach (var d in Info.Drives.Where(d => Store.Drives.All(c => c.Key != d.Key)).ToList())
            {
                var used = Store.Drives.Select(c => c.Letter).ToList();
                var letter = await Task.Run(() => Drives.FreeLetter(used));
                Store.Drives.Add(new DriveChoice { Key = d.Key, Letter = letter, On = letter != null });
            }
            List = Info.Drives.Select(d =>
            {
                var choice = Store.Drives.First(c => c.Key == d.Key);
                var was = List.FirstOrDefault(l => l.Key == d.Key);
                return new DriveNow { Key = d.Key, Name = d.Name, Edit = d.Edit, Letter = choice.Letter, On = choice.On, Connected = was != null && was.Connected };
            }).ToList();
            Tell();

            DriveProblem = null;
            if (!Info.NetworkDrives)
            {
                DriveProblem = "Network drives are turned off on the server. The owner can turn them on in the server panel, under Devices.";
                off++;
                if (off >= Sure) foreach (var choice in Store.Drives) await Drop(choice, off > 2 * Sure);
                foreach (var d in List) d.Connected = false;
                Store.Save();
                return;
            }
            off = 0;
            if (!await Server.SharingAnswers(Ip))
            {
                DriveProblem = "The server answers, but file sharing doesn't get through on this network. Some networks block it.";
                foreach (var d in List) d.Connected = false;
                return;
            }
            var renewed = false;
            if (!Info.HasPassword || Store.SmbPassword == null) { await Server.NewDrivePassword(Ip); renewed = true; }

            foreach (var d in List)
            {
                var choice = Store.Drives.First(c => c.Key == d.Key);
                var wanted = @"\\" + Ip + @"\" + d.Key;
                var now = choice.Letter == null ? null : await Task.Run(() => Drives.Target(choice.Letter));
                if (!choice.On) { d.Connected = false; d.Problem = await Drop(choice, false); d.Connected = d.Problem != null; continue; }
                if (choice.Letter == null) { d.Problem = "Every letter is in use on this PC."; d.Connected = false; continue; }
                if (Same(now, wanted) && !renewed) { choice.Mapped = wanted; d.Connected = true; continue; }
                if (choice.Mapped != null)
                {
                    // Never pull a drive away in the middle of a copy: it only moves when nothing on it
                    // is open, unless the address it uses has been silent for a while.
                    var there = choice.Mapped.Split('\\')[2];
                    if (now == null || await Server.SharingAnswers(there)) dead.Remove(d.Key); else Count(dead, d.Key);
                    var silent = dead.ContainsKey(d.Key) && dead[d.Key] >= Sure;
                    var stuck = await Drop(choice, renewed || now == null || silent) != null;
                    // A folder window is enough to hold a drive back. At home that would leave every copy
                    // going the slow way, through Tailscale. Only a file that is open is worth waiting for.
                    if (stuck && Link == Link.Home && (there == Store.AwayIp || IsAway(there)))
                    {
                        if (await Server.FilesOpen(Ip, d.Key) == 0) stuck = Count(idle, d.Key) < 2 || await Drop(choice, true) != null; else idle.Remove(d.Key);
                        if (stuck) d.Problem = "This drive still goes through Tailscale, which is slower. It moves to your home network by itself once the files on it are closed.";
                    }
                    if (stuck) { d.Connected = true; continue; }
                    dead.Remove(d.Key);
                    idle.Remove(d.Key);
                }
                var password = Store.SmbPassword;
                var result = await Task.Run(() => Drives.Taken(choice.Letter) ? 85 : Drives.Connect(choice.Letter, Ip, d.Key, d.Name, Store.SmbUser, password));
                if ((result == 86 || result == 1326) && !renewed)
                {
                    await Server.NewDrivePassword(Ip);
                    renewed = true;
                    password = Store.SmbPassword;
                    result = await Task.Run(() => Drives.Connect(choice.Letter, Ip, d.Key, d.Name, Store.SmbUser, password));
                }
                d.Connected = result == Drives.Fine;
                d.Problem = d.Connected ? null : Drives.Explain(result);
                if (d.Connected) choice.Mapped = wanted;
                Tell();
            }
            Store.Save();
        }

        static int Count(Dictionary<string, int> of, string key)
        {
            int n;
            of.TryGetValue(key, out n);
            return of[key] = n + 1;
        }

        static bool Same(string a, string b) { return string.Equals(a, b, StringComparison.OrdinalIgnoreCase); }

        /// Take a drive away, but only if it is one that we connected.
        async Task<string> Drop(DriveChoice choice, bool force)
        {
            if (choice.Mapped == null || choice.Letter == null) return null;
            var letter = choice.Letter;
            var mapped = choice.Mapped;
            var result = await Task.Run(() => Same(Drives.Target(letter), mapped) ? Drives.Disconnect(letter, force) : Drives.Fine);
            if (result != Drives.Fine) return Drives.Explain(result);
            choice.Mapped = null;
            return null;
        }

        /// Turn a drive on or off, or give it another letter.
        public async Task<string> Choose(string key, bool on, string letter)
        {
            string problem = null;
            await one.WaitAsync();
            try
            {
                var choice = Store.Drives.FirstOrDefault(c => c.Key == key);
                if (choice == null) return null;
                if (!on || letter != choice.Letter) problem = await Drop(choice, false);
                if (problem == null) { choice.On = on; choice.Letter = letter; Store.Save(); }
            }
            finally { one.Release(); }
            if (problem == null) await Refresh(true); else Tell();
            return problem;
        }

        public async Task Pair(string host, string name, string password)
        {
            await one.WaitAsync();
            try { await Server.Pair(host, name, password); Link = Link.Looking; }
            finally { one.Release(); }
            await Refresh(true);
        }

        /// Sign this PC out: drives go, the key stops working, and nothing is remembered.
        public async Task Leave()
        {
            await one.WaitAsync();
            try
            {
                foreach (var choice in Store.Drives) await Drop(choice, true);
                foreach (var ip in new[] { Ip, Store.HomeIp, Store.AwayIp }.Where(a => a != null).Distinct())
                {
                    try { await Server.Leave(ip); break; }
                    catch (Exception e) when (e is NoAnswer || e is WrongServer || e is Refused) { }
                }
                Store.Forget();
                List = new List<DriveNow>();
                Link = Link.NotSetUp;
                Ip = null; Info = null; DriveProblem = null;
            }
            finally { one.Release(); Tell(); }
        }
    }
}
