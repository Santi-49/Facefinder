package es.facefinder.tv;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Handler;
import android.os.Looper;
import android.view.KeyEvent;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** The page with the photos, which the computer of the house serves. */
final class Photos {
    private static final String ADDRESS = "address";
    private static final int RETRY = 10_000;

    private Photos() {}

    /** Remember where the computer is. It is given once, when installing the app. */
    static void setAddress(Context context, String address) {
        if (address != null && address.startsWith("http://")) {
            preferences(context).edit().putString(ADDRESS, address).apply();
        }
    }

    static WebView create(Context context) {
        WebView view = new WebView(context);
        view.setBackgroundColor(Color.BLACK);
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setMediaPlaybackRequiresUserGesture(false); // videos start alone
        view.getSettings().setCacheMode(WebSettings.LOAD_DEFAULT);
        Handler handler = new Handler(Looper.getMainLooper());
        view.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView web, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    say(web, "No encuentro el ordenador. ¿Está encendido, con Facefinder abierto?");
                    handler.removeCallbacksAndMessages(null);
                    handler.postDelayed(() -> open(web), RETRY);
                }
            }
        });
        open(view);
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

    private static void open(WebView view) {
        String address = preferences(view.getContext()).getString(ADDRESS, null);
        if (address == null) {
            say(view, "Falta conectar la tele con el ordenador.");
        } else {
            view.loadUrl(address);
        }
    }

    private static void say(WebView view, String text) {
        String page = "<body style='margin:0;height:100vh;display:flex;align-items:center;"
                + "justify-content:center;background:#000;color:#a3b0a9;font:2.2vw sans-serif'>" + text;
        view.loadDataWithBaseURL(null, page, "text/html", "utf-8", null);
    }

    private static SharedPreferences preferences(Context context) {
        return context.getSharedPreferences("photos", Context.MODE_PRIVATE);
    }
}
