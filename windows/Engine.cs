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
            foreach (var old in Store.Drives.Where(c => Info.Drives.All(d => d.Key != c.Key)).ToList())
            {
                await Drop(old, true);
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
                foreach (var choice in Store.Drives) await Drop(choice, true);
                foreach (var d in List) d.Connected = false;
                Store.Save();
                return;
            }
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
                    // The address it uses still works: only move it when nothing on it is open.
                    var working = !renewed && Working.Contains(choice.Mapped.Split('\\')[2]) && now != null;
                    if (await Drop(choice, !working) != null) { d.Connected = true; continue; }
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
