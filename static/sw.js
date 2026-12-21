/* Service worker for the signage player.
 * - player shell, player.js and manifest: network first, fall back to cache (so a reboot while offline still plays)
 * - /m/ media files: cache first (the page pre-downloads them), with HTTP Range support for <video>
 * Requires HTTPS (or localhost).
 */
const SHELL = 'shell-v1';
const MEDIA = 'media-v1';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

async function networkFirst(req) {
  const cache = await caches.open(SHELL);
  try {
    const res = await fetch(req);
    if (res && res.ok) cache.put(new URL(req.url).pathname, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(req, { ignoreSearch: true });
    if (hit) return hit;
    throw err;
  }
}

async function rangeFromCache(req, hit) {
  const range = req.headers.get('range');
  if (!range) return hit;
  const m = /bytes=(\d*)-(\d*)/.exec(range);
  if (!m) return hit;
  const blob = await hit.blob();
  const size = blob.size;
  let start = m[1] === '' ? Math.max(0, size - parseInt(m[2], 10)) : parseInt(m[1], 10);
  let end = m[1] === '' || m[2] === '' ? size - 1 : Math.min(parseInt(m[2], 10), size - 1);
  if (start >= size || start > end) {
    return new Response(null, { status: 416, headers: { 'Content-Range': `bytes */${size}` } });
  }
  return new Response(blob.slice(start, end + 1), {
    status: 206,
    headers: {
      'Content-Type': hit.headers.get('Content-Type') || 'application/octet-stream',
      'Content-Range': `bytes ${start}-${end}/${size}`,
      'Content-Length': String(end - start + 1),
      'Accept-Ranges': 'bytes',
    },
  });
}

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;

  if (url.pathname.startsWith('/m/')) {
    event.respondWith((async () => {
      const cache = await caches.open(MEDIA);
      const hit = await cache.match(url.pathname, { ignoreSearch: true });
      if (hit) return rangeFromCache(req, hit);
      return fetch(req);
    })());
    return;
  }
  if (/^\/p\/[^/]+$/.test(url.pathname) || url.pathname === '/static/player.js' ||
      /^\/api\/player\/[^/]+\/manifest$/.test(url.pathname)) {
    event.respondWith(networkFirst(req));
  }
});
