package es.facefinder.tv;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.media.AudioManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.view.KeyEvent;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import org.json.JSONArray;

/** The page with the photos, which the computer of the house serves. */
final class Photos {
    private static final String ADDRESS = "address";
    private static final String OTHERS = "others";
    private static final String NOW_AT = "now_at";
    private static final int RETRY = 10_000;
    private static final String CLOCK = "Reloj";
    private static final String VOLUME = "android.media.VOLUME_CHANGED_ACTION";
    private static final String STREAM = "android.media.EXTRA_VOLUME_STREAM_TYPE";
    private static final String NOW = "android.media.EXTRA_VOLUME_STREAM_VALUE";
    private static final String BEFORE = "android.media.EXTRA_PREV_VOLUME_STREAM_VALUE";

    /** Only something in the same house, as the page can use the disk of the television. */
    private static final String HOUSE = "http://(10\\.\\d+|192\\.168|172\\.(1[6-9]|2\\d|3[01]))"
            + "\\.\\d+\\.\\d+(:\\d+)?/.*";

    private Photos() {}

    private static boolean isHouse(String address) {
        return address != null && address.matches(HOUSE);
    }

    /** Remember where the computer is. It is given once, when installing the app. */
    static void setAddress(Context context, String address) {
        if (isHouse(address)) {
            preferences(context).edit().putString(ADDRESS, address).remove(NOW_AT).remove(Disk.ALONE).apply();
        }
    }

    /**
     * Remember that another computer of the house shows its photos from now on. The first one is not
     * forgotten: it does it while that one is off, and what is in the disk comes from it.
     */
    static void move(Context context, String address) {
        if (isHouse(address)) {
            preferences(context).edit().putString(NOW_AT, address).apply();
        }
    }

    /** Where the photos may be, the best place first. */
    static String[] addresses(Context context) {
        String home = address(context);
        String now = preferences(context).getString(NOW_AT, home);
        return now.equals(home) ? new String[] {home} : new String[] {now, home};
    }

    /** All the computers of the house that may have photos for the disk, the first one first. */
    static List<String> computers(Context context) {
        List<String> all = new ArrayList<>(Arrays.asList(address(context)));
        for (String address : addresses(context)) {
            if (!all.contains(address)) {
                all.add(address);
            }
        }
        for (String address : preferences(context).getString(OTHERS, "").split(" ")) {
            if (isHouse(address) && !all.contains(address)) {
                all.add(address);
            }
        }
        return all;
    }

    /** Remember where the other computers of the house are, if one says it. */
    static void setOthers(Context context, JSONArray told) {
        if (told != null && told.length() > 0) {
            StringBuilder all = new StringBuilder();
            for (int i = 0; i < told.length(); i++) {
                all.append(told.optString(i)).append(' ');
            }
            preferences(context).edit().putString(OTHERS, all.toString()).apply();
        }
    }

    static WebView create(Context context) {
        WebView view = new WebView(context);
        view.setTag(new Disk(view));
        view.setBackgroundColor(Color.BLACK);
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setMediaPlaybackRequiresUserGesture(false); // videos start alone
        view.getSettings().setCacheMode(WebSettings.LOAD_DEFAULT);
        Handler handler = new Handler(Looper.getMainLooper());
        view.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView web, WebResourceRequest request) {
                String address = request.getUrl().toString();
                return !isHouse(address) && !address.startsWith(Disk.PAGE); // it does not go there
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView web, WebResourceRequest request) {
                String address = request.getUrl().toString();
                return address.startsWith(Disk.PAGE) ? Disk.answer(context, address) : null;
            }

            @Override
            public void onReceivedError(WebView web, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    if (Disk.folder(context) != null) {
                        ((Disk) web.getTag()).show();
                        return;
                    }
                    lost(web);
                    handler.removeCallbacksAndMessages(null);
                    handler.postDelayed(() -> open(web), RETRY);
                }
            }
        });
        return view;
    }

    /** Close the settings of the page, or leave if they were not open. */
    static void goBack(WebView view, Runnable leave) {
        view.evaluateJavascript("!!window.goBack && window.goBack()", closed -> {
            if (!"true".equals(closed)) {
                leave.run();
            }
        });
    }

    /** Tell the page about the buttons to play of the remote. Return whether it was one of them. */
    static boolean media(WebView view, KeyEvent event) {
        String button = button(event.getKeyCode());
        if (button != null && event.getAction() == KeyEvent.ACTION_UP) {
            view.evaluateJavascript("window.media && window.media('" + button + "')", null);
        }
        return button != null;
    }

    /**
     * Tell the page when the television is turned up, so that a silent video is heard. Televisions
     * keep the volume buttons for themselves: only the change is known.
     */
    static BroadcastReceiver listen(Context context, WebView view) {
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context from, Intent change) {
                boolean media = change.getIntExtra(STREAM, -1) == AudioManager.STREAM_MUSIC;
                if (media && change.getIntExtra(NOW, 0) > change.getIntExtra(BEFORE, 0)) {
                    view.evaluateJavascript("window.louder && window.louder()", null);
                }
            }
        };
        IntentFilter volume = new IntentFilter(VOLUME);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            context.registerReceiver(receiver, volume, Context.RECEIVER_EXPORTED);
        } else {
            context.registerReceiver(receiver, volume);
        }
        return receiver;
    }

    private static String button(int key) {
        switch (key) {
            case KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE:
            case KeyEvent.KEYCODE_HEADSETHOOK:
                return "toggle";
            case KeyEvent.KEYCODE_MEDIA_PLAY:
                return "play";
            case KeyEvent.KEYCODE_MEDIA_PAUSE:
            case KeyEvent.KEYCODE_MEDIA_STOP:
                return "pause";
            case KeyEvent.KEYCODE_MEDIA_NEXT:
            case KeyEvent.KEYCODE_MEDIA_FAST_FORWARD:
            case KeyEvent.KEYCODE_MEDIA_SKIP_FORWARD:
            case KeyEvent.KEYCODE_MEDIA_STEP_FORWARD:
                return "next";
            case KeyEvent.KEYCODE_MEDIA_PREVIOUS:
            case KeyEvent.KEYCODE_MEDIA_REWIND:
            case KeyEvent.KEYCODE_MEDIA_SKIP_BACKWARD:
            case KeyEvent.KEYCODE_MEDIA_STEP_BACKWARD:
                return "previous";
            default:
                return null;
        }
    }

    static void open(WebView view) {
        String address = address(view.getContext());
        if (address == null) {
            say(view, "Falta conectar la tele con el ordenador.");
        } else {
            ((Disk) view.getTag()).start();
        }
    }

    static String address(Context context) {
        return preferences(context).getString(ADDRESS, null);
    }

    static void close(WebView view) {
        ((Disk) view.getTag()).close();
        view.destroy();
    }

    /** Show the time while there are no photos. What is wrong is only said to who presses a button. */
    static void lost(WebView view) {
        if (CLOCK.equals(view.getTitle())) {
            return; // it goes on, as to open it again would be seen
        }
        // It moves a little each minute, so as not to mark the screen
        String page = "<title>" + CLOCK + "</title><meta charset=utf-8>"
                + "<body style='margin:0;height:100vh;overflow:hidden;background:#000'>"
                + "<div id=c style='position:absolute;left:4vw;bottom:3.4vw;color:#d5dbd8;"
                + "font:600 5vw sans-serif'></div><div id=t style='position:absolute;right:4vw;"
                + "bottom:4.4vw;color:#a3b0a9;font:1.7vw sans-serif' hidden>"
                + "No encuentro el ordenador. ¿Está encendido, con Facefinder abierto?</div>"
                + "<script>var h;function k(){var d=new Date(),m=d.getMinutes();"
                + "c.textContent=d.getHours()+':'+(m<10?'0':'')+m;"
                + "c.style.transform='translate('+(m%7)*.4+'vw,-'+(m%5)*.4+'vw)'}"
                + "k();setInterval(k,1000);onkeydown=function(){t.hidden=false;clearTimeout(h);"
                + "h=setTimeout(function(){t.hidden=true},8000)}</script>";
        view.loadDataWithBaseURL(null, page, "text/html", "utf-8", null);
    }

    private static void say(WebView view, String text) {
        String page = "<body style='margin:0;height:100vh;display:flex;align-items:center;"
                + "justify-content:center;background:#000;color:#a3b0a9;font:2.2vw sans-serif'>" + text;
        view.loadDataWithBaseURL(null, page, "text/html", "utf-8", null);
    }

    static SharedPreferences preferences(Context context) {
        return context.getSharedPreferences("photos", Context.MODE_PRIVATE);
    }
}
