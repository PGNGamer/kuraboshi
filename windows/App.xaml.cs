using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Windows;
using System.Windows.Threading;
using Microsoft.Win32;
using Forms = System.Windows.Forms;

namespace Kuraboshi
{
    public partial class App : Application
    {
        const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        Mutex only;
        EventWaitHandle show;
        Forms.NotifyIcon tray;
        MainWindow window;
        public Engine Engine { get; private set; }
        public bool Quitting { get; private set; }

        protected override void OnStartup(StartupEventArgs e)
        {
            base.OnStartup(e);
            AppDomain.CurrentDomain.UnhandledException += (s, x) => Note(x.ExceptionObject as Exception);
            DispatcherUnhandledException += (s, x) => { Note(x.Exception); x.Handled = window != null; };
            if (e.Args.Contains("--goodbye")) { Goodbye(); return; }

            bool first;
            only = new Mutex(true, "Kuraboshi.App", out first);
            show = new EventWaitHandle(false, EventResetMode.AutoReset, "Kuraboshi.Show");
            if (!first) { show.Set(); Shutdown(); return; }

            var store = Store.Load();
            Engine = new Engine(store, Dispatcher);
            window = new MainWindow(Engine);
            MakeTray();
            ThreadPool.RegisterWaitForSingleObject(show, (s, late) => Dispatcher.BeginInvoke(new Action(() => Open(null))), null, -1, false);
            SessionEnding += (s, x) => Quitting = true;
            if (!e.Args.Contains("--tray") || !store.Connected) Open(null);
            var start = Engine.Start();
        }

        void MakeTray()
        {
            using (var icon = GetResourceStream(new Uri("pack://application:,,,/kuraboshi.ico")).Stream)
                tray = new Forms.NotifyIcon { Icon = new System.Drawing.Icon(icon, Forms.SystemInformation.SmallIconSize), Text = "Kuraboshi", Visible = true };
            tray.MouseClick += (s, x) => { if (x.Button == Forms.MouseButtons.Left) Open(null); };
            tray.ContextMenuStrip = new Forms.ContextMenuStrip();
            tray.ContextMenuStrip.Opening += (s, x) => { x.Cancel = false; FillMenu(); };
            FillMenu();
            Engine.Changed += () => tray.Text = "Kuraboshi: " + window.Words(Engine.Link).ToLowerInvariant();
        }

        void FillMenu()
        {
            var items = tray.ContextMenuStrip.Items;
            items.Clear();
            items.Add("Open Kuraboshi", null, (s, x) => Open(null));
            if (Engine.Store.Connected) items.Add("Server panel", null, (s, x) => Open("panel"));
            foreach (var d in Engine.List.Where(d => d.Connected))
            {
                var letter = d.Letter;
                items.Add("Open " + d.Name + " (" + letter + ":)", null, (s, x) => Explore(letter));
            }
            items.Add(new Forms.ToolStripSeparator());
            items.Add("Quit", null, (s, x) => Quit());
        }

        public static void Explore(string letter)
        {
            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("explorer.exe", letter + @":\") { UseShellExecute = false });
        }

        void Open(string page)
        {
            window.Show();
            if (window.WindowState == WindowState.Minimized) window.WindowState = WindowState.Normal;
            window.Activate();
            if (page != null) window.Go(page);
        }

        public void HiddenToTray()
        {
            if (Engine.Store.TrayTipShown) return;
            Engine.Store.TrayTipShown = true;
            Engine.Store.Save();
            tray.ShowBalloonTip(6000, "Kuraboshi is still running", "It keeps your network drives connected. Use this icon to open or quit it.", Forms.ToolTipIcon.None);
        }

        public void Quit()
        {
            Quitting = true;
            if (tray != null) { tray.Visible = false; tray.Dispose(); }
            Shutdown();
        }

        // ---- starting with Windows ----
        public static bool StartsWithWindows
        {
            get { using (var key = Registry.CurrentUser.OpenSubKey(RunKey)) return key != null && key.GetValue("Kuraboshi") != null; }
            set
            {
                using (var key = Registry.CurrentUser.CreateSubKey(RunKey))
                    if (value) key.SetValue("Kuraboshi", "\"" + System.Reflection.Assembly.GetExecutingAssembly().Location + "\" --tray");
                    else key.DeleteValue("Kuraboshi", false);
            }
        }

        /// Run while the app is being removed from the PC.
        async void Goodbye()
        {
            try
            {
                StartsWithWindows = false;
                var store = Store.Load();
                if (store.Connected) await new Engine(store, Dispatcher).Leave();
            }
            catch (Exception e) { Note(e); }
            Shutdown();
        }

        public static void Note(Exception e)
        {
            try
            {
                Directory.CreateDirectory(Store.Folder);
                var file = Path.Combine(Store.Folder, "problems.txt");
                if (File.Exists(file) && new FileInfo(file).Length > 200000) File.Delete(file);
                File.AppendAllText(file, DateTime.Now.ToString("s") + " " + e + Environment.NewLine + Environment.NewLine);
            }
            catch (Exception x) when (x is IOException || x is UnauthorizedAccessException) { }
        }
    }
}
