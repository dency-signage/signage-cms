/* Signage web player. Opened full-screen on the standee at /p/<screen-token>.
 * Pulls its configuration from the CMS, caches media for offline playback, resolves the
 * schedule locally (so it keeps following the schedule without internet), reports
 * status via heartbeat and can upload a preview screenshot.
 */
(() => {
  'use strict';
  const PLAYER_VERSION = '1.1.0';
  const token = location.pathname.split('/').filter(Boolean)[1];
  const API = '/api/player/' + token;
  const $ = (id) => document.getElementById(id);
  const wrap = $('wrap'), tickerEl = $('ticker'), trackEl = $('track'), idleEl = $('idle');
  const tickStyle = document.createElement('style');
  document.head.appendChild(tickStyle);
  $('webmanifest').href = `/p/${token}/app.webmanifest`;
  document.addEventListener('contextmenu', (e) => e.preventDefault());

  // Optional Android kiosk app: it injects window.AndroidSignage and puts a per-launch key in the URL hash
  // (#k=...). Without the key (e.g. a third-party iframe) the bridge is not used. '?lite=1' = low-power mode.
  const appKey = ((/[#&]k=([A-Za-z0-9]+)/).exec(location.hash) || [])[1] || '';
  const bridge = appKey && window.AndroidSignage ? window.AndroidSignage : null;
  const lite = new URLSearchParams(location.search).get('lite') === '1';
  if (lite) document.documentElement.classList.add('lite');
  let alive = Date.now();   // refreshed every tick; the app's watchdog restarts a player that stops ticking

  let manifest = null;
  let cachedCount = null;

  // ------------------------------------------------------------------ zones
  function dispose(el) {
    if (!el) return;
    if (el.tagName === 'VIDEO') { try { el.pause(); el.removeAttribute('src'); el.load(); } catch (e) {} }
    el.remove();
  }

  class Zone {
    constructor(el) {
      this.el = el; this.items = []; this.key = ''; this.idx = -1; this.timer = null;
      this.layer = null; this.gen = 0; this.fails = 0; this.nowPlaying = '';
    }
    set(items, opts) {
      const key = JSON.stringify([items.map((i) => [i.id, i.url, i.duration, i.kind]), opts.fit, opts.muted]);
      if (key === this.key) return;
      this.key = key; this.items = items; this.opts = opts; this.idx = -1; this.fails = 0;
      this.stop();
      if (!items.length) { this.clear(); return; }
      this.next();
    }
    stop() { clearTimeout(this.timer); this.timer = null; this.gen++; }
    clear() {
      dispose(this.layer); this.layer = null; this.nowPlaying = '';
      [...this.el.querySelectorAll('.layer')].forEach(dispose);
    }
    next() {
      this.stop();
      const n = this.items.length;
      if (!n) return;
      this.idx = (this.idx + 1) % n;
      this.show(this.items[this.idx], this.gen);
    }
    show(it, gen) {
      const single = this.items.length === 1;
      const o = this.opts;
      let el;
      const stale = () => { if (this.gen !== gen) { dispose(el); return true; } return false; };
      const done = () => { if (this.gen === gen) this.next(); };
      const fail = () => {
        if (stale()) return;
        dispose(el);
        this.fails++;
        this.timer = setTimeout(done, this.fails >= this.items.length ? 10000 : 800);
      };
      let loadTimer = null;
      const ready = () => {
        clearTimeout(loadTimer);
        if (stale()) return;
        const old = this.layer;
        this.layer = el;
        this.nowPlaying = it.name;
        this.fails = 0;
        requestAnimationFrame(() => el.classList.add('on'));
        if (old) { old.classList.remove('on'); setTimeout(() => dispose(old), 700); }
        if (it.kind === 'video') {
          if (!single) {
            const len = isFinite(el.duration) && el.duration > 0 ? el.duration : 600;
            this.timer = setTimeout(done, (len + 15) * 1000); // safety net if 'ended' never fires
          }
        } else if (!single) {
          this.timer = setTimeout(done, it.duration * 1000);
        }
      };

      if (it.kind === 'image') {
        el = new Image();
        el.className = 'layer';
        el.style.objectFit = o.fit;
        el.onload = ready; el.onerror = fail;
        this.el.appendChild(el);
        el.src = it.url;
      } else if (it.kind === 'video') {
        el = document.createElement('video');
        el.className = 'layer';
        el.style.objectFit = o.fit;
        el.muted = o.muted; el.defaultMuted = o.muted;
        el.autoplay = true; el.playsInline = true; el.preload = 'auto'; el.loop = single;
        el.setAttribute('playsinline', '');
        el.addEventListener('playing', ready, { once: true });
        el.onended = () => { if (!single) done(); };
        el.onerror = fail;
        this.el.appendChild(el);
        el.src = it.url;
        const p = el.play();
        if (p && p.catch) p.catch(() => {
          if (!el.muted) { el.muted = true; el.play().catch(fail); } else fail();
        });
      } else {
        el = document.createElement('iframe');
        el.className = 'layer';
        el.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms allow-popups');
        el.onload = ready;
        this.el.appendChild(el);
        el.src = it.url;
      }
      loadTimer = setTimeout(() => { if (this.gen === gen && this.layer !== el) fail(); }, 25000);
    }
  }

  const zoneMain = new Zone($('z-main'));
  const zoneSide = new Zone($('z-side'));

  // ------------------------------------------------------------------ scheduling (local, tz-aware)
  const DAY = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
  function nowInTz(tz) {
    let parts;
    const opts = { weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
    try { parts = new Intl.DateTimeFormat('en-GB', { ...opts, timeZone: tz }).formatToParts(new Date()); }
    catch (e) { parts = new Intl.DateTimeFormat('en-GB', opts).formatToParts(new Date()); }
    const p = Object.fromEntries(parts.map((x) => [x.type, x.value]));
    return { day: DAY[p.weekday], min: parseInt(p.hour, 10) * 60 + parseInt(p.minute, 10) };
  }
  const toMin = (s) => parseInt(s.slice(0, 2), 10) * 60 + parseInt(s.slice(3), 10);
  function ruleActive(r, day, min) {
    const s = toMin(r.start), e = toMin(r.end);
    if (s === e) return r.days.includes(day);               // same start/end = all day
    if (s < e) return r.days.includes(day) && min >= s && min < e;
    return (r.days.includes(day) && min >= s) || (r.days.includes((day + 6) % 7) && min < e); // overnight
  }
  function pickMain() {
    const { day, min } = nowInTz(manifest.screen.tz);
    for (const r of manifest.rules) {
      if (manifest.playlists[String(r.playlist_id)] && ruleActive(r, day, min)) return r.playlist_id;
    }
    return manifest.default_playlist_id;
  }
  function applyContent() {
    alive = Date.now();
    if (!manifest) return;
    const s = manifest.screen;
    const opts = { fit: s.fit, muted: s.muted };
    const mainItems = manifest.playlists[String(pickMain())] || [];
    zoneMain.set(mainItems, opts);
    const split = s.layout === 'split';
    zoneSide.set(split ? (manifest.playlists[String(manifest.split_playlist_id)] || []) : [], { fit: s.fit, muted: true });
    const empty = !mainItems.length && !(split && zoneSide.items.length);
    idleEl.style.display = empty ? 'flex' : 'none';
  }

  // ------------------------------------------------------------------ layout, rotation, ticker
  function applyTicker(t) {
    if (!t.enabled) { tickerEl.classList.remove('on'); return; }
    tickerEl.classList.add('on');
    const h = Math.max(40, Math.round(wrap.offsetHeight * 0.055));
    tickerEl.style.height = h + 'px';
    tickerEl.style.background = t.bg; tickerEl.style.color = t.fg;
    tickerEl.style.fontSize = Math.round(h * 0.5) + 'px';
    trackEl.textContent = t.text;
    const W = tickerEl.offsetWidth, tw = trackEl.offsetWidth;
    const speed = t.speed * (W / 40); // px per second
    trackEl.style.animation = 'none';
    void trackEl.offsetWidth;
    tickStyle.textContent = `@keyframes tick{from{transform:translate(${W}px,-50%)}to{transform:translate(-${tw}px,-50%)}}`;
    trackEl.style.animation = `tick ${(W + tw) / speed}s linear infinite`;
  }
  function applyLayout() {
    if (!manifest) return;
    const s = manifest.screen, w = innerWidth, h = innerHeight, r = s.rotation;
    const swap = r === 90 || r === 270;
    wrap.style.width = (swap ? h : w) + 'px';
    wrap.style.height = (swap ? w : h) + 'px';
    wrap.style.transform = r === 0 ? 'none' : r === 90 ? `translateX(${w}px) rotate(90deg)`
      : r === 180 ? `translate(${w}px,${h}px) rotate(180deg)` : `translateY(${h}px) rotate(270deg)`;
    const split = s.layout === 'split';
    $('z-main').style.flex = split ? `${s.split_ratio} 1 0` : '1 1 0';
    $('z-side').style.flex = `${100 - s.split_ratio} 1 0`;
    $('z-side').classList.toggle('hidden', !split);
    $('idle-name').textContent = s.name;
    document.title = s.name;
    applyTicker(s.ticker);
  }
  let rz = null;
  window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(applyLayout, 200); });

  // ------------------------------------------------------------------ offline media cache
  let precaching = false, precacheAgain = false;
  async function precache() {
    if (!('caches' in window) || !manifest) return;
    if (precaching) { precacheAgain = true; return; }
    precaching = true;
    try {
      do {
        precacheAgain = false;
        const urls = [...new Set(Object.values(manifest.playlists).flat()
          .filter((i) => i.kind !== 'web').map((i) => i.url))];
        const cache = await caches.open('media-v1');
        for (const req of await cache.keys()) {
          if (!urls.includes(new URL(req.url).pathname)) await cache.delete(req);
        }
        let n = 0;
        for (const u of urls) {
          if (await cache.match(u)) { n++; continue; }
          try { const r = await fetch(u); if (r.ok) { await cache.put(u, r); n++; } } catch (e) { /* retry next cycle */ }
        }
        cachedCount = n;
      } while (precacheAgain);
    } finally { precaching = false; }
  }

  // ------------------------------------------------------------------ manifest + heartbeat
  async function loadManifest() {
    try {
      const r = await fetch(API + '/manifest', { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const m = await r.json();
      try { localStorage.setItem('manifest:' + token, JSON.stringify(m)); } catch (e) {}
      return m;
    } catch (e) {
      try { return JSON.parse(localStorage.getItem('manifest:' + token)); } catch (e2) { return null; }
    }
  }
  async function refresh() {
    const m = await loadManifest();
    if (!m || (manifest && m.version === manifest.version)) return;
    if (m.player_version !== PLAYER_VERSION) {
      const last = +sessionStorage.getItem('pv-reload') || 0;
      if (Date.now() - last > 600000) { sessionStorage.setItem('pv-reload', Date.now()); location.reload(); return; }
    }
    manifest = m;
    applyLayout();
    applyContent();
    precache();
  }

  function appInfo() {
    if (!bridge) return undefined;
    try { return JSON.parse(bridge.info(appKey)); } catch (e) { return undefined; }
  }

  async function beat() {
    const payload = {
      app: appInfo(),
      playing: { main: zoneMain.nowPlaying, side: zoneSide.nowPlaying },
      version: manifest ? manifest.version : '', player_version: PLAYER_VERSION,
      viewport: `${innerWidth}x${innerHeight}`, ua: navigator.userAgent, cached: cachedCount,
    };
    try {
      const r = await fetch(API + '/heartbeat', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      if (!r.ok) return;
      const d = await r.json();
      for (const c of d.commands || []) {
        if (c === 'reload') setTimeout(() => location.reload(), 300);
        if (c === 'restart_app') {
          if (bridge) { try { bridge.restart(appKey); } catch (e) { location.reload(); } }
          else setTimeout(() => location.reload(), 300);
        }
        if (c === 'screenshot') shot();
      }
      if (!manifest || d.version !== manifest.version) refresh();
    } catch (e) { /* offline: keep playing from cache */ }
  }

  // ------------------------------------------------------------------ screenshot (composited preview)
  function drawFit(g, src, sw, sh, x, y, w, h, fit) {
    if (!sw || !sh) return;
    const k = fit === 'cover' ? Math.max(w / sw, h / sh) : Math.min(w / sw, h / sh);
    const dw = sw * k, dh = sh * k;
    g.save(); g.beginPath(); g.rect(x, y, w, h); g.clip();
    g.drawImage(src, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh);
    g.restore();
  }
  async function shot() {
    if (!manifest) return;
    if (bridge && bridge.capture) {            // true screen capture from the Android app (includes video + web pages)
      try {
        const b64 = bridge.capture(appKey);
        if (b64) {
          const bin = atob(b64), u8 = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
          const r = await fetch(API + '/screenshot', { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: u8 });
          if (r.ok) return;
        }
      } catch (e) { /* fall back to the canvas preview below */ }
    }
    try {
      const W = 540, lw = wrap.offsetWidth, lh = wrap.offsetHeight, k = W / lw;
      const c = document.createElement('canvas');
      c.width = W; c.height = Math.round(lh * k);
      const g = c.getContext('2d');
      g.fillStyle = '#000'; g.fillRect(0, 0, c.width, c.height);
      for (const z of [zoneMain, zoneSide]) {
        if (z.el.classList.contains('hidden') || !z.layer) continue;
        const x = z.el.offsetLeft * k, y = z.el.offsetTop * k, w = z.el.offsetWidth * k, h = z.el.offsetHeight * k;
        const l = z.layer;
        if (l.tagName === 'IMG') drawFit(g, l, l.naturalWidth, l.naturalHeight, x, y, w, h, manifest.screen.fit);
        else if (l.tagName === 'VIDEO') drawFit(g, l, l.videoWidth, l.videoHeight, x, y, w, h, manifest.screen.fit);
        else {
          g.fillStyle = '#1f2937'; g.fillRect(x, y, w, h);
          g.fillStyle = '#9ca3af'; g.font = `${Math.round(w / 18)}px sans-serif`; g.textAlign = 'center';
          g.fillText('web page (no preview)', x + w / 2, y + h / 2);
        }
      }
      if (tickerEl.classList.contains('on')) {
        const t = manifest.screen.ticker, ty = tickerEl.offsetTop * k, th = tickerEl.offsetHeight * k;
        g.fillStyle = t.bg; g.fillRect(0, ty, W, th);
        g.fillStyle = t.fg; g.font = `600 ${Math.round(th * 0.5)}px sans-serif`; g.textBaseline = 'middle';
        g.fillText(t.text, 8, ty + th / 2, W - 16);
      }
      const blob = await new Promise((res) => c.toBlob(res, 'image/jpeg', 0.7));
      if (blob) await fetch(API + '/screenshot', { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: blob });
    } catch (e) { /* ignore */ }
  }

  // The first page load happens before the service worker controls the page, so the shell
  // (this page, player.js, manifest) must be stored explicitly or a reboot while offline shows nothing.
  async function cacheShell() {
    if (!('caches' in window)) return;
    try {
      const cache = await caches.open('shell-v1');
      for (const u of [location.pathname, '/static/player.js', API + '/manifest', `/p/${token}/app.webmanifest`]) {
        const r = await fetch(u, { cache: 'reload' });
        if (r.ok) await cache.put(u, r);
      }
    } catch (e) { /* offline or no storage */ }
  }

  // ------------------------------------------------------------------ start up
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
  if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
  async function keepAwake() {
    try { if ('wakeLock' in navigator) await navigator.wakeLock.request('screen'); } catch (e) {}
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) keepAwake(); });
  window.addEventListener('online', beat);
  keepAwake();

  refresh().then(beat).then(cacheShell);
  setInterval(cacheShell, 6 * 3600 * 1000);
  setInterval(applyContent, 10000);
  setInterval(beat, 30000);
  setTimeout(shot, 20000);
  setInterval(shot, lite ? 600000 : 300000);
  window.__player = { zoneMain, zoneSide, shot, get alive() { return alive; }, get manifest() { return manifest; } }; // for diagnostics/tests
})();
