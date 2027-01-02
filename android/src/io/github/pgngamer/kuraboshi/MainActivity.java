package io.github.pgngamer.kuraboshi;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.provider.MediaStore;
import android.provider.Settings;
import android.text.InputType;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.inputmethod.EditorInfo;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.cert.X509Certificate;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import javax.net.ssl.HttpsURLConnection;

/** The first connection, and then Kuraboshi's own page, signed in with this phone's key. */
public final class MainActivity extends Activity {
    static final int PICK = 1, PHOTOS = 2, NOTES = 3;
    static final int INK = 0xFFF4F3F0, MUTED = 0xFFC3C6CD, GROUND = 0xFF121316, CARD = 0xFF1D1F24, BAR = 0xFF1A1C20;

    static volatile boolean visible;

    private Store store;
    private Server server;
    private Backup backup;
    private FrameLayout root;
    private WebView web;
    private String at;                  // the address the page is open at
    private boolean asking;
    private ValueCallback<Uri[]> picking;
    private final ExecutorService behind = Executors.newSingleThreadExecutor();
    private ConnectivityManager.NetworkCallback watching;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        backup = Backup.get(this);
        store = backup.store;
        server = backup.server;
        root = new FrameLayout(this);
        root.setBackgroundColor(GROUND);
        // Keep clear of the status bar, the gesture bar, the camera hole and the keyboard
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(i.left, i.top, i.right, i.bottom);
                return WindowInsets.CONSUMED;
            }
            v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(), insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets.consumeSystemWindowInsets();
        });
        setContentView(root);
        if (store.connected()) { message("Looking for your server", null, false); look(); } else connectScreen(null);
        Jobs.arrange(this);
    }

    @Override protected void onStart() {
        super.onStart();
        watching = new ConnectivityManager.NetworkCallback() {
            @Override public void onAvailable(Network n) { runOnUiThread(() -> look()); }
            // Android itself only starts background work on Wi-Fi that reaches the internet. At home the server is enough.
            @Override public void onCapabilitiesChanged(Network n, android.net.NetworkCapabilities now) {
                if (store.on("auto") && backup.status.equals("wifi") && now.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_NOT_METERED)) backup.run(null);
            }
        };
        getSystemService(ConnectivityManager.class).registerDefaultNetworkCallback(watching);
        backup.changed = this::changed;
        changed();
        visible = true;
        Updates.changed = () -> runOnUiThread(() -> { if (web != null) web.evaluateJavascript("window.kuraUpdated && kuraUpdated()", null); });
        if (Updates.goOn(this)) new Thread(() -> Updates.go(this, true), "update").start();
        else if (store.connected() && store.on("updates") && Updates.due(this)) new Thread(() -> Updates.go(this, false), "update").start();
    }

    @Override protected void onStop() {
        super.onStop();
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(watching);
        backup.changed = null;
        Updates.changed = null;
        visible = false;
    }

    @Override protected void onDestroy() {
        super.onDestroy();
        behind.shutdown();
        if (web != null) web.destroy();
    }

    private void changed() { runOnUiThread(() -> { if (web != null) web.evaluateJavascript("window.kuraChanged && kuraChanged()", null); }); }

    // ---- finding the server ----
    /** Finds the address that works now, signs in there and opens the page, unless it is open there already. */
    private void look() {
        if (asking || !store.connected() || behind.isShutdown()) return;
        asking = true;
        behind.execute(() -> {
            String found = null, problem = null;
            boolean removed = false;
            try {
                found = server.find();
                if (!found.equals(at)) signIn(found);
            } catch (Server.Refused e) { removed = e.status == 401; problem = e.getMessage(); }
            catch (IOException e) { problem = "Is it turned on? Away from home, this phone needs the Tailscale app, signed in to the same account and turned on."; }
            String good = problem == null ? found : null, why = problem;
            boolean gone = removed;
            runOnUiThread(() -> {
                asking = false;
                if (isDestroyed()) return;
                if (gone) { forget("This phone was removed from Kuraboshi. Connect it again to go on."); return; }
                if (good != null && (web == null || !good.equals(at))) openPage(good);
                else if (good == null && web == null) message("Your server isn't reachable", why, true);
            });
        });
    }

    private void signIn(String where) throws IOException {
        HttpsURLConnection c = server.open(where, "/api/devices/session", "POST");
        Server.send(c, new org.json.JSONObject());
        Server.answer(c);
        CookieManager jar = CookieManager.getInstance();
        for (Map.Entry<String, List<String>> h : c.getHeaderFields().entrySet())
            if ("set-cookie".equalsIgnoreCase(h.getKey())) for (String cookie : h.getValue()) jar.setCookie("https://" + where + "/", cookie);
        jar.flush();
    }

    // ---- the page ----
    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private void openPage(String where) {
        at = where;
        if (web == null) {
            web = new WebView(this);
            web.setBackgroundColor(GROUND);
            WebSettings s = web.getSettings();
            s.setJavaScriptEnabled(true);
            s.setDomStorageEnabled(true);
            s.setAllowFileAccess(false);
            s.setAllowContentAccess(false);
            s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
            web.setWebViewClient(new Page());
            web.setWebChromeClient(new Chooser());
            web.addJavascriptInterface(new Bridge(), "KuraAndroid");
        }
        show(web);
        web.loadUrl("https://" + where + "/");
        filled(web, 0);
    }

    /** A page can stay empty when the connection breaks at the wrong moment. Then it is loaded again. */
    private void filled(WebView page, int again) {
        page.postDelayed(() -> {
            if (web != page || isDestroyed() || again > 5) return;
            page.evaluateJavascript("!!document.querySelector('#root > *')", there -> {
                if ("true".equals(there) || web != page) return;
                page.evaluateJavascript("document.readyState + ' ' + performance.getEntriesByType('resource').map((r) => r.name.split('/').pop() + ':' + Math.round(r.responseEnd)).join(' ') + ' boot:' + typeof boot",
                        how -> android.util.Log.w("Kuraboshi", "the page is empty: " + how));
                page.reload();
                filled(page, again + 1);
            });
        }, 12000);
    }

    private boolean ours(Uri url) { return "https".equals(url.getScheme()) && at != null && at.equals(url.getAuthority()); }

    private final class Page extends WebViewClient {
        @Override public void onReceivedSslError(WebView v, SslErrorHandler handler, SslError error) {
            X509Certificate c = certificate(error);
            boolean known = false;
            android.util.Log.i("Kuraboshi", "certificate asked for " + error.getUrl());
            try { known = c != null && ours(Uri.parse(error.getUrl())) && Server.hash(c.getEncoded()).equals(store.get("cert")); }
            catch (java.security.cert.CertificateEncodingException e) { /* not known */ }
            if (known) handler.proceed(); else handler.cancel();
        }

        /** Our own page stays here. Everything else opens in the phone's browser, where it can't use this app. */
        @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            if (ours(r.getUrl())) return false;
            if ("https".equals(r.getUrl().getScheme())) try { startActivity(new Intent(Intent.ACTION_VIEW, r.getUrl())); } catch (ActivityNotFoundException e) { /* no browser */ }
            return true;
        }

        @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
            if (r.isForMainFrame()) lost();
        }

        @Override public boolean onRenderProcessGone(WebView v, android.webkit.RenderProcessGoneDetail d) { lost(); return true; }
    }

    /** The page is gone, so look for the server again from the start. */
    private void lost() {
        if (web == null) return;
        WebView old = web;
        web = null;
        at = null;
        message("Looking for your server", null, false);
        old.post(old::destroy);
        look();
    }

    private static X509Certificate certificate(SslError error) { return error.getCertificate() == null ? null : error.getCertificate().getX509Certificate(); }

    private final class Chooser extends WebChromeClient {
        @Override public boolean onConsoleMessage(android.webkit.ConsoleMessage m) {
            if (m.messageLevel() == android.webkit.ConsoleMessage.MessageLevel.ERROR) android.util.Log.w("Kuraboshi", "page: " + m.message() + " " + m.sourceId() + ":" + m.lineNumber());
            return true;
        }

        @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> to, FileChooserParams how) {
            if (picking != null) picking.onReceiveValue(null);
            picking = to;
            try { startActivityForResult(how.createIntent().putExtra(Intent.EXTRA_ALLOW_MULTIPLE, how.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE), PICK); }
            catch (ActivityNotFoundException e) { picking = null; return false; }
            return true;
        }
    }

    @Override protected void onActivityResult(int code, int result, Intent data) {
        if (code != PICK || picking == null) return;
        Uri[] picked = null;
        if (result == RESULT_OK && data != null && data.getClipData() != null) {
            picked = new Uri[data.getClipData().getItemCount()];
            for (int i = 0; i < picked.length; i++) picked[i] = data.getClipData().getItemAt(i).getUri();
        } else if (result == RESULT_OK && data != null && data.getData() != null) picked = new Uri[]{data.getData()};
        picking.onReceiveValue(picked);
        picking = null;
    }

    /** Puts a file from the server in this phone's Downloads, or a folder as a zip file. */
    private void save(String drive, String path, boolean folder) {
        if (at == null) return;
        String where = at, name = path.substring(path.lastIndexOf('/') + 1) + (folder ? ".zip" : ""), cookie = CookieManager.getInstance().getCookie("https://" + where + "/");
        Toast.makeText(this, "Saving " + name, Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            Uri to = null;
            boolean good = false;
            try {
                ContentValues v = new ContentValues();
                v.put(MediaStore.Downloads.DISPLAY_NAME, name);
                v.put(MediaStore.Downloads.IS_PENDING, 1);
                to = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                HttpsURLConnection c = Server.connect(where, (folder ? "/api/files/download-folder" : "/api/files/download") + Server.query("drive", drive, "path", path), "GET", store.get("cert"), null);
                c.setRequestProperty("Cookie", cookie);
                c.setReadTimeout(60000);
                if (to != null && c.getResponseCode() == 200) {
                    long want = c.getContentLengthLong(), got = 0;
                    try (InputStream in = c.getInputStream(); OutputStream out = getContentResolver().openOutputStream(to)) {
                        byte[] part = new byte[1 << 17];
                        for (int n; (n = in.read(part)) > 0; got += n) out.write(part, 0, n);
                    }
                    good = want < 0 || want == got;
                }
                if (good) { v.clear(); v.put(MediaStore.Downloads.IS_PENDING, 0); getContentResolver().update(to, v, null, null); }
            } catch (IOException | RuntimeException e) { android.util.Log.w("Kuraboshi", "saving", e); good = false; }
            if (!good && to != null) getContentResolver().delete(to, null, null);
            boolean fine = good;
            runOnUiThread(() -> Toast.makeText(this, fine ? name + " is in Downloads" : name + " couldn't be saved. Try again.", Toast.LENGTH_LONG).show());
        }, "save").start();
    }

    /** What the page may ask of the app. Only our own page is ever shown in it. */
    private final class Bridge {
        @JavascriptInterface public String state() {
            try { return backup.state(getPackageManager().getPackageInfo(getPackageName(), 0).versionName); }
            catch (PackageManager.NameNotFoundException e) { throw new IllegalStateException(e); }
        }

        @JavascriptInterface public void set(String key, boolean on) {
            if (!List.of("auto", "data", "charge", "heat", "alerts", "updates").contains(key)) return;
            store.set(key, on);
            Jobs.arrange(MainActivity.this);
            if (key.equals("auto") && on) runOnUiThread(() -> { if (backup.somePhotos()) backup.run(null); else askPhotos(); });
            if (key.equals("alerts") && on) {
                if (Build.VERSION.SDK_INT >= 33) requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTES);
                new Thread(() -> Jobs.lookForAlerts(MainActivity.this)).start();        // learns where to start from
            }
        }

        @JavascriptInterface public String update() { return Updates.json(MainActivity.this); }
        @JavascriptInterface public void updateLook() { new Thread(() -> Updates.go(MainActivity.this, false), "update").start(); }
        @JavascriptInterface public void updateNow() { Updates.wanted(MainActivity.this, true); new Thread(() -> Updates.go(MainActivity.this, true), "update").start(); }
        @JavascriptInterface public void run() { backup.run(null); }
        @JavascriptInterface public void stop() { backup.stop(); }
        @JavascriptInterface public void askPhotos() { runOnUiThread(MainActivity.this::askPhotos); }
        @JavascriptInterface public void save(String drive, String path) { runOnUiThread(() -> MainActivity.this.save(drive, path, false)); }
        @JavascriptInterface public void saveFolder(String drive, String path) { runOnUiThread(() -> MainActivity.this.save(drive, path, true)); }
        @JavascriptInterface public void signIn() { runOnUiThread(() -> { at = null; look(); }); }
        @JavascriptInterface public void leave() {
            behind.execute(() -> {
                try { server.ask(server.find(), "POST", "/api/devices/leave", new org.json.JSONObject()); } catch (IOException e) { /* the owner can still remove it */ }
                runOnUiThread(() -> forget(null));
            });
        }
    }

    private void askPhotos() {
        String[] want = Build.VERSION.SDK_INT >= 34 ? new String[]{Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO, Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED, Manifest.permission.ACCESS_MEDIA_LOCATION}
                : Build.VERSION.SDK_INT == 33 ? new String[]{Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO, Manifest.permission.ACCESS_MEDIA_LOCATION}
                : new String[]{Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.ACCESS_MEDIA_LOCATION};
        requestPermissions(want, PHOTOS);
    }

    @Override public void onRequestPermissionsResult(int code, String[] what, int[] given) {
        if (code == PHOTOS && what.length > 0) {
            if (backup.somePhotos()) { Jobs.arrange(this); if (store.on("auto")) backup.run(null); }
            else if (!shouldShowRequestPermissionRationale(what[0])) {      // Android won't ask again, so go to where it can be changed
                Toast.makeText(this, "Allow photos and videos under Permissions", Toast.LENGTH_LONG).show();
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", getPackageName(), null)));
            }
            changed();
        }
        if (code == NOTES && given.length > 0 && given[0] != PackageManager.PERMISSION_GRANTED) {
            store.set("alerts", false);
            Jobs.arrange(this);
            Toast.makeText(this, "Notifications aren't allowed, so alerts stay off", Toast.LENGTH_LONG).show();
            if (web != null) web.evaluateJavascript("render()", null);
        }
    }

    @Override public void onBackPressed() {
        if (web == null) { super.onBackPressed(); return; }
        web.evaluateJavascript("window.kuraBack ? kuraBack() : false", went -> { if (!"true".equals(went)) moveTaskToBack(true); });
    }

    private void forget(String why) {
        store.forget();
        backup.forget();
        Jobs.arrange(this);
        CookieManager.getInstance().removeAllCookies(null);
        at = null;
        if (web != null) { WebView old = web; web = null; root.removeAllViews(); old.destroy(); }
        connectScreen(why);
    }

    // ---- the few screens the app draws itself ----
    private int dp(float n) { return Math.round(n * getResources().getDisplayMetrics().density); }

    private void show(View v) {
        root.removeAllViews();
        root.addView(v, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        getWindow().getDecorView().setBackgroundColor(v == web ? BAR : GROUND);
    }

    private TextView text(String words, float size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(words);
        t.setTextSize(size);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        t.setLineSpacing(0, 1.15f);
        return t;
    }

    private Button button(String words) {
        Button b = new Button(this, null, 0);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(INK);
        shape.setCornerRadius(dp(27));
        b.setBackground(new android.graphics.drawable.RippleDrawable(ColorStateList.valueOf(0x33000000), shape, null));
        b.setText(words);
        b.setTextColor(GROUND);
        b.setTextSize(17);
        b.setAllCaps(false);
        b.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        b.setGravity(android.view.Gravity.CENTER);
        return b;
    }

    private LinearLayout column(View... parts) {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        l.setPadding(dp(24), dp(40), dp(24), dp(24));
        for (View v : parts) {
            if (v == null) continue;
            LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, v instanceof Button ? dp(54) : ViewGroup.LayoutParams.WRAP_CONTENT);
            p.bottomMargin = dp(14);
            l.addView(v, p);
        }
        return l;
    }

    private void screen(View... parts) {
        ScrollView s = new ScrollView(this);
        s.setFillViewport(true);
        s.addView(column(parts));
        show(s);
    }

    private void message(String title, String words, boolean again) {
        Button b = again ? button("Try again") : null, other = again ? button("Connect to another server") : null;
        if (b != null) b.setOnClickListener(v -> { message("Looking for your server", null, false); look(); });
        if (other != null) {
            other.setBackgroundColor(Color.TRANSPARENT);
            other.setTextColor(0xFF8AB8FF);
            other.setOnClickListener(v -> connectScreen("This disconnects the phone from the server it knows now."));
        }
        screen(text(title, 28, INK, true), words == null ? null : text(words, 16, MUTED, false), b, other);
    }

    private EditText field(String label, String value, int type) {
        EditText e = new EditText(this);
        GradientDrawable box = new GradientDrawable();
        box.setColor(CARD);
        box.setCornerRadius(dp(14));
        box.setStroke(dp(1), 0xFF4A4F5A);
        e.setBackground(box);
        e.setPadding(dp(16), dp(14), dp(16), dp(14));
        e.setHint(label);
        e.setContentDescription(label);
        e.setText(value);
        e.setTextColor(INK);
        e.setHintTextColor(0xFFA9ADB6);
        e.setSingleLine(true);       // before the type: afterwards it would show passwords as they are typed
        e.setInputType(type);
        return e;
    }

    private void connectScreen(String note) {
        TextView problem = text(note == null ? "" : note, 15, 0xFFFFD3CF, false);
        problem.setVisibility(note == null ? View.GONE : View.VISIBLE);
        problem.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        EditText host = field("Address", store.get("host") != null ? store.get("host") : "kuraboshi.local", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        EditText name = field("Name", "", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_WORDS);
        EditText password = field("Password", "", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        name.setAutofillHints(View.AUTOFILL_HINT_USERNAME);
        password.setAutofillHints(View.AUTOFILL_HINT_PASSWORD);
        password.setImeOptions(EditorInfo.IME_ACTION_GO);
        Button go = button("Connect");
        Runnable connect = () -> {
            go.setEnabled(false);
            go.setText("Connecting");
            problem.setVisibility(View.GONE);
            String h = host.getText().toString(), n = name.getText().toString(), p = password.getText().toString();
            behind.execute(() -> {
                String why = null;
                try {
                    server.pair(h, n, p, Build.MODEL == null || Build.MODEL.isEmpty() ? "Android phone" : Build.MODEL);
                    backup.forget();     // another server may not have the photos yet
                } catch (IOException e) { why = e.getMessage() == null ? "The server didn't answer." : e.getMessage(); }
                String said = why;
                runOnUiThread(() -> {
                    if (said == null) { at = null; Jobs.arrange(MainActivity.this); message("Connected", null, false); look(); return; }
                    go.setEnabled(true);
                    go.setText("Connect");
                    problem.setText(said);
                    problem.setVisibility(View.VISIBLE);
                });
            });
        };
        go.setOnClickListener(v -> connect.run());
        password.setOnEditorActionListener((v, action, e) -> { if (action == EditorInfo.IME_ACTION_GO && go.isEnabled()) connect.run(); return true; });
        screen(text("Connect to Kuraboshi", 28, INK, true), text("Do this once, on your home Wi-Fi. Use the name and password from the server's page.", 16, MUTED, false),
                problem, text("The server's address", 14, MUTED, false), host, text("Your name", 14, MUTED, false), name, text("Your password", 14, MUTED, false), password, go);
    }
}
