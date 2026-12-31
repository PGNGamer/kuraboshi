package io.github.pgngamer.kuraboshi;

import android.content.Context;
import android.content.SharedPreferences;

/** What this phone remembers. Kept in the app's own private space and out of phone backups. */
final class Store {
    final SharedPreferences prefs;

    Store(Context c) { prefs = c.getApplicationContext().getSharedPreferences("kuraboshi", Context.MODE_PRIVATE); }

    String get(String key) { return prefs.getString(key, null); }
    void set(String key, String value) { prefs.edit().putString(key, value).apply(); }
    boolean on(String key) { return prefs.getBoolean(key, key.equals("heat") || key.equals("updates")); }
    void set(String key, boolean on) { prefs.edit().putBoolean(key, on).apply(); }
    boolean connected() { return get("token") != null; }
    void forget() { prefs.edit().clear().commit(); }
}
