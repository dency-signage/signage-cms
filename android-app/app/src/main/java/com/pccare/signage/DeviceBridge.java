package com.pccare.signage;

import android.app.ActivityManager;
import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Build;
import android.os.StatFs;
import android.os.SystemClock;
import android.webkit.JavascriptInterface;

import org.json.JSONObject;

/**
 * JavaScript bridge exposed to the player page as window.AndroidSignage.
 * Every call needs the per-launch key that the app puts in the page URL (#k=...). The key is
 * unknown to third-party web pages shown inside iframes, so they cannot use the bridge.
 */
final class DeviceBridge {
    private final MainActivity a;

    DeviceBridge(MainActivity a) { this.a = a; }

    /** Hardware/health snapshot that the player forwards to the CMS with each heartbeat. */
    @JavascriptInterface
    public String info(String key) {
        JSONObject o = new JSONObject();
        if (!a.keyOk(key)) return o.toString();
        try {
            o.put("appVersion", Config.APP_VERSION);
            o.put("android", Build.VERSION.RELEASE);
            o.put("model", Build.MODEL);
            ActivityManager am = (ActivityManager) a.getSystemService(Context.ACTIVITY_SERVICE);
            ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
            am.getMemoryInfo(mi);
            o.put("ramTotalMb", mi.totalMem >> 20);
            o.put("ramAvailMb", mi.availMem >> 20);
            StatFs fs = new StatFs(a.getFilesDir().getAbsolutePath());
            o.put("storageFreeMb", fs.getAvailableBytes() >> 20);
            o.put("uptimeMin", SystemClock.elapsedRealtime() / 60000L);
            o.put("net", netType());
            o.put("scale", a.renderScale());
        } catch (Exception ignored) {
            // return whatever was collected
        }
        return o.toString();
    }

    /** Rebuilds the web view (same as the nightly restart). */
    @JavascriptInterface
    public void restart(String key) {
        if (!a.keyOk(key)) return;
        a.runOnUiThread(new Runnable() {
            @Override public void run() { a.rebuildAndLoad(); }
        });
    }

    /** True screen capture as base64 JPEG (540 px wide), or "" if the system refuses. */
    @JavascriptInterface
    public String capture(String key) {
        return a.keyOk(key) ? a.captureBase64() : "";
    }

    private String netType() {
        try {
            ConnectivityManager cm = (ConnectivityManager) a.getSystemService(Context.CONNECTIVITY_SERVICE);
            Network n = cm.getActiveNetwork();
            NetworkCapabilities c = n == null ? null : cm.getNetworkCapabilities(n);
            if (c == null) return "none";
            if (c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) return "ethernet";
            if (c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return "wifi";
            if (c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) return "cellular";
            return "other";
        } catch (Exception e) {
            return "unknown";
        }
    }
}
