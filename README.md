# Signage CMS

A self-hosted, multi-client content manager for digital standees. You (admin) manage many client sites
and screens from one dashboard; each client can log in and see only their own screens, media and playlists.
The standee just opens one web address full-screen. No app to install on it.

* **Dashboard**: clients, sites, screens, media library, playlists, schedules, live status and preview.
* **Player** (`/p/<screen-token>`): images, MP4/WebM video, web pages; split screen (two zones), scrolling
  ticker, rotation, day/time schedule (follows the schedule even offline), offline playback from cache,
  heartbeat + preview screenshot, remote reload.
* **Stack**: Python/Flask + SQLite + plain JavaScript. One small server, no external services. Built for roughly 1 to 10 screens.

## 1. Install on a server (Docker + automatic HTTPS)

You need a small Linux VPS (1 vCPU / 1 GB RAM is enough to start), Docker, and a domain name whose DNS
points at the server (for example `cms.pccareengineers.com`).

```bash
cp .env.example .env        # then edit: DOMAIN, ADMIN_EMAIL, ADMIN_PASSWORD, SECRET_KEY
docker compose up -d --build
```

Open `https://<your domain>` and sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD` (the admin account is
created on first start only; change the password under **Account**). Caddy obtains the HTTPS certificate
automatically. HTTPS matters: the offline cache on the standee only works over HTTPS.

Without Docker: create a venv, `pip install -r requirements.txt`, and use `deploy/signage-cms.service`
(gunicorn) behind Caddy or nginx. Local trial: `python app.py` then open http://127.0.0.1:8000
(first create an admin: `python app.py create-admin you@example.com 'a-long-password'`).

**Backups**: everything lives in the `/data` volume (database + uploads). Back up that volume regularly, e.g.
`docker compose exec cms python -c "import sqlite3;sqlite3.connect('/data/cms.db').execute(\"VACUUM INTO '/data/backup.db'\")"`
and copy `/data` off the server.

## 2. Set up a client

1. **Clients & sites** → *+ Client*, then *+ Site* (a client can have several sites).
2. **Users** → *+ User* → role *Client*, pick the client. Give them their email and password.
3. **Screens** → *+ Screen* → choose the site. The screen window shows the **player link**.
4. **Media** → pick the client in the top bar → upload files. **Playlists** → create, *Add media*, *Save*.
5. Open the screen (*Manage*): set the default playlist, optional split layout, ticker and schedule → *Save changes*.

Changes reach the standee within about 30 seconds. The **Screens** page shows online/offline, what is playing
now and a preview picture.

## 3. Set up the standee (Android 11 board)

1. Connect the **LAN cable** (the board's Wi-Fi is 2.4 GHz only).
2. Open **Chrome** on the board and go to the player link from the screen window.
3. Chrome menu → **Add to Home screen / Install app**, then open it from the home screen so it runs full-screen.
4. In the board's Android settings: turn off screen timeout/sleep, and (if the firmware offers a *boot app* /
   *startup app* option) set Chrome or the installed app to launch at boot.
5. Leave it running. If the internet drops it keeps playing from its cache and catches up when back online.

Content tips for the 75" 9:16 board: **1080×1920** images and **H.264 MP4 at 1080×1920** (≈8-10 Mbps). Avoid
4K video and H.265 on this quad-core board; the dashboard warns about heavy files when `ffprobe` is available (it is in the Docker image).
Video plays **muted** by default, because browsers block sound on autoplay; see limits below.

## 4. Tests (what was actually run)

```bash
python -m pytest tests/test_api.py     # 10 API tests: logins, permissions between clients, uploads, player API, cascades, app health data
python tests/e2e.py                    # 36 browser checks in real Chrome (needs google-chrome, ffmpeg, playwright, Pillow)
```

The browser test drives the dashboard through the UI (create client/site/screen, upload, playlists, settings,
client-user view), then runs the player: cycling image/image/video, split layout, ticker, video playback,
online status, offline reload from cache, preview screenshot, schedule switching, remote reload, rotation. It also runs the
player against a fake Android-app bridge (device health, restart command, native preview, lite mode, key check).
Last run: all 10 API tests and all 36 browser checks passed (Google Chrome 158, desktop, headless).

## 5. Optional Android app (recommended for delivered standees)

`android-app/` is a tiny kiosk app (plain Java, no libraries) that wraps this player: starts at boot, locks the screen,
recovers from freezes, renders efficiently on the 4K panel, takes true screen previews and reports device health to the
dashboard. See `android-app/README.md` for building, installing and the on-board test list.
**It has not been compiled or run yet** (no Android SDK in the build environment); the web player works without it.

## 6. Known limits and things to verify on the real board

* **Not yet tested on the actual standee** (Android 11 Chrome/WebView on its ARM board). Before delivering a unit,
  test on that unit: 1080p video smoothness, overnight run, power-off and boot (does it relaunch itself?), unplug
  the LAN and reboot (does it still play?), and rotation.
* The Docker/Caddy/systemd files are written but were **not run** in the build environment (no Docker daemon there). The app itself ran under Flask's server only; first deploy should be checked with `docker compose logs`.
* **Sound**: Chrome may block unmuted autoplay. Unmuting needs the site's sound/autoplay permission allowed in Chrome on the board; test before promising audio.
* **Offline** needs HTTPS (or `localhost`) and enough free storage; each screen caches every file in its playlists, so keep total media per screen to a few GB.
* The **preview** is built from the current picture/video frame in the player, not a true screen capture. Web-page items show a placeholder, and some sites refuse to appear inside another page.
* Commands (reload, preview) and edits take up to ~30 s to arrive. Schedules are weekly (days + time range); there are no one-off date campaigns yet.
* Security basics are in (hashed passwords, per-client isolation, upload type checks, login throttling, CSRF header, no HTML injection in the dashboard) but there is **no 2FA, no password-reset email and no audit log**. Anyone with a screen's player link can view that screen's content, so treat the link as a secret (admin can issue a new link).
* One server, SQLite, no high availability. Fine for a handful of screens; revisit for dozens.
