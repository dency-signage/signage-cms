# Signage Player (Android kiosk app)

A tiny full-screen host for the CMS web player, written for the **AR75T1 75" board** (Android 11, 4K portrait,
1.8 GHz quad-core ARM, 2-4 GB RAM, 16-32 GB storage, LAN + 2.4 GHz Wi-Fi, no HDMI input).
Plain Java, **zero libraries** (framework classes only), about 760 lines; with no dependencies the APK should be tiny (not built yet, so size is unconfirmed).

> **Status: written and syntax-checked, not yet compiled or run on a device.** The build environment had no
> Android SDK and no way to download one, so the first build on your PC may need a small fix, and everything marked
> "verify on the board" below is untested. The *web side* of the app contract (bridge, key, restart command, health
> reporting, lite mode, native preview) is covered by the CMS browser tests using a fake bridge.

## What it adds over opening the link in Chrome

| Problem on a standee | What the app does |
|---|---|
| Must start by itself after a power cut | Registers as a **HOME launcher** (the system starts the home app at boot) plus a boot receiver |
| Visitors must not be able to leave it | Immersive full-screen, back/home keys ignored, screen kept awake, optional lock-task mode if the app is made device owner |
| Page freezes or the browser crashes | **Watchdog** checks every 30 s that the player is ticking; reloads, then rebuilds the web view. Renderer crashes are caught and rebuilt instead of killing the app |
| Memory/leaks over months | Nightly rebuild of the web view (default 04:00, adjustable) |
| Network not ready at boot / server unreachable | Retries every 10 s, reloads the moment a network appears, clear on-screen message (wrong link, bad certificate or wrong board clock, server down) |
| Unmuted video blocked by the browser | Autoplay allowed; the CMS "Mute video sound" setting decides |
| Heavy 4K panel on a weak GPU | Renders the page at **half resolution** on 4K panels and lets the GPU scale it up |
| Dashboard preview misses video and web pages | **True screen capture** (PixelCopy) instead of the canvas preview, with automatic fallback |
| No view of the device | Reports RAM, free storage, network type (ethernet/wifi), uptime and app version to the CMS; remote **Restart app** button |
| Setup without a keyboard | Provision over adb (below), or paste the link once; 5 taps in the top-left corner or the remote's MENU key opens the PIN-protected menu |

## How it is tuned to the data sheet

| Data sheet | Decision |
|---|---|
| Android 11 | `targetSdk 30` (matches the board; avoids Android 12+ rules), `minSdk 26`, no AndroidX. Boot start via HOME-launcher role because Android 10+ blocks most background activity starts |
| 1.8 GHz quad-core ARM Cortex | One WebView/renderer, hardware layers, **Lite mode** on by default (no fade transitions, previews every 10 min instead of 5), nothing polling faster than 30 s |
| 2 GB RAM (now 4 GB) | No second process or service, nightly rebuild, watchdog; the CMS warns when free RAM drops below 300 MB |
| 16/32 GB storage (now 32 GB) | Offline cache lives in the app's own storage; the CMS warns below 2 GB free. Keep each screen's media to a few GB |
| 4K UHD, 9:16 portrait | Automatic **2x downscale** when the panel is 3000 px or more on its long side (menu: Auto / 1x / 2x). Rotation stays a per-screen CMS setting; the app does not lock orientation |
| RJ45 LAN + 2.4 GHz Wi-Fi only | Network-available callback; use the LAN cable for the signal and bandwidth |
| No HDMI input | The app *is* the only source, hence the boot, watchdog and recovery work |
| 2 x 10 W speakers | Sound allowed; untick "Mute video sound" for that screen in the CMS |

Content advice for this board: 1080 x 1920 images and **H.264 MP4 at 1080 x 1920**; avoid 4K video and H.265.

## Build

Needs Android Studio (Hedgehog or newer, JDK 17) with the Android 14 (API 34) SDK platform.

1. Open the `android-app` folder in Android Studio and let Gradle sync.
2. **Build > Build Bundle(s) / APK(s) > Build APK(s)**. The release APK is signed with the debug key so it installs
   directly: `app/build/outputs/apk/release/app-release.apk` (use your own keystore if you distribute widely).

Command line: `gradle wrapper --gradle-version 8.7`, set `ANDROID_HOME`, then `./gradlew assembleRelease`.
The *debug* build allows `http://` (handy for a lab server); the *release* build requires `https://`.

## Install on the standee

1. Copy the APK to a USB stick, open it with the board's file manager, allow "install unknown apps". Or over the
   network: `adb connect <board-ip>:5555` (if the board offers it) then `adb install -r app-release.apk`.
2. Press Home and choose **Signage Player -> Always**, or: `adb shell cmd package set-home-activity com.pccare.signage/.MainActivity`.
3. Optional helpers (standard Android commands, not yet run on your board):
   * `adb shell appops set com.pccare.signage SYSTEM_ALERT_WINDOW allow` (lets the boot receiver start the app)
   * `adb shell dumpsys deviceidle whitelist +com.pccare.signage` (exempt from battery optimisation)
4. First start asks for the **player link** (CMS -> Screens -> Manage -> Copy link) and a **menu PIN**. Without a
   touch screen or keyboard, provision over adb instead:
   `adb shell am start -n com.pccare.signage/.MainActivity --es link "https://cms.example.com/p/TOKEN" --es pin 1234`
   (once a PIN exists, the same `--es pin` must be supplied to change the link).

Menu (5 quick taps top-left, or the remote's MENU key, then PIN): change link/PIN, render scale, lite mode, nightly
restart hour, diagnostics, restart now, open Android settings.

## Security notes

* The app only navigates inside the CMS site; web-page items are shown in iframes and cannot take over the screen.
* The JavaScript bridge needs a random per-launch key that is only in the page's own URL, so third-party pages shown
  in iframes cannot read device info, capture the screen or restart the app.
* The link and PIN are stored in the app's private storage; there is no cloud backup (`allowBackup=false`).
* Anyone with adb access to the board can read or change the app: keep the board's developer options off in the field.

## Verify on the real board before delivering a unit

1. Boots straight into the player after unplugging and re-plugging power (HOME launcher path).
2. 1080 x 1920 H.264 video plays smoothly for an hour; check 1x versus the default 2x render scale if video looks wrong.
3. Unplug the LAN, reboot: it still plays from the cache; replug: it recovers and the CMS shows it online.
4. The CMS "Restart app" button and "Request preview" work (preview should now include video frames).
5. Leave it running overnight: the nightly restart happens and playback continues.
6. If the picture shows "Secure connection failed", fix the board's date/time (Android needs a correct clock for HTTPS).
7. Check the diagnostics screen: free RAM, free storage, WebView version.
