using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32;

namespace Kuraboshi
{
    /// Windows' own network drives. Everything here can take a while, so it is
    /// never called from the part of the program that draws the window.
    public static class Drives
    {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct Resource { public int Scope, Type, DisplayType, Usage; public string LocalName, RemoteName, Comment, Provider; }

        [DllImport("mpr.dll", CharSet = CharSet.Unicode)] static extern int WNetAddConnection2(ref Resource what, string password, string user, int flags);
        [DllImport("mpr.dll", CharSet = CharSet.Unicode)] static extern int WNetCancelConnection2(string name, int flags, bool force);
        [DllImport("mpr.dll", CharSet = CharSet.Unicode)] static extern int WNetGetConnection(string local, StringBuilder remote, ref int length);

        public const int Fine = 0, NotConnected = 2250, OtherName = 1219, OpenFiles = 2401, InUse = 2404;
        const int Temporary = 4, Disk = 1;

        /// Where a letter goes now, or null.
        public static string Target(string letter)
        {
            var size = 1024;
            var text = new StringBuilder(size);
            return WNetGetConnection(letter + ":", text, ref size) == Fine ? text.ToString() : null;
        }

        public static bool Taken(string letter)
        {
            return Target(letter) != null || DriveInfo.GetDrives().Any(d => d.Name.StartsWith(letter, StringComparison.OrdinalIgnoreCase));
        }

        public static string FreeLetter(IEnumerable<string> notThese)
        {
            var skip = new HashSet<string>(notThese);
            return "KLMNOPQRSTUVWXYZJIHGFED".Select(c => c.ToString()).FirstOrDefault(l => !skip.Contains(l) && !Taken(l));
        }

        public static int Connect(string letter, string ip, string key, string label, string user, string password)
        {
            var remote = @"\\" + ip + @"\" + key;
            Label(ip, key, label);
            var what = new Resource { Type = Disk, LocalName = letter + ":", RemoteName = remote };
            // Not remembered by Windows: this app connects them again at every sign-in,
            // to whichever address works then.
            var result = WNetAddConnection2(ref what, password, @"KURABOSHI\" + user, Temporary);
            if (result != OtherName) return result;
            WNetCancelConnection2(@"\\" + ip + @"\IPC$", 0, true);
            WNetCancelConnection2(remote, 0, true);
            return WNetAddConnection2(ref what, password, @"KURABOSHI\" + user, Temporary);
        }

        public static int Disconnect(string letter, bool force)
        {
            var result = WNetCancelConnection2(letter + ":", 0, force);
            return result == NotConnected ? Fine : result;
        }

        /// So File Explorer says "Plex (K:)" and not the server's address.
        static void Label(string ip, string key, string label)
        {
            try
            {
                using (var at = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Explorer\MountPoints2\##" + ip + "#" + key))
                    at.SetValue("_LabelFromReg", label);
            }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException || e is System.Security.SecurityException) { }
        }

        public static string Explain(int code) { return Words(code) + (code == 5 || code == 85 || code == OpenFiles || code == InUse ? "" : " (Windows error " + code + ")"); }

        static string Words(int code)
        {
            switch (code)
            {
                case 5: return "The server didn't allow it. Ask the owner to check your drive access.";
                case 85: return "That letter is used by something else. Pick another one.";
                case 86: case 1326: return "The server didn't accept this PC's drive password.";
                case 53: case 64: case 67: case 1203: case 1231: case 1232: return "The server didn't answer. It is tried again every few seconds.";
                case OtherName: return "Windows is already connected to this server under another name. Sign out of Windows and in again.";
                case OpenFiles: case InUse: return "Something on this drive is still open. Close it, then try again.";
                default: return "Windows couldn't do it: " + new System.ComponentModel.Win32Exception(code).Message;
            }
        }
    }
}
