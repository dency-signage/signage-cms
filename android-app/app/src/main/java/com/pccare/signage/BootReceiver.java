package com.pccare.signage;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * Starts the player after a reboot or an app update.
 * On Android 10+ background activity starts can be blocked; the app is therefore also a HOME
 * launcher (the system starts the home app by itself at boot), which is the reliable path.
 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        try {
            Intent i = new Intent(context, MainActivity.class);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            context.startActivity(i);
        } catch (Exception ignored) {
            // blocked by the system: the HOME-launcher path still starts the app
        }
    }
}
