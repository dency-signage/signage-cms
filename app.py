"""
Signage CMS - multi-client remote content management for web-based digital signage players.

Run (dev):   python app.py
Run (prod):  gunicorn -w 2 -b 0.0.0.0:8000 app:app      (behind HTTPS reverse proxy)
CLI:         python app.py create-admin EMAIL PASSWORD
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (Flask, Response, abort, g, jsonify, request, send_file,
                   send_from_directory, session)
from werkzeug.security import check_password_hash, generate_password_hash

PLAYER_VERSION = "1.1.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.environ.get("CMS_DATA", os.path.join(BASE_DIR, "data")))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
SHOT_DIR = os.path.join(DATA_DIR, "shots")
DB_PATH = os.path.join(DATA_DIR, "cms.db")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "1024"))
ONLINE_WINDOW = 90  # seconds without heartbeat before a screen shows offline

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(SHOT_DIR, exist_ok=True)


def _secret_key():
    env = os.environ.get("SECRET_KEY")
    if env:
        return env
    path = os.path.join(DATA_DIR, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__, static_folder=os.path.join(BASE_DIR, "static"), static_url_path="/static")
app.config.update(
    SECRET_KEY=_secret_key(),
    MAX_CONTENT_LENGTH=MAX_UPLOAD_MB * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 14,
    JSON_SORT_KEYS=False,
)

if os.environ.get("BEHIND_PROXY") == "1":  # running behind Caddy/nginx: trust one proxy hop for client IP + https
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# --------------------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS clients(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL DEFAULT '',
  pw_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','client')),
  client_id INTEGER REFERENCES clients(id) ON DELETE CASCADE, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sites(
  id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  name TEXT NOT NULL, address TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS media(
  id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN ('image','video','web')), name TEXT NOT NULL,
  filename TEXT, url TEXT, mime TEXT, size INTEGER NOT NULL DEFAULT 0,
  width INTEGER, height INTEGER, codec TEXT, duration INTEGER NOT NULL DEFAULT 10,
  warn TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS playlists(
  id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  name TEXT NOT NULL, items TEXT NOT NULL DEFAULT '[]', updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS screens(
  id INTEGER PRIMARY KEY, site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  name TEXT NOT NULL, token TEXT NOT NULL UNIQUE, tz TEXT NOT NULL DEFAULT 'Asia/Kolkata',
  rotation INTEGER NOT NULL DEFAULT 0, fit TEXT NOT NULL DEFAULT 'contain',
  muted INTEGER NOT NULL DEFAULT 1, layout TEXT NOT NULL DEFAULT 'full',
  split_ratio INTEGER NOT NULL DEFAULT 70,
  default_playlist_id INTEGER REFERENCES playlists(id) ON DELETE SET NULL,
  split_playlist_id INTEGER REFERENCES playlists(id) ON DELETE SET NULL,
  rules TEXT NOT NULL DEFAULT '[]',
  ticker_enabled INTEGER NOT NULL DEFAULT 0, ticker_text TEXT NOT NULL DEFAULT '',
  ticker_speed INTEGER NOT NULL DEFAULT 5, ticker_bg TEXT NOT NULL DEFAULT '#111111',
  ticker_fg TEXT NOT NULL DEFAULT '#ffffff',
  commands TEXT NOT NULL DEFAULT '[]', last_seen INTEGER, last_info TEXT NOT NULL DEFAULT '{}',
  last_ip TEXT, shot_at INTEGER, created_at INTEGER NOT NULL);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    con.commit()
    con.close()


init_db()


def now():
    return int(time.time())


def q(sql, args=()):
    return get_db().execute(sql, args).fetchall()


def q1(sql, args=()):
    return get_db().execute(sql, args).fetchone()


def run(sql, args=()):
    cur = get_db().execute(sql, args)
    get_db().commit()
    return cur


# --------------------------------------------------------------------------- helpers / auth
def err(msg, code=400):
    return jsonify({"error": msg}), code


def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    if "user" not in g:
        g.user = q1("SELECT * FROM users WHERE id=?", (uid,))
    return g.user


def login_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not current_user():
            return err("Not signed in", 401)
        return fn(*a, **k)
    return w


def admin_required(fn):
    @wraps(fn)
    def w(*a, **k):
        u = current_user()
        if not u:
            return err("Not signed in", 401)
        if u["role"] != "admin":
            return err("Admin only", 403)
        return fn(*a, **k)
    return w


def is_admin():
    return current_user()["role"] == "admin"


def can_client(client_id):
    u = current_user()
    return u["role"] == "admin" or u["client_id"] == client_id


@app.before_request
def csrf_guard():
    # Session-authenticated API writes must carry a custom header. Browsers will not add it
    # on cross-site requests without a CORS preflight (which we never allow).
    if request.path.startswith("/api/") and not request.path.startswith("/api/player/"):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-CMS") != "1":
            return err("Missing X-CMS header", 403)


@app.after_request
def sec_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


_fail = {}


def _throttled(key):
    t = now()
    _fail[key] = [x for x in _fail.get(key, []) if t - x < 600]
    return len(_fail[key]) >= 10


def body():
    return request.get_json(silent=True) or {}


def clean(s, n=200):
    return str(s or "").strip()[:n]


# --------------------------------------------------------------------------- auth endpoints
@app.post("/api/login")
def login():
    d = body()
    email, pw = clean(d.get("email")), str(d.get("password") or "")
    key = f"{request.remote_addr}|{email.lower()}"
    if _throttled(key):
        return err("Too many attempts. Try again in a few minutes.", 429)
    u = q1("SELECT * FROM users WHERE email=?", (email,))
    if not u or not check_password_hash(u["pw_hash"], pw):
        _fail.setdefault(key, []).append(now())
        return err("Wrong email or password", 401)
    session.clear()
    session.permanent = True
    session["uid"] = u["id"]
    return jsonify(user_json(u))


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


def user_json(u):
    c = q1("SELECT name FROM clients WHERE id=?", (u["client_id"],)) if u["client_id"] else None
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"],
            "client_id": u["client_id"], "client_name": c["name"] if c else None}


@app.get("/api/me")
@login_required
def me():
    return jsonify(user_json(current_user()))


@app.post("/api/me/password")
@login_required
def change_password():
    d, u = body(), current_user()
    if not check_password_hash(u["pw_hash"], str(d.get("current") or "")):
        return err("Current password is wrong", 403)
    new = str(d.get("new") or "")
    if len(new) < 8:
        return err("New password must be at least 8 characters")
    run("UPDATE users SET pw_hash=? WHERE id=?", (generate_password_hash(new), u["id"]))
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- clients / users / sites
@app.get("/api/clients")
@login_required
def clients_list():
    if is_admin():
        rows = q("SELECT * FROM clients ORDER BY name COLLATE NOCASE")
    else:
        rows = q("SELECT * FROM clients WHERE id=?", (current_user()["client_id"],))
    return jsonify([dict(r) for r in rows])


@app.post("/api/clients")
@admin_required
def clients_create():
    name = clean(body().get("name"), 100)
    if not name:
        return err("Name required")
    try:
        cur = run("INSERT INTO clients(name,created_at) VALUES(?,?)", (name, now()))
    except sqlite3.IntegrityError:
        return err("A client with that name exists")
    return jsonify({"id": cur.lastrowid, "name": name})


@app.patch("/api/clients/<int:cid>")
@admin_required
def clients_rename(cid):
    name = clean(body().get("name"), 100)
    if not name:
        return err("Name required")
    try:
        run("UPDATE clients SET name=? WHERE id=?", (name, cid))
    except sqlite3.IntegrityError:
        return err("A client with that name exists")
    return jsonify({"ok": True})


@app.delete("/api/clients/<int:cid>")
@admin_required
def clients_delete(cid):
    for s in q("SELECT sc.id FROM screens sc JOIN sites st ON st.id=sc.site_id WHERE st.client_id=?", (cid,)):
        _rm(os.path.join(SHOT_DIR, f"{s['id']}.jpg"))
    run("DELETE FROM clients WHERE id=?", (cid,))
    shutil.rmtree(os.path.join(UPLOAD_DIR, str(cid)), ignore_errors=True)
    return jsonify({"ok": True})


@app.get("/api/users")
@admin_required
def users_list():
    rows = q("""SELECT u.id,u.email,u.name,u.role,u.client_id,c.name AS client_name FROM users u
                LEFT JOIN clients c ON c.id=u.client_id ORDER BY u.role, u.email""")
    return jsonify([dict(r) for r in rows])


@app.post("/api/users")
@admin_required
def users_create():
    d = body()
    email, name, role = clean(d.get("email")), clean(d.get("name"), 100), d.get("role", "client")
    pw = str(d.get("password") or "")
    cid = d.get("client_id")
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return err("Valid email required")
    if len(pw) < 8:
        return err("Password must be at least 8 characters")
    if role not in ("admin", "client"):
        return err("Bad role")
    if role == "client":
        if not isinstance(cid, int) or not q1("SELECT 1 FROM clients WHERE id=?", (cid,)):
            return err("Pick a client for a client user")
    else:
        cid = None
    try:
        cur = run("INSERT INTO users(email,name,pw_hash,role,client_id,created_at) VALUES(?,?,?,?,?,?)",
                  (email, name, generate_password_hash(pw), role, cid, now()))
    except sqlite3.IntegrityError:
        return err("That email is already used")
    return jsonify({"id": cur.lastrowid})


@app.patch("/api/users/<int:uid>")
@admin_required
def users_update(uid):
    d = body()
    if d.get("password"):
        if len(str(d["password"])) < 8:
            return err("Password must be at least 8 characters")
        run("UPDATE users SET pw_hash=? WHERE id=?", (generate_password_hash(str(d["password"])), uid))
    if "name" in d:
        run("UPDATE users SET name=? WHERE id=?", (clean(d["name"], 100), uid))
    return jsonify({"ok": True})


@app.delete("/api/users/<int:uid>")
@admin_required
def users_delete(uid):
    if uid == current_user()["id"]:
        return err("You cannot delete yourself")
    run("DELETE FROM users WHERE id=?", (uid,))
    return jsonify({"ok": True})


@app.get("/api/sites")
@login_required
def sites_list():
    u = current_user()
    if u["role"] == "admin":
        rows = q("SELECT s.*, c.name AS client_name FROM sites s JOIN clients c ON c.id=s.client_id ORDER BY c.name, s.name")
    else:
        rows = q("SELECT s.*, c.name AS client_name FROM sites s JOIN clients c ON c.id=s.client_id WHERE s.client_id=? ORDER BY s.name", (u["client_id"],))
    return jsonify([dict(r) for r in rows])


@app.post("/api/sites")
@admin_required
def sites_create():
    d = body()
    cid, name = d.get("client_id"), clean(d.get("name"), 100)
    if not name or not isinstance(cid, int) or not q1("SELECT 1 FROM clients WHERE id=?", (cid,)):
        return err("Client and site name required")
    cur = run("INSERT INTO sites(client_id,name,address) VALUES(?,?,?)", (cid, name, clean(d.get("address"), 300)))
    return jsonify({"id": cur.lastrowid})


@app.patch("/api/sites/<int:sid>")
@admin_required
def sites_update(sid):
    d = body()
    if clean(d.get("name")):
        run("UPDATE sites SET name=? WHERE id=?", (clean(d["name"], 100), sid))
    if "address" in d:
        run("UPDATE sites SET address=? WHERE id=?", (clean(d["address"], 300), sid))
    return jsonify({"ok": True})


@app.delete("/api/sites/<int:sid>")
@admin_required
def sites_delete(sid):
    for s in q("SELECT id FROM screens WHERE site_id=?", (sid,)):
        _rm(os.path.join(SHOT_DIR, f"{s['id']}.jpg"))
    run("DELETE FROM sites WHERE id=?", (sid,))
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- media
IMG_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}
VID_EXT = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm"}


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def magic_ok(ext, head):
    if ext in (".jpg", ".jpeg"):
        return head[:3] == b"\xff\xd8\xff"
    if ext == ".png":
        return head[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == ".gif":
        return head[:4] == b"GIF8"
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in (".mp4", ".m4v"):
        return head[4:8] == b"ftyp"
    if ext == ".webm":
        return head[:4] == b"\x1a\x45\xdf\xa3"
    return False


def probe(path, kind):
    """Optional: read dimensions/codec with ffprobe if installed, to warn about heavy files."""
    info = {"width": None, "height": None, "codec": None}
    if shutil.which("ffprobe"):
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=width,height,codec_name", "-of", "json", path],
                capture_output=True, text=True, timeout=30).stdout
            st = (json.loads(out).get("streams") or [{}])[0]
            info.update(width=st.get("width"), height=st.get("height"), codec=st.get("codec_name"))
        except Exception:
            pass
    return info


def make_warning(kind, info):
    w, h, codec = info.get("width"), info.get("height"), info.get("codec")
    msgs = []
    if kind == "video":
        if codec and codec.lower() in ("hevc", "h265"):
            msgs.append("H.265/HEVC may not play on Android 11 browsers - re-encode to H.264.")
        if w and h and max(w, h) > 2000:
            msgs.append(f"{w}x{h} is heavy for a quad-core board - use 1080x1920 for best results.")
    elif kind == "image" and w and h and max(w, h) > 4500:
        msgs.append(f"{w}x{h} image is very large - 1080x1920 or 2160x3840 is enough.")
    return " ".join(msgs)


def media_json(r):
    d = dict(r)
    d["src"] = f"/api/media/{r['id']}/file" if r["kind"] != "web" else r["url"]
    d.pop("filename", None)
    return d


def media_for(mid):
    m = q1("SELECT * FROM media WHERE id=?", (mid,))
    if not m or not can_client(m["client_id"]):
        return None
    return m


def scope_client(arg_name="client_id", required=False):
    """Client id the request operates on. Client users are pinned to their own client."""
    u = current_user()
    if u["role"] != "admin":
        return u["client_id"]
    raw = request.args.get(arg_name) or (body().get(arg_name) if request.is_json else None) or request.form.get(arg_name)
    try:
        return int(raw) if raw not in (None, "") else None
    except ValueError:
        return None


@app.get("/api/media")
@login_required
def media_list():
    cid = scope_client()
    if cid:
        rows = q("SELECT m.*, c.name AS client_name FROM media m JOIN clients c ON c.id=m.client_id WHERE client_id=? ORDER BY m.id DESC", (cid,))
    else:
        rows = q("SELECT m.*, c.name AS client_name FROM media m JOIN clients c ON c.id=m.client_id ORDER BY m.id DESC")
    return jsonify([media_json(r) for r in rows])


@app.post("/api/media")
@login_required
def media_create():
    cid = scope_client()
    if not cid or not q1("SELECT 1 FROM clients WHERE id=?", (cid,)):
        return err("Choose a client first")
    if request.files.get("file"):
        f = request.files["file"]
        orig = clean(f.filename, 200)
        ext = os.path.splitext(orig)[1].lower()
        if ext in IMG_EXT:
            kind, mime = "image", IMG_EXT[ext]
        elif ext in VID_EXT:
            kind, mime = "video", VID_EXT[ext]
        else:
            return err("Allowed: jpg, png, gif, webp, mp4, webm")
        head = f.stream.read(16)
        f.stream.seek(0)
        if not magic_ok(ext, head):
            return err("File content does not match its extension")
        d = os.path.join(UPLOAD_DIR, str(cid))
        os.makedirs(d, exist_ok=True)
        fname = uuid.uuid4().hex + ext
        path = os.path.join(d, fname)
        f.save(path)
        info = probe(path, kind)
        cur = run("""INSERT INTO media(client_id,kind,name,filename,mime,size,width,height,codec,duration,warn,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (cid, kind, clean(request.form.get("name")) or os.path.splitext(orig)[0] or fname, fname, mime,
                   os.path.getsize(path), info["width"], info["height"], info["codec"], 10,
                   make_warning(kind, info), now()))
        return jsonify(media_json(q1("SELECT * FROM media WHERE id=?", (cur.lastrowid,))))
    d = body()
    url = clean(d.get("url"), 1000)
    if not re.match(r"^https?://[^\s]+$", url, re.I):
        return err("Enter a valid http(s) URL, or upload a file")
    cur = run("INSERT INTO media(client_id,kind,name,url,duration,created_at) VALUES(?,?,?,?,?,?)",
              (cid, "web", clean(d.get("name")) or url[:60], url, 15, now()))
    return jsonify(media_json(q1("SELECT * FROM media WHERE id=?", (cur.lastrowid,))))


@app.patch("/api/media/<int:mid>")
@login_required
def media_update(mid):
    m = media_for(mid)
    if not m:
        return err("Not found", 404)
    d = body()
    if clean(d.get("name")):
        run("UPDATE media SET name=? WHERE id=?", (clean(d["name"], 200), mid))
    if "duration" in d:
        try:
            dur = max(1, min(3600, int(d["duration"])))
        except (TypeError, ValueError):
            return err("Bad duration")
        run("UPDATE media SET duration=? WHERE id=?", (dur, mid))
    return jsonify(media_json(q1("SELECT * FROM media WHERE id=?", (mid,))))


def _strip_media_from_playlists(client_id, mid):
    for p in q("SELECT id, items FROM playlists WHERE client_id=?", (client_id,)):
        items = json.loads(p["items"])
        kept = [i for i in items if i.get("media_id") != mid]
        if len(kept) != len(items):
            get_db().execute("UPDATE playlists SET items=?, updated_at=? WHERE id=?", (json.dumps(kept), now(), p["id"]))
    get_db().commit()


@app.delete("/api/media/<int:mid>")
@login_required
def media_delete(mid):
    m = media_for(mid)
    if not m:
        return err("Not found", 404)
    _strip_media_from_playlists(m["client_id"], mid)
    run("DELETE FROM media WHERE id=?", (mid,))
    if m["filename"]:
        _rm(os.path.join(UPLOAD_DIR, str(m["client_id"]), m["filename"]))
    return jsonify({"ok": True})


@app.get("/api/media/<int:mid>/file")
@login_required
def media_file_admin(mid):
    m = media_for(mid)
    if not m or not m["filename"]:
        abort(404)
    return _send_media(m)


def _send_media(m):
    path = os.path.join(UPLOAD_DIR, str(m["client_id"]), m["filename"])
    if not os.path.exists(path):
        abort(404)
    resp = send_file(path, mimetype=m["mime"], conditional=True, max_age=3600)
    resp.headers["Content-Disposition"] = "inline"
    return resp


# --------------------------------------------------------------------------- playlists
def playlist_for(pid):
    p = q1("SELECT * FROM playlists WHERE id=?", (pid,))
    if not p or not can_client(p["client_id"]):
        return None
    return p


def playlist_json(p):
    d = dict(p)
    d["items"] = json.loads(p["items"])
    return d


@app.get("/api/playlists")
@login_required
def playlists_list():
    cid = scope_client()
    base = "SELECT p.*, c.name AS client_name FROM playlists p JOIN clients c ON c.id=p.client_id"
    rows = q(base + " WHERE p.client_id=? ORDER BY p.name COLLATE NOCASE", (cid,)) if cid else q(base + " ORDER BY c.name, p.name COLLATE NOCASE")
    return jsonify([playlist_json(r) for r in rows])


@app.post("/api/playlists")
@login_required
def playlists_create():
    cid = scope_client()
    name = clean(body().get("name"), 100)
    if not cid or not name or not q1("SELECT 1 FROM clients WHERE id=?", (cid,)):
        return err("Client and playlist name required")
    cur = run("INSERT INTO playlists(client_id,name,items,updated_at) VALUES(?,?,?,?)", (cid, name, "[]", now()))
    return jsonify(playlist_json(q1("SELECT * FROM playlists WHERE id=?", (cur.lastrowid,))))


@app.put("/api/playlists/<int:pid>")
@login_required
def playlists_save(pid):
    p = playlist_for(pid)
    if not p:
        return err("Not found", 404)
    d = body()
    items = []
    for it in d.get("items", [])[:300]:
        try:
            mid = int(it.get("media_id"))
            dur = max(1, min(3600, int(it.get("duration") or 10)))
        except (TypeError, ValueError):
            return err("Bad item")
        m = q1("SELECT client_id FROM media WHERE id=?", (mid,))
        if not m or m["client_id"] != p["client_id"]:
            return err("Item does not belong to this client")
        items.append({"media_id": mid, "duration": dur})
    name = clean(d.get("name"), 100) or p["name"]
    run("UPDATE playlists SET name=?, items=?, updated_at=? WHERE id=?", (name, json.dumps(items), now(), pid))
    return jsonify(playlist_json(q1("SELECT * FROM playlists WHERE id=?", (pid,))))


@app.delete("/api/playlists/<int:pid>")
@login_required
def playlists_delete(pid):
    p = playlist_for(pid)
    if not p:
        return err("Not found", 404)
    for s in q("""SELECT sc.id, sc.rules FROM screens sc JOIN sites st ON st.id=sc.site_id WHERE st.client_id=?""", (p["client_id"],)):
        rules = json.loads(s["rules"])
        kept = [r for r in rules if r.get("playlist_id") != pid]
        if len(kept) != len(rules):
            get_db().execute("UPDATE screens SET rules=? WHERE id=?", (json.dumps(kept), s["id"]))
    get_db().commit()
    run("DELETE FROM playlists WHERE id=?", (pid,))
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- screens
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def screen_row(sid):
    s = q1("""SELECT sc.*, st.client_id, st.name AS site_name, c.name AS client_name FROM screens sc
              JOIN sites st ON st.id=sc.site_id JOIN clients c ON c.id=st.client_id WHERE sc.id=?""", (sid,))
    if not s or not can_client(s["client_id"]):
        return None
    return s


def screen_json(s, full=False):
    seen = s["last_seen"]
    d = {"id": s["id"], "name": s["name"], "site_id": s["site_id"], "site_name": s["site_name"],
         "client_id": s["client_id"], "client_name": s["client_name"],
         "online": bool(seen and now() - seen <= ONLINE_WINDOW), "last_seen": seen,
         "now_playing": json.loads(s["last_info"]).get("playing", {}), "shot_at": s["shot_at"],
         "layout": s["layout"], "default_playlist_id": s["default_playlist_id"]}
    if full:
        d.update({k: s[k] for k in ("token", "tz", "rotation", "fit", "split_ratio", "split_playlist_id",
                                     "ticker_text", "ticker_speed", "ticker_bg", "ticker_fg", "last_ip")})
        d["muted"] = bool(s["muted"])
        d["ticker_enabled"] = bool(s["ticker_enabled"])
        d["rules"] = json.loads(s["rules"])
        d["player_info"] = json.loads(s["last_info"])
    return d


@app.get("/api/screens")
@login_required
def screens_list():
    u = current_user()
    sql = """SELECT sc.*, st.client_id, st.name AS site_name, c.name AS client_name FROM screens sc
             JOIN sites st ON st.id=sc.site_id JOIN clients c ON c.id=st.client_id"""
    if u["role"] == "admin":
        rows = q(sql + " ORDER BY c.name, st.name, sc.name")
    else:
        rows = q(sql + " WHERE st.client_id=? ORDER BY st.name, sc.name", (u["client_id"],))
    return jsonify([screen_json(r) for r in rows])


@app.post("/api/screens")
@admin_required
def screens_create():
    d = body()
    sid, name = d.get("site_id"), clean(d.get("name"), 100)
    if not name or not isinstance(sid, int) or not q1("SELECT 1 FROM sites WHERE id=?", (sid,)):
        return err("Site and screen name required")
    cur = run("INSERT INTO screens(site_id,name,token,created_at) VALUES(?,?,?,?)",
              (sid, name, secrets.token_urlsafe(24), now()))
    return jsonify(screen_json(screen_row(cur.lastrowid), True))


@app.get("/api/screens/<int:sid>")
@login_required
def screens_get(sid):
    s = screen_row(sid)
    return jsonify(screen_json(s, True)) if s else err("Not found", 404)


def _valid_pl(pid, client_id):
    if pid in (None, ""):
        return None
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        raise ValueError("Bad playlist")
    p = q1("SELECT client_id FROM playlists WHERE id=?", (pid,))
    if not p or p["client_id"] != client_id:
        raise ValueError("Playlist does not belong to this client")
    return pid


@app.patch("/api/screens/<int:sid>")
@login_required
def screens_update(sid):
    s = screen_row(sid)
    if not s:
        return err("Not found", 404)
    d, cid, sets = body(), s["client_id"], {}
    try:
        if "name" in d:
            if not clean(d["name"]):
                return err("Name required")
            sets["name"] = clean(d["name"], 100)
        if "tz" in d:
            try:
                ZoneInfo(str(d["tz"]))
            except Exception:
                return err("Unknown time zone (example: Asia/Kolkata)")
            sets["tz"] = str(d["tz"])
        if "rotation" in d:
            if d["rotation"] not in (0, 90, 180, 270):
                return err("Rotation must be 0, 90, 180 or 270")
            sets["rotation"] = d["rotation"]
        if "fit" in d:
            if d["fit"] not in ("contain", "cover"):
                return err("Bad fit")
            sets["fit"] = d["fit"]
        if "muted" in d:
            sets["muted"] = 1 if d["muted"] else 0
        if "layout" in d:
            if d["layout"] not in ("full", "split"):
                return err("Bad layout")
            sets["layout"] = d["layout"]
        if "split_ratio" in d:
            sets["split_ratio"] = max(20, min(90, int(d["split_ratio"])))
        if "default_playlist_id" in d:
            sets["default_playlist_id"] = _valid_pl(d["default_playlist_id"], cid)
        if "split_playlist_id" in d:
            sets["split_playlist_id"] = _valid_pl(d["split_playlist_id"], cid)
        if "ticker_enabled" in d:
            sets["ticker_enabled"] = 1 if d["ticker_enabled"] else 0
        if "ticker_text" in d:
            sets["ticker_text"] = clean(d["ticker_text"], 500)
        if "ticker_speed" in d:
            sets["ticker_speed"] = max(1, min(10, int(d["ticker_speed"])))
        for k in ("ticker_bg", "ticker_fg"):
            if k in d:
                if not HEX.match(str(d[k])):
                    return err("Colours must look like #112233")
                sets[k] = d[k]
        if "rules" in d:
            rules = []
            for r in d["rules"][:50]:
                days = sorted({int(x) for x in r.get("days", []) if int(x) in range(7)})
                if not days or not TIME.match(str(r.get("start"))) or not TIME.match(str(r.get("end"))):
                    return err("Each schedule rule needs days and HH:MM start/end")
                rules.append({"playlist_id": _valid_pl(r.get("playlist_id"), cid), "days": days,
                              "start": r["start"], "end": r["end"]})
            sets["rules"] = json.dumps(rules)
    except (ValueError, TypeError) as e:
        return err(str(e) or "Bad value")
    if sets:
        cols = ", ".join(f"{k}=?" for k in sets)
        run(f"UPDATE screens SET {cols} WHERE id=?", (*sets.values(), sid))
    return jsonify(screen_json(screen_row(sid), True))


@app.delete("/api/screens/<int:sid>")
@admin_required
def screens_delete(sid):
    run("DELETE FROM screens WHERE id=?", (sid,))
    _rm(os.path.join(SHOT_DIR, f"{sid}.jpg"))
    return jsonify({"ok": True})


@app.post("/api/screens/<int:sid>/regenerate-token")
@admin_required
def screens_regen(sid):
    if not screen_row(sid):
        return err("Not found", 404)
    run("UPDATE screens SET token=? WHERE id=?", (secrets.token_urlsafe(24), sid))
    return jsonify(screen_json(screen_row(sid), True))


@app.post("/api/screens/<int:sid>/command")
@login_required
def screens_command(sid):
    s = screen_row(sid)
    cmd = body().get("command")
    if not s:
        return err("Not found", 404)
    if cmd not in ("reload", "screenshot", "restart_app"):
        return err("Unknown command")
    cmds = json.loads(s["commands"])
    if cmd not in cmds:
        cmds.append(cmd)
    run("UPDATE screens SET commands=? WHERE id=?", (json.dumps(cmds), sid))
    return jsonify({"queued": cmd})


@app.get("/api/screens/<int:sid>/screenshot")
@login_required
def screens_shot(sid):
    if not screen_row(sid):
        abort(404)
    path = os.path.join(SHOT_DIR, f"{sid}.jpg")
    if not os.path.exists(path):
        abort(404)
    resp = send_file(path, mimetype="image/jpeg", max_age=0)
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --------------------------------------------------------------------------- player-facing
def screen_by_token(token):
    s = q1("""SELECT sc.*, st.client_id, st.name AS site_name FROM screens sc
              JOIN sites st ON st.id=sc.site_id WHERE sc.token=?""", (token,))
    if not s:
        abort(404)
    return s


def build_manifest(s):
    cid = s["client_id"]
    rules = json.loads(s["rules"])
    pl_ids = {s["default_playlist_id"], s["split_playlist_id"], *[r["playlist_id"] for r in rules]} - {None}
    playlists = {}
    for pid in pl_ids:
        p = q1("SELECT * FROM playlists WHERE id=? AND client_id=?", (pid, cid))
        if not p:
            continue
        items = []
        for it in json.loads(p["items"]):
            m = q1("SELECT * FROM media WHERE id=? AND client_id=?", (it["media_id"], cid))
            if not m:
                continue
            url = m["url"] if m["kind"] == "web" else f"/m/{s['token']}/{m['id']}"
            items.append({"id": m["id"], "kind": m["kind"], "name": m["name"], "url": url, "duration": it["duration"]})
        playlists[str(pid)] = items
    man = {
        "player_version": PLAYER_VERSION,
        "screen": {"name": s["name"], "tz": s["tz"], "rotation": s["rotation"], "fit": s["fit"],
                   "muted": bool(s["muted"]), "layout": s["layout"], "split_ratio": s["split_ratio"],
                   "ticker": {"enabled": bool(s["ticker_enabled"]) and bool(s["ticker_text"]),
                              "text": s["ticker_text"], "speed": s["ticker_speed"],
                              "bg": s["ticker_bg"], "fg": s["ticker_fg"]}},
        "default_playlist_id": s["default_playlist_id"], "split_playlist_id": s["split_playlist_id"],
        "rules": rules, "playlists": playlists,
    }
    man["version"] = hashlib.sha1(json.dumps(man, sort_keys=True).encode()).hexdigest()[:16]
    return man


@app.get("/p/<token>")
def player_page(token):
    screen_by_token(token)
    resp = send_from_directory(app.static_folder, "player.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/p/<token>/app.webmanifest")
def player_webmanifest(token):
    s = screen_by_token(token)
    data = {"name": f"Signage - {s['name']}", "short_name": "Signage", "start_url": f"/p/{token}",
            "scope": f"/p/{token}", "display": "fullscreen", "orientation": "any",
            "background_color": "#000000", "theme_color": "#000000",
            "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}
    return Response(json.dumps(data), mimetype="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/api/player/<token>/manifest")
def player_manifest(token):
    s = screen_by_token(token)
    resp = jsonify(build_manifest(s))
    resp.headers["Cache-Control"] = "no-store"
    return resp


APP_KEYS = {"appVersion": str, "android": str, "model": str, "net": str, "ramTotalMb": int,
            "ramAvailMb": int, "storageFreeMb": int, "uptimeMin": int, "scale": int}


def clean_app_info(raw):
    """Device health reported by the optional Android app: known keys only, bounded values."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, t in APP_KEYS.items():
        v = raw.get(k)
        if v is None:
            continue
        if t is int:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = max(0, min(int(v), 10**9))
        else:
            out[k] = clean(v, 60)
    return out


@app.post("/api/player/<token>/heartbeat")
def player_heartbeat(token):
    s = screen_by_token(token)
    d = body()
    info = {"playing": d.get("playing") if isinstance(d.get("playing"), dict) else {},
            "version": clean(d.get("version"), 40), "player_version": clean(d.get("player_version"), 20),
            "viewport": clean(d.get("viewport"), 20), "ua": clean(d.get("ua"), 300),
            "online": bool(d.get("online", True)), "cached": d.get("cached") if isinstance(d.get("cached"), (int, float)) else None}
    app_info = clean_app_info(d.get("app"))
    if app_info:
        info["app"] = app_info
    for k, v in list(info["playing"].items()):
        info["playing"][k] = clean(v, 120)
    cmds = json.loads(s["commands"])
    run("UPDATE screens SET last_seen=?, last_info=?, last_ip=?, commands='[]' WHERE id=?",
        (now(), json.dumps(info), request.remote_addr, s["id"]))
    return jsonify({"version": build_manifest(s)["version"], "commands": cmds})


@app.post("/api/player/<token>/screenshot")
def player_screenshot(token):
    s = screen_by_token(token)
    data = request.get_data(cache=False)
    if not data or len(data) > 2 * 1024 * 1024 or data[:3] != b"\xff\xd8\xff":
        return err("Expected a JPEG under 2MB")
    with open(os.path.join(SHOT_DIR, f"{s['id']}.jpg"), "wb") as f:
        f.write(data)
    run("UPDATE screens SET shot_at=? WHERE id=?", (now(), s["id"]))
    return jsonify({"ok": True})


@app.get("/m/<token>/<int:mid>")
def player_media(token, mid):
    s = screen_by_token(token)
    m = q1("SELECT * FROM media WHERE id=? AND client_id=? AND filename IS NOT NULL", (mid, s["client_id"]))
    if not m:
        abort(404)
    return _send_media(m)


# --------------------------------------------------------------------------- dashboard + misc
@app.get("/")
def dashboard():
    resp = send_from_directory(app.static_folder, "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/healthz")
def healthz():
    q1("SELECT 1")
    return jsonify({"ok": True, "player_version": PLAYER_VERSION})


@app.errorhandler(413)
def too_big(_e):
    return err(f"File too large (limit {MAX_UPLOAD_MB} MB)", 413)


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith(("/api/", "/m/", "/p/")):
        return err("Not found", 404)
    return Response("Not found", 404)


def create_admin(email, password, name="Admin"):
    con = sqlite3.connect(DB_PATH)
    try:
        con.execute("INSERT INTO users(email,name,pw_hash,role,created_at) VALUES(?,?,?,?,?)",
                    (email, name, generate_password_hash(password), "admin", now()))
        con.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        con.close()


def bootstrap_admin():
    e, p = os.environ.get("ADMIN_EMAIL"), os.environ.get("ADMIN_PASSWORD")
    con = sqlite3.connect(DB_PATH)
    has = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    con.close()
    if e and p and not has:
        create_admin(e, p)


bootstrap_admin()

if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "create-admin":
        print("created" if create_admin(sys.argv[2], sys.argv[3]) else "email already exists")
    else:
        app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")), threaded=True)
