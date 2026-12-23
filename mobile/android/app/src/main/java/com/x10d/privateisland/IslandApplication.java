package com.x10d.privateisland;

import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import com.chaquo.python.android.PyApplication;

/**
 * Starts the embedded Python backend (same island.* package as the TUI)
 * before Capacitor's MainActivity loads the web UI.
 */
public class IslandApplication extends PyApplication {
    @Override
    public void onCreate() {
        super.onCreate();
        try {
            if (!Python.isStarted()) {
                Python.start(new AndroidPlatform(this));
            }
            Python.getInstance()
                    .getModule("island.mobile.server")
                    .callAttr("start_android", getFilesDir().getAbsolutePath());
        } catch (Throwable error) {
            Log.e("Island", "Failed to start embedded Python backend", error);
        }
    }
}
