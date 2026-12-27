package es.facefinder.tv;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * What a phone of the house uses to see and change the photos while no computer is on. It only
 * answers to who has the code that the television shows, and only gives what is on the screen.
 */
final class Remote {
    static final int NOBODY = 0;
    static final int GUEST = 1; // sees what the television shows, and changes the photo
    static final int HOME = 2; // also says who the guests are

    private static final int PORT = 8127;
    private static final int WAIT = 10_000;
    private static final int MOST_HEAD = 8_192;
    private static final int MOST_BODY = 16_384;
    private static final int AT_ONCE = 8;

    /** What the television gives. It is asked from other threads. */
    interface Screen {
        int who(String key);

        String state(int who);

        /** One of the pictures of a person, or the photo of now if there is no name. */
        InputStream picture(String name);

        /** Whether the photo of now is a video. */
        boolean isVideo();

        InputStream file(String name);

        void act(String asked);
    }

    private final Screen screen;
    private final ServerSocket door;
    private final ThreadPoolExecutor workers =
            new ThreadPoolExecutor(0, AT_ONCE, 10, TimeUnit.SECONDS, new SynchronousQueue<>());

    Remote(Screen screen) throws IOException {
        this.screen = screen;
        ServerSocket found;
        try {
            found = new ServerSocket(PORT);
        } catch (IOException error) {
            found = new ServerSocket(0); // the other page of the app may still be closing
        }
        door = found;
        new Thread(this::attend, "remote").start();
    }

    void close() {
        try {
            door.close();
        } catch (IOException error) {
            // it was closed
        }
        workers.shutdownNow();
    }

    /** Where a phone finds it, or null if there is no network. */
    String address() {
        try {
            for (NetworkInterface line : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!line.isUp() || line.isPointToPoint()) {
                    continue;
                }
                for (InetAddress one : Collections.list(line.getInetAddresses())) {
                    if (one instanceof Inet4Address && one.isSiteLocalAddress()) {
                        return "http://" + one.getHostAddress() + ":" + door.getLocalPort() + "/";
                    }
                }
            }
        } catch (IOException error) {
            return null;
        }
        return null;
    }

    private void attend() {
        while (!door.isClosed()) {
            try {
                Socket line = door.accept();
                try {
                    workers.execute(() -> answer(line));
                } catch (RejectedExecutionException error) {
                    line.close(); // too many at once: the phone asks again
                }
            } catch (IOException error) {
                // it is closing, or that phone has gone
            }
        }
    }

    private void answer(Socket line) {
        try (Socket open = line; InputStream in = open.getInputStream(); OutputStream out = open.getOutputStream()) {
            open.setSoTimeout(WAIT);
            InetAddress from = open.getInetAddress();
            if (from.isSiteLocalAddress() || from.isLinkLocalAddress() || from.isLoopbackAddress()) {
                attend(in, out);
            }
        } catch (IOException | RuntimeException error) {
            // that phone has gone, or it is not one
        }
    }

    private void attend(InputStream in, OutputStream out) throws IOException {
        String[] head = head(in).split("\r\n");
        String[] first = head[0].split(" ");
        int size = 0;
        String host = "";
        String type = "";
        for (String one : head) {
            String low = one.toLowerCase(java.util.Locale.ROOT);
            if (low.startsWith("content-length:")) {
                size = Integer.parseInt(low.substring(15).trim());
            } else if (low.startsWith("host:")) {
                host = low.substring(5).trim();
            } else if (low.startsWith("content-type:")) {
                type = low.substring(13).trim();
            }
        }
        // By its number, so that a page of the internet cannot reach it with a name of its own
        String[] parts = first.length < 2 ? new String[0] : first[1].split("[/?]", -1);
        int who = parts.length < 3 || !host.matches("\\d+(\\.\\d+){3}:\\d+") ? NOBODY : screen.who(parts[1]);
        if (who == NOBODY) {
            send(out, "404 Not Found", "text/html; charset=utf-8", screen.file("remote-over.html"), "");
            return;
        }
        String name = first[1].substring(parts[1].length() + 2).split("\\?")[0];
        if (first[0].equals("POST")) {
            if (!name.equals("do") || !type.startsWith("application/json") || size < 1 || size > MOST_BODY) {
                send(out, "400 Bad Request", "text/plain", null, "");
                return;
            }
            byte[] body = new byte[size];
            for (int at = 0; at < size; ) {
                int some = in.read(body, at, size - at);
                if (some < 0) {
                    return;
                }
                at += some;
            }
            String asked = new String(body, StandardCharsets.UTF_8);
            if (who == HOME || asked.matches("\\{\"what\":\"(next|previous|toggle)\"\\}")) {
                screen.act(asked);
            }
            send(out, "200 OK", "application/json", text("{}"), "");
        } else if (!first[0].equals("GET")) {
            send(out, "405 Method Not Allowed", "text/plain", null, "");
        } else if (name.isEmpty()) {
            send(out, "200 OK", "text/html; charset=utf-8", screen.file("remote.html"), "");
        } else if (name.equals("familjen.woff2")) {
            send(out, "200 OK", "font/woff2", screen.file(name), "");
        } else if (name.equals("state")) {
            send(out, "200 OK", "application/json; charset=utf-8", text(screen.state(who)), "");
        } else if (name.equals("photo")) {
            boolean video = screen.isVideo();
            String save = first[1].endsWith("?guardar")
                    ? "Content-Disposition: attachment; filename=\"Facefinder." + (video ? "mp4" : "jpg") + "\"\r\n" : "";
            send(out, "200 OK", video ? "video/mp4" : "image/jpeg", screen.picture(null), save);
        } else if (who == HOME && name.startsWith("faces/")) {
            send(out, "200 OK", "image/jpeg", screen.picture(name), "");
        } else {
            send(out, "404 Not Found", "text/plain", null, "");
        }
    }

    private static String head(InputStream in) throws IOException {
        ByteArrayOutputStream all = new ByteArrayOutputStream();
        int end = 0;
        while (end < 4) { // until the empty line
            int one = in.read();
            if (one < 0 || all.size() > MOST_HEAD) {
                throw new IOException("It is not a question");
            }
            all.write(one);
            end = one == (end % 2 == 0 ? '\r' : '\n') ? end + 1 : one == '\r' ? 1 : 0;
        }
        return all.toString("UTF-8");
    }

    private static InputStream text(String text) {
        return new java.io.ByteArrayInputStream(text.getBytes(StandardCharsets.UTF_8));
    }

    private static void send(OutputStream out, String state, String type, InputStream body, String more) throws IOException {
        String told = body == null && state.startsWith("200") ? "404 Not Found" : state;
        out.write(("HTTP/1.1 " + told + "\r\nContent-Type: " + type + "\r\n" + more
                + "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
                + "X-Frame-Options: DENY\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
        if (body != null) {
            try (InputStream in = body) {
                byte[] some = new byte[1 << 16];
                for (int size = in.read(some); size >= 0; size = in.read(some)) {
                    out.write(some, 0, size);
                }
            }
        }
        out.flush();
    }
}
