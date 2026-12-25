package es.facefinder.tv;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.WindowManager;
import android.webkit.WebView;

/** Shows the photos when the app is opened by hand. */
public final class MainActivity extends Activity {
    private WebView view;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        start(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        view.destroy();
        start(intent);
    }

    private void start(Intent intent) {
        Photos.setAddress(this, intent.getStringExtra("address"));
        view = Photos.create(this);
        setContentView(view);
        view.requestFocus();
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
        view.destroy();
        super.onDestroy();
    }
}
