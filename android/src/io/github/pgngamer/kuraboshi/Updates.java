package io.github.pgngamer.kuraboshi;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

import javax.net.ssl.HttpsURLConnection;

/**
 * New versions of this app, from the same releases as the server's. A new version is
 * only used when it is complete, newer, and signed with the same key as this one.
 */
public final class Updates extends BroadcastReceiver {
    static final int NOTE = 98;
    static final long HALF_DAY = 12 * 3600_000L;

    /** Something to tell the person, not a fault in the program. */
    static final class Trouble extends IOException { Trouble(String text) { super(text); } }

    static final class Found { long code, size; String version, file, sha256; }

    // idle, looking, newest, found, loading, asking (Android wants a yes), failed
    static volatile String state = "idle", error = "";
    static volatile int percent;
    static volatile Found found;
    static volatile Runnable changed;
    private static volatile boolean busy;

    private static void now(String next) {
        state = next;
        Runnable r = changed;
        if (r != null) r.run();
    }

    static PackageInfo me(Context c, int flags) {
        try { return c.getPackageManager().getPackageInfo(c.getPackageName(), flags); }
        catch (PackageManager.NameNotFoundException e) { throw new IllegalStateException(e); }
    }

    static String json(Context c) {
        try {
            Found f = found;
            return new JSONObject().put("version", me(c, 0).versionName).put("state", state).put("error", error).put("percent", percent)
                    .put("next", f == null ? JSONObject.NULL : f.version).put("auto", new Store(c).on("updates")).put("looked", new Store(c).prefs.getLong("looked", 0) / 1000).toString();
        } catch (JSONException e) { throw new IllegalStateException(e); }
    }

    private static HttpURLConnection open(String url) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        if (!(c instanceof HttpsURLConnection)) throw new Trouble("The update address isn't safe.");
        c.setConnectTimeout(15000);
        c.setReadTimeout(30000);
        c.setUseCaches(false);
        if (c.getResponseCode() != 200) throw new Trouble("The update server answered with " + c.getResponseCode() + ".");
        return c;
    }

    /** The newer version, or null when this is the newest. */
    private static Found ask(Context c) throws IOException {
        ByteArrayOutputStream all = new ByteArrayOutputStream();
        try (InputStream in = open(c.getString(R.string.update_source) + "android.json").getInputStream()) {
            byte[] part = new byte[4096];
            for (int n; (n = in.read(part)) > 0 && all.size() < 65536; ) all.write(part, 0, n);
        }
        Found f = new Found();
        try {
            JSONObject o = new JSONObject(all.toString("UTF-8"));
            f.version = o.getString("version");
            f.code = o.getLong("code");
            f.size = o.getLong("size");
            f.file = o.getString("file");
            f.sha256 = o.getString("sha256");
        } catch (JSONException e) { throw new Trouble("The update server's answer couldn't be read."); }
        if (!f.version.matches("[0-9.]{1,20}") || !f.file.matches("[A-Za-z0-9._-]+\\.apk") || !f.sha256.matches("[0-9a-f]{64}") || f.size <= 0 || f.size > 200_000_000)
            throw new Trouble("The update server's answer couldn't be read.");
        new Store(c).prefs.edit().putLong("looked", System.currentTimeMillis()).apply();
        return f.code > me(c, 0).getLongVersionCode() ? f : null;
    }

    /** Opening the app looks as well, but not every time. */
    static boolean due(Context c) { return found == null && Math.abs(System.currentTimeMillis() - new Store(c).prefs.getLong("looked", 0)) > 3600_000L; }

    /** Someone pressed Install. Android ends the app when it is allowed to install, so this is remembered. */
    static void wanted(Context c, boolean yes) { new Store(c).prefs.edit().putLong("wanted", yes ? System.currentTimeMillis() : 0).commit(); }

    /** Back from allowing it: go on with what was asked for. */
    static boolean goOn(Context c) {
        long asked = new Store(c).prefs.getLong("wanted", 0);
        return !busy && !state.equals("asking") && Math.abs(System.currentTimeMillis() - asked) < 10 * 60_000L && c.getPackageManager().canRequestPackageInstalls();
    }

    /** Look for a new version, and install it when asked to. Waits until that is done. */
    static void go(Context context, boolean install) {
        Context c = context.getApplicationContext();
        synchronized (Updates.class) {
            if (busy) return;
            busy = true;
        }
        try {
            error = "";
            now("looking");
            found = ask(c);
            if (found == null) { wanted(c, false); now("newest"); return; }
            if (!install) { now("found"); return; }
            percent = 0;
            now("loading");
            File file = load(c, found);
            check(c, file, found);
            hand(c, file, found);
        } catch (Trouble e) { wanted(c, false); error = e.getMessage(); now("failed"); }
        catch (IOException | RuntimeException e) {
            android.util.Log.w("Kuraboshi", "update", e);
            wanted(c, false);
            error = found == null ? "The update server can't be reached right now." : "The new version couldn't be downloaded. Try again later.";
            now("failed");
        } finally { busy = false; }
    }

    private static File load(Context c, Found f) throws IOException {
        File file = new File(c.getCacheDir(), "update.apk");
        MessageDigest sum;
        try { sum = MessageDigest.getInstance("SHA-256"); } catch (GeneralSecurityException e) { throw new IllegalStateException(e); }
        long got = 0;
        try (InputStream in = open(c.getString(R.string.update_source) + f.file).getInputStream(); OutputStream out = new FileOutputStream(file)) {
            byte[] part = new byte[1 << 16];
            for (int n; (n = in.read(part)) > 0; ) {
                got += n;
                if (got > f.size) break;
                sum.update(part, 0, n);
                out.write(part, 0, n);
                percent = (int) (100 * got / f.size);
            }
        }
        StringBuilder hex = new StringBuilder();
        for (byte b : sum.digest()) hex.append(String.format(Locale.ROOT, "%02x", b));
        if (got != f.size || !hex.toString().equals(f.sha256)) { file.delete(); throw new Trouble("The download is damaged, so it wasn't used."); }
        return file;
    }

    private static Set<Signature> signers(PackageInfo p) {
        return p == null || p.signingInfo == null || p.signingInfo.getApkContentsSigners() == null ? new HashSet<>() : new HashSet<>(Arrays.asList(p.signingInfo.getApkContentsSigners()));
    }

    /** Android checks the key again itself. Looking first means a clear answer, and no question for the person. */
    private static void check(Context c, File file, Found f) throws IOException {
        PackageInfo p = c.getPackageManager().getPackageArchiveInfo(file.getPath(), PackageManager.GET_SIGNING_CERTIFICATES);
        PackageInfo mine = me(c, PackageManager.GET_SIGNING_CERTIFICATES);
        boolean good = p != null && c.getPackageName().equals(p.packageName) && p.getLongVersionCode() == f.code && p.getLongVersionCode() > mine.getLongVersionCode()
                && !signers(mine).isEmpty() && signers(mine).equals(signers(p));
        if (!good) { file.delete(); throw new Trouble("The new version isn't signed with Kuraboshi's key, so it wasn't used."); }
    }

    /** Hands it to Android. That ends this program when it goes through. */
    private static void hand(Context c, File file, Found f) throws IOException {
        PackageInstaller installer = c.getPackageManager().getPackageInstaller();
        for (PackageInstaller.SessionInfo old : installer.getMySessions()) try { installer.abandonSession(old.getSessionId()); } catch (RuntimeException e) { /* already gone */ }
        PackageInstaller.SessionParams p = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        p.setAppPackageName(c.getPackageName());
        p.setSize(file.length());
        if (Build.VERSION.SDK_INT >= 31) p.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
        int id = installer.createSession(p);
        try (PackageInstaller.Session s = installer.openSession(id)) {
            try (InputStream in = new FileInputStream(file); OutputStream out = s.openWrite("app", 0, file.length())) {
                byte[] part = new byte[1 << 16];
                for (int n; (n = in.read(part)) > 0; ) out.write(part, 0, n);
                s.fsync(out);
            }
            Intent back = new Intent(c, Updates.class).setAction("installed").putExtra("next", f.version);
            // Android writes its answer into this one, so it has to be changeable. It can only reach this app.
            s.commit(PendingIntent.getBroadcast(c, id, back, PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0)).getIntentSender());
        } finally { file.delete(); }
        now("asking");
    }

    @Override public void onReceive(Context c, Intent i) {
        if (Intent.ACTION_MY_PACKAGE_REPLACED.equals(i.getAction())) {      // the new version starts here
            c.getSystemService(NotificationManager.class).cancel(NOTE);
            wanted(c, false);
            Jobs.arrange(c);
            return;
        }
        if (!"installed".equals(i.getAction())) return;
        int status = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            @SuppressWarnings("deprecation") Intent ask = i.getParcelableExtra(Intent.EXTRA_INTENT);
            now("asking");
            if (ask == null) return;
            ask.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            if (MainActivity.visible) c.startActivity(ask);
            else note(c, i.getStringExtra("next"), ask);
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {      // the person said no
            if (state.equals("asking")) wanted(c, false);
            now("found");
        }
        else if (status != PackageInstaller.STATUS_SUCCESS) {
            android.util.Log.w("Kuraboshi", "installing: " + status + " " + i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE));
            wanted(c, false);
            error = status == PackageInstaller.STATUS_FAILURE_STORAGE ? "There isn't enough room on the phone for the new version."
                    : status == PackageInstaller.STATUS_FAILURE_BLOCKED ? "This phone doesn't allow Kuraboshi to install its new version." : "Android couldn't install the new version.";
            now("failed");
        }
    }

    /** Told once for each version, when Android wants a yes and nobody is looking. */
    private static void note(Context c, String version, Intent ask) {
        Store store = new Store(c);
        if (version == null || version.equals(store.get("told"))) return;
        store.set("told", version);
        NotificationManager notes = c.getSystemService(NotificationManager.class);
        notes.createNotificationChannel(new NotificationChannel("updates", "New versions of the app", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(c, 1, ask, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        notes.notify(NOTE, new Notification.Builder(c, "updates").setSmallIcon(R.drawable.note).setColor(0xFF8AB8FF).setContentTitle("Kuraboshi " + version + " is ready")
                .setContentText("Tap to install it.").setContentIntent(open).setAutoCancel(true).build());
    }
}
