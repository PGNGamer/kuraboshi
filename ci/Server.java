import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** Stands in for the Minecraft server in tests, because running the real one means
 *  accepting its EULA, which is for you to do. Answers the server list, obeys
 *  commands, saves a world, and looks around for things it shouldn't see. */
public class Server {
    static void say(String s) { System.out.println("[12:00:00] [Server thread/INFO]: " + s); }

    static void varint(OutputStream o, int n) throws IOException {
        while (n >= 128) { o.write(n & 127 | 128); n >>>= 7; }
        o.write(n);
    }

    static int varint(InputStream i) throws IOException {
        int n = 0, shift = 0, b;
        do { b = i.read(); if (b < 0) throw new EOFException(); n |= (b & 127) << shift; shift += 7; } while (b >= 128);
        return n;
    }

    public static void main(String[] args) throws Exception {
        Properties p = new Properties();
        try (Reader r = Files.newBufferedReader(Path.of("server.properties"))) { p.load(r); }
        Files.createDirectories(Path.of("world"));
        Files.writeString(Path.of("world/level.dat"), "a world");
        for (String s : List.of("/srv/kura/drives", "/srv/kura/minecraft", "/var/lib/kuraboshi", "/etc/shadow", "/home/admin", "/etc/samba/smb.conf"))
            say("sees " + s + ": " + (Files.isReadable(Path.of(s)) && (!Files.isDirectory(Path.of(s)) || new File(s).list() != null)));
        try { Files.writeString(Path.of("/etc/evil"), "x"); say("wrote to /etc"); } catch (IOException e) { say("can't write to /etc"); }
        say("memory " + Runtime.getRuntime().maxMemory() / 1048576 + " MB, folder " + Path.of("").toAbsolutePath());
        ServerSocket door = new ServerSocket(Integer.parseInt(p.getProperty("server-port")));
        Thread t = new Thread(() -> {
            while (true) try (Socket c = door.accept()) {
                InputStream in = new BufferedInputStream(c.getInputStream());
                in.readNBytes(varint(in));
                in.readNBytes(varint(in));
                byte[] text = "{\"players\":{\"max\":20,\"online\":1,\"sample\":[{\"name\":\"Tester\",\"id\":\"x\"}]}}".getBytes(StandardCharsets.UTF_8);
                ByteArrayOutputStream body = new ByteArrayOutputStream(), all = new ByteArrayOutputStream();
                body.write(0); varint(body, text.length); body.write(text);
                varint(all, body.size()); body.writeTo(all);
                c.getOutputStream().write(all.toByteArray());
            } catch (IOException e) { /* the next one */ }
        });
        t.setDaemon(true);
        t.start();
        say("Done (1.0s)! For help, type \"help\"");
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null; ) {
            say("got " + line);
            if (line.startsWith("save-all")) say("Saved the game");
            if (line.equals("stop")) { Files.writeString(Path.of("world/level.dat"), "a saved world"); say("Stopping the server"); System.exit(0); }
        }
        say("the console closed");
    }
}
