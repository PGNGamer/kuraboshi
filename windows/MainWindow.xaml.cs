using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using Microsoft.Web.WebView2.Core;

namespace Kuraboshi
{
    /// One drive on the page.
    public class DriveRow : INotifyPropertyChanged
    {
        public event PropertyChangedEventHandler PropertyChanged;
        readonly Func<DriveRow, bool, string, Task> choose;
        string name, letter, problem; bool on, connected, edit, busy;
        public string Key { get; private set; }
        public ObservableCollection<string> Letters { get; private set; } = new ObservableCollection<string>();

        public DriveRow(string key, Func<DriveRow, bool, string, Task> choose) { Key = key; this.choose = choose; }

        public string Name { get { return name; } }
        public bool Connected { get { return connected; } }
        public string Problem { get { return problem; } }
        public Visibility ProblemShown { get { return string.IsNullOrEmpty(problem) ? Visibility.Collapsed : Visibility.Visible; } }
        public string Status { get { return (edit ? "View and edit" : "View only") + ", " + (busy ? "working on it" : connected ? "connected" : on ? "not connected" : "turned off"); } }
        public string StatusId { get { return "Status-" + Key; } }
        public string OpenName { get { return "Open " + name; } }
        public string LetterName { get { return "Letter for " + name; } }
        public string SwitchName { get { return "Connect " + name; } }

        public string Letter { get { return letter == null ? null : letter + ":"; } set { if (value != null && value != Letter) Ask(on, value.Substring(0, 1)); } }
        public bool On { get { return on; } set { if (value != on) Ask(value, letter); } }

        async void Ask(bool wantOn, string wantLetter)
        {
            on = wantOn; letter = wantLetter; busy = true; Tell();
            try { await choose(this, wantOn, wantLetter); }
            catch (Exception e) { App.Note(e); }
            finally { busy = false; Tell(); }
        }

        public void Take(DriveNow d)
        {
            name = d.Name; edit = d.Edit; problem = d.Problem;
            if (!busy) { connected = d.Connected; on = d.On; letter = d.Letter; }
            if (letter != null && !Letters.Contains(letter + ":")) Letters.Add(letter + ":");
            Tell();
        }

        public void Fill(IEnumerable<string> free)
        {
            var wanted = free.Concat(letter == null ? new string[0] : new[] { letter + ":" }).Distinct().OrderBy(l => l).ToList();
            foreach (var gone in Letters.Except(wanted).ToList()) Letters.Remove(gone);
            for (var i = 0; i < wanted.Count; i++) if (!Letters.Contains(wanted[i])) Letters.Insert(Math.Min(i, Letters.Count), wanted[i]);
        }

        void Tell() { if (PropertyChanged != null) PropertyChanged(this, new PropertyChangedEventArgs(null)); }
    }

    public partial class MainWindow : Window
    {
        readonly Engine engine;
        readonly ObservableCollection<DriveRow> rows = new ObservableCollection<DriveRow>();
        string page, panelIp;
        bool webReady, webBusy, armed;
        DateTime signedIn;
        TailscaleState tailscale;
        Updater.Release release;

        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int what, ref int value, int size);

        public MainWindow(Engine engine)
        {
            this.engine = engine;
            InitializeComponent();
            Rows.ItemsSource = rows;
            Width = Math.Min(Width, SystemParameters.WorkArea.Width - 40);
            Height = Math.Min(Height, SystemParameters.WorkArea.Height - 40);
            SourceInitialized += (s, e) => { var dark = 1; DwmSetWindowAttribute(new WindowInteropHelper(this).Handle, 20, ref dark, 4); };
            engine.Changed += Draw;
            UpdateText.Text = "You have version " + Updater.Now + ".";
            Go(engine.Store.Connected ? "drives" : "connect");
            Draw();
        }

        protected override void OnClosing(CancelEventArgs e)
        {
            var app = (App)Application.Current;
            if (!app.Quitting && engine.Store.Connected) { e.Cancel = true; Hide(); app.HiddenToTray(); }
            base.OnClosing(e);
            if (!e.Cancel && !app.Quitting) app.Quit();
        }

        // ---- moving between pages ----
        void Tab_Checked(object sender, RoutedEventArgs e) { Go((string)((FrameworkElement)sender).Tag); }

        public void Go(string to)
        {
            if (!engine.Store.Connected) to = "connect";
            if (page == to) return;
            page = to;
            armed = false;
            LeaveButton.Content = "Disconnect this PC";
            foreach (var p in new[] { Tuple.Create("connect", (UIElement)PageConnect), Tuple.Create("drives", (UIElement)PageDrives), Tuple.Create("panel", (UIElement)PagePanel), Tuple.Create("away", (UIElement)PageAway), Tuple.Create("settings", (UIElement)PageSettings) })
                p.Item2.Visibility = p.Item1 == to ? Visibility.Visible : Visibility.Collapsed;
            TopRow.Visibility = to == "connect" ? Visibility.Collapsed : Visibility.Visible;
            var tab = to == "drives" ? TabDrives : to == "panel" ? TabPanel : to == "away" ? TabAway : to == "settings" ? TabSettings : null;
            if (tab != null) tab.IsChecked = true;
            if (to == "panel") OpenPanel();
            if (to == "away") LookAway();
            if (to == "settings") StartUp.IsChecked = App.StartsWithWindows;
            if (to == "connect") { ConnectProblem.Visibility = Visibility.Collapsed; UserName.Focus(); }
        }

        public string Words(Link link)
        {
            switch (link)
            {
                case Link.Home: return "Connected at home";
                case Link.Away: return "Connected from outside";
                case Link.Looking: return "Looking for the server";
                case Link.Offline: return "Not connected";
                case Link.WrongServer: return "Different server";
                case Link.Removed: return "This PC was removed";
                case Link.HomeOnly: return "Only allowed at home";
                default: return "Not set up";
            }
        }

        void Draw()
        {
            if (!engine.Store.Connected) { if (page != "connect") Go("connect"); return; }
            if (page == "connect") Go("drives");
            var good = engine.Link == Link.Home || engine.Link == Link.Away;
            LinkText.Text = Words(engine.Link);
            LinkDot.Fill = (Brush)FindResource(good ? "Accent" : engine.Link == Link.Looking ? "Soft" : "Warn");

            foreach (var gone in rows.Where(r => engine.List.All(d => d.Key != r.Key)).ToList()) rows.Remove(gone);
            foreach (var d in engine.List)
            {
                var row = rows.FirstOrDefault(r => r.Key == d.Key);
                if (row == null) rows.Add(row = new DriveRow(d.Key, Choose));
                row.Take(d);
            }
            NoDrives.Visibility = good && engine.Info != null && engine.Info.Drives.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
            TrashNote.Visibility = rows.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

            var trouble = engine.Link == Link.Offline ? (engine.Store.AwayIp == null
                    ? "The server doesn't answer. If you're away from home, set up \"Away from home\" the next time you're there."
                    : "The server doesn't answer, at home or through Tailscale. It is tried again every few seconds.")
                : engine.Link == Link.WrongServer ? "Another server answered instead of yours, so nothing was sent to it. If you reinstalled Kuraboshi, disconnect this PC and connect it again."
                : engine.Link == Link.Removed ? "This PC was removed on the server, or your account changed. Connect it again to go on."
                : engine.Link == Link.HomeOnly ? "Your account can only be used at home. The owner can change that under Users."
                : good ? engine.DriveProblem : null;
            Trouble.Visibility = trouble == null ? Visibility.Collapsed : Visibility.Visible;
            TroubleText.Text = trouble ?? "";
            var again = engine.Link == Link.WrongServer || engine.Link == Link.Removed;
            TroubleButton.Visibility = again || engine.Link == Link.Offline ? Visibility.Visible : Visibility.Collapsed;
            TroubleButton.Content = again ? "Disconnect this PC" : "Try again now";

            AccountText.Text = "Signed in as " + engine.Store.User + " on " + engine.Store.Host + ". This PC is called " + engine.Store.Device + ".";
            if (page == "away") ShowAway();
            // The page only moves to another address when the one it uses stopped working.
            if (page == "panel" && good && !engine.Working.Contains(panelIp ?? "")) OpenPanel();
        }

        // ---- connecting for the first time ----
        async void Connect_Click(object sender, RoutedEventArgs e)
        {
            ConnectButton.IsEnabled = false;
            ConnectButton.Content = "Connecting";
            ConnectProblem.Visibility = Visibility.Collapsed;
            try
            {
                await engine.Pair(Host.Text, UserName.Text, Password.Password);
                Password.Clear();
                App.StartsWithWindows = true;
                page = null;
                Go("drives");
            }
            catch (Exception x) when (x is Refused || x is NoAnswer || x is WrongServer)
            {
                ConnectProblem.Text = x.Message;
                ConnectProblem.Visibility = Visibility.Visible;
            }
            finally { ConnectButton.IsEnabled = true; ConnectButton.Content = "Connect"; }
        }

        // ---- drives ----
        async Task Choose(DriveRow row, bool on, string letter) { await engine.Choose(row.Key, on, letter); }

        void Explore_Click(object sender, RoutedEventArgs e)
        {
            var row = (DriveRow)((FrameworkElement)sender).DataContext;
            if (row.Letter != null) App.Explore(row.Letter.Substring(0, 1));
        }

        async void Letters_Opened(object sender, EventArgs e)
        {
            var row = (DriveRow)((FrameworkElement)sender).DataContext;
            var ours = engine.Store.Drives.Where(c => c.Key != row.Key).Select(c => c.Letter).ToList();
            var free = await Task.Run(() => "DEFGHIJKLMNOPQRSTUVWXYZ".Select(c => c.ToString()).Where(l => !ours.Contains(l) && !Drives.Taken(l)).Select(l => l + ":").ToList());
            row.Fill(free);
        }

        async void Trouble_Click(object sender, RoutedEventArgs e)
        {
            TroubleButton.IsEnabled = false;
            if (engine.Link == Link.Offline) await engine.Refresh(true); else await LeavePc();
            TroubleButton.IsEnabled = true;
        }

        // ---- the server's own page ----
        void Say(string title, string text, bool get, bool outside)
        {
            WebTitle.Text = title;
            WebText.Text = text;
            WebGet.Visibility = get ? Visibility.Visible : Visibility.Collapsed;
            WebOut.Visibility = outside ? Visibility.Visible : Visibility.Collapsed;
            WebNote.Visibility = Visibility.Visible;
            Web.Visibility = Visibility.Collapsed;
        }

        async void OpenPanel()
        {
            if (webBusy) return;
            if (engine.Ip == null) { panelIp = null; Say("The server doesn't answer", "The panel opens by itself as soon as the server can be reached.", false, false); return; }
            if (panelIp != null && engine.Working.Contains(panelIp)) return;
            webBusy = true;
            var ip = engine.Ip;
            try
            {
                Say("Opening the server panel", "", false, false);
                if (!webReady)
                {
                    CoreWebView2Environment browser;
                    try { browser = await Browser.Start(Path.Combine(Store.Folder, "WebView")); }
                    catch (WebView2RuntimeNotFoundException)
                    {
                        Say("One part of Windows is missing", "The panel needs Microsoft's WebView2, which is on most PCs already. Install it and open this page again, or use your browser.", true, true);
                        return;
                    }
                    catch (Browser.Broken x)
                    {
                        App.Note(x);
                        Say("One part of Windows is damaged", "The panel needs Microsoft's WebView2, and the one on this PC doesn't start. To repair it, open Windows Settings, Apps, Installed apps, find Microsoft Edge WebView2 Runtime, and choose Modify, then Repair. Until then, use your browser.\n\n" + x.Message, false, true);
                        return;
                    }
                    await Web.EnsureCoreWebView2Async(browser);
                    var core = Web.CoreWebView2;
                    core.Settings.AreDevToolsEnabled = false;
                    core.Settings.IsPasswordAutosaveEnabled = false;
                    core.Settings.IsStatusBarEnabled = false;
                    // The server's certificate is its own, so Windows doesn't know it. Accept exactly
                    // the one we kept when this PC was connected, and nothing else.
                    core.ServerCertificateErrorDetected += (s, e) =>
                    {
                        using (X509Certificate2 seen = e.ServerCertificate.ToX509Certificate2())
                            e.Action = Server.Hash(seen.RawData) == engine.Store.CertHash ? CoreWebView2ServerCertificateErrorAction.AlwaysAllow : CoreWebView2ServerCertificateErrorAction.Cancel;
                    };
                    core.NavigationStarting += (s, e) => { if (!Ours(e.Uri)) { e.Cancel = true; Outside(e.Uri); } };
                    core.NewWindowRequested += (s, e) => { e.Handled = true; if (Ours(e.Uri)) core.Navigate(e.Uri); else Outside(e.Uri); };
                    core.NavigationCompleted += (s, e) =>
                    {
                        if (e.IsSuccess) { WebNote.Visibility = Visibility.Collapsed; Web.Visibility = Visibility.Visible; }
                        else if (e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled) { panelIp = null; Say("The panel didn't open", "The server stopped answering. It is tried again every few seconds.", false, true); }
                    };
                    // The page says so when it is signed out, for example after a month.
                    core.WebMessageReceived += (s, e) =>
                    {
                        if (!Ours(e.Source) || DateTime.UtcNow - signedIn < TimeSpan.FromMinutes(1)) return;
                        panelIp = null;
                        OpenPanel();
                    };
                    webReady = true;
                }
                var session = await engine.Server.PageSession(ip);
                var cookies = Web.CoreWebView2.CookieManager;
                var cookie = cookies.CreateCookie("kuraboshi", session, ip, "/");
                cookie.IsHttpOnly = true;
                cookie.IsSecure = true;
                cookie.SameSite = CoreWebView2CookieSameSiteKind.Strict;
                cookies.AddOrUpdateCookie(cookie);
                panelIp = ip;
                signedIn = DateTime.UtcNow;
                Web.Visibility = Visibility.Visible;      // it has to be shown once before it draws anything
                Web.CoreWebView2.Navigate("https://" + ip + "/");
            }
            catch (Exception x) when (x is NoAnswer || x is WrongServer || x is Refused) { panelIp = null; Say("The panel didn't open", x.Message, false, false); }
            catch (Exception x) { App.Note(x); panelIp = null; Say("The panel didn't open", x.Message, false, true); }
            finally { webBusy = false; }
        }

        bool Ours(string address) { Uri u; return Uri.TryCreate(address, UriKind.Absolute, out u) && u.Scheme == "https" && u.Host == (panelIp ?? "") && u.IsDefaultPort; }

        static void Outside(string address)
        {
            Uri u;
            if (Uri.TryCreate(address, UriKind.Absolute, out u) && u.Scheme == "https") Process.Start(new ProcessStartInfo(u.AbsoluteUri) { UseShellExecute = true });
        }

        void WebGet_Click(object sender, RoutedEventArgs e) { Outside("https://go.microsoft.com/fwlink/p/?LinkId=2124703"); }
        void WebOut_Click(object sender, RoutedEventArgs e) { if (engine.Ip != null) Outside("https://" + engine.Ip + "/"); }

        // ---- away from home ----
        async void LookAway() { ShowAway(); tailscale = await Tailscale.Look(); ShowAway(); }

        void ShowAway()
        {
            var info = engine.Info;
            var server = engine.Store.AwayIp != null;
            var allowed = info == null || info.AwayAllowed;
            AwayServerTitle.Text = "1. On the server: " + (server ? "ready" : "not set up yet");
            AwayServerText.Text = !server ? "The owner opens the server panel, chooses Devices, then Turn on away from home, and signs in to Tailscale once."
                : allowed ? "The server is on Tailscale as " + (engine.Store.AwayName ?? engine.Store.AwayIp) + "."
                : "The server is on Tailscale, but your account is only allowed at home. The owner can change that under Users.";
            AwayServerButton.Visibility = server ? Visibility.Collapsed : Visibility.Visible;
            AwayPcTitle.Text = "2. On this PC: " + (tailscale == TailscaleState.On ? "ready" : tailscale == TailscaleState.Missing ? "Tailscale isn't installed" : tailscale == TailscaleState.Off ? "Tailscale is turned off" : "sign in to Tailscale");
            AwayPcText.Text = tailscale == TailscaleState.On ? "Tailscale is running. Leave it on when you go out."
                : tailscale == TailscaleState.Missing ? "Install Tailscale and sign in with the same account as the server. Then come back to this page."
                : "Open Tailscale beside the clock and sign in with the same account as the server.";
            AwayPcButton.Content = tailscale == TailscaleState.Missing ? "Get Tailscale" : tailscale == TailscaleState.On ? "Look again" : "Open Tailscale";
            if (AwayTestText.Text == "") AwayTestText.Text = "Checks the way in from outside. You can do this at home too.";
            AwayTestButton.IsEnabled = server;
        }

        void AwayServer_Click(object sender, RoutedEventArgs e) { Go("panel"); }

        void AwayPc_Click(object sender, RoutedEventArgs e)
        {
            if (tailscale == TailscaleState.Missing) Outside("https://tailscale.com/download/windows");
            else if (tailscale != TailscaleState.On) Tailscale.Open();
            LookAway();
        }

        async void AwayTest_Click(object sender, RoutedEventArgs e)
        {
            AwayTestButton.IsEnabled = false;
            AwayTestText.Text = "Checking";
            var ip = engine.Store.AwayIp;
            try
            {
                await engine.Server.Me(ip, 10);
                AwayTestText.Text = await Server.SharingAnswers(ip) ? "It works. The panel and the network drives can both be reached from outside."
                    : "The server panel can be reached from outside, but the network drives can't. Check that they are turned on under Devices.";
            }
            catch (NoAnswer) { AwayTestText.Text = "The server didn't answer through Tailscale. Check that both are signed in to the same Tailscale account."; }
            catch (Exception x) when (x is WrongServer || x is Refused) { AwayTestText.Text = x.Message; }
            finally { AwayTestButton.IsEnabled = true; }
        }

        // ---- settings ----
        void StartUp_Click(object sender, RoutedEventArgs e) { App.StartsWithWindows = StartUp.IsChecked == true; }

        async void Update_Click(object sender, RoutedEventArgs e)
        {
            UpdateButton.IsEnabled = false;
            try
            {
                if (release != null)
                {
                    UpdateText.Text = "Downloading version " + release.Version + ".";
                    release = await Updater.Look(engine.Server, engine.Ip) ?? release;      // a newer one may be out since it was found
                    await Updater.Install(release, engine.Server, engine.Ip);
                    ((App)Application.Current).Quit();
                    return;
                }
                UpdateText.Text = "Looking for a new version.";
                release = await Updater.Look(engine.Server, engine.Ip);
                UpdateText.Text = release == null ? "You have version " + Updater.Now + ", the newest." : "Version " + release.Version + " is ready. The app closes for a moment while it installs.";
                UpdateButton.Content = release == null ? "Look for a new version" : "Install version " + release.Version;
            }
            catch (Exception x)
            {
                App.Note(x);
                UpdateText.Text = "That didn't work: " + x.Message;
            }
            finally { UpdateButton.IsEnabled = true; }
        }

        async void Leave_Click(object sender, RoutedEventArgs e)
        {
            if (!armed) { armed = true; LeaveButton.Content = "Yes, disconnect it"; return; }
            LeaveButton.IsEnabled = false;
            await LeavePc();
            LeaveButton.IsEnabled = true;
        }

        async Task LeavePc()
        {
            await engine.Leave();
            App.StartsWithWindows = false;
            panelIp = null;
            if (webReady) Web.CoreWebView2.CookieManager.DeleteAllCookies();
        }
    }
}
