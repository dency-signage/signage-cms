"""End-to-end test in real Chrome: dashboard UI + web player (playback, split, ticker, rotation,
schedule, offline playback after reload, screenshot upload, remote reload).

    python tests/e2e.py           (needs: google-chrome, ffmpeg, playwright, Pillow)
"""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect, sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("E2E_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    return cond


def make_png(path, text, color, size=(1080, 1920)):
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.load_default(size=160)
    except TypeError:
        f = ImageFont.load_default()
    d.text((size[0] // 2, size[1] // 2), text, fill="white", font=f, anchor="mm")
    im.save(path)


def make_mp4(path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=25:duration=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", path], check=True)


def main():
    tmp = tempfile.mkdtemp()
    data = os.path.join(tmp, "data")
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    for n, c in (("one", (200, 40, 40)), ("two", (40, 160, 60)), ("side", (40, 80, 200)), ("night", (90, 30, 140))):
        make_png(os.path.join(media, n + ".png"), n.upper(), c)
    make_mp4(os.path.join(media, "clip.mp4"))
    env = {**os.environ, "CMS_DATA": data, "PORT": str(PORT), "ADMIN_EMAIL": "admin@example.com", "ADMIN_PASSWORD": "adminpass123"}
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(BASE + "/healthz", timeout=1)
                break
            except Exception:
                time.sleep(0.2)
        run_tests(media)
    finally:
        srv.terminate()
        try:
            out = srv.communicate(timeout=5)[0].decode()
        except Exception:
            out = ""
        if "Traceback" in out:
            print("SERVER TRACEBACK:\n" + out[-3000:])
            results.append(("server had no tracebacks", False))
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


def run_tests(media):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME, headless=True,
                                     args=["--autoplay-policy=no-user-gesture-required", "--no-sandbox"])
        # ---------------------------------------------------------------- dashboard (admin) through the UI
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(BASE + "/")
        expect(page.get_by_role("heading", name="Signage CMS")).to_be_visible()
        page.get_by_label("Email").fill("admin@example.com")
        page.get_by_label("Password").fill("wrong")
        page.get_by_role("button", name="Sign in").click()
        expect(page.locator(".err")).to_have_text("Wrong email or password")
        page.get_by_label("Password").fill("adminpass123")
        page.get_by_role("button", name="Sign in").click()
        expect(page.get_by_role("heading", name="Screens")).to_be_visible()
        check("admin can sign in through the UI", True)

        page.get_by_role("button", name="Clients & sites").click()
        page.get_by_role("button", name="+ Client").click()
        page.get_by_placeholder("Client / company name").fill("Acme <b>Stores</b>")
        page.locator(".modal footer").get_by_role("button", name="Add").click()
        expect(page.get_by_text("Acme <b>Stores</b>")).to_be_visible()
        check("client name with HTML is shown as text, not parsed", page.locator("main b b").count() == 0)

        page.get_by_role("button", name="+ Site").first.click()
        page.get_by_placeholder("e.g. Chunkankadai showroom").fill("Main showroom")
        page.locator(".modal footer").get_by_role("button", name="Add site").click()
        expect(page.get_by_text("Main showroom")).to_be_visible()

        page.get_by_role("button", name="Screens", exact=True).click()
        page.get_by_role("button", name="+ Screen").click()
        page.get_by_placeholder("e.g. Lobby standee").fill("Lobby standee")
        page.locator(".modal footer").get_by_role("button", name="Create").click()
        expect(page.get_by_text("Player", exact=True)).to_be_visible()  # manage modal opened
        url = page.locator(".url").inner_text()
        token = url.rsplit("/", 1)[1]
        check("screen created and player URL shown", url.startswith(BASE + "/p/") and len(token) >= 20, url)
        page.locator(".modal footer").get_by_role("button", name="Close").click()

        # media upload through the file chooser
        page.get_by_role("button", name="Media").click()
        page.get_by_role("button", name="Upload files").click()
        expect(page.locator("#toast")).to_contain_text("Choose a client")
        page.locator(".topbar select").select_option(label="Acme <b>Stores</b>")
        with page.expect_file_chooser() as fc:
            page.get_by_role("button", name="Upload files").click()
        fc.value.set_files([os.path.join(media, f) for f in ("one.png", "two.png", "side.png", "night.png", "clip.mp4")])
        expect(page.locator(".mcard")).to_have_count(5, timeout=20000)
        check("5 media files uploaded via UI", True)
        shot_dir = os.environ.get("SHOTS", "")
        if shot_dir:
            page.screenshot(path=os.path.join(shot_dir, "media.png"))

        # playlists through the UI
        def make_playlist(name, picks):
            page.get_by_role("button", name="Playlists").click()
            page.get_by_role("button", name="+ New playlist").click()
            page.get_by_placeholder("e.g. Morning offers").fill(name)
            page.locator(".modal footer").get_by_role("button", name="Create").click()
            expect(page.locator(".card input[type=text]").first).to_have_value(name)
            page.get_by_role("button", name="+ Add media").click()
            for p in picks:
                page.locator(".modal .mcard", has_text=p).click()
            page.locator(".modal footer").get_by_role("button", name="Add selected").click()
            page.get_by_role("button", name="Save", exact=True).click()
            expect(page.locator("#toast")).to_contain_text("Playlist saved")

        make_playlist("Main", ["one", "two", "clip"])
        make_playlist("Side", ["side"])
        make_playlist("Night", ["night"])
        if shot_dir:
            page.screenshot(path=os.path.join(shot_dir, "playlists.png"))
        check("3 playlists created via UI", True)

        # screen settings through the UI
        page.get_by_role("button", name="Screens", exact=True).click()
        page.get_by_role("button", name="Manage").click()
        selects = page.locator(".modal select")
        # order: rotation, fit, default playlist, layout (side playlist select appears later)
        page.locator(".modal label.f", has_text="Default playlist").locator("select").select_option(label="Main")
        page.locator(".modal label.f", has_text="Layout").locator("select").select_option("split")
        page.locator(".modal label.f", has_text="Bottom zone playlist").locator("select").select_option(label="Side")
        page.locator(".modal label.f", has_text="Top zone height").locator("input").fill("65")
        page.get_by_label("Show ticker at bottom").check()
        page.get_by_placeholder("Scrolling message").fill("Diwali sale: 20% off all interiors")
        page.get_by_role("button", name="+ Add rule").click()
        page.locator(".rule select").select_option(label="Night")
        page.locator(".rule input[type=time]").nth(0).fill("00:00")
        page.locator(".rule input[type=time]").nth(1).fill("00:01")  # not active now (set properly below)
        if shot_dir:
            page.locator(".overlay").screenshot(path=os.path.join(shot_dir, "screen_modal.png"))
        page.locator(".modal footer").get_by_role("button", name="Save changes").click()
        expect(page.locator("#toast")).to_contain_text("Saved")
        check("screen settings saved via UI", True)
        page.locator(".modal footer").get_by_role("button", name="Close").click()

        # helper: admin API calls from the signed-in browser session
        def api(method, path, body=None):
            return page.evaluate("""async ([m,p,b]) => { const r = await fetch(p,{method:m,headers:{'X-CMS':'1','Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
                                     return {status:r.status, json: await r.json().catch(()=>null)}; }""", [method, path, body])

        screens = api("GET", "/api/screens")["json"]
        sid = screens[0]["id"]
        night_id = [p for p in api("GET", "/api/playlists")["json"] if p["name"] == "Night"][0]["id"]

        # ---------------------------------------------------------------- player
        pctx = browser.new_context(viewport={"width": 540, "height": 960}, service_workers="allow")
        pp = pctx.new_page()
        perrors = []
        pdebug = []
        pp.on("pageerror", lambda e: perrors.append(str(e)))
        pp.on("requestfailed", lambda r: pdebug.append(("FAILED", r.url, r.failure)))
        pp.on("response", lambda r: pdebug.append((r.status, r.url, r.from_service_worker)) if "/m/" in r.url else None)
        pp.goto(f"{BASE}/p/{token}")
        pp.wait_for_function("window.__player && window.__player.manifest", timeout=10000)

        seen = set()
        end = time.time() + 45
        while time.time() < end and not {"one", "two", "clip"} <= seen:
            seen.add(pp.evaluate("window.__player.zoneMain.nowPlaying"))
            time.sleep(0.2)
        seen.discard("")
        check("player cycles image, image, video from the playlist", seen == {"one", "two", "clip"}, str(seen))
        first = pp.evaluate("window.__player.zoneMain.items.map(i => i.name)")
        check("playlist keeps the order the media was picked in (one, two, clip)", first == ["one", "two", "clip"], str(first))

        layout = pp.evaluate("""() => { const r = (id) => document.getElementById(id).getBoundingClientRect();
            return {main:r('z-main'), side:r('z-side'), tick:r('ticker'), wrap:r('wrap'),
                    anim: getComputedStyle(document.getElementById('track')).animationName, tickText: document.getElementById('track').textContent}; }""")
        mh, sh = layout["main"]["height"], layout["side"]["height"]
        check("split layout: top zone ~65% of the zone area", abs(mh / (mh + sh) - 0.65) < 0.02, f"{mh} {sh}")
        check("ticker visible, animated and showing the message", layout["tick"]["height"] > 30 and layout["anim"] == "tick" and "Diwali" in layout["tickText"], str(layout))
        check("bottom zone plays its own playlist", pp.evaluate("window.__player.zoneSide.nowPlaying") == "side")
        check("ticker sits at the bottom edge", abs(layout["tick"]["bottom"] - 960) < 2, str(layout["tick"]))

        # video really plays (time advances) - catch the video when it is on screen
        t_ok = False
        end = time.time() + 12
        while time.time() < end and not t_ok:
            if pp.evaluate("window.__player.zoneMain.nowPlaying") == "clip":
                a = pp.evaluate("document.querySelector('#z-main video')?.currentTime ?? -1")
                time.sleep(0.8)
                b = pp.evaluate("document.querySelector('#z-main video')?.currentTime ?? -1")
                t_ok = a >= 0 and b > a
            time.sleep(0.2)
        check("video plays (currentTime advances)", t_ok)

        # status reaches the CMS
        end = time.time() + 5
        st = {}
        while time.time() < end:
            st = api("GET", f"/api/screens/{sid}")["json"]
            if st["online"]:
                break
            time.sleep(0.3)
        check("screen reported online with viewport 540x960", st.get("online") and st["player_info"].get("viewport") == "540x960", str(st.get("player_info")))

        # offline cache then reload with the network off
        pp.wait_for_function("""async () => { const c = await caches.open('media-v1'); return (await c.keys()).length >= 5; }""", timeout=20000)
        check("media pre-cached for offline playback (all 5 files)", True)
        pp.wait_for_function("navigator.serviceWorker.controller !== null", timeout=10000)
        pctx.set_offline(True)
        pp.reload()
        pp.wait_for_function("window.__player && window.__player.manifest", timeout=10000)
        seen = set()
        end = time.time() + 45
        while time.time() < end and not {"one", "two", "clip"} <= seen:
            seen.add(pp.evaluate("window.__player.zoneMain.nowPlaying"))
            time.sleep(0.25)
        check("OFFLINE after reload: player loads from cache and still plays all items", {"one", "two", "clip"} <= seen, str(seen))
        if not {"one", "two", "clip"} <= seen:
            print("DEBUG", pdebug[-12:])
        ok_img = False
        end = time.time() + 8
        while time.time() < end and not ok_img:
            ok_img = pp.evaluate("(() => { const i = document.querySelector('#z-side img.on'); return !!i && i.naturalWidth > 0; })()")
            time.sleep(0.2)
        check("OFFLINE: cached image actually rendered", ok_img)
        pctx.set_offline(False)

        # screenshot upload (explicit) and content
        pp.evaluate("window.__player.shot()")
        end = time.time() + 5
        while time.time() < end and not api("GET", f"/api/screens/{sid}")["json"].get("shot_at"):
            time.sleep(0.3)
        raw = page.evaluate("""async (id) => { const r = await fetch('/api/screens/'+id+'/screenshot'); const b = new Uint8Array(await r.arrayBuffer()); return {s:r.status, a:Array.from(b)}; }""", sid)
        im = Image.open(io.BytesIO(bytes(raw["a"]))).convert("RGB")
        px = im.resize((8, 16)).tobytes()
        check("screenshot uploaded: 540 wide JPEG that is not blank", raw["s"] == 200 and im.size[0] == 540 and len(set(px)) > 3, f"{im.size}")

        # schedule: make a rule active right now -> Night plays; wait for the heartbeat to pick it up
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        day = (now.weekday() + 1) % 7  # python Mon=0 -> JS Sun=0
        start = (now - timedelta(minutes=1)).strftime("%H:%M")
        end_t = (now + timedelta(minutes=30)).strftime("%H:%M")
        crosses = start > end_t  # window spans midnight: still handled by the overnight logic
        r = api("PATCH", f"/api/screens/{sid}", {"rules": [{"playlist_id": night_id, "days": [0, 1, 2, 3, 4, 5, 6], "start": start, "end": end_t}]})
        check("rule saved via API", r["status"] == 200, str(r))
        pp.wait_for_function("window.__player.zoneMain.nowPlaying === 'night'", timeout=50000)
        check("SCHEDULE: active rule overrides default (change arrives via heartbeat, ~30s)", True)
        # now a rule that is NOT active (window in the past) -> default again
        past_s, past_e = (now - timedelta(hours=3)).strftime("%H:%M"), (now - timedelta(hours=2)).strftime("%H:%M")
        if past_s < past_e:
            api("PATCH", f"/api/screens/{sid}", {"rules": [{"playlist_id": night_id, "days": [0, 1, 2, 3, 4, 5, 6], "start": past_s, "end": past_e}]})
            pp.wait_for_function("['one','two','clip'].includes(window.__player.zoneMain.nowPlaying)", timeout=50000)
            check("SCHEDULE: inactive rule falls back to the default playlist", True)

        # remote reload command
        pp.evaluate("window.__marker = 1")
        api("POST", f"/api/screens/{sid}/command", {"command": "reload"})
        pp.wait_for_function("window.__marker === undefined", timeout=50000)
        check("remote 'reload' command reloads the player", True)

        # rotation 90: the logical canvas swaps, but it still exactly covers the viewport
        api("PATCH", f"/api/screens/{sid}", {"rotation": 90})
        pp.wait_for_function("window.__player.manifest && window.__player.manifest.screen.rotation === 90", timeout=50000)
        rot = pp.evaluate("""() => { const w = document.getElementById('wrap'); const r = w.getBoundingClientRect();
            return {ow: w.offsetWidth, oh: w.offsetHeight, l: r.left, t: r.top, r: r.right, b: r.bottom}; }""")
        check("rotation 90: wrap is 960x540 logically and covers the 540x960 viewport",
              rot["ow"] == 960 and rot["oh"] == 540 and abs(rot["l"]) < 1 and abs(rot["t"]) < 1 and abs(rot["r"] - 540) < 1 and abs(rot["b"] - 960) < 1, str(rot))
        api("PATCH", f"/api/screens/{sid}", {"rotation": 0})

        check("no JS errors in player", not perrors, str(perrors))
        pctx.close()  # only one player per screen from here on (commands are delivered to whichever polls first)

        # ---------------------------------------------------------------- Android app contract (fake bridge, real player code)
        jpg = io.BytesIO()
        Image.new("RGB", (540, 960), (255, 0, 255)).save(jpg, "JPEG", quality=90)
        b64 = base64.b64encode(jpg.getvalue()).decode()
        actx = browser.new_context(viewport={"width": 540, "height": 960})
        actx.add_init_script("""
          window.__calls = []; window.__restarts = 0;
          window.AndroidSignage = {
            info(k) { window.__calls.push(['info', k]); return JSON.stringify({appVersion:'1.0.0', android:'11', model:'AR75T1',
                      ramTotalMb:3900, ramAvailMb:2100, storageFreeMb:21000, uptimeMin:5, net:'ethernet', scale:2}); },
            restart(k) { window.__calls.push(['restart', k]); window.__restarts++; },
            capture(k) { window.__calls.push(['capture', k]); return '%s'; }
          };""" % b64)
        ap = actx.new_page()
        aerrors = []
        ap.on("pageerror", lambda e: aerrors.append(str(e)))
        ap.goto(f"{BASE}/p/{token}?app=1&lite=1#k=abc123def456")
        ap.wait_for_function("window.__player && window.__player.manifest", timeout=10000)
        check("lite mode: class set and fade transition disabled",
              ap.evaluate("document.documentElement.classList.contains('lite')")
              and ap.evaluate("(() => { const l = document.querySelector('#z-main .layer'); return !l || getComputedStyle(l).transitionDuration === '0s'; })()"))
        end = time.time() + 8
        appinfo = None
        while time.time() < end and not appinfo:
            appinfo = api("GET", f"/api/screens/{sid}")["json"]["player_info"].get("app")
            time.sleep(0.3)
        check("device health from the bridge reaches the CMS", bool(appinfo) and appinfo["ramTotalMb"] == 3900 and appinfo["model"] == "AR75T1", str(appinfo))
        check("bridge is called with the key from the URL hash", ["info", "abc123def456"] in ap.evaluate("window.__calls"))
        a1 = ap.evaluate("window.__player.alive")
        time.sleep(11)
        check("watchdog heartbeat: player 'alive' timestamp keeps advancing", ap.evaluate("window.__player.alive") > a1)
        ap.evaluate("window.__marker = 1")
        api("POST", f"/api/screens/{sid}/command", {"command": "restart_app"})
        ap.wait_for_function("window.__restarts >= 1", timeout=50000)
        check("'restart_app' command is routed to the app bridge (no browser reload)",
              ap.evaluate("window.__marker") == 1 and ["restart", "abc123def456"] in ap.evaluate("window.__calls"))
        before = api("GET", f"/api/screens/{sid}")["json"].get("shot_at") or 0
        ap.evaluate("window.__player.shot()")
        end = time.time() + 6
        while time.time() < end and (api("GET", f"/api/screens/{sid}")["json"].get("shot_at") or 0) == before:
            time.sleep(0.3)
        raw = page.evaluate("""async (id) => { const r = await fetch('/api/screens/'+id+'/screenshot'); const b = new Uint8Array(await r.arrayBuffer()); return Array.from(b); }""", sid)
        px = Image.open(io.BytesIO(bytes(raw))).convert("RGB").getpixel((270, 480))
        check("preview uses the app's true screen capture when available (magenta test frame)",
              px[0] > 200 and px[1] < 60 and px[2] > 200 and ["capture", "abc123def456"] in ap.evaluate("window.__calls"), str(px))
        # without the key (like a third-party iframe) the bridge must not be touched
        kctx = browser.new_context(viewport={"width": 540, "height": 960})
        kctx.add_init_script("window.__calls = []; window.AndroidSignage = { info(k){ window.__calls.push(['info',k]); return '{}'; }, restart(k){ window.__calls.push(['restart',k]); }, capture(k){ window.__calls.push(['capture',k]); return ''; } };")
        kp = kctx.new_page()
        kp.goto(f"{BASE}/p/{token}")
        kp.wait_for_function("window.__player && window.__player.manifest", timeout=10000)
        time.sleep(2)
        check("no URL key -> bridge is never called", kp.evaluate("window.__calls.length") == 0)
        check("no JS errors with the bridge present", not aerrors, str(aerrors))
        kctx.close()
        actx.close()

        # ---------------------------------------------------------------- XSS + client user through the UI
        mid = api("GET", "/api/media")["json"][0]["id"]
        api("PATCH", f"/api/media/{mid}", {"name": "<img src=x onerror=window.__xss=1>"})
        cid = api("GET", "/api/clients")["json"][0]["id"]
        api("POST", "/api/users", {"email": "client@example.com", "password": "clientpass1", "role": "client", "client_id": cid, "name": "Acme user"})
        page.get_by_role("button", name="Media").click()
        page.wait_for_timeout(500)
        check("XSS: HTML in a media name is not executed", page.evaluate("window.__xss") is None)

        cctx = browser.new_context(viewport={"width": 1280, "height": 900})
        cp = cctx.new_page()
        cp.goto(BASE + "/")
        cp.get_by_label("Email").fill("client@example.com")
        cp.get_by_label("Password").fill("clientpass1")
        cp.get_by_role("button", name="Sign in").click()
        expect(cp.get_by_role("heading", name="Screens")).to_be_visible()
        check("client user does not see admin menus or the add-screen button",
              cp.get_by_role("button", name="Users").count() == 0 and cp.get_by_role("button", name="Clients & sites").count() == 0
              and cp.get_by_role("button", name="+ Screen").count() == 0)
        cp.get_by_role("button", name="Manage").click()
        expect(cp.get_by_text("Player", exact=True)).to_be_visible()
        check("client user can open their screen and sees no delete button", cp.get_by_role("button", name="Delete screen").count() == 0)
        if shot_dir:
            page.get_by_role("button", name="Screens", exact=True).click()
            page.wait_for_timeout(600)
            page.screenshot(path=os.path.join(shot_dir, "screens.png"))
        check("no JS errors in dashboard", not [e for e in errors if "favicon" not in e.lower() and "401" not in e], str(errors))
        browser.close()


if __name__ == "__main__":
    main()
