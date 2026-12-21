import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

H = {"X-CMS": "1"}


def png_bytes():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (64, 114), (200, 30, 30)).save(b, "PNG")
    return b.getvalue()


def fake_mp4():
    return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + os.urandom(4096)


class CMSTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        os.environ["CMS_DATA"] = cls.tmp
        os.environ["ADMIN_EMAIL"] = "admin@example.com"
        os.environ["ADMIN_PASSWORD"] = "adminpass123"
        if "app" in sys.modules:
            del sys.modules["app"]
        cls.m = importlib.import_module("app")
        cls.m.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # helpers -----------------------------------------------------------
    def client(self, email=None, pw=None):
        c = self.m.app.test_client()
        if email:
            r = c.post("/api/login", json={"email": email, "password": pw}, headers=H)
            self.assertEqual(r.status_code, 200, r.get_json())
        return c

    def post(self, c, url, **kw):
        return c.post(url, headers=H, **kw)

    def setup_world(self):
        """admin + two clients, each with a site, a screen and a user."""
        a = self.client("admin@example.com", "adminpass123")
        w = {"admin": a}
        for key in ("A", "B"):
            cid = self.post(a, "/api/clients", json={"name": f"Client {key} {time.time_ns()}"}).get_json()["id"]
            sid = self.post(a, "/api/sites", json={"client_id": cid, "name": f"Site {key}"}).get_json()["id"]
            sc = self.post(a, "/api/screens", json={"site_id": sid, "name": f"Screen {key}"}).get_json()
            email = f"user{key}{time.time_ns()}@example.com"
            r = self.post(a, "/api/users", json={"email": email, "password": "password123", "role": "client", "client_id": cid})
            self.assertEqual(r.status_code, 200, r.get_json())
            w[key] = {"cid": cid, "sid": sid, "screen": sc, "client": self.client(email, "password123")}
        return w

    def upload(self, c, cid, name="pic.png", data=None, **extra):
        data = data if data is not None else png_bytes()
        return c.post("/api/media", headers=H, data={"file": (io.BytesIO(data), name), "client_id": str(cid), **extra},
                      content_type="multipart/form-data")

    # tests -------------------------------------------------------------
    def test_login_and_csrf(self):
        c = self.m.app.test_client()
        self.assertEqual(c.get("/api/me").status_code, 401)
        self.assertEqual(c.post("/api/login", json={"email": "admin@example.com", "password": "nope"}, headers=H).status_code, 401)
        self.assertEqual(c.post("/api/login", json={"email": "admin@example.com", "password": "adminpass123"}, headers=H).status_code, 200)
        self.assertEqual(c.get("/api/me").get_json()["role"], "admin")
        # write without the custom header is rejected even when signed in
        self.assertEqual(c.post("/api/clients", json={"name": "x"}).status_code, 403)
        self.assertEqual(c.post("/api/logout", headers=H).status_code, 200)
        self.assertEqual(c.get("/api/me").status_code, 401)

    def test_login_throttle(self):
        c = self.m.app.test_client()
        codes = [c.post("/api/login", json={"email": "victim@example.com", "password": "x"}, headers=H).status_code for _ in range(12)]
        self.assertIn(429, codes)

    def test_tenant_isolation(self):
        w = self.setup_world()
        a, b = w["A"], w["B"]
        # each client user sees only their own screen/site
        sa = a["client"].get("/api/screens").get_json()
        self.assertEqual([s["id"] for s in sa], [a["screen"]["id"]])
        self.assertEqual(a["client"].get(f"/api/screens/{b['screen']['id']}").status_code, 404)
        self.assertEqual(a["client"].patch(f"/api/screens/{b['screen']['id']}", json={"name": "hack"}, headers=H).status_code, 404)
        # client users cannot create screens/clients/users
        self.assertEqual(self.post(a["client"], "/api/screens", json={"site_id": a["sid"], "name": "n"}).status_code, 403)
        self.assertEqual(self.post(a["client"], "/api/clients", json={"name": "n"}).status_code, 403)
        self.assertEqual(a["client"].get("/api/users").status_code, 403)
        # media: upload as A, B cannot see / delete / fetch it, even by passing client_id
        mid = self.upload(a["client"], b["cid"]).get_json()["id"]  # client_id param is ignored for client users
        self.assertEqual(len(b["client"].get("/api/media").get_json()), 0)
        self.assertEqual(b["client"].get(f"/api/media/{mid}/file").status_code, 404)
        self.assertEqual(b["client"].delete(f"/api/media/{mid}", headers=H).status_code, 404)
        self.assertEqual(len(a["client"].get(f"/api/media?client_id={b['cid']}").get_json()), 1)  # still scoped to A
        # playlists: B cannot put A's media in a playlist, nor assign A's playlist to B's screen
        plB = self.post(b["client"], "/api/playlists", json={"name": "B list"}).get_json()
        r = b["client"].put(f"/api/playlists/{plB['id']}", json={"items": [{"media_id": mid, "duration": 5}]}, headers=H)
        self.assertEqual(r.status_code, 400)
        plA = self.post(a["client"], "/api/playlists", json={"name": "A list"}).get_json()
        r = b["client"].patch(f"/api/screens/{b['screen']['id']}", json={"default_playlist_id": plA["id"]}, headers=H)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(b["client"].put(f"/api/playlists/{plA['id']}", json={"items": []}, headers=H).status_code, 404)
        # player media route is bound to the screen's own client
        tokB = b["screen"]["token"]
        self.assertEqual(self.m.app.test_client().get(f"/m/{tokB}/{mid}").status_code, 404)
        tokA = a["screen"]["token"]
        self.assertEqual(self.m.app.test_client().get(f"/m/{tokA}/{mid}").status_code, 200)

    def test_upload_validation(self):
        w = self.setup_world()
        c, cid = w["A"]["client"], w["A"]["cid"]
        self.assertEqual(self.upload(c, cid, "evil.svg", b"<svg onload=alert(1)/>").status_code, 400)
        self.assertEqual(self.upload(c, cid, "run.exe", b"MZ....").status_code, 400)
        self.assertEqual(self.upload(c, cid, "fake.png", b"this is not a png").status_code, 400)
        self.assertEqual(self.upload(c, cid, "clip.mp4", fake_mp4()).status_code, 200)
        r = self.upload(c, cid, "../../etc/passwd.png")  # path tricks: stored under a random name
        self.assertEqual(r.status_code, 200)
        files = os.listdir(os.path.join(self.m.UPLOAD_DIR, str(cid)))
        self.assertTrue(all(len(f) > 30 and "/" not in f for f in files))
        # web pages
        self.assertEqual(self.post(c, "/api/media", json={"url": "javascript:alert(1)"}).status_code, 400)
        self.assertEqual(self.post(c, "/api/media", json={"url": "https://example.com/menu", "name": "Menu"}).status_code, 200)

    def test_player_flow_manifest_heartbeat_commands(self):
        w = self.setup_world()
        a = w["A"]
        c = a["client"]
        img = self.upload(c, a["cid"], "one.png").get_json()["id"]
        img2 = self.upload(c, a["cid"], "two.png").get_json()["id"]
        web = self.post(c, "/api/media", json={"url": "https://example.com", "name": "Web"}).get_json()["id"]
        pl = self.post(c, "/api/playlists", json={"name": "Main"}).get_json()
        r = c.put(f"/api/playlists/{pl['id']}", json={"name": "Main", "items": [{"media_id": img, "duration": 7}, {"media_id": web, "duration": 20}]}, headers=H)
        self.assertEqual(r.status_code, 200)
        pl2 = self.post(c, "/api/playlists", json={"name": "Evening"}).get_json()
        c.put(f"/api/playlists/{pl2['id']}", json={"items": [{"media_id": img2, "duration": 5}]}, headers=H)
        sid, tok = a["screen"]["id"], a["screen"]["token"]
        r = c.patch(f"/api/screens/{sid}", headers=H, json={
            "default_playlist_id": pl["id"], "layout": "split", "split_ratio": 65, "split_playlist_id": pl2["id"],
            "ticker_enabled": True, "ticker_text": "Welcome", "ticker_speed": 4, "rotation": 90, "tz": "Asia/Kolkata",
            "rules": [{"playlist_id": pl2["id"], "days": [1, 2, 3], "start": "18:00", "end": "23:00"}]})
        self.assertEqual(r.status_code, 200, r.get_json())
        p = self.m.app.test_client()  # anonymous player
        man = p.get(f"/api/player/{tok}/manifest").get_json()
        self.assertEqual(man["screen"]["layout"], "split")
        self.assertEqual(man["screen"]["rotation"], 90)
        self.assertTrue(man["screen"]["ticker"]["enabled"])
        self.assertEqual([i["kind"] for i in man["playlists"][str(pl["id"])]], ["image", "web"])
        self.assertEqual(man["playlists"][str(pl["id"])][0]["url"], f"/m/{tok}/{img}")
        self.assertEqual(man["rules"][0]["days"], [1, 2, 3])
        v1 = man["version"]
        # editing content changes the version, no change keeps it
        self.assertEqual(p.get(f"/api/player/{tok}/manifest").get_json()["version"], v1)
        c.patch(f"/api/screens/{sid}", json={"ticker_text": "Welcome back"}, headers=H)
        v2 = p.get(f"/api/player/{tok}/manifest").get_json()["version"]
        self.assertNotEqual(v1, v2)
        # heartbeat: marks online, stores now-playing, returns version and queued commands once
        self.assertFalse(c.get(f"/api/screens/{sid}").get_json()["online"])
        c.post(f"/api/screens/{sid}/command", json={"command": "reload"}, headers=H)
        c.post(f"/api/screens/{sid}/command", json={"command": "screenshot"}, headers=H)
        self.assertEqual(c.post(f"/api/screens/{sid}/command", json={"command": "rm -rf"}, headers=H).status_code, 400)
        hb = p.post(f"/api/player/{tok}/heartbeat", json={"playing": {"main": "one", "side": "two"}, "version": v2, "viewport": "1080x1920", "cached": 2}).get_json()
        self.assertEqual(hb["version"], v2)
        self.assertEqual(sorted(hb["commands"]), ["reload", "screenshot"])
        self.assertEqual(p.post(f"/api/player/{tok}/heartbeat", json={}).get_json()["commands"], [])
        st = c.get(f"/api/screens/{sid}").get_json()
        self.assertTrue(st["online"])
        # screenshot upload: needs a JPEG, retrievable only when signed in with access
        self.assertEqual(p.post(f"/api/player/{tok}/screenshot", data=b"not a jpeg", content_type="image/jpeg").status_code, 400)
        jpg = io.BytesIO()
        from PIL import Image
        Image.new("RGB", (54, 96), (10, 120, 200)).save(jpg, "JPEG")
        self.assertEqual(p.post(f"/api/player/{tok}/screenshot", data=jpg.getvalue(), content_type="image/jpeg").status_code, 200)
        self.assertEqual(c.get(f"/api/screens/{sid}/screenshot").status_code, 200)
        self.assertEqual(p.get(f"/api/screens/{sid}/screenshot").status_code, 401)
        self.assertEqual(w["B"]["client"].get(f"/api/screens/{sid}/screenshot").status_code, 404)
        # unknown token
        self.assertEqual(p.get("/api/player/nope/manifest").status_code, 404)
        self.assertEqual(p.get("/p/nope").status_code, 404)
        self.assertEqual(p.get(f"/p/{tok}").status_code, 200)
        # HTTP range requests (needed for <video>)
        r = p.get(f"/m/{tok}/{img}", headers={"Range": "bytes=0-9"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(len(r.data), 10)
        # token regeneration kills the old link
        old = tok
        new = self.post(w["admin"], f"/api/screens/{sid}/regenerate-token").get_json()["token"]
        self.assertNotEqual(old, new)
        self.assertEqual(p.get(f"/api/player/{old}/manifest").status_code, 404)

    def test_android_app_info_and_restart_command(self):
        w = self.setup_world()
        a = w["A"]
        c, sid, tok = a["client"], a["screen"]["id"], a["screen"]["token"]
        p = self.m.app.test_client()
        self.assertEqual(self.post(c, f"/api/screens/{sid}/command", json={"command": "restart_app"}).status_code, 200)
        payload = {"app": {"appVersion": "1.0.0", "ramTotalMb": 3900.7, "ramAvailMb": 1200, "model": "M" * 500,
                           "evil": "<script>", "uptimeMin": True, "net": "ethernet", "storageFreeMb": -5}}
        hb = p.post(f"/api/player/{tok}/heartbeat", json=payload).get_json()
        self.assertEqual(hb["commands"], ["restart_app"])
        app = c.get(f"/api/screens/{sid}").get_json()["player_info"]["app"]
        self.assertEqual(app["ramTotalMb"], 3900)            # floats are truncated
        self.assertEqual(len(app["model"]), 60)               # strings are bounded
        self.assertNotIn("evil", app)                         # unknown keys dropped
        self.assertNotIn("uptimeMin", app)                    # booleans are not numbers
        self.assertEqual(app["storageFreeMb"], 0)             # never negative
        for junk in ("text", 5, [1], None):                   # malformed payloads must not break the heartbeat
            self.assertEqual(p.post(f"/api/player/{tok}/heartbeat", json={"app": junk}).status_code, 200)
        self.assertNotIn("app", c.get(f"/api/screens/{sid}").get_json()["player_info"])

    def test_rule_validation(self):
        w = self.setup_world()
        a = w["A"]
        pl = self.post(a["client"], "/api/playlists", json={"name": "P"}).get_json()
        sid = a["screen"]["id"]
        bad = [{"playlist_id": pl["id"], "days": [], "start": "09:00", "end": "10:00"},
               {"playlist_id": pl["id"], "days": [1], "start": "9am", "end": "10:00"},
               {"playlist_id": 99999, "days": [1], "start": "09:00", "end": "10:00"}]
        for rule in bad:
            r = a["client"].patch(f"/api/screens/{sid}", json={"rules": [rule]}, headers=H)
            self.assertEqual(r.status_code, 400, rule)
        self.assertEqual(a["client"].patch(f"/api/screens/{sid}", json={"tz": "Mars/Base"}, headers=H).status_code, 400)
        self.assertEqual(a["client"].patch(f"/api/screens/{sid}", json={"rotation": 45}, headers=H).status_code, 400)
        self.assertEqual(a["client"].patch(f"/api/screens/{sid}", json={"ticker_bg": "red"}, headers=H).status_code, 400)

    def test_cascades(self):
        w = self.setup_world()
        a = w["A"]
        c = a["client"]
        m1 = self.upload(c, a["cid"]).get_json()["id"]
        m2 = self.upload(c, a["cid"], "b.png").get_json()["id"]
        pl = self.post(c, "/api/playlists", json={"name": "P"}).get_json()
        c.put(f"/api/playlists/{pl['id']}", json={"items": [{"media_id": m1, "duration": 5}, {"media_id": m2, "duration": 5}]}, headers=H)
        sid = a["screen"]["id"]
        c.patch(f"/api/screens/{sid}", json={"default_playlist_id": pl["id"], "rules": [{"playlist_id": pl["id"], "days": [1], "start": "09:00", "end": "10:00"}]}, headers=H)
        # deleting media removes it from playlists and from disk
        c.delete(f"/api/media/{m1}", headers=H)
        items = c.get("/api/playlists").get_json()[0]["items"]
        self.assertEqual([i["media_id"] for i in items], [m2])
        self.assertEqual(len(os.listdir(os.path.join(self.m.UPLOAD_DIR, str(a["cid"])))), 1)
        # deleting the playlist clears the default and removes rules
        c.delete(f"/api/playlists/{pl['id']}", headers=H)
        scr = c.get(f"/api/screens/{sid}").get_json()
        self.assertIsNone(scr["default_playlist_id"])
        self.assertEqual(scr["rules"], [])
        # deleting the client removes everything including files
        self.assertEqual(w["admin"].delete(f"/api/clients/{a['cid']}", headers=H).status_code, 200)
        self.assertFalse(os.path.exists(os.path.join(self.m.UPLOAD_DIR, str(a["cid"]))))
        self.assertEqual(self.m.app.test_client().get(f"/api/player/{a['screen']['token']}/manifest").status_code, 404)

    def test_password_change_and_user_rules(self):
        w = self.setup_world()
        c = w["A"]["client"]
        self.assertEqual(self.post(c, "/api/me/password", json={"current": "wrong", "new": "newpassword1"}).status_code, 403)
        self.assertEqual(self.post(c, "/api/me/password", json={"current": "password123", "new": "short"}).status_code, 400)
        self.assertEqual(self.post(c, "/api/me/password", json={"current": "password123", "new": "newpassword1"}).status_code, 200)
        me = c.get("/api/me").get_json()
        self.assertEqual(self.client(me["email"], "newpassword1").get("/api/me").status_code, 200)
        a = w["admin"]
        self.assertEqual(self.post(a, "/api/users", json={"email": "bad", "password": "password123", "role": "admin"}).status_code, 400)
        self.assertEqual(a.delete(f"/api/users/{a.get('/api/me').get_json()['id']}", headers=H).status_code, 400)

    def test_dashboard_assets(self):
        c = self.m.app.test_client()
        for path in ("/", "/static/app.js", "/static/style.css", "/static/player.js", "/static/player.html", "/sw.js", "/healthz"):
            self.assertEqual(c.get(path).status_code, 200, path)
        self.assertEqual(c.get("/sw.js").headers["Service-Worker-Allowed"], "/")


if __name__ == "__main__":
    unittest.main(verbosity=2)
