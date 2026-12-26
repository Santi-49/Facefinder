package es.facefinder.tv;

import android.content.Context;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;
import android.support.v4.media.MediaMetadataCompat;
import android.support.v4.media.session.MediaSessionCompat;
import android.support.v4.media.session.PlaybackStateCompat;
import android.util.Log;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import com.google.android.gms.cast.tv.CastReceiverContext;
import com.google.android.gms.cast.tv.CastReceiverOptions;
import com.google.android.gms.cast.tv.ReceiverOptionsProvider;

/**
 * Tells the phones of the house what is shown, with buttons to move on. Only for whoever has
 * registered the app in Google Cast. Whatever fails here, the photos go on.
 */
public final class Cast {
    private static final String TAG = "Facefinder";
    private static final String APP = "cast";
    private static final long ACTIONS = PlaybackStateCompat.ACTION_PLAY
            | PlaybackStateCompat.ACTION_PAUSE
            | PlaybackStateCompat.ACTION_STOP
            | PlaybackStateCompat.ACTION_PLAY_PAUSE
            | PlaybackStateCompat.ACTION_SKIP_TO_NEXT
            | PlaybackStateCompat.ACTION_SKIP_TO_PREVIOUS;
    private static boolean ready;

    private final Context context;
    private final WebView view;
    private final Handler main = new Handler(Looper.getMainLooper());
    private MediaSessionCompat session;
    private boolean control;

    /** Has to be made in the main thread, before the page is opened. */
    Cast(Context context, WebView view) {
        this.context = context;
        this.view = view;
        view.addJavascriptInterface(this, "Television");
        start();
    }

    /** The page tells which app was registered, or none. */
    @JavascriptInterface
    public void register(String app) {
        main.post(() -> {
            if (!app.equals(appOf(context))) {
                Photos.preferences(context).edit().putString(APP, app).apply();
                stop();
                start();
            }
        });
    }

    /** Another computer of the house shows its photos from now on. The page goes there by itself. */
    @JavascriptInterface
    public void move(String address) {
        Photos.move(context, address);
    }

    /** The same, as the computers with Facefinder 1.8 or before ask for it. */
    @JavascriptInterface
    public void show(String title, String subtitle, boolean paused, boolean allowed) {
        play(title, subtitle, paused, allowed, 0, 0);
    }

    /**
     * The page tells what is seen now, and whether the phones may change it. Cast does not say which
     * phone it is, so it is for all of them or for none.
     */
    @JavascriptInterface
    public void play(String title, String subtitle, boolean paused, boolean allowed, int length, int position) {
        main.post(() -> {
            control = allowed;
            if (session == null) {
                return;
            }
            session.setMetadata(new MediaMetadataCompat.Builder()
                    // Without an identifier the phones take it as if nothing were played
                    .putString(MediaMetadataCompat.METADATA_KEY_MEDIA_ID, title + subtitle)
                    .putString(MediaMetadataCompat.METADATA_KEY_TITLE, title)
                    .putString(MediaMetadataCompat.METADATA_KEY_DISPLAY_TITLE, title)
                    .putString(MediaMetadataCompat.METADATA_KEY_ARTIST, subtitle)
                    .putString(MediaMetadataCompat.METADATA_KEY_DISPLAY_SUBTITLE, subtitle)
                    // Cast needs it, also for a photo: it is how long it stays
                    .putLong(MediaMetadataCompat.METADATA_KEY_DURATION, length)
                    .build());
            session.setPlaybackState(new PlaybackStateCompat.Builder()
                    .setActions(allowed ? ACTIONS : 0)
                    .setState(paused ? PlaybackStateCompat.STATE_PAUSED : PlaybackStateCompat.STATE_PLAYING,
                            position, paused ? 0f : 1f)
                    .build());
        });
    }

    void open(Intent intent) {
        try {
            if (session != null) {
                CastReceiverContext.getInstance().getMediaManager().onNewIntent(intent);
            }
        } catch (Throwable error) {
            Log.w(TAG, "Cast did not understand how it was opened", error);
        }
    }

    private void start() {
        if (appOf(context).isEmpty()) {
            return;
        }
        try {
            if (!ready) {
                CastReceiverContext.initInstance(context.getApplicationContext());
                ready = true;
            }
            session = new MediaSessionCompat(context, TAG);
            session.setCallback(new MediaSessionCompat.Callback() {
                @Override
                public void onPlay() {
                    press("play");
                }

                @Override
                public void onPause() {
                    press("pause");
                }

                @Override
                public void onStop() {
                    press("pause");
                }

                @Override
                public void onSkipToNext() {
                    press("next");
                }

                @Override
                public void onSkipToPrevious() {
                    press("previous");
                }
            });
            session.setRepeatMode(PlaybackStateCompat.REPEAT_MODE_NONE);
            session.setShuffleMode(PlaybackStateCompat.SHUFFLE_MODE_NONE);
            session.setActive(true);
            CastReceiverContext cast = CastReceiverContext.getInstance();
            cast.getMediaManager().setSessionCompatToken(session.getSessionToken());
            cast.start();
            Log.i(TAG, "Cast has started");
        } catch (Throwable error) { // old or missing services of Google
            Log.w(TAG, "Cast could not start", error);
            stop();
        }
    }

    void stop() {
        if (session == null) {
            return;
        }
        try {
            CastReceiverContext cast = CastReceiverContext.getInstance();
            cast.getMediaManager().setSessionCompatToken(null);
            cast.stop();
        } catch (Throwable error) {
            Log.w(TAG, "Cast could not stop", error);
        }
        session.release();
        session = null;
    }

    private void press(String button) {
        if (control) {
            view.evaluateJavascript("window.media && window.media('" + button + "')", null);
        }
    }

    static String appOf(Context context) {
        return Photos.preferences(context).getString(APP, "");
    }

    /** The library asks for this by its name, which is in the manifest. */
    public static final class Options implements ReceiverOptionsProvider {
        @Override
        public CastReceiverOptions getOptions(Context context) {
            return new CastReceiverOptions.Builder(context)
                    .setCastAppId(appOf(context))
                    .setStatusText(context.getString(R.string.name))
                    .build();
        }
    }
}
