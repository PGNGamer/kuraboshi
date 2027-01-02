package io.github.pgngamer.kuraboshi;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.provider.MediaStore;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;

/** What happens by itself: backing up new photos, and looking for alerts. Android decides the exact moment. */
public final class Jobs extends JobService {
    static final int REGULAR = 1, NEW_PHOTO = 2, ALERTS = 3, NOW = 4, UPDATE = 5;
    static final long QUARTER = 15 * 60_000L;

    static JobInfo.Builder job(Context c, int id) { return new JobInfo.Builder(id, new ComponentName(c, Jobs.class)); }

    /** Puts the right ones in place. Fine to call often. */
    static void arrange(Context c) {
        Store store = new Store(c);
        JobScheduler all = c.getSystemService(JobScheduler.class);
        if (store.connected() && store.on("auto")) {
            all.schedule(job(c, REGULAR).setPeriodic(QUARTER).setPersisted(true).setRequiresCharging(store.on("charge"))
                    .setRequiredNetworkType(store.on("data") ? JobInfo.NETWORK_TYPE_ANY : JobInfo.NETWORK_TYPE_UNMETERED).build());
            watch(c);
        } else { all.cancel(REGULAR); all.cancel(NEW_PHOTO); all.cancel(NOW); }
        if (store.connected() && store.on("alerts")) {
            if (all.getPendingJob(ALERTS) == null) all.schedule(job(c, ALERTS).setPeriodic(QUARTER).setPersisted(true).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build());
        } else all.cancel(ALERTS);
        if (store.connected() && store.on("updates")) {
            if (all.getPendingJob(UPDATE) == null) all.schedule(job(c, UPDATE).setPeriodic(Updates.HALF_DAY).setPersisted(true).setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED).build());
        } else all.cancel(UPDATE);
    }

    /** Go on as soon as the Wi-Fi or charger it waits for is there, not only at the next regular time. */
    static void soon(Context c, long wait) {
        Store store = new Store(c);
        if (!store.connected() || !store.on("auto")) return;
        c.getSystemService(JobScheduler.class).schedule(job(c, NOW).setMinimumLatency(wait).setRequiresCharging(store.on("charge"))
                .setRequiredNetworkType(store.on("data") ? JobInfo.NETWORK_TYPE_ANY : JobInfo.NETWORK_TYPE_UNMETERED).build());
    }

    /** Wakes up shortly after a photo is taken. */
    private static void watch(Context c) {
        c.getSystemService(JobScheduler.class).schedule(job(c, NEW_PHOTO).setTriggerContentUpdateDelay(10_000).setTriggerContentMaxDelay(120_000)
                .addTriggerContentUri(new JobInfo.TriggerContentUri(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, JobInfo.TriggerContentUri.FLAG_NOTIFY_FOR_DESCENDANTS))
                .addTriggerContentUri(new JobInfo.TriggerContentUri(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, JobInfo.TriggerContentUri.FLAG_NOTIFY_FOR_DESCENDANTS)).build());
    }

    @Override public boolean onStartJob(JobParameters p) {
        if (p.getJobId() == ALERTS) {
            new Thread(() -> { lookForAlerts(this); jobFinished(p, false); }, "alerts").start();
            return true;
        }
        if (p.getJobId() == UPDATE) {
            // Installing ends the app, so not while someone uses it or photos are on their way. Then it only looks.
            new Thread(() -> { Updates.go(this, !MainActivity.visible && !Backup.get(this).status.equals("working")); jobFinished(p, false); }, "update").start();
            return true;
        }
        Backup.get(this).run(() -> {
            if (p.getJobId() == NEW_PHOTO && new Store(this).on("auto")) watch(this);
            jobFinished(p, false);
        });
        return true;
    }

    @Override public boolean onStopJob(JobParameters p) {
        if (p.getJobId() != ALERTS && p.getJobId() != UPDATE) Backup.get(this).stop();      // it goes on where it was, next time
        return true;
    }

    static void lookForAlerts(Context c) {
        Store store = new Store(c);
        if (!store.connected() || !store.on("alerts")) return;
        Server server = new Server(store);
        try {
            String at = server.find();
            JSONObject got = server.ask(at, "GET", "/api/alerts?after=" + store.prefs.getInt("alert", -1), null);
            store.prefs.edit().putInt("alert", got.getInt("last")).putInt("silent", 0).apply();
            JSONArray items = got.getJSONArray("items");
            for (int i = 0; i < items.length(); i++) say(c, 100 + items.getJSONObject(i).getInt("id"), items.getJSONObject(i).getString("text"));
        } catch (Server.Refused | JSONException e) { /* it is on, and that is what counts here */ }
        catch (IOException e) {
            if (!sameNetwork(c, store.get("home"))) return;
            int silent = store.prefs.getInt("silent", 0) + 1;
            store.prefs.edit().putInt("silent", silent).apply();
            if (silent == 2) say(c, 99, "Your server isn't answering. If you are at home, it may have turned itself off. Kuraboshi does that when a drive gets too hot.");
        }
    }

    /** Whether this phone has an address next to the server's, as it does at home. */
    static boolean sameNetwork(Context c, String home) {
        android.net.ConnectivityManager net = c.getSystemService(android.net.ConnectivityManager.class);
        for (android.net.Network n : net.getAllNetworks()) {
            android.net.LinkProperties link = net.getLinkProperties(n);
            if (link == null || home == null) continue;
            String start = home.substring(0, home.lastIndexOf('.') + 1);
            for (android.net.LinkAddress a : link.getLinkAddresses()) if (a.getAddress().getHostAddress().startsWith(start)) return true;
        }
        return false;
    }

    static void say(Context c, int id, String text) {
        NotificationManager notes = c.getSystemService(NotificationManager.class);
        notes.createNotificationChannel(new NotificationChannel("alerts", "Drive heat and problems", NotificationManager.IMPORTANCE_HIGH));
        PendingIntent open = PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE);
        notes.notify(id, new Notification.Builder(c, "alerts").setSmallIcon(R.drawable.note).setColor(0xFF8AB8FF).setContentTitle("Kuraboshi").setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text)).setContentIntent(open).setAutoCancel(true).build());
    }
}
