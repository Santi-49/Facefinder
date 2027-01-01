package es.facefinder.tv;

import android.Manifest;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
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
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * The photos that the computer left in a disk connected to the television, for when it is off. Without
 * such a disk nothing here does anything. The computer can write the first copy (see disk.py), or ask
 * the television to bring them all through the network.
 */
public final class Disk implements Remote.Screen {
    private static final String FONT = "familjen.woff2";
    static final String PAGE = "https://disk.facefinder/";
    private static final String TAG = "Facefinder";
    private static final String LIST = "list.json";
    private static final String GUESTS = "guests.json";
    private static final String RESTING = "resting";
    private static final String HOME_KEY = "home_key";
    private static final String GUEST_KEY = "guest_key";
    private static final String MARK = "facefinder.json";
    private static final int LISTED = 100; // copies between one list and the next
    private static final String NAME = "(photos/[0-9a-f]{2}|faces)/[0-9a-f]{24}\\.(jpg|mp4)";
    private static final String ORIGINAL = "original/";
    private static final long FREE = 500_000_000;
    private static final int RETRY = 60_000;
    private static final int SOON = 4_000;
    private static final int AGAIN = 10_000;
    private static final int ATTEND = 5_000;
    static final String ALONE = "alone";
    private static final int REFRESH = 6 * 3600_000;
    private static final AtomicBoolean busy = new AtomicBoolean();
    private static volatile int copied;
    private static volatile int total;
    private static volatile String problem = "";

    private final WebView view;
    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable again = this::refresh;
    private volatile boolean closed;
    private volatile JSONObject now = new JSONObject(); // what is on the screen, as the page tells it
    private Remote remote;

    /** Has to be made in the main thread, before the page is opened. */
    Disk(WebView view) {
        this.view = view;
        context = view.getContext().getApplicationContext();
        view.addJavascriptInterface(this, "Disk");
        main.postDelayed(again, RETRY);
    }

    void close() {
        closed = true;
        main.removeCallbacksAndMessages(null);
        shut();
    }

    /** Let the phones of the house in, while the photos of the disk are shown. */
    private void attendPhones() {
        if (remote == null) {
            try {
                remote = new Remote(this);
            } catch (IOException error) {
                Log.w(TAG, "The phones cannot be used", error);
            }
        }
    }

    private void shut() {
        if (remote != null) {
            remote.close();
            remote = null;
        }
        now = new JSONObject();
    }

    /** Where a phone sees and changes this, for the code on the screen, or nothing. */
    @JavascriptInterface
    public String phones() {
        Remote open = remote;
        String address = open == null ? null : open.address();
        return address == null ? "" : address + key(isVisited(context) ? GUEST_KEY : HOME_KEY) + "/";
    }

    /** The page tells what it shows. */
    @JavascriptInterface
    public void showing(String told) {
        try {
            now = new JSONObject(told);
        } catch (JSONException error) {
            now = new JSONObject();
        }
    }

    private String key(String name) {
        SharedPreferences kept = Photos.preferences(context);
        String key = kept.getString(name, "");
        if (key.isEmpty()) {
            byte[] some = new byte[8];
            new SecureRandom().nextBytes(some);
            StringBuilder made = new StringBuilder();
            for (byte one : some) {
                made.append(String.format("%02x", one));
            }
            key = made.toString();
            kept.edit().putString(name, key).apply();
        }
        return key;
    }

    private static JSONObject visit(Context context) {
        try {
            return new JSONObject(Photos.preferences(context).getString(GUESTS, "{}"));
        } catch (JSONException error) {
            return new JSONObject(); // nobody
        }
    }

    private static Set<String> names(JSONObject visit) {
        Set<String> all = new HashSet<>();
        JSONArray names = visit.optJSONArray("names");
        for (int i = 0; names != null && visit.optLong("until") > System.currentTimeMillis() && i < names.length(); i++) {
            all.add(names.optString(i));
        }
        return all;
    }

    private static boolean isVisited(Context context) {
        return !names(visit(context)).isEmpty();
    }

    /** The key of the guests ends with their visit, as they do not see the photos of the house. */
    @Override
    public int who(String key) {
        byte[] given = key.getBytes(StandardCharsets.UTF_8);
        if (MessageDigest.isEqual(given, key(HOME_KEY).getBytes(StandardCharsets.UTF_8))) {
            return Remote.HOME;
        }
        boolean guest = isVisited(context)
                && MessageDigest.isEqual(given, key(GUEST_KEY).getBytes(StandardCharsets.UTF_8));
        return guest ? Remote.GUEST : Remote.NOBODY;
    }

    @Override
    public String state(int who) {
        try {
            JSONObject told = new JSONObject(now.toString());
            told.remove("source");
            if (who != Remote.HOME) {
                told.remove("people");
                told.remove("guests");
            }
            return told.toString();
        } catch (JSONException error) {
            return "{}";
        }
    }

    @Override
    public InputStream picture(String name) {
        String source = name == null ? now.optString("source") : name;
        if (source.isEmpty() || name != null && !name.matches(NAME)) {
            return null;
        }
        return answer(context, PAGE + source).getData();
    }

    @Override
    public boolean isVideo() {
        return now.optBoolean("video");
    }

    @Override
    public InputStream file(String name) {
        try {
            return context.getAssets().open(name);
        } catch (IOException error) {
            return null;
        }
    }

    @Override
    public void act(String asked) {
        String told;
        try {
            told = new JSONObject(asked).toString(); // only data gets to the page
        } catch (JSONException error) {
            return;
        }
        main.post(() -> {
            if (!closed) {
                view.evaluateJavascript("window.asked && window.asked(" + JSONObject.quote(told) + ")", null);
            }
        });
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

    /** Start to use the first disk that is connected, or go on. The page calls it when asked to. */
    @JavascriptInterface
    public void use() {
        File folder = ours(context);
        if (folder == null) {
            File disk = removable(context);
            if (disk == null) {
                return;
            }
            folder = new File(disk, "Facefinder");
            try {
                write(new File(folder, MARK), text("{\"facefinder\": 1}"));
                new File(folder, ".nomedia").createNewFile();
            } catch (IOException error) {
                Log.w(TAG, "The disk cannot be used", error);
                problem = "write";
                return;
            }
        }
        problem = "";
        main.post(this::refresh);
    }

    /** Delete our copies, and nothing else. */
    @JavascriptInterface
    public void leave() {
        File folder = ours(context);
        if (folder == null || !busy.compareAndSet(false, true)) {
            return;
        }
        new Thread(() -> {
            try {
                for (String name : new String[] {LIST, MARK, ".nomedia"}) {
                    new File(folder, name).delete();
                }
                tidy(folder, new HashSet<>());
                folder.delete();
                copied = total = 0;
            } finally {
                busy.set(false);
            }
        }).start();
    }

    /** Who the guests are, as the last one who said it: the computer, or somebody with the remote. */
    @JavascriptInterface
    public String told() {
        return Photos.preferences(context).getString(GUESTS, "null");
    }

    /** Remember who the guests are, or null, for when the computer does not answer. */
    @JavascriptInterface
    public void guests(String told) {
        Set<String> before = names(visit(context));
        Photos.preferences(context).edit().putString(GUESTS, told).apply();
        if (before.isEmpty() || !names(visit(context)).containsAll(before)) {
            Photos.preferences(context).edit().remove(GUEST_KEY).apply(); // the others see no more
        }
        now = new JSONObject(); // until the page shows one of theirs
    }

    /** Whether only the time is shown, and if it was said here while the computer was off, or null. */
    @JavascriptInterface
    public String resting() {
        return Photos.preferences(context).getString(RESTING, "null");
    }

    /** Remember to show only the time, or the photos again, until somebody changes it. */
    @JavascriptInterface
    public void rest(boolean on, boolean here) {
        String told = "{\"on\":" + on + ",\"here\":" + here + "}";
        Photos.preferences(context).edit().putString(RESTING, told).apply();
    }

    /** What the computer tells the user about the disk. */
    @JavascriptInterface
    public String status() {
        File folder = ours(context);
        File place = folder != null ? folder : removable(context);
        try {
            return new JSONObject()
                    .put("there", place != null)
                    .put("used", folder != null)
                    .put("busy", busy.get())
                    .put("copied", copied)
                    .put("total", total)
                    .put("free", place == null ? 0 : place.getUsableSpace())
                    .put("problem", problem)
                    .put("version", version(context))
                    .put("originals", mayRead(context))
                    .toString();
        } catch (JSONException error) {
            return "{}";
        }
    }

    private static int version(Context context) {
        try {
            return context.getPackageManager().getPackageInfo(context.getPackageName(), 0).versionCode;
        } catch (PackageManager.NameNotFoundException error) {
            return 0;
        }
    }

    /** Whether it can show the photos of the user that are in the disk. The computer lets it. */
    private static boolean mayRead(Context context) {
        String permission = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                ? Manifest.permission.READ_MEDIA_IMAGES : Manifest.permission.READ_EXTERNAL_STORAGE;
        return context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    /** A photo of the user in the same disk as our folder, or null if it cannot be read. */
    private static File original(File folder, String name) throws IOException {
        File disk = folder;
        for (int i = 0; i < 5 && disk != null; i++) { // Android/data/es.facefinder.tv/files/Facefinder
            disk = disk.getParentFile();
        }
        if (disk == null || !name.toLowerCase(Locale.ROOT).matches("(?s).+\\.jpe?g")) {
            return null;
        }
        File found = new File(disk, name).getCanonicalFile();
        boolean inside = found.getPath().startsWith(disk.getCanonicalPath() + File.separator);
        return inside && found.isFile() && found.canRead() ? found : null;
    }

    /**
     * Show the photos of a computer or, if none answers soon, those of the disk. A computer that is
     * off does not refuse: the page would wait for it two minutes, in black.
     */
    void start() {
        if (isAlone() && folder(context) != null) {
            show();
            return;
        }
        find(() -> {
            if (folder(context) != null) {
                show();
            } else {
                Photos.lost(view);
                main.postDelayed(this::start, AGAIN);
            }
        });
    }

    /** Open the page of the first computer that answers, or do something else. */
    private void find(Runnable otherwise) {
        String[] addresses = Photos.addresses(context);
        new Thread(() -> {
            String found = null;
            for (String address : addresses) {
                if (found == null && answers(address)) {
                    found = address;
                }
            }
            String there = found;
            main.post(() -> {
                if (closed) {
                    return;
                }
                if (there != null) {
                    shut();
                    view.loadUrl(there);
                } else {
                    otherwise.run();
                }
            });
        }).start();
    }

    private static boolean answers(String address) {
        try {
            HttpURLConnection line = connect(address);
            line.setConnectTimeout(SOON);
            line.setReadTimeout(SOON);
            return line.getResponseCode() == 200;
        } catch (IOException | RuntimeException error) {
            return false;
        }
    }

    /** Show the photos of the disk, and look for the computer from time to time. */
    void show() {
        if (!closed) {
            attendPhones();
            view.loadUrl(PAGE);
            main.postDelayed(this::look, isAlone() ? ATTEND : RETRY);
        }
    }

    private void look() {
        if (isAlone() && folder(context) != null) {
            attend();
        } else {
            find(() -> main.postDelayed(this::look, RETRY));
        }
    }

    private boolean isAlone() {
        return Photos.preferences(context).getBoolean(ALONE, false);
    }

    /** Go on with the disk although there are computers, until somebody asks one of them for it. */
    @JavascriptInterface
    public boolean alone() {
        if (folder(context) == null) {
            return false;
        }
        Photos.preferences(context).edit().putBoolean(ALONE, true).apply();
        main.post(() -> {
            main.removeCallbacksAndMessages(null);
            main.postDelayed(again, RETRY);
            show();
        });
        return true;
    }

    /** Look for a computer that wants the television. */
    private void attend() {
        new Thread(() -> {
            String found = null;
            for (String address : Photos.computers(context)) {
                if (found == null && address != null && wants(address)) {
                    found = address;
                }
            }
            String there = found;
            main.post(() -> {
                if (closed) {
                    return;
                }
                if (there == null) {
                    main.postDelayed(this::look, ATTEND);
                    return;
                }
                Photos.preferences(context).edit().remove(ALONE).apply();
                Photos.move(context, there);
                shut();
                view.loadUrl(there);
            });
        }).start();
    }

    private static boolean wants(String address) {
        try {
            HttpURLConnection line = connect(address + "/wants");
            line.setConnectTimeout(SOON);
            line.setReadTimeout(SOON);
            return line.getResponseCode() == 200 && "true".equals(new String(read(line), "UTF-8").trim());
        } catch (IOException | RuntimeException error) {
            return false;
        }
    }

    /** Give the page what it asks for: itself, or a file of the disk. */
    static WebResourceResponse answer(Context context, String address) {
        String name = address.substring(PAGE.length());
        try {
            if (name.isEmpty()) {
                return new WebResourceResponse("text/html", "utf-8", context.getAssets().open("disk.html"));
            }
            if (name.equals(FONT)) {
                return new WebResourceResponse("font/woff2", null, context.getAssets().open(FONT));
            }
            if (name.equals(GUESTS)) {
                String told = Photos.preferences(context).getString(GUESTS, "null");
                return new WebResourceResponse("application/json", "utf-8", text(told));
            }
            File folder = folder(context);
            if (folder != null && name.startsWith(ORIGINAL)) {
                File found = original(folder, Uri.decode(name.substring(ORIGINAL.length())));
                if (found != null) {
                    return new WebResourceResponse("image/jpeg", null, new FileInputStream(found));
                }
            }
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

    /** The folder of the app in a disk, once it is used, although it has no photos yet. */
    private static File ours(Context context) {
        for (File place : context.getExternalFilesDirs(null)) {
            File folder = place == null ? null : new File(place, "Facefinder");
            if (folder != null && (new File(folder, MARK).exists() || new File(folder, LIST).exists())) {
                return folder;
            }
        }
        return null;
    }

    /** The folder of the app in the disk with more room, never in the television itself. */
    private static File removable(Context context) {
        File best = null;
        for (File place : context.getExternalFilesDirs(null)) {
            if (place != null && Environment.isExternalStorageRemovable(place)
                    && (best == null || place.getUsableSpace() > best.getUsableSpace())) {
                best = place;
            }
        }
        return best;
    }

    /** Bring the new photos from the computer, one at a time and one thread at most. */
    private void refresh() {
        String home = Photos.address(context);
        File folder = ours(context);
        if (folder != null && home != null && busy.compareAndSet(false, true)) {
            new Thread(() -> {
                try {
                    // Each computer of the house has its photos, and tells where the others are
                    Set<String> asked = new HashSet<>();
                    for (String address : Photos.computers(context)) {
                        try {
                            asked.add(address);
                            Photos.setOthers(context, bring(address, folder));
                        } catch (Exception error) { // the computer or the disk may go at any moment
                            Log.i(TAG, "The disk will be brought up to date later: " + error);
                        }
                    }
                    for (String address : Photos.computers(context)) {
                        if (asked.add(address)) { // it has just been known
                            try {
                                bring(address, folder);
                            } catch (Exception error) {
                                Log.i(TAG, "The disk will be brought up to date later: " + error);
                            }
                        }
                    }
                } finally {
                    busy.set(false);
                    if (!closed && copied < total) {
                        main.post(() -> next(RETRY)); // the computer went off in the middle
                    }
                }
            }).start();
        }
        next(REFRESH);
    }

    private void next(int wait) {
        main.removeCallbacks(again);
        main.postDelayed(again, wait);
    }

    /** Bring what a computer has. Return where the others of the house are. */
    private JSONArray bring(String address, File folder) throws Exception {
        byte[] text = ask(address + "/disk", new File(folder, LIST));
        JSONObject all = new JSONObject(new String(text, StandardCharsets.UTF_8));
        JSONArray photos = all.getJSONArray("photos");
        Set<String> wanted = new HashSet<>();
        JSONArray here = new JSONArray(); // those that can already be shown
        boolean first = !new File(folder, LIST).exists();
        total = photos.length();
        copied = 0;
        faces(address, folder, all.optJSONArray("people"), wanted);
        for (int i = 0; i < photos.length(); i++) {
            String name = photos.getJSONObject(i).getString("file");
            if (!name.matches(NAME)) {
                continue;
            }
            String own = photos.getJSONObject(i).optString("original");
            if (!own.isEmpty()) {
                if (original(folder, own) != null) { // it needs no copy
                    here.put(photos.getJSONObject(i));
                    copied++;
                    continue;
                }
                photos.getJSONObject(i).remove("original");
            }
            wanted.add(name);
            File target = new File(folder, name);
            if (target.length() > 0) {
                here.put(photos.getJSONObject(i));
                copied++;
                continue;
            }
            boolean full = folder.getUsableSpace() < FREE;
            if (full) {
                problem = "full";
            }
            if (closed || full) {
                if (first) {
                    list(folder, all, here);
                }
                return all.optJSONArray("others"); // the next time it goes on from here
            }
            try {
                write(target, connect(address + "/disk/" + name).getInputStream());
                here.put(photos.getJSONObject(i));
                copied++;
                if (first && here.length() % LISTED == 0) {
                    list(folder, all, here); // it can already be used without the computer
                }
            } catch (java.net.SocketException | java.net.SocketTimeoutException error) {
                if (first) {
                    list(folder, all, here);
                }
                throw error; // the computer has gone: the rest would fail too
            } catch (IOException error) {
                if (!folder.isDirectory()) {
                    throw error;
                }
                Log.i(TAG, "Not brought: " + name);
            }
        }
        if (wanted.isEmpty() && here.length() == 0) {
            return null; // something is wrong in the computer: better what there is than nothing
        }
        list(folder, all, here);
        tidy(folder, wanted);
        return all.optJSONArray("others");
    }

    /** Tell a computer what there is in the disk, so that it says how it has to be. */
    private static byte[] ask(String address, File list) throws IOException {
        if (list.length() > 0) {
            HttpURLConnection line = connect(address);
            line.setDoOutput(true);
            line.setRequestProperty("Content-Type", "application/json");
            try (OutputStream out = line.getOutputStream(); InputStream in = new FileInputStream(list)) {
                copy(in, out);
            }
            if (line.getResponseCode() == 200) {
                return read(line);
            }
            if (line.getResponseCode() != 405) { // an older version, which only gives its own
                throw new IOException("It answers " + line.getResponseCode());
            }
        }
        return read(connect(address));
    }

    /** Bring the pictures of who can be a guest. They are few, and go first. */
    private void faces(String address, File folder, JSONArray people, Set<String> wanted) throws Exception {
        for (int i = 0; people != null && i < people.length(); i++) {
            String name = people.getJSONObject(i).getString("face");
            File target = new File(folder, name);
            if (!name.matches(NAME) || closed) {
                continue;
            }
            wanted.add(name);
            if (target.length() == 0) {
                try {
                    write(target, connect(address + "/disk/" + name).getInputStream());
                } catch (java.net.SocketException | java.net.SocketTimeoutException error) {
                    throw error;
                } catch (IOException error) {
                    Log.i(TAG, "Not brought: " + name);
                }
            }
        }
    }

    /** Write what there is, never what is missing. */
    private static void list(File folder, JSONObject all, JSONArray here) throws IOException, JSONException {
        JSONObject some = new JSONObject().put("seconds", all.optInt("seconds", 60)).put("photos", here);
        some.put("people", all.has("people") ? all.getJSONArray("people") : new JSONArray());
        write(new File(folder, LIST), text(some.toString()));
    }

    private static InputStream text(String text) {
        return new java.io.ByteArrayInputStream(text.getBytes(StandardCharsets.UTF_8));
    }

    /** Delete the copies that are not wanted. */
    private static void tidy(File folder, Set<String> wanted) {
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
        String[] faces = new File(folder, "faces").list();
        for (String one : faces == null ? new String[0] : faces) {
            if (("faces/" + one).matches(NAME) && !wanted.contains("faces/" + one)) {
                new File(folder, "faces/" + one).delete();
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
        // Without waiting for the disk after each one, which takes longer than the copy itself. If it
        // is taken out in the middle, the page passes over a photo that cannot be read
        try (InputStream in = from; FileOutputStream out = new FileOutputStream(partial)) {
            copy(in, out);
            if (target.getName().equals(LIST)) {
                out.getFD().sync();
            }
        }
        if (!partial.renameTo(target)) {
            throw new IOException("It cannot be written");
        }
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] some = new byte[1 << 16];
        for (int size = in.read(some); size >= 0; size = in.read(some)) {
            out.write(some, 0, size);
        }
    }
}
