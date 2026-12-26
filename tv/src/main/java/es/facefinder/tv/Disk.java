package es.facefinder.tv;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * The photos that the computer left in a disk connected to the television, for when it is off. Without
 * such a disk nothing here does anything. See disk.py, which writes the first copy.
 */
public final class Disk {
    static final String PAGE = "https://disk.facefinder/";
    private static final String TAG = "Facefinder";
    private static final String LIST = "list.json";
    private static final String NAME = "photos/[0-9a-f]{2}/[0-9a-f]{24}\\.(jpg|mp4)";
    private static final long FREE = 500_000_000;
    private static final int RETRY = 60_000;
    private static final int REFRESH = 6 * 3600_000;
    private static final AtomicBoolean busy = new AtomicBoolean();

    private final WebView view;
    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile boolean closed;

    /** Has to be made in the main thread, before the page is opened. */
    Disk(WebView view) {
        this.view = view;
        context = view.getContext().getApplicationContext();
        view.addJavascriptInterface(this, "Disk");
        main.postDelayed(this::refresh, RETRY);
    }

    void close() {
        closed = true;
        main.removeCallbacksAndMessages(null);
    }

    /** The page tells that the computer does not answer. Return whether the disk goes on. */
    @JavascriptInterface
    public boolean open() {
        if (folder(context) == null) {
            return false;
        }
        main.post(this::show);
        return true;
    }

    /** Show the photos of the disk, and look for the computer from time to time. */
    void show() {
        if (!closed) {
            view.loadUrl(PAGE);
            main.postDelayed(this::look, RETRY);
        }
    }

    private void look() {
        String address = Photos.address(context);
        new Thread(() -> {
            boolean there = false;
            try {
                there = connect(address).getResponseCode() == 200;
            } catch (IOException | RuntimeException error) {
                // it is still off
            }
            boolean found = there;
            main.post(() -> {
                if (closed) {
                    return;
                }
                if (found) {
                    Photos.open(view);
                } else {
                    main.postDelayed(this::look, RETRY);
                }
            });
        }).start();
    }

    /** Give the page what it asks for: itself, or a file of the disk. */
    static WebResourceResponse answer(Context context, String address) {
        String name = address.substring(PAGE.length());
        try {
            if (name.isEmpty()) {
                return new WebResourceResponse("text/html", "utf-8", context.getAssets().open("disk.html"));
            }
            File folder = folder(context);
            if (folder != null && (name.equals(LIST) || name.matches(NAME))) {
                String type = name.endsWith("jpg") ? "image/jpeg" : name.endsWith("mp4") ? "video/mp4" : "application/json";
                return new WebResourceResponse(type, null, new FileInputStream(new File(folder, name)));
            }
        } catch (IOException error) {
            Log.w(TAG, "The disk could not be read", error);
        }
        return new WebResourceResponse("text/plain", "utf-8", 404, "Not found", null, null);
    }

    /** The folder of the app in the first disk that has photos, or null. */
    static File folder(Context context) {
        for (File place : context.getExternalFilesDirs(null)) {
            if (place != null) {
                File folder = new File(place, "Facefinder");
                if (new File(folder, LIST).length() > 0) {
                    return folder;
                }
            }
        }
        return null;
    }

    /** Bring the new photos from the computer, one at a time and one thread at most. */
    private void refresh() {
        String address = Photos.address(context);
        File folder = folder(context);
        if (folder != null && address != null && busy.compareAndSet(false, true)) {
            new Thread(() -> {
                try {
                    bring(address, folder);
                } catch (Exception error) { // the computer or the disk may go at any moment
                    Log.i(TAG, "The disk will be brought up to date later: " + error);
                } finally {
                    busy.set(false);
                }
            }).start();
        }
        main.postDelayed(this::refresh, REFRESH);
    }

    private void bring(String address, File folder) throws Exception {
        byte[] text = read(connect(address + "/disk"));
        JSONArray photos = new JSONObject(new String(text, StandardCharsets.UTF_8)).getJSONArray("photos");
        Set<String> wanted = new HashSet<>();
        for (int i = 0; i < photos.length(); i++) {
            String name = photos.getJSONObject(i).getString("file");
            if (!name.matches(NAME)) {
                continue;
            }
            wanted.add(name);
            File target = new File(folder, name);
            if (target.length() > 0) {
                continue;
            }
            if (closed || folder.getUsableSpace() < FREE) {
                return; // the list stays as it was, and the next time it goes on from here
            }
            try {
                write(target, connect(address + "/disk/" + name).getInputStream());
            } catch (IOException error) {
                if (!folder.isDirectory()) {
                    throw error;
                }
                Log.i(TAG, "Not brought: " + name);
            }
        }
        if (wanted.isEmpty()) {
            return; // something is wrong in the computer: better what there is than nothing
        }
        // A photo that could not be brought is passed over by the page
        write(new File(folder, LIST), new java.io.ByteArrayInputStream(text));
        File[] places = new File(folder, "photos").listFiles();
        for (File place : places == null ? new File[0] : places) {
            String[] names = place.list();
            for (String one : names == null ? new String[0] : names) {
                String name = "photos/" + place.getName() + "/" + one;
                if (name.matches(NAME) && !wanted.contains(name)) {
                    new File(folder, name).delete();
                }
            }
        }
    }

    private static HttpURLConnection connect(String address) throws IOException {
        HttpURLConnection line = (HttpURLConnection) new URL(address).openConnection();
        line.setConnectTimeout(5_000);
        line.setReadTimeout(60_000);
        return line;
    }

    private static byte[] read(HttpURLConnection line) throws IOException {
        try (InputStream in = line.getInputStream()) {
            java.io.ByteArrayOutputStream all = new java.io.ByteArrayOutputStream();
            copy(in, all);
            return all.toByteArray();
        }
    }

    private static void write(File target, InputStream from) throws IOException {
        File partial = new File(target.getPath() + ".part");
        target.getParentFile().mkdirs();
        try (InputStream in = from; FileOutputStream out = new FileOutputStream(partial)) {
            copy(in, out);
            out.getFD().sync();
        }
        if (!partial.renameTo(target)) {
            throw new IOException("It cannot be written");
        }
    }

    private static void copy(InputStream in, java.io.OutputStream out) throws IOException {
        byte[] some = new byte[1 << 16];
        for (int size = in.read(some); size >= 0; size = in.read(some)) {
            out.write(some, 0, size);
        }
    }
}
