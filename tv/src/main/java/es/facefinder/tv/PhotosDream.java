package es.facefinder.tv;

import android.content.BroadcastReceiver;
import android.service.dreams.DreamService;
import android.view.KeyEvent;
import android.webkit.WebView;

/** The screensaver. The arrows, OK and those to play are for the page; other keys end it, as usual. */
public final class PhotosDream extends DreamService {
    private WebView view;
    private BroadcastReceiver volume;
    private Cast cast;

    @Override
    public void onAttachedToWindow() {
        super.onAttachedToWindow();
        setInteractive(true);
        setFullscreen(true);
        view = Photos.create(this);
        cast = new Cast(this, view);
        Photos.open(view);
        setContentView(view);
        view.requestFocus();
        volume = Photos.listen(this, view);
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (Photos.media(view, event)) {
            return true;
        }
        switch (event.getKeyCode()) {
            case KeyEvent.KEYCODE_DPAD_LEFT:
            case KeyEvent.KEYCODE_DPAD_RIGHT:
            case KeyEvent.KEYCODE_DPAD_UP:
            case KeyEvent.KEYCODE_DPAD_DOWN:
            case KeyEvent.KEYCODE_DPAD_CENTER:
            case KeyEvent.KEYCODE_ENTER:
                return view.dispatchKeyEvent(event);
            case KeyEvent.KEYCODE_VOLUME_UP:
            case KeyEvent.KEYCODE_VOLUME_DOWN:
            case KeyEvent.KEYCODE_VOLUME_MUTE:
                return super.dispatchKeyEvent(event);
            case KeyEvent.KEYCODE_BACK:
                if (event.getAction() == KeyEvent.ACTION_UP) {
                    Photos.goBack(view, this::wakeUp);
                }
                return true;
            default:
                if (event.getAction() == KeyEvent.ACTION_UP) {
                    wakeUp();
                }
                return true;
        }
    }

    @Override
    public void onDetachedFromWindow() {
        unregisterReceiver(volume);
        cast.stop();
        Photos.close(view);
        super.onDetachedFromWindow();
    }
}
