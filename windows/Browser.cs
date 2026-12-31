using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;

namespace Kuraboshi
{
    /// Starts Microsoft's WebView2, which draws the server panel. PCs can have broken or
    /// mismatched pieces of it, so this picks each piece itself and checks that it fits.
    public static class Browser
    {
        /// No WebView2 on this PC works. Details says what was found, for a report.
        public class Broken : Exception { public Broken(string details, Exception why) : base(details, why) { } }

        static string Kind
        {
            get
            {
                var a = RuntimeInformation.ProcessArchitecture;
                return a == Architecture.Arm64 ? "arm64" : a == Architecture.X86 ? "x86" : "x64";
            }
        }

        /// Which kind of processor a program file is for, read from the file itself.
        public static string KindOf(string file)
        {
            try
            {
                using (var f = new BinaryReader(File.Open(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)))
                {
                    if (f.ReadUInt16() != 0x5A4D) return "damaged";
                    f.BaseStream.Position = 0x3C;
                    f.BaseStream.Position = f.ReadUInt32();
                    if (f.ReadUInt32() != 0x4550) return "damaged";
                    var m = f.ReadUInt16();
                    return m == 0x8664 ? "x64" : m == 0x14C ? "x86" : m == 0xAA64 ? "arm64" : "unknown";
                }
            }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { return e is FileNotFoundException || e is DirectoryNotFoundException ? "missing" : "damaged"; }
        }

        static bool loaderSet;
        static string LoaderFolder { get { return Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtimes", "win-" + Kind, "native"); } }

        /// Use the loader that came with this app and suits it, never one that another program left somewhere.
        static void SetLoader()
        {
            if (loaderSet) return;
            if (KindOf(Path.Combine(LoaderFolder, "WebView2Loader.dll")) == Kind) CoreWebView2Environment.SetLoaderDllFolderPath(LoaderFolder);
            loaderSet = true;
        }

        static IEnumerable<string> Installed()
        {
            var places = new[] { Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.ProgramFiles, Environment.SpecialFolder.LocalApplicationData };
            foreach (var root in places.Select(p => Path.Combine(Environment.GetFolderPath(p), "Microsoft", "EdgeWebView", "Application")).Distinct())
            {
                string[] found;
                try { found = Directory.Exists(root) ? Directory.GetDirectories(root) : new string[0]; }
                catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { continue; }
                Version v;
                foreach (var folder in found.Where(f => Version.TryParse(Path.GetFileName(f), out v)).OrderByDescending(f => Version.Parse(Path.GetFileName(f)))) yield return folder;
            }
        }

        static string Part(string folder) { return KindOf(Path.Combine(folder, "EBWebView", Kind, "EmbeddedBrowserWebView.dll")); }

        /// WebView2RuntimeNotFoundException when there is none at all.
        public static async Task<CoreWebView2Environment> Start(string data)
        {
            Exception first;
            try
            {
                SetLoader();
                CoreWebView2Environment.GetAvailableBrowserVersionString();
                return await CoreWebView2Environment.CreateAsync(null, data);
            }
            catch (WebView2RuntimeNotFoundException) { throw; }
            catch (Exception e) { first = e; }

            App.Note(first);
            // The newest one doesn't start. Windows often keeps the one before it, too.
            foreach (var folder in Installed().Where(f => Part(f) == Kind))
            {
                try { return await CoreWebView2Environment.CreateAsync(folder, data + "-" + Path.GetFileName(folder)); }
                catch (Exception e) { App.Note(e); }
            }
            throw new Broken(Details(), first);
        }

        static string Details()
        {
            var t = new StringBuilder("Kuraboshi is " + Kind + ", Windows is " + RuntimeInformation.OSArchitecture + ". Its loader is " + KindOf(Path.Combine(LoaderFolder, "WebView2Loader.dll")) + ".");
            foreach (var folder in Installed()) t.Append(" WebView2 " + Path.GetFileName(folder) + " is " + Part(folder) + ".");
            return t.ToString();
        }
    }
}
