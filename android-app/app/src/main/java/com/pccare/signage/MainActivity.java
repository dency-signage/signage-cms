package com.pccare.signage;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.admin.DevicePolicyManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.StatFs;
import android.os.SystemClock;
import android.text.InputType;
import android.util.Base64;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.PixelCopy;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.security.SecureRandom;
import java.util.Calendar;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Full-screen kiosk host for the CMS web player. One WebView, no libraries.
 *
 * Tuned for a 75" 4K portrait board with a 1.8 GHz quad-core ARM, 2-4 GB RAM and Android 11:
 *  - renders the page at half resolution on 4K panels and lets the GPU scale it up (less to draw)
 *  - one renderer process, hardware layers, no extra services
 *  - watchdog + crash recovery + optional nightly rebuild so it can run for months unattended
 */
public class MainActivity extends Activity {
    private static final long WATCHDOG_MS = 30000L;
    private static final long CLOCK_MS = 60000L;
    private static final long RETRY_MS = 10000L;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private Config cfg;
    private FrameLayout root;
    private WebView web;
    private TextView overlay;
    private volatile String bridgeKey = newKey();
    private boolean loaded;
    private boolean failed;
    private int badChecks;
    private int stuckReloads;
    private long lastReply = SystemClock.elapsedRealtime();
    private long lastRebuild = SystemClock.elapsedRealtime();
    private int tapCount;
    private long tapStart;
    private ConnectivityManager.NetworkCallback netCb;

    // ------------------------------------------------------------------ lifecycle
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        cfg = new Config(this);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        setContentView(root);

        overlay = new TextView(this);
        overlay.setTextColor(0xFF9CA3AF);
        overlay.setTextSize(22f);
        overlay.setGravity(Gravity.CENTER);
        overlay.setBackgroundColor(Color.BLACK);
        overlay.setPadding(48, 48, 48, 48);
        root.addView(overlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        applyProvisioningExtras(getIntent());
        hideSystemUi();
        registerNetworkCallback();
        ui.postDelayed(watchdog, WATCHDOG_MS);
        ui.postDelayed(clock, CLOCK_MS);

        if (cfg.hasLink()) {
            rebuildAndLoad();
        } else {
            showOverlay("Setup needed");
            showSetup(true);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (applyProvisioningExtras(intent) || (cfg.hasLink() && web == null)) rebuildAndLoad();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        hideSystemUi();
        try { // only takes effect when the app is a device owner / allow-listed for lock task
            DevicePolicyManager dpm = (DevicePolicyManager) getSystemService(Context.DEVICE_POLICY_SERVICE);
            if (dpm != null && dpm.isLockTaskPermitted(getPackageName())) startLockTask();
        } catch (Exception ignored) {
            // not permitted: immersive mode still hides the system bars
        }
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        try {
            if (netCb != null) {
                ((ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE)).unregisterNetworkCallback(netCb);
            }
        } catch (Exception ignored) {
            // already unregistered
        }
        if (web != null) {
            root.removeView(web);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemUi();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        // kiosk: the back button does nothing
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_MENU || keyCode == KeyEvent.KEYCODE_SETTINGS) { // remote control
            askPin(new Runnable() { @Override public void run() { showMenu(); } });
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    /** Five quick taps in the top-left corner open the PIN-protected menu. */
    @Override
    public boolean dispatchTouchEvent(MotionEvent e) {
        if (e.getActionMasked() == MotionEvent.ACTION_DOWN
                && e.getX() < root.getWidth() * 0.15f && e.getY() < root.getHeight() * 0.08f) {
            long now = SystemClock.elapsedRealtime();
            if (now - tapStart > 4000L) { tapStart = now; tapCount = 0; }
            if (++tapCount >= 5) {
                tapCount = 0;
                askPin(new Runnable() { @Override public void run() { showMenu(); } });
            }
        }
        return super.dispatchTouchEvent(e);
    }

    @SuppressWarnings("deprecation")
    private void hideSystemUi() {
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
    }

    // ------------------------------------------------------------------ provisioning (adb / bulk setup)
    /**
     * adb shell am start -n com.pccare.signage/.MainActivity --es link https://cms/p/TOKEN --es pin 1234
     * When a PIN is already set, the same PIN must be supplied to change the link.
     */
    private boolean applyProvisioningExtras(Intent i) {
        if (i == null) return false;
        String link = i.getStringExtra("link");
        if (link == null) return false;
        String n = Config.normalize(link);
        String pin = i.getStringExtra("pin");
        i.removeExtra("link");
        i.removeExtra("pin");
        if (n == null) return false;
        if (!cfg.pin().isEmpty() && !cfg.pin().equals(pin)) return false;
        if (cfg.pin().isEmpty() && pin != null && pin.length() >= 4) cfg.setPin(pin);
        cfg.setLink(n);
        return true;
    }

    // ------------------------------------------------------------------ web view
    int renderScale() {
        int s = cfg.scale();
        if (s != 0) return s;
        DisplayMetrics dm = new DisplayMetrics();
        getWindowManager().getDefaultDisplay().getRealMetrics(dm);
        return Math.max(dm.widthPixels, dm.heightPixels) >= 3000 ? 2 : 1; // 4K panel -> draw at half size
    }

    boolean keyOk(String k) {
        return k != null && k.equals(bridgeKey);
    }

    /** Destroys and recreates the WebView, then loads the player. Safe to call at any time. */
    void rebuildAndLoad() {
        loaded = false;
        failed = false;
        badChecks = 0;
        stuckReloads = 0;
        lastRebuild = SystemClock.elapsedRealtime();
        lastReply = lastRebuild;
        ui.removeCallbacks(retryLoad);
        if (web != null) {
            root.removeView(web);
            web.destroy();
            web = null;
        }
        if (!cfg.hasLink()) return;
        bridgeKey = newKey();
        web = buildWebView();
        int s = renderScale();
        DisplayMetrics dm = new DisplayMetrics();
        getWindowManager().getDefaultDisplay().getRealMetrics(dm);
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                (int) Math.ceil(dm.widthPixels / (float) s), (int) Math.ceil(dm.heightPixels / (float) s));
        web.setPivotX(0f);
        web.setPivotY(0f);
        web.setScaleX((float) s);
        web.setScaleY((float) s);
        root.addView(web, 0, lp);
        showOverlay("Starting…");
        loadPlayer();
    }

    private void loadPlayer() {
        if (web == null) return;
        loaded = false;
        String url = cfg.link() + "?app=1" + (cfg.lite() ? "&lite=1" : "") + "#k=" + bridgeKey;
        web.loadUrl(url);
    }

    private final Runnable retryLoad = new Runnable() {
        @Override public void run() { loadPlayer(); }
    };

    private boolean sameOrigin(String url) {
        Uri a = Uri.parse(url);
        Uri b = Uri.parse(cfg.link());
        return a.getScheme() != null && a.getScheme().equals(b.getScheme())
                && a.getHost() != null && a.getHost().equals(b.getHost()) && a.getPort() == b.getPort();
    }

    private void fail(String msg) {
        loaded = false;
        failed = true;
        showOverlay(msg);
        ui.removeCallbacks(retryLoad);
        ui.postDelayed(retryLoad, RETRY_MS);
    }

    private void showOverlay(String msg) {
        overlay.setText(msg);
        overlay.setVisibility(View.VISIBLE);
    }

    @SuppressWarnings("deprecation")
    private WebView buildWebView() {
        WebView w = new WebView(this);
        WebSettings s = w.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);                      // localStorage + CacheStorage for offline play
        s.setMediaPlaybackRequiresUserGesture(false);      // autoplay video, with sound when the CMS allows it
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        s.setUserAgentString(s.getUserAgentString() + " PCCareSignage/" + Config.APP_VERSION);
        if (Build.VERSION.SDK_INT >= 26) s.setSafeBrowsingEnabled(false);   // skip the per-page lookup
        w.setBackgroundColor(Color.BLACK);
        w.setOverScrollMode(View.OVER_SCROLL_NEVER);
        w.setVerticalScrollBarEnabled(false);
        w.setHorizontalScrollBarEnabled(false);
        w.setLongClickable(false);
        w.setHapticFeedbackEnabled(false);
        w.setLayerType(View.LAYER_TYPE_HARDWARE, null);
        if (Build.VERSION.SDK_INT >= 26) w.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);
        w.addJavascriptInterface(new DeviceBridge(this), "AndroidSignage");

        w.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                // the player never leaves its own site; iframes (web page items) are sub-frames and unaffected
                return r.isForMainFrame() && !sameOrigin(r.getUrl().toString());
            }

            @Override
            public void onPageStarted(WebView v, String url, Bitmap favicon) {
                if (v == web) failed = false;
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                if (v != web || failed) return;
                loaded = true;
                ui.removeCallbacks(retryLoad);
                overlay.setVisibility(View.GONE);
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (v == web && r.isForMainFrame()) fail("Cannot reach the server (" + e.getDescription() + "). Retrying…");
            }

            @Override
            public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse resp) {
                if (v == web && r.isForMainFrame() && resp.getStatusCode() >= 400) {
                    fail(resp.getStatusCode() == 404
                            ? "This screen link was not recognised (404). Open the menu and enter the current link."
                            : "Server problem (" + resp.getStatusCode() + "). Retrying…");
                }
            }

            @Override
            public void onReceivedSslError(WebView v, SslErrorHandler h, SslError e) {
                h.cancel();
                if (v == web) fail("Secure connection failed. Check the board's date and time and the server certificate.");
            }

            @Override
            public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
                ui.post(new Runnable() { @Override public void run() { rebuildAndLoad(); } });
                return true;   // handled: we rebuild instead of crashing the app
            }
        });

        w.setWebChromeClient(new WebChromeClient() {
            @Override
            public Bitmap getDefaultVideoPoster() { // avoid the grey play-icon flash before video starts
                return Bitmap.createBitmap(new int[]{Color.BLACK}, 1, 1, Bitmap.Config.ARGB_8888);
            }

            @Override
            public void onPermissionRequest(PermissionRequest r) { r.deny(); }
        });
        return w;
    }

    // ------------------------------------------------------------------ watchdog, nightly restart, network
    /** Every 30 s asks the page whether the player is still ticking; reloads / rebuilds when it is not. */
    private final Runnable watchdog = new Runnable() {
        @Override public void run() {
            final long asked = SystemClock.elapsedRealtime();
            if (web != null && loaded) {
                web.evaluateJavascript(
                        "(function(){var p=window.__player;return p&&p.alive?(Date.now()-p.alive):-1})()",
                        new android.webkit.ValueCallback<String>() {
                            @Override public void onReceiveValue(String v) {
                                lastReply = SystemClock.elapsedRealtime();
                                long age = -1;
                                try { age = Long.parseLong(v.replace("\"", "").trim()); } catch (Exception ignored) { /* null */ }
                                if (age < 0 || age > 120000L) {
                                    if (++badChecks >= 3) { badChecks = 0; recover(); }
                                } else {
                                    badChecks = 0;
                                    stuckReloads = 0;
                                }
                            }
                        });
                // the page did not even answer: renderer is hung
                if (asked - lastReply > 150000L) rebuildAndLoad();
            } else {
                lastReply = asked;
            }
            ui.postDelayed(this, WATCHDOG_MS);
        }
    };

    private void recover() {
        if (web == null) return;
        if (++stuckReloads <= 2) {
            loaded = false;
            web.reload();
        } else {
            rebuildAndLoad();
        }
    }

    private final Runnable clock = new Runnable() {
        @Override public void run() {
            int h = cfg.restartHour();
            if (h >= 0 && web != null && SystemClock.elapsedRealtime() - lastRebuild > 20L * 3600000L
                    && Calendar.getInstance().get(Calendar.HOUR_OF_DAY) == h) {
                rebuildAndLoad();
            }
            ui.postDelayed(this, CLOCK_MS);
        }
    };

    private void registerNetworkCallback() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            netCb = new ConnectivityManager.NetworkCallback() {
                @Override public void onAvailable(Network n) {
                    ui.post(new Runnable() {
                        @Override public void run() { if (web != null && !loaded) loadPlayer(); }
                    });
                }
            };
            cm.registerDefaultNetworkCallback(netCb);
        } catch (Exception ignored) {
            netCb = null;   // the 10 s retry loop still recovers
        }
    }

    // ------------------------------------------------------------------ true screen capture for the CMS preview
    /** Called from the JavaScript bridge thread (never the UI thread). */
    String captureBase64() {
        if (Build.VERSION.SDK_INT < 26 || web == null) return "";
        final int sw = root.getWidth();
        final int sh = root.getHeight();
        if (sw <= 0 || sh <= 0) return "";
        final Bitmap bmp = Bitmap.createBitmap(540, Math.max(1, Math.round(540f * sh / sw)), Bitmap.Config.ARGB_8888);
        final CountDownLatch done = new CountDownLatch(1);
        final int[] result = {PixelCopy.ERROR_UNKNOWN};
        HandlerThread t = new HandlerThread("capture");
        t.start();
        try {
            PixelCopy.request(getWindow(), bmp, new PixelCopy.OnPixelCopyFinishedListener() {
                @Override public void onPixelCopyFinished(int r) { result[0] = r; done.countDown(); }
            }, new Handler(t.getLooper()));
            if (!done.await(3, TimeUnit.SECONDS) || result[0] != PixelCopy.SUCCESS) return "";
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            bmp.compress(Bitmap.CompressFormat.JPEG, 70, out);
            return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
        } catch (Throwable e) {
            return "";   // the player falls back to its own canvas preview
        } finally {
            t.quitSafely();
            bmp.recycle();
        }
    }

    // ------------------------------------------------------------------ setup, PIN, menu
    private EditText edit(String hint, int type) {
        EditText e = new EditText(this);
        e.setHint(hint);
        e.setSingleLine(true);
        e.setInputType(type);
        return e;
    }

    private void showSetup(final boolean first) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(48, 24, 48, 0);
        final EditText link = edit("https://your-cms.example.com/p/…", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        link.setText(cfg.link());
        final EditText pin = edit(first ? "Choose a menu PIN (4+ digits)" : "New PIN (leave empty to keep)",
                InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        box.addView(link);
        box.addView(pin);
        AlertDialog.Builder b = new AlertDialog.Builder(this)
                .setTitle("Screen setup")
                .setMessage("Paste the player link from the CMS (Screens → Manage).")
                .setView(box)
                .setCancelable(!first)
                .setPositiveButton("Save", null);
        if (!first) b.setNegativeButton("Cancel", null);
        final AlertDialog d = b.create();
        d.show();
        d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                String n = Config.normalize(link.getText().toString());
                String p = pin.getText().toString().trim();
                if (n == null) { link.setError("Not a valid player link"); return; }
                if ((first || !p.isEmpty()) && p.length() < 4) { pin.setError("At least 4 digits"); return; }
                boolean changed = !n.equals(cfg.link());
                cfg.setLink(n);
                if (!p.isEmpty()) cfg.setPin(p);
                d.dismiss();
                hideSystemUi();
                if (changed || web == null) rebuildAndLoad();
            }
        });
    }

    private void askPin(final Runnable ok) {
        if (cfg.pin().isEmpty()) { ok.run(); return; }
        final EditText pin = edit("PIN", InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        LinearLayout box = new LinearLayout(this);
        box.setPadding(48, 24, 48, 0);
        box.addView(pin, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        new AlertDialog.Builder(this).setTitle("Enter PIN").setView(box)
                .setPositiveButton("OK", new android.content.DialogInterface.OnClickListener() {
                    @Override public void onClick(android.content.DialogInterface d, int w) {
                        if (cfg.pin().equals(pin.getText().toString().trim())) ok.run();
                        else Toast.makeText(MainActivity.this, "Wrong PIN", Toast.LENGTH_SHORT).show();
                        hideSystemUi();
                    }
                })
                .setNegativeButton("Cancel", null).show();
    }

    private void showMenu() {
        int rs = cfg.restartHour();
        String[] items = {
                "Screen link / PIN…",
                "Render scale: " + (cfg.scale() == 0 ? "Auto (now " + renderScale() + "×)" : cfg.scale() + "×"),
                "Lite mode (no fades): " + (cfg.lite() ? "ON" : "OFF"),
                "Nightly restart: " + (rs < 0 ? "OFF" : String.format(Locale.US, "%02d:00", rs)),
                "Diagnostics",
                "Restart player now",
                "Open Android settings",
                "Close menu"};
        new AlertDialog.Builder(this).setTitle("Signage Player " + Config.APP_VERSION)
                .setItems(items, new android.content.DialogInterface.OnClickListener() {
                    @Override public void onClick(android.content.DialogInterface d, int i) {
                        switch (i) {
                            case 0: showSetup(false); break;
                            case 1: cfg.setScale((cfg.scale() + 1) % 3); rebuildAndLoad(); showMenu(); break;
                            case 2: cfg.setLite(!cfg.lite()); rebuildAndLoad(); showMenu(); break;
                            case 3: cycleRestartHour(); showMenu(); break;
                            case 4: showDiagnostics(); break;
                            case 5: rebuildAndLoad(); hideSystemUi(); break;
                            case 6: startActivity(new Intent(android.provider.Settings.ACTION_SETTINGS)); break;
                            default: hideSystemUi();
                        }
                    }
                }).show();
    }

    private void cycleRestartHour() {
        int[] opts = {-1, 2, 3, 4, 5};
        int cur = cfg.restartHour();
        int next = opts[0];
        for (int i = 0; i < opts.length; i++) if (opts[i] == cur) next = opts[(i + 1) % opts.length];
        cfg.setRestartHour(next);
    }

    private void showDiagnostics() {
        StringBuilder s = new StringBuilder();
        try {
            Uri u = Uri.parse(cfg.link());
            String l = cfg.link();
            s.append("Server: ").append(u.getHost()).append("\nScreen link: …").append(l.substring(Math.max(0, l.length() - 4)));
        } catch (Exception ignored) {
            s.append("Server: (not set)");
        }
        s.append("\nStatus: ").append(loaded ? "player loaded" : "not loaded");
        s.append("\nDevice: ").append(Build.MODEL).append(", Android ").append(Build.VERSION.RELEASE);
        try {
            android.app.ActivityManager.MemoryInfo mi = new android.app.ActivityManager.MemoryInfo();
            ((android.app.ActivityManager) getSystemService(Context.ACTIVITY_SERVICE)).getMemoryInfo(mi);
            s.append("\nRAM: ").append(mi.availMem >> 20).append(" / ").append(mi.totalMem >> 20).append(" MB free");
            s.append("\nStorage free: ").append(new StatFs(getFilesDir().getAbsolutePath()).getAvailableBytes() >> 20).append(" MB");
        } catch (Exception ignored) {
            // skip
        }
        s.append("\nRender scale: ").append(renderScale()).append("×");
        s.append("\nUptime: ").append(SystemClock.elapsedRealtime() / 60000L).append(" min");
        if (Build.VERSION.SDK_INT >= 26) {
            android.content.pm.PackageInfo wv = WebView.getCurrentWebViewPackage();
            if (wv != null) s.append("\nWebView: ").append(wv.versionName);
        }
        new AlertDialog.Builder(this).setTitle("Diagnostics").setMessage(s.toString())
                .setPositiveButton("OK", null).show();
    }

    private static String newKey() {
        byte[] b = new byte[12];
        new SecureRandom().nextBytes(b);
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format(Locale.US, "%02x", x));
        return s.toString();
    }
}
