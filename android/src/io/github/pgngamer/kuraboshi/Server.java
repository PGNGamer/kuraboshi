package io.github.pgngamer.kuraboshi;

import android.net.Uri;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * Talks to Kuraboshi. The server makes its own certificate, so the phone keeps its
 * fingerprint from the first connection and accepts nothing else from then on.
 */
final class Server {
    /** The server answered, and said no. */
    static final class Refused extends IOException {
        final int status;
        Refused(int status, String text) { super(text); this.status = status; }
        /** Busy or restarting, as during an update. Asking again later helps, unless it is full. */
        boolean later() { return status == 408 || status == 409 || status == 423 || (status >= 500 && status != 507); }
    }

    final Store store;

    Server(Store store) { this.store = store; }

    static String hash(byte[] certificate) {
        try {
            StringBuilder out = new StringBuilder();
            for (byte b : MessageDigest.getInstance("SHA-256").digest(certificate)) out.append(String.format(Locale.ROOT, "%02x", b));
            return out.toString();
        } catch (GeneralSecurityException e) { throw new IllegalStateException(e); }
    }

    /** Only the known certificate, or, when pin is null, whichever comes first, which is written to saw. */
    private static final class Pinned implements X509TrustManager {
        final String pin;
        final String[] saw;
        Pinned(String pin, String[] saw) { this.pin = pin; this.saw = saw; }
        @Override public void checkClientTrusted(X509Certificate[] chain, String how) throws CertificateException { throw new CertificateException("No."); }
        @Override public void checkServerTrusted(X509Certificate[] chain, String how) throws CertificateException {
            String now = hash(chain[0].getEncoded());
            if (pin != null && !pin.equals(now)) throw new CertificateException("Another server answered at that address.");
            if (saw != null) saw[0] = now;
        }
        @Override public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
    }

    static HttpsURLConnection connect(String at, String path, String method, String pin, String[] saw) throws IOException {
        HttpsURLConnection c = (HttpsURLConnection) new URL("https://" + at + path).openConnection(java.net.Proxy.NO_PROXY);
        try {
            SSLContext ssl = SSLContext.getInstance("TLS");
            ssl.init(null, new TrustManager[]{new Pinned(pin, saw)}, null);
            c.setSSLSocketFactory(ssl.getSocketFactory());
        } catch (GeneralSecurityException e) { throw new IOException(e); }
        c.setHostnameVerifier((host, session) -> true);     // the fingerprint already says which server it is
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setConnectTimeout(5000);
        c.setReadTimeout(20000);
        c.setRequestMethod(method);
        c.setRequestProperty("X-Kuraboshi", "1");
        return c;
    }

    HttpsURLConnection open(String at, String path, String method) throws IOException {
        HttpsURLConnection c = connect(at, path, method, store.get("cert"), null);
        c.setRequestProperty("Authorization", "Bearer " + store.get("token"));
        return c;
    }

    static JSONObject answer(HttpsURLConnection c) throws IOException {
        int status = c.getResponseCode();
        String text = "";
        try (InputStream in = status < 400 ? c.getInputStream() : c.getErrorStream()) {
            if (in != null) {
                ByteArrayOutputStream all = new ByteArrayOutputStream();
                byte[] part = new byte[16384];
                for (int n; (n = in.read(part)) > 0 && all.size() < 4_000_000; ) all.write(part, 0, n);
                text = all.toString("UTF-8");
            }
        }
        JSONObject found = null;
        try { found = new JSONObject(text); } catch (JSONException e) { /* not from Kuraboshi itself */ }
        if (status == 200 && found != null) return found;
        String why = found == null ? null : found.optString("detail", null);
        throw new Refused(status, why != null && !why.startsWith("[") ? why : "The server had a problem (" + status + ").");
    }

    JSONObject ask(String at, String method, String path, JSONObject body) throws IOException {
        HttpsURLConnection c = open(at, path, method);
        if (body != null) send(c, body);
        return answer(c);
    }

    static void send(HttpsURLConnection c, JSONObject body) throws IOException {
        byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
        c.setDoOutput(true);
        c.setRequestProperty("Content-Type", "application/json");
        c.setFixedLengthStreamingMode(data.length);
        try (OutputStream out = c.getOutputStream()) { out.write(data); }
    }

    static String query(Object... pairs) {
        Uri.Builder b = new Uri.Builder();
        for (int i = 0; i < pairs.length; i += 2) b.appendQueryParameter((String) pairs[i], String.valueOf(pairs[i + 1]));
        return b.build().toString();
    }

    static boolean isAway(String at) {
        String[] p = at.split("[.:]");
        try { return p.length >= 4 && p[0].equals("100") && Integer.parseInt(p[1]) >= 64 && Integer.parseInt(p[1]) < 128; }
        catch (NumberFormatException e) { return false; }
    }

    /** Where the server answers right now: at home first, then through Tailscale. */
    String find() throws IOException {
        Set<String> tries = new LinkedHashSet<>();
        if (store.get("home") != null) tries.add(store.get("home"));
        String host = store.get("host");
        if (host != null) tries.addAll(numbers(host));
        List<String> away = new ArrayList<>();
        for (String t : tries) if (isAway(t)) away.add(t);
        tries.removeAll(away);
        tries.addAll(away);
        if (store.get("away") != null) tries.add(store.get("away"));
        IOException last = new IOException("The server didn't answer.");
        for (String at : tries) {
            try {
                JSONObject me = ask(at, "GET", "/api/devices/me", null);
                if (!isAway(at)) store.set("home", at);
                if (!me.isNull("away_ip")) store.set("away", me.getString("away_ip"));
                return at;
            } catch (Refused e) { if (e.status == 401 || e.status == 403) last = e; }
            catch (IOException | JSONException e) { /* try the next address */ }
        }
        throw last;
    }

    /** First connection: prove who you are once, and get a key for this phone. */
    void pair(String typed, String name, String password, String phone) throws IOException {
        String host = typed.trim();
        int scheme = host.indexOf("://");
        if (scheme >= 0) host = host.substring(scheme + 3);
        host = host.split("/", 2)[0].trim();
        if (!host.matches("[A-Za-z0-9.-]+(:[0-9]{1,5})?")) throw new IOException("Type the server's address, such as kuraboshi.local or 192.168.1.50.");
        List<String> found = numbers(host);
        if (found.isEmpty()) throw new IOException("\"" + host + "\" can't be found on this network. Try the number address shown on the server's own screen.");
        String[] saw = {null};
        String at = null;
        for (int round = 0; round < 3 && at == null; round++) {      // one lost answer on weak Wi-Fi says nothing
            for (String t : found) {
                try { answer(connect(t, "/api/state", "GET", null, saw)); at = t; break; }
                catch (IOException e) { saw[0] = null; android.util.Log.w("Kuraboshi", "connecting to " + t + ": " + e); }
            }
        }
        if (at == null) throw new IOException("The server didn't answer. Is this phone on your home Wi-Fi?");
        try {
            HttpsURLConnection c = connect(at, "/api/devices/pair", "POST", saw[0], null);
            send(c, new JSONObject().put("name", name.trim()).put("password", password).put("device", phone));
            JSONObject got = answer(c);
            store.prefs.edit().putString("host", host).putString(isAway(at) ? "away" : "home", at).putString("cert", saw[0])
                    .putString("token", got.getString("token")).putString("phone", phone).commit();
        } catch (JSONException e) { throw new IOException("The server gave an answer this app doesn't know. It may need an update."); }
    }

    /** The number addresses behind a name, with the port kept. */
    static List<String> numbers(String host) {
        String port = "";
        int colon = host.indexOf(':');
        if (colon >= 0) { port = host.substring(colon); host = host.substring(0, colon); }
        List<String> out = new ArrayList<>();
        try { for (InetAddress a : InetAddress.getAllByName(host)) if (a instanceof Inet4Address) out.add(a.getHostAddress() + port); }
        catch (IOException e) { /* asked the other way below */ }
        if (out.isEmpty() && host.endsWith(".local")) {
            String a = askNetwork(host);
            if (a != null) out.add(a + port);
        }
        return out;
    }

    /** Older phones don't know .local names, so ask everyone on the home network. */
    private static String askNetwork(String host) {
        try (DatagramSocket socket = new DatagramSocket()) {
            ByteArrayOutputStream q = new ByteArrayOutputStream();
            q.write(new byte[]{0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0});
            for (String part : host.split("\\.")) { byte[] b = part.getBytes(StandardCharsets.UTF_8); q.write(b.length); q.write(b); }
            q.write(new byte[]{0, 0, 1, (byte) 0x80, 1});
            byte[] data = q.toByteArray();
            socket.setSoTimeout(1200);
            for (int i = 0; i < 3; i++) {
                socket.send(new DatagramPacket(data, data.length, InetAddress.getByName("224.0.0.251"), 5353));
                DatagramPacket in = new DatagramPacket(new byte[1500], 1500);
                try { socket.receive(in); } catch (IOException e) { continue; }
                byte[] d = in.getData();
                // An address in the answer: type A, some class, how long it lasts, four bytes
                for (int at = 12; at + 14 <= in.getLength(); at++)
                    if (d[at] == 0 && d[at + 1] == 1 && (d[at + 2] & 0x7f) == 0 && d[at + 3] == 1 && d[at + 8] == 0 && d[at + 9] == 4)
                        return (d[at + 10] & 255) + "." + (d[at + 11] & 255) + "." + (d[at + 12] & 255) + "." + (d[at + 13] & 255);
            }
        } catch (IOException e) { /* not found */ }
        return null;
    }
}
