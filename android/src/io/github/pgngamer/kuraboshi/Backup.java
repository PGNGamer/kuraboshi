package io.github.pgngamer.kuraboshi;

import android.Manifest;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.net.ConnectivityManager;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Build;
import android.os.ParcelFileDescriptor;
import android.provider.MediaStore;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.FileInputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;

import javax.net.ssl.HttpsURLConnection;

/** Copies new photos and videos to the server, newest first. Only one runs at a time. */
final class Backup {
    private static Backup only;
    static synchronized Backup get(Context c) {
        if (only == null) only = new Backup(c.getApplicationContext());
        return only;
    }

    static final long PIECE = 32L << 20;

    final Context context;
    final Store store;
    final Server server;
    private final Done done;
    private Thread thread;
    private volatile boolean stop;
    volatile Runnable changed;
    volatile String status = "idle", name = "", error = "";
    volatile int finished, total, percent;
    private long told;
    /** What is being sent, and when something last went out. A lost Wi-Fi can leave it waiting for a very long time. */
    private volatile HttpsURLConnection sending;
    private volatile long moved;

    private Backup(Context c) {
        context = c;
        store = new Store(c);
        server = new Server(store);
        done = new Done(c);
    }

    /** Remembers what is on the server already, so the phone isn't asked to read it all again. */
    private static final class Done extends SQLiteOpenHelper {
        Done(Context c) { super(c, "backup.db", null, 1); }
        @Override public void onCreate(SQLiteDatabase db) { db.execSQL("create table done(id integer primary key, size integer not null)"); }
        @Override public void onUpgrade(SQLiteDatabase db, int from, int to) { }
        void add(long id, long size) {
            ContentValues v = new ContentValues();
            v.put("id", id);
            v.put("size", size);
            getWritableDatabase().replace("done", null, v);
        }
    }

    static final class Item { long id, size, taken; String name; boolean video; Uri uri; }

    private boolean has(String permission) { return context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED; }

    boolean allPhotos() {
        return Build.VERSION.SDK_INT >= 33 ? has(Manifest.permission.READ_MEDIA_IMAGES) && has(Manifest.permission.READ_MEDIA_VIDEO) : has(Manifest.permission.READ_EXTERNAL_STORAGE);
    }
    boolean somePhotos() { return allPhotos() || (Build.VERSION.SDK_INT >= 34 && has(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED)); }

    /** What isn't on the server yet, from the camera and pictures folders. */
    List<Item> left() {
        List<Item> out = new ArrayList<>();
        if (!somePhotos()) return out;
        java.util.Map<Long, Long> known = new java.util.HashMap<>();
        try (Cursor c = done.getReadableDatabase().rawQuery("select id, size from done", null)) { while (c.moveToNext()) known.put(c.getLong(0), c.getLong(1)); }
        String[] what = {MediaStore.Files.FileColumns._ID, MediaStore.Files.FileColumns.DISPLAY_NAME, MediaStore.Files.FileColumns.SIZE, MediaStore.Images.Media.DATE_TAKEN,
                MediaStore.Files.FileColumns.DATE_ADDED, MediaStore.Files.FileColumns.MEDIA_TYPE};
        String where = "media_type in (1,3) and (relative_path like 'DCIM/%' or relative_path like 'Pictures/%' or relative_path like 'Movies/%')";
        try (Cursor c = context.getContentResolver().query(MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL), what, where, null, "date_added desc")) {
            while (c != null && c.moveToNext()) {
                Item i = new Item();
                i.id = c.getLong(0);
                i.name = c.getString(1);
                i.size = c.getLong(2);
                i.taken = c.isNull(3) || c.getLong(3) <= 0 ? c.getLong(4) : c.getLong(3) / 1000;
                i.video = c.getInt(5) == 3;
                i.uri = ContentUris.withAppendedId(i.video ? MediaStore.Video.Media.EXTERNAL_CONTENT_URI : MediaStore.Images.Media.EXTERNAL_CONTENT_URI, i.id);
                if (i.name != null && i.size > 0 && !Long.valueOf(i.size).equals(known.get(i.id))) out.add(i);
            }
        }
        return out;
    }

    /** Why nothing may be sent right now, or null. */
    private String waiting() {
        ConnectivityManager net = context.getSystemService(ConnectivityManager.class);
        NetworkCapabilities now = net.getNetworkCapabilities(net.getActiveNetwork());
        if (now == null) return "offline";
        if (!store.on("data") && !now.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)) return "wifi";
        if (store.on("charge") && !context.getSystemService(BatteryManager.class).isCharging()) return "charge";
        return null;
    }

    synchronized void run(Runnable after) {
        if (thread != null && thread.isAlive()) {
            Thread running = thread;
            if (after != null) new Thread(() -> { try { running.join(); } catch (InterruptedException e) { /* told below */ } after.run(); }).start();
            return;
        }
        stop = false;
        thread = new Thread(() -> {
            String end;
            try { end = work(); }
            catch (Server.Refused e) { error = e.getMessage(); end = "refused"; if (e.later()) Jobs.soon(context, 60_000); }
            catch (IOException e) { end = "offline"; }
            catch (JSONException | RuntimeException e) { android.util.Log.e("Kuraboshi", "backup", e); error = "Something went wrong with a photo. It is tried again later."; end = "refused"; }
            android.util.Log.i("Kuraboshi", "backup ended: " + end + ", " + finished + " of " + total);
            status = end;
            if (end.equals("offline")) Jobs.soon(context, 60_000);
            else if (end.equals("wifi") || end.equals("charge")) Jobs.soon(context, 3_000);      // starts once that is there
            tell(true);
            if (after != null) after.run();
        }, "backup");
        status = "working";
        name = "";
        finished = total = percent = 0;
        thread.start();
        Thread mine = thread;
        Thread watch = new Thread(() -> {
            while (mine.isAlive()) {
                pause(1000);
                HttpsURLConnection c = sending;
                if (c != null && (stop || android.os.SystemClock.elapsedRealtime() - moved > 30_000)) { sending = null; c.disconnect(); }
            }
        }, "backup-watch");
        watch.setDaemon(true);
        watch.start();
        tell(true);
    }

    void stop() { stop = true; }

    void tell(boolean now) {
        long at = System.currentTimeMillis();
        Runnable r = changed;
        if (r != null && (now || at - told > 400)) { told = at; r.run(); }
    }

    private String work() throws IOException, JSONException {
        if (!store.connected()) return "idle";
        if (!somePhotos()) return "permission";
        List<Item> items = left();
        if (items.isEmpty()) return "idle";
        String why = waiting();
        if (why != null) return why;
        total = items.size();
        String at = server.find();
        int odd = 0;
        for (int from = 0; from < items.size(); from += 20) {
            if (stop) return "waiting";
            List<Item> some = items.subList(from, Math.min(items.size(), from + 20));
            JSONArray list = new JSONArray();
            for (Item i : some) list.put(new JSONObject().put("name", i.name).put("size", i.size).put("taken", i.taken));
            JSONObject plan = server.ask(at, "POST", "/api/photos/plan", new JSONObject().put("phone", store.get("phone")).put("items", list));
            if (plan.getBoolean("warm") && store.on("heat")) return "hot";
            JSONArray paths = plan.getJSONArray("paths");
            for (int n = 0; n < some.size(); n++) {
                Item i = some.get(n);
                name = i.name;
                percent = (int) (100L * finished / total);
                tell(false);
                if (!paths.isNull(n)) {
                    int tries = 0;
                    while (true) {
                        try {
                            Boolean sent = send(at, i, paths.getString(n));
                            if (sent == null) { why = waiting(); return why == null ? "waiting" : why; }
                            if (!sent) odd++;       // gone from the phone, or still being written
                            else server.ask(at, "POST", "/api/photos/done", new JSONObject().put("name", i.name).put("size", i.size).put("taken", i.taken).put("path", paths.getString(n)));
                            if (sent) done.add(i.id, i.size);
                            break;
                        } catch (Server.Refused e) { if (stop || !e.later() || ++tries > 8) throw e; pause(2000L * tries); }
                        catch (IOException e) {     // a dropped connection goes on where it was
                            if (stop || ++tries > 8) throw e;
                            pause(2000L * tries);
                            try { at = server.find(); }
                            catch (Server.Refused no) { if (!no.later()) throw no; }
                            catch (IOException later) { /* still away: the next try finds out */ }
                        }
                    }
                } else done.add(i.id, i.size);
                finished++;
            }
        }
        percent = 100;
        return odd > 0 ? "waiting" : "idle";
    }

    private static void pause(long ms) { try { Thread.sleep(ms); } catch (InterruptedException e) { Thread.currentThread().interrupt(); } }

    /** True when it is all there, false when the phone can't give the file, null when it has to wait. */
    private Boolean send(String at, Item i, String path) throws IOException, JSONException {
        Uri uri = has(Manifest.permission.ACCESS_MEDIA_LOCATION) ? MediaStore.setRequireOriginal(i.uri) : i.uri;
        ParcelFileDescriptor file;
        try { file = context.getContentResolver().openFileDescriptor(uri, "r"); }
        catch (IOException | SecurityException | UnsupportedOperationException e) {
            try { file = context.getContentResolver().openFileDescriptor(i.uri, "r"); } catch (IOException | SecurityException gone) { return false; }
        }
        if (file == null) return false;
        try (ParcelFileDescriptor f = file; FileInputStream in = new FileInputStream(f.getFileDescriptor())) {
            if (f.getStatSize() != i.size) return false;
            String where = "/api/files/part" + Server.query("drive", "photos", "path", path, "total", i.size, "stamp", i.taken + "-" + i.size);
            long have = server.ask(at, "GET", where, null).getLong("have");
            byte[] part = new byte[1 << 17];
            while (true) {
                if (stop || waiting() != null) return null;
                long piece = Math.min(PIECE, i.size - have);
                HttpsURLConnection c = server.open(at, where + "&at=" + have, "PUT");
                c.setDoOutput(true);
                c.setReadTimeout(120000);
                c.setFixedLengthStreamingMode(piece);
                in.getChannel().position(have);
                moved = android.os.SystemClock.elapsedRealtime();
                sending = c;
                try (OutputStream out = c.getOutputStream()) {
                    for (long sent = 0; sent < piece; ) {
                        if (stop) { c.disconnect(); return null; }
                        int n = in.read(part, 0, (int) Math.min(part.length, piece - sent));
                        if (n <= 0) { c.disconnect(); return false; }
                        out.write(part, 0, n);
                        sent += n;
                        moved = android.os.SystemClock.elapsedRealtime();
                        percent = (int) ((100.0 * finished + 100.0 * (have + sent) / i.size) / total);
                        tell(false);
                    }
                } catch (IOException | RuntimeException e) { if (stop) return null; throw new IOException(e); }
                finally { sending = null; }
                JSONObject got = Server.answer(c);
                if (got.getBoolean("done")) return true;
                have = got.getLong("have");
            }
        }
    }

    void forget() {
        stop();
        done.getWritableDatabase().delete("done", null, null);
        status = "idle";
        error = "";
    }

    String state(String version) {
        JSONObject o = new JSONObject();
        try {
            int n = left().size();
            String s = status;
            if (!s.equals("working")) {
                if (!somePhotos()) s = "permission";
                else if (n == 0) s = "idle";
                else if (!store.on("auto")) s = "off";
                else if (s.equals("idle") || s.equals("permission")) { s = waiting(); if (s == null) s = "waiting"; }
            }
            o.put("status", s).put("left", n).put("name", name).put("done", finished).put("total", total).put("percent", percent).put("error", error).put("version", version)
                    .put("some", somePhotos() && !allPhotos());
            for (String key : new String[]{"auto", "data", "charge", "heat", "alerts"}) o.put(key, store.on(key));
        } catch (JSONException e) { throw new IllegalStateException(e); }
        return o.toString();
    }
}
