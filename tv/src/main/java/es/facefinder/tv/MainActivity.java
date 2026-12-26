package es.facefinder.tv;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Intent;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.WindowManager;
import android.webkit.WebView;

/** Shows the photos when the app is opened by hand. */
public final class MainActivity extends Activity {
    private WebView view;
    private BroadcastReceiver volume;
    private Cast cast;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        start(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        stop();
        start(intent);
    }

    private void start(Intent intent) {
        Photos.setAddress(this, intent.getStringExtra("address"));
        view = Photos.create(this);
        cast = new Cast(this, view);
        cast.open(intent);
        Photos.open(view);
        setContentView(view);
        view.requestFocus();
        volume = Photos.listen(this, view);
    }

    private void stop() {
        unregisterReceiver(volume);
        cast.stop();
        Photos.close(view);
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        return Photos.media(view, event) || super.dispatchKeyEvent(event);
    }

    @Override
    public void onBackPressed() {
        Photos.goBack(view, this::finish);
    }

    @Override
    protected void onStop() {
        super.onStop();
        finish(); // otherwise it would go on asking for photos that nobody sees
    }

    @Override
    protected void onDestroy() {
        stop();
        super.onDestroy();
    }
}
