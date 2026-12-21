package com.pccare.signage;

import android.content.Context;
import android.content.SharedPreferences;

import java.util.regex.Pattern;

/** Tiny wrapper around SharedPreferences. */
final class Config {
    static final String APP_VERSION = "1.0.0";

    // https://host[:port]/p/<screen token>   (token is URL-safe base64 from the CMS)
    private static final Pattern LINK =
            Pattern.compile("^https?://[A-Za-z0-9.-]+(:\\d{1,5})?/p/[A-Za-z0-9_-]{16,}$");

    private final SharedPreferences p;

    Config(Context c) {
        p = c.getSharedPreferences("signage", Context.MODE_PRIVATE);
    }

    /** Returns the cleaned player link, or null when it is not a valid CMS player link. */
    static String normalize(String raw) {
        if (raw == null) return null;
        String s = raw.trim();
        int i = s.indexOf('#');
        if (i >= 0) s = s.substring(0, i);
        i = s.indexOf('?');
        if (i >= 0) s = s.substring(0, i);
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return LINK.matcher(s).matches() ? s : null;
    }

    String link() { return p.getString("link", ""); }
    boolean hasLink() { return !link().isEmpty(); }
    void setLink(String v) { p.edit().putString("link", v).apply(); }

    String pin() { return p.getString("pin", ""); }
    void setPin(String v) { p.edit().putString("pin", v).apply(); }

    /** 0 = automatic (2x downscale on 4K panels), 1 = native, 2 = half resolution. */
    int scale() { return p.getInt("scale", 0); }
    void setScale(int v) { p.edit().putInt("scale", v).apply(); }

    /** Lite mode: the player skips fade transitions and takes previews less often. */
    boolean lite() { return p.getBoolean("lite", true); }
    void setLite(boolean v) { p.edit().putBoolean("lite", v).apply(); }

    /** Hour of day (0-23) for the nightly restart of the web view, or -1 for off. */
    int restartHour() { return p.getInt("restartHour", 4); }
    void setRestartHour(int v) { p.edit().putInt("restartHour", v).apply(); }
}
