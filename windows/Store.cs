using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

namespace Kuraboshi
{
    /// What this PC remembers about one network drive.
    public class DriveChoice
    {
        public string Key { get; set; }
        public string Letter { get; set; }
        public bool On { get; set; }
        public string Mapped { get; set; }      // the address we connected it to, so we only ever remove our own
    }

    /// Settings of this Windows account. The two secrets are scrambled by Windows,
    /// so only this account on this PC can read them. The password is never kept.
    public class Store
    {
        public string Host { get; set; }
        public string HomeIp { get; set; }
        public string AwayIp { get; set; }
        public string AwayName { get; set; }
        public string CertHash { get; set; }
        public string User { get; set; }
        public string Device { get; set; }
        public string SmbUser { get; set; }
        public string KeyBox { get; set; }
        public string SmbBox { get; set; }
        public bool TrayTipShown { get; set; }
        public List<DriveChoice> Drives { get; set; } = new List<DriveChoice>();

        [ScriptIgnore] public bool Connected { get { return !string.IsNullOrEmpty(KeyBox) && !string.IsNullOrEmpty(CertHash); } }
        [ScriptIgnore] public string Key { get { return Open(KeyBox); } set { KeyBox = Close(value); } }
        [ScriptIgnore] public string SmbPassword { get { return Open(SmbBox); } set { SmbBox = Close(value); } }

        public static string Folder { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Kuraboshi"); } }
        static string FileName { get { return Path.Combine(Folder, "settings.json"); } }
        string saved;
        static readonly byte[] Salt = Encoding.UTF8.GetBytes("Kuraboshi for Windows");

        static string Close(string text)
        {
            return text == null ? null : Convert.ToBase64String(ProtectedData.Protect(Encoding.UTF8.GetBytes(text), Salt, DataProtectionScope.CurrentUser));
        }

        static string Open(string box)
        {
            if (string.IsNullOrEmpty(box)) return null;
            try { return Encoding.UTF8.GetString(ProtectedData.Unprotect(Convert.FromBase64String(box), Salt, DataProtectionScope.CurrentUser)); }
            catch (Exception e) when (e is CryptographicException || e is FormatException) { return null; }
        }

        public static Store Load()
        {
            try
            {
                var store = new JavaScriptSerializer().Deserialize<Store>(File.ReadAllText(FileName));
                if (store != null) { store.Drives = store.Drives ?? new List<DriveChoice>(); return store; }
            }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException || e is ArgumentException || e is InvalidOperationException) { }
            return new Store();
        }

        public void Save()
        {
            var text = new JavaScriptSerializer().Serialize(this);
            if (text == saved) return;
            Directory.CreateDirectory(Folder);
            var next = FileName + ".new";
            for (var tries = 0; ; tries++)
            {
                try
                {
                    File.WriteAllText(next, text);
                    if (File.Exists(FileName)) File.Replace(next, FileName, null); else File.Move(next, FileName);
                    saved = text;
                    return;
                }
                // A virus scanner or a backup can be reading it right now.
                catch (Exception e) when (tries < 10 && (e is IOException || e is UnauthorizedAccessException)) { System.Threading.Thread.Sleep(50); }
            }
        }

        public void Forget()
        {
            Host = HomeIp = AwayIp = AwayName = CertHash = User = Device = SmbUser = KeyBox = SmbBox = null;
            Drives.Clear();
            Save();
        }
    }
}
